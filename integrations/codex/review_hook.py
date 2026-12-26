"""Optional local Codex turn guard. Read one event from stdin. Never parse transcripts."""

import argparse
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate import contracts
from gate.hook import CLIENT_ERROR, Hook, TESTER, registry, select_project, tool_failed
from gate.messages import (CHECK_INSTRUCTIONS, FOLLOWUP, REMINDER, ROLE_INSTRUCTIONS, START, TASK_PREFIX,
                           assignment_marker, context, deny, matches_phase, retry_marker)
from gate.persistence import review_status, update_session
from gate.progress import review_checks
from gate.session import DISPUTE_MESSAGE, ROLES, UNVERIFIED, Observation, StopDecision, digest
from gate.tools import ToolEffect, patch_in_project, patch_paths, tool_effect, tool_name
from gate.turn import MCP


def _hashed(value):
    return digest(value) if isinstance(value, str) and value else ""


def _result(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


def _in_progress(result):
    return result.get("status") in ("running", "pending")


def _findings(role, message, marker):
    """Refer to the objection lines without recording a reviewer's message."""
    activation = r"using timmy-(?:code-style|posd|ui) sha256=(?:[a-f0-9]{12}|unknown)"
    lines = [line for line in map(str.strip, message.splitlines()[1:])
             if line and line != marker and not re.fullmatch(activation, line)]
    report = contracts.digest([role, lines])[:12]
    return lines, tuple(f"review-{report}-{i+1}" for i in range(max(1, len(lines))))


def _delivery_key(name, owner, turn, identifier):
    return contracts.digest([name, owner or None, turn, identifier])


def _process_handle(data):
    handle = data.get("session_id")
    return str(handle) if type(handle) in (str, int) else ""


def _process(agent, data):
    handle = _process_handle(data)
    return "process/" + contracts.digest([agent, handle]) if handle else ""


def _continuation(text):
    """Desktop can echo a Stop response inside a hook_prompt element."""
    if text.startswith("<hook_prompt ") and text.endswith("</hook_prompt>"):
        return text.partition(">")[2].removesuffix("</hook_prompt>")
    return text


class Hooks:
    """Translate Codex deliveries and observations from the project into session facts."""

    def __init__(self, session, hook):
        self.session = session
        self.hook = hook
        self.now = time.time()

    def handle(self, event):
        name = event["hook_event_name"]
        session = self.session
        if name == "SessionStart":
            return self.instructions(name)
        if name == "Interrupt":
            if event.get("agent_id") or event.get("agent_type") or not session.turn:
                return {}
            if "turn_id" in event and _hashed(event["turn_id"]) != session.turn:
                return {}
            if self._duplicate(event):
                return {}
            if session.gate:
                self.hook.close(session.gate)
            session.reset()
            return {}
        session.closed = session.refusal(self.now)
        if name == "UserPromptSubmit":
            return self.submit(event)
        if name == "Stop":
            return self.stop(event)
        if name == "PreToolUse" and event.get("agent_type") == TESTER:
            return deny("Роль не может запускать эту операцию.")
        if name == "PreToolUse" and (session.closed or session.disputed):
            if tool_name(event["tool_name"]) == MCP and (event.get("tool_input") or {}).get("action") in ("status", "doctor"):
                self._duplicate(event)
                return {}
            return deny(DISPUTE_MESSAGE if session.disputed else session.closed)
        # A refusal seals the decision. An open dispute still collects
        # stop confirmations for the rest of the pair.
        if session.closed and name != "PostToolUse" and not session.busy:
            return {}
        if name in ("SubagentStart", "SubagentStop"):
            return self.child(event)
        if name in ("PreToolUse", "PostToolUse"):
            if name == "PostToolUse" and self._duplicate(event):
                return {}
            return self.tool(event)
        return {}

    def submit(self, event):
        if event.get("agent_id") or event.get("agent_type"):
            return {}
        session = self.session
        turn = digest(event["turn_id"])
        cwd = digest(event["cwd"])
        prompt = event.get("prompt") or ""
        if self._duplicate(event):
            return self.instructions("UserPromptSubmit") if session.turn == turn else {}
        reminder = _hashed(_continuation(prompt))
        if session.resume_prompt(cwd, turn, reminder):
            if session.disputed or session.closed:
                return context("UserPromptSubmit", DISPUTE_MESSAGE if session.disputed else session.closed)
            message = FOLLOWUP[session.phase]
            if session.skip and not session.requested:
                message = session.missing() or START
            if session.gate:
                message += " " + self.hook.instruction(session.gate)
            return context("UserPromptSubmit", message)
        if session.gate:
            self.hook.close(session.gate)
        session.reset()
        session.requests += 1
        session.turn = turn
        session.prompt_cwd = cwd
        session.gate = self.hook.open(event["cwd"], prompt)
        return self.instructions("UserPromptSubmit")

    def instructions(self, name):
        session = self.session
        message = START if session.skip and not session.requested else FOLLOWUP[session.phase]
        if session.gate:
            message += " " + self.hook.instruction(session.gate)
        return context(name, session.closed or message)

    def launch(self, args, call, fingerprint):
        session = self.session
        role = args["agent_type"]
        if args.get("fork_turns") != "none" or "fork_context" in args:
            return deny("Запусти без истории. Задай только fork_turns=none.")
        if not matches_phase(args, session.phase):
            return deny(f"Начни message строкой {session.phase}, а task_name с {TASK_PREFIX[session.phase]}. Используй новую пару.")
        if session.gate and not str(args.get("task_name", "")).startswith(TASK_PREFIX[session.phase]):
            return deny(f"Укажи task_name с префиксом {TASK_PREFIX[session.phase]}.")
        if session.gate and (session.gate.managed or session.gate.client) and not call:
            return deny("Нужен идентификатор вызова spawn_agent.")
        if not session.gate:
            session.skip = False
        if reason := session.can_launch(role):
            return deny(reason)
        ticket = ""
        if role in session.retry_offers:
            prefix = TASK_PREFIX[session.phase] + "retry_"
            marker = assignment_marker(args, prefix)
            ticket = session.retry_offers[role]
            if not marker or not ticket or digest(role + marker) != ticket:
                token = secrets.token_hex(8)
                marker = "review-id: " + token
                session.retry_offers[role] = digest(role + marker)
                return deny(
                    f"Запуск {role} требует подтверждения. Повтори spawn_agent без истории. "
                    f"Укажи task_name={prefix}{token}. "
                    f"В message первая строка {session.phase}, вторая строка ровно «{marker}». "
                    "Попроси ревьюера повторить вторую строку сразу под вердиктом."
                )
            session.retry_offers[role] = ""
        session.launch(role, call, ticket, self.now, fingerprint=fingerprint)
        return {}

    def participant_client(self, launch):
        """A child keeps its original trust requirement across parent interrupts."""
        if launch:
            return self.hook.verify_client(launch) if launch.client else ""
        gate = self.session.gate
        if gate:
            self.hook.require_client(gate)
            return gate.client
        return ""

    def reject_client(self):
        session = self.session
        session.revoke()
        session.fail(CLIENT_ERROR)
        if session.gate:
            session.gate.lose_events(CLIENT_ERROR)

    def child(self, event):
        session = self.session
        role = event.get("agent_type")
        start = event["hook_event_name"] == "SubagentStart"
        agent = digest(event["agent_id"])
        turn = _hashed(event.get("turn_id"))
        message = event.get("last_assistant_message") or ""
        gate = session.gate
        if self._duplicate(event):
            pending = session.pending.get(agent, {}).get(turn)
            if not start and not session.closed and pending and pending.get("delivery") == contracts.digest(event):
                return self.pending(agent, pending)
            return {}
        if session.workers.ignores(role, agent, turn, start):
            return {}
        if (agent in session.retired_agents and not session.assignment(role, agent)
                and agent not in session.workers.agents and not session.workers.assignment(agent)):
            return {}
        launch = session.participant(agent, role=role)
        if launch and launch.role != role:
            return {}
        try:
            client = self.participant_client(launch)
        except (ValueError, KeyError, OSError):
            self.reject_client()
            return {"systemMessage": session.closed}
        if role not in ROLES and not client and (not gate or launch and not launch.run):
            session.worker_event(role, agent, turn, start)
            return {}
        if start:
            if role in ROLES:
                session.apply(Observation("start", role, agent, turn))
                text = ROLE_INSTRUCTIONS[role]
                if not gate:
                    text += CHECK_INSTRUCTIONS
                if questions := session.review_questions():
                    text += (" Проверь каждое замечание на текущей версии. Для PASS укажи для каждого "
                             "из следующих ID отдельную строку «ID: как проверено и что получилось». "
                             + ", ".join(questions))
                if role in session.retry_offers:
                    text += " Если во второй строке задания есть review-id, повтори эту строку без изменений сразу под вердиктом."
                return context("SubagentStart", text)
            return self.participant(role, agent, turn)
        if role not in ROLES:
            if not client:
                return self.participant(role, agent, turn, message)
            observation = dict(role=role, agent=agent, turn=turn)
            if role == TESTER:
                observation["packet"] = self.hook.tester_result(gate, message)
        else:
            verdict = message.partition("\n")[0].strip()
            if verdict not in {"PASS", "CHANGES", "DISPUTED"} or (
                    verdict == "PASS" and gate and not gate.answers(role, message, session.review_questions())):
                verdict = "OPEN"
            marker = retry_marker(message)
            lines, findings = _findings(role, message, marker) if verdict == "CHANGES" else ([], ())
            observation = asdict(Observation("finish", role, agent, turn, verdict,
                                             digest(role + marker) if marker else "", finding=findings))
            if not client:
                if self._repeat_effect(event, ["verdict", observation, message]):
                    return {}
                if not gate and lines:
                    observation["checks"] = review_checks(event["cwd"], lines, findings)
                session.apply(Observation(**observation))
                return {}
            session.outcome.clear()
        observation["delivery"] = contracts.digest(event)
        return self.pending(agent, observation)

    def _repeat_effect(self, event, effect):
        """Index all weaker identities too. A replay may lack a call or delivery ID."""
        deliveries = self.session.deliveries
        key = contracts.digest([effect, "turn", event.get("turn_id")])
        repeated = key in deliveries
        deliveries[key] = "effect"
        if delivery := event.get("hook_run_id"):
            key = contracts.digest([effect, "delivery", delivery])
            repeated = key in deliveries
            deliveries[key] = "effect"
        return repeated and not event.get("tool_use_id")

    @staticmethod
    def _operation_key(event, call):
        if not call and event.get("hook_run_id"):
            return "delivery/" + digest(event["hook_run_id"])
        return call

    def _delivery(self, event):
        post_tool = tool_name(event["tool_name"]) if event["hook_event_name"] == "PostToolUse" else ""
        raw = event.get("tool_response")
        if post_tool in ("spawn_agent", "Agent") and (tool_failed(raw) or tool_failed(_result(raw))):
            refusal = ["refusal", post_tool, event.get("agent_id"), event.get("agent_type"), event.get("tool_input")]
            if self._repeat_effect(event, refusal):
                return "", "", True
        identifier = event.get("hook_run_id")
        if event["hook_event_name"] in ("PreToolUse", "PostToolUse") and event.get("tool_use_id"):
            identifier = ["tool_use_id", event["tool_use_id"]]
            event = {k: v for k, v in event.items() if k != "hook_run_id"}
        if not identifier:
            return "", "", False
        key = _delivery_key(event["hook_event_name"], event.get("agent_id"), event.get("turn_id"), identifier)
        if post_tool == "close_agent" and event.get("tool_use_id") and _in_progress(_result(raw)):
            # Once the call has a final reply, late progress must not start another close.
            if key in self.session.deliveries:
                return "", "", True
            key = contracts.digest([key, "progress", raw])
        if post_tool in ("Bash", "write_stdin"):
            result = _result(raw)
            running, exited = self._command_status(result)
            if not exited and not _process_handle(result):
                call = self._operation_key(event, _hashed(event.get("tool_use_id")))
                operation = self.session.operations.get(call)
                # Output can be replayed after the exit. Reserve the call key for its final result.
                update = contracts.digest([key, "progress", raw])
                if running or update in self.session.deliveries or (operation and operation.phase == "RUNNING"):
                    key = update
        content = contracts.digest(event)
        previous = self.session.deliveries.get(key)
        original = previous["event"] if isinstance(previous, dict) else previous
        if original and original != content:
            self.session.fail("Повтор события с другими данными.")
        if self.session.gate and event.get("tool_use_id") and event.get("tool_name"):
            content = dict(event=content, operation=contracts.digest([self.session.gate.run, tool_name(event["tool_name"])]))
        return key, content, bool(previous)

    def missing_tool_event(self, operations):
        """Use the accepted deliveries from this run, including commands of closed children."""
        for owner, turn, call, tool in operations:
            expected = contracts.digest([self.session.gate.run, tool])
            for name in ("PreToolUse", "PostToolUse"):
                key = _delivery_key(name, owner, turn, ["tool_use_id", call])
                proof = self.session.deliveries.get(key)
                if not isinstance(proof, dict) or proof["operation"] != expected:
                    return f"Нет подтверждения {name} операции Codex."
        return ""

    def _duplicate(self, event):
        key, content, repeated = self._delivery(event)
        if key and not repeated:
            self.session.deliveries[key] = content
        return repeated

    def participant(self, role, agent, turn, message=None):
        session = self.session
        gate = session.gate
        if role == TESTER:
            self.hook.tester_event(gate, message is None, agent, turn, message)
        elif not session.worker_event(role, agent, turn, message is None) and message is None:
            gate.lose_events("Нет соответствующего запуска исполнителя.")
        return {}

    def pending(self, owner, observation):
        token = secrets.token_hex(16)
        if not owner:
            self.session.pending.pop(owner, None)
        self.session.pending.setdefault(owner, {})[observation["turn"]] = dict(observation, marker=digest(token))
        return {"systemMessage": "timmy-stop/1 " + token}

    def tool(self, event):
        session = self.session
        tool = tool_name(event["tool_name"])
        args = event.get("tool_input") or {}
        role = event.get("agent_type")
        gate = session.gate
        status = gate.command("status") if gate and not (gate.prompt_hash or role or event.get("agent_id")) else ""
        effect = tool_effect(tool, args, status_command=status)
        pre = event["hook_event_name"] == "PreToolUse"
        # A reviewer's or tester's call is never a receipt for the parent's operation.
        agent = _hashed(event.get("agent_id"))
        if role == TESTER and session.gate:
            if session.closed or (effect == ToolEffect.READ and agent in session.retired_agents):
                return {}
            session.gate.lose_events("Тестировщик вызвал инструмент. Независимость проверки не подтверждена.")
            session.revoke()
            return {"systemMessage": session.gate.loss_reason}
        if role and agent and role != TESTER:
            turn = _hashed(event.get("turn_id"))
            if role in ROLES and not session.closed and (effect == ToolEffect.READ or tool == "send_message"):
                if pre and self._duplicate(event):
                    return {}
                if tool == "send_message":
                    session.apply(Observation("tool", role, agent, turn))
                else:
                    session.apply(Observation("read", role, agent, digest(event["turn_id"]), shell=tool == "Bash"))
                return {}
            if not pre and role not in ROLES and effect == ToolEffect.MAY_WRITE:
                # The operation owns this reply. A mismatched turn cannot establish a resume.
                if self._operation_key(event, _hashed(event.get("tool_use_id"))) in session.operations:
                    turn = ""
            session.apply(Observation("tool", role, agent, turn))
        if role in ROLES:
            if session.closed:
                return {}
            if pre:
                return deny(ROLE_INSTRUCTIONS[role])
            if effect != ToolEffect.CONTROL:
                self.unobserved_write()
            return {}
        action = effect == ToolEffect.MAY_WRITE or tool in {"Bash", "spawn_agent", "Agent", "close_agent"}
        if pre and not action and gate and event.get("tool_use_id"):
            self._duplicate(event)
        if not pre or not action:
            return self._apply_tool(event, tool, args, effect)
        if not role and not event.get("agent_id") and digest(event["turn_id"]) != session.turn:
            return deny("Запрос операции относится к другому ходу.")
        key, content, repeated = self._delivery(event)
        if repeated:
            return deny("Операция уже зарегистрирована.")
        response = self._apply_tool(event, tool, args, effect)
        # A refusal grants no permission. The same call may become valid after freeze.
        if key and response.get("hookSpecificOutput", {}).get("permissionDecision") != "deny":
            session.deliveries[key] = content
        return response

    def _apply_tool(self, event, tool, args, effect):
        session = self.session
        pre = event["hook_event_name"] == "PreToolUse"
        call = _hashed(event.get("tool_use_id"))
        role = event.get("agent_type")
        agent = _hashed(event.get("agent_id"))
        turn = digest(event["turn_id"])
        gate = session.gate
        parent = not agent and not role and turn == session.turn
        spawn = tool in {"spawn_agent", "Agent"}
        actor = contracts.digest([role, agent])
        polled = _process(actor, args) if tool == "write_stdin" else ""
        owner = contracts.digest([actor, turn, tool, polled])
        fingerprint = ""
        if spawn and not call:
            fingerprint = owner = contracts.digest([owner, args])
        key = self._operation_key(event, call)
        if tool == "close_agent":
            if not role and not agent:
                return self.cancel(event, pre, owner, call, parent)
            return {}
        operation = session.operations.get(key)
        if not pre and operation:
            if operation.phase == "FINISHED":
                if operation.owner != owner and effect == ToolEffect.MAY_WRITE and not session.closed:
                    self.unobserved_write()
                return {}
            if operation.owner != owner:
                return {}
            self.command_result(event, tool, key, owner, actor, polled)
            if gate and operation.run == gate.run and not session.closed:
                self.hook.finish_write(gate, tool, event.get("tool_response"))
                return {"systemMessage": gate.loss_reason} if gate.loss_reason else {}
            if operation.run or gate or session.closed:
                return {}
        target = args.get("agent_type", "") if spawn else ""
        if not pre and spawn and call and not target:
            target = next((entry.role for entry in session.assignments if entry.call == call), "")
        tester = gate and call and call == gate.tester_call
        if not pre and spawn and (tester or target in ROLES):
            if role or agent:
                return {}
            raw = event.get("tool_response")
            result = _result(raw)
            child = _hashed(result.get("agent_id"))
            failed = tool_failed(raw) or tool_failed(result)
            # In a managed session only app-server binds a name to its actual thread.
            if tester:
                self.hook.tester_launch_result(gate, turn, child, failed=failed)
                if gate.loss_reason:
                    session.fail(gate.loss_reason)
            else:
                session.response(call, turn, target, child, failed=failed, origin=_hashed(result.get("turn_id")),
                                 observation_only=True, fingerprint=fingerprint)
            return {}
        if not pre and spawn and target not in ROLES and self.worker_response(event, owner, call, target):
            return {}
        if session.closed:
            return {}
        if target in ROLES:
            if not pre:
                return {}
            if not parent:
                return deny("Ревью запрашивает основной агент текущего хода.")
            if gate:
                try:
                    if not session.skip:
                        self.hook.admit(gate)
                        session.progress("admission")
                    else:
                        gate.require_events()
                        self.hook.require_client(gate)
                except (OSError, ValueError, KeyError, TypeError) as cause:
                    session.revoke()
                    return deny(str(cause))
            if session.used(call):
                return deny("Запуск уже зарегистрирован.")
            return self.launch(args, call, fingerprint)
        if tool == "wait_agent":
            if not pre and parent and call and _result(event.get("tool_response")).get("timed_out") is False:
                session.wait(call)
            return {}
        if pre and spawn and args.get("agent_type", "default") not in ("worker", "explorer", "default", TESTER):
            return deny("Неизвестная роль исполнителя. Проверь регистрацию событий.")
        if gate:
            return self.gate_tool(event, turn, tool, effect, parent, owner)
        if spawn:
            if session.used(call):
                return deny("Запуск уже зарегистрирован.")
            session.launch_worker(target or "default", owner, call, turn)
            return {}
        if effect == ToolEffect.CONTROL:
            return {}
        if effect == ToolEffect.READ and (tool != "Bash" or session.skip):
            return {}
        if pre:
            if session.used(key):
                return deny("Операция уже зарегистрирована.")
            profiles = registry(self.hook.directory)
            if profiles and effect != ToolEffect.READ:
                paths = patch_paths(args.get("command", args.get("patch", "")), event["cwd"]) if tool == "apply_patch" else []
                if not paths or any(select_project(profiles, path) for path in paths):
                    return deny("Открой подключённый проект через timmy-gate client.")
            session.start_operation(key, owner)
        elif not operation:
            self.command_result(event, tool, key, owner, actor, polled)
        if parent and session.rejected_rounds:
            if version := session.fix.observe(event, tool, call):
                session.correction(version)
        session.revoke()
        if session.skip:
            session.skip = False
            if not agent and not role:
                return context(event["hook_event_name"], REMINDER)
        return {}

    def worker_response(self, event, owner, call, target):
        """Settle an admitted launch even if its parent has been interrupted or refused."""
        session = self.session
        gate = session.gate
        raw = event.get("tool_response")
        result = _result(raw)
        agent = _hashed(result.get("agent_id"))
        launch = session.workers.reservation(owner, call, agent)
        if launch:
            if owner != launch.owner or target and target != launch.role:
                return True
        elif agent and agent in session.retired_agents:
            return True
        elif gate or session.closed:
            return False
        elif not (event.get("tool_input") or call):
            # An unidentified response with no arguments may belong to a reviewer.
            if session.ready:
                session.revoke()
            return True
        role = target or "default"
        failed = tool_failed(raw) or tool_failed(result)
        if session.workers.response(launch, role, owner, call, agent, _hashed(result.get("turn_id")), failed):
            session.revoke()
        if gate and launch and launch.run == gate.run and not session.closed:
            self.hook.finish_write(gate, event["tool_name"], raw)
        return True

    def unobserved_write(self):
        session = self.session
        session.revoke()
        session.skip = False
        if session.gate:
            session.gate.lose_events()

    @staticmethod
    def _command_status(result):
        code = result.get("exit_code", result.get("exitCode"))
        running = _in_progress(result)
        return running, not running and type(code) is int

    def command_result(self, event, tool, call, owner, actor, polled):
        result = _result(event.get("tool_response"))
        process = _process(actor, result) if tool in ("Bash", "write_stdin") else ""
        running, exited = self._command_status(result)
        self.session.command_result(call, owner, process=process, running=running, polled=polled,
                                    exited=exited and not process)

    def cancel(self, event, pre, owner, call, current):
        target = (event.get("tool_input") or {}).get("id")
        agent = _hashed(target)
        if not agent:
            return {}
        session = self.session
        request = contracts.digest([owner, call, None if call else agent])
        # A previous parent may finish only its own identified request.
        if not current and (pre or not call or request not in session.close_requests):
            return {}
        if call and session.deliveries.setdefault("close/" + call, owner) != owner:
            return deny("ID отмены уже использован в другом ходе.") if pre else {}
        if request not in session.close_requests:
            # A reply missing the request's ID cannot authorize a fresh snapshot.
            if not session.request_close(request, owner, agent, call, standalone=not pre):
                return deny("Дождись ответа на предыдущую отмену этого агента.") if pre else {}
        elif pre:
            return deny("Отмена уже зарегистрирована.")
        if pre:
            return {}
        result = _result(event.get("tool_response"))
        if _in_progress(result):
            return {}
        closed = result.get("status") == "closed" and result.get("agent_id", target) == target
        if closed:
            try:
                if session.gate:
                    self.hook.require_client(session.gate)
                for launch in session.closing_launches(request):
                    self.participant_client(launch)
            except (OSError, ValueError, KeyError):
                self.reject_client()
                closed = False
        if closed and self._repeat_effect(event, ["close", agent]):
            closed = False
        session.confirm_close(request, agent if closed else "")
        return {}

    def gate_tool(self, event, turn, tool, effect, parent, owner):
        session = self.session
        gate = session.gate
        hook = self.hook
        pre = event["hook_event_name"] == "PreToolUse"
        args = event.get("tool_input") or {}
        role = event.get("agent_type")
        actor = _hashed(event.get("agent_id"))
        call = event.get("tool_use_id")
        spawn = tool in {"spawn_agent", "Agent"}
        target = args.get("agent_type", "default") if spawn else ""
        if tool == MCP:
            if not gate.prompt_hash or (pre and not parent):
                return deny("Quality Gate доступен только родителю текущей задачи.") if pre else {}
            if args.get("action") in ("doctor", "status"):
                return {}
            if not pre:
                # A blocked Stop can change the parent turn while the original call is in flight.
                if role or actor or turn != gate.mcp_call.get("parent", session.turn):
                    return {}
                if args.get("run", gate.run) != gate.run:
                    return {}
                try:
                    hook.require_client(gate)
                except ValueError:
                    session.revoke()
                    return {"systemMessage": gate.loss_reason}
                hook.finish_mcp(gate, call, args, event.get("tool_response"))
                if not gate.loss_reason and not gate.blocked_action and args.get("action") in ("begin", "freeze"):
                    session.progress(args["action"])
                return {"systemMessage": gate.loss_reason} if gate.loss_reason else {}
            if session.busy or session.disputed:
                return deny("Заверши текущий раунд ревью.")
            return self.reserve(call, hook.start_mcp, gate, call, args, turn)
        if target == TESTER:
            if not pre:
                return {}
            if gate.prompt_hash:
                return deny("Тестировщика запускает изолированный исполнитель Quality Gate.")
            if not parent or session.busy:
                return deny("Запуск разрешён только родителю текущего хода.")
            return self.reserve(call, hook.start_tester, gate, args, call, turn)
        if not spawn and effect != ToolEffect.MAY_WRITE:
            return {}
        if pre and tool == "apply_patch" and gate.managed:
            patch = args.get("command")
            if not isinstance(patch, str) or not patch_in_project(patch, event["cwd"], gate.root):
                return deny("Нужна однозначная правка внутри подключённого проекта.")
        if pre and gate.prompt_hash and (tool != "apply_patch" or not parent):
            return deny("В этом профиле правки разрешены только через apply_patch. Проверяй через MCP.")
        if pre and (session.reviewing or gate.prompt_hash and session.busy):
            return deny("Дождись завершения ревьюеров перед записью.")
        if not pre:
            self.unobserved_write()
            return {}
        worker = actor and session.workers.authorized(actor, role, turn, gate.client, run=gate.run)
        if session.disputed or not (parent or worker):
            return deny("Нет действующего разрешения на запись.")
        if spawn and session.workers.awaiting_start():
            return deny("Дождись завершения запуска агента.")
        return self.reserve(call, hook.start_write, gate, call, owner=owner, worker=target, turn=turn)

    def reserve(self, call, operation, *args, owner="", worker="", turn=""):
        session = self.session
        key = _hashed(call)
        if session.used(key):
            return deny("Операция уже зарегистрирована.")
        try:
            operation(*args)
        except (OSError, ValueError, KeyError, TypeError) as cause:
            return deny(str(cause))
        if worker:
            session.launch_worker(worker, owner, key, turn)
        else:
            if owner:
                session.start_operation(key, owner)
            else:
                session.issued.append(key)
            session.revoke()
        session.skip = False
        return {}

    def stop(self, event):
        session = self.session
        if event.get("agent_id") or event.get("agent_type"):
            return {}
        if session.turn != digest(event["turn_id"]) or session.prompt_cwd != digest(event["cwd"]):
            return {"systemMessage": UNVERIFIED}
        # Keep every identified delivery for the session, including questions
        # and terminal refusals. Only this request owns the decision itself.
        key = contracts.digest(event) if event.get("hook_run_id") else ""
        repeated = self._duplicate(event)
        if session.disputed or session.closed:
            decision = StopDecision()
        elif repeated:
            decision = session.replay_stop(key) or self.reminder(
                "Подтверди актуальное состояние новой остановкой.", stale=key not in session.stops)
        else:
            decision = self.decide_stop(event)
        session.record_stop(key, decision)
        return self.finish_parent(decision)

    def decide_stop(self, event):
        session = self.session
        gate = session.gate
        session.parent_confirmed = False
        message = event.get("last_assistant_message") or ""
        if gate and not gate.loss_reason:
            try:
                self.hook.require_client(gate)
            except ValueError:
                session.revoke()
        if gate and gate.loss_reason:
            session.fail(gate.loss_reason)
            return StopDecision()
        if session.question:
            return StopDecision()
        first, _, body = message.partition("\n")
        if session.rejected_rounds >= 2 and not session.busy and first.strip() == "DISPUTED" and body.strip():
            session.disputed = True
            return StopDecision()
        evidence, problem = {}, ""
        if gate and not session.skip:
            try:
                if gate.blocked_action in ("begin", "freeze") and not gate.busy():
                    session.fail(f"{gate.blocked_action} заблокирован. Уточни требования или проверь стенд.")
                    return StopDecision()
                if not session.busy and (pause := self.hook.pause(gate, message)):
                    session.revoke()
                    return StopDecision(pause=pause)
                if gate.admission:
                    state = self.hook.admit(gate)
                    evidence = self.evidence(state)
                elif gate.busy():
                    problem = "Проверь завершение всех операций и доставку событий."
                else:
                    problem = f"Проверь состояние через {gate.command('status')}."
            except (OSError, ValueError, KeyError, TypeError) as cause:
                problem = str(cause)
            if problem:
                session.revoke()
        stop = secrets.token_hex(32)
        problem = session.stop(evidence, problem, stop)
        if session.final:
            return StopDecision(approval=stop)
        if session.skip and not session.requested:
            reason = problem or "Дождись завершения исполнителей."
        else:
            reason = FOLLOWUP[session.phase] + (" " + problem if problem else "")
        return self.reminder(reason, problem)

    def reminder(self, reason, problem="", *, stale=False):
        session = self.session
        if not session.idle_reminders and "SubagentStart" in problem:
            reason += " Проверь доверие к хукам. Если события не приходят, полностью перезагрузи беседу."
        return session.offer_reminder(reason + " Запрос " + secrets.token_hex(8), problem, stale=stale)

    def evidence(self, state):
        gate = self.session.gate
        info = dict(revision=state["revision"], attempt=state["attempt"], key=state["key"],
                    candidate=state["result"]["inputs"]["candidate"], environment=state["environment"],
                    checks=contracts.digest(state["result"]), root=digest(gate.root),
                    deferred=bool(state["result"].get("deferred")), client=gate.client)
        if gate.client:
            info["installation"] = contracts.digest(
                contracts.decode((self.hook.directory / "installation.json").read_bytes()))
        return info

    def finish_parent(self, decision):
        """A redelivery keeps the decision but only the latest marker can confirm it."""
        reminder = decision.reminder
        session = self.session
        gate = session.gate
        rejection = DISPUTE_MESSAGE if session.disputed else session.closed
        result = {"decision": "block", "reason": reminder} if reminder else {}
        if gate and gate.client and not gate.loss_reason:
            result.update(self.pending("", dict(turn=session.turn, stop=session.final.get("stop"), pause=decision.pause,
                                                reminder=_hashed(reminder), rejected=bool(rejection))))
        elif rejection:
            session.pending.pop("", None)
            result["systemMessage"] = rejection
        return result

    def client_event(self, hooks, event):
        session = self.session
        gate = session.gate
        parent_stop = event["kind"] == "stop" and event["parent"]
        rejected = bool(session.closed or session.disputed)
        agent = digest(event["agent"])
        participant_stop = event["kind"] == "stop" and (agent in session.workers.agents or agent in session.pending)
        call = digest(event["call"]) if event["kind"] == "launch" else ""
        launch = None if event.get("parent") else session.participant(agent, call=call)
        if not hooks or (session.closed and not (parent_stop or participant_stop)):
            raise ValueError("Нет проверенного клиента для этого запуска.")
        if self.participant_client(launch) != hooks:
            raise ValueError("Нет проверенного клиента для этого запуска.")
        if not rejected and (expired := session.expire(self.now)):
            session.fail(expired)
            return
        if event["kind"] == "launch":
            parent = digest(event["parent_turn"])
            if launch := session.workers.by_call(call):
                if not session.workers.confirm(launch, hooks, parent, agent):
                    session.fail("Исполнитель не совпадает с запущенным агентом.")
            elif gate and call == gate.tester_call:
                gate.confirm_tester_launch(parent, agent)
                if gate.loss_reason:
                    session.fail(gate.loss_reason)
            elif not session.response(call, parent, "", agent):
                session.fail("Неизвестный вызов запуска агента.")
            return
        turn = digest(event["turn"])
        owner = "" if event["parent"] else agent
        if event["kind"] == "resume":
            session.outcome.clear()
            session.parent_confirmed = False
            role = launch.role if launch else session.seen.get(agent)
            if not owner:
                session.pending.pop(owner, None)
                return
            if role in ROLES:
                session.apply(Observation("resume", role, agent, turn))
            else:
                session.fail("Участник возобновлён после завершения.")
            return
        pending = session.take_stop(owner, turn)
        if (event["kind"] != "stop" or not pending or pending["turn"] != turn
                or pending.pop("marker") != digest(event["marker"])):
            session.fail("Нет подтверждения последней остановки.")
            return
        if not owner:
            turn_changes = [[digest(old), digest(marker), digest(new)]
                            for old, marker, new in event.get("turn_changes", ())]
            if event["request"] != session.requests or turn_changes != gate.turn_changes:
                session.fail("Не подтверждено продолжение по напоминанию Stop.")
                return
            for child, call in event.get("unstarted", {}).items():
                if not session.closed_before_start(digest(call), digest(child)):
                    session.fail(f"Нет подтверждения отмены потока {digest(child)[:8]} до старта.")
                    return
            if (session.turn != turn or pending["reminder"] or pending.get("rejected") != rejected
                    or (session.pending and not rejected) or pending["stop"] != session.final.get("stop")):
                session.fail("Изменились условия завершения.")
                return
            previous = event.get("continue_from")
            if previous and not self.hook.continues(gate, previous):
                session.fail("Не подтверждено продолжение исходной задачи")
                return
            if missing := self.missing_tool_event(event.get("operations", ())):
                session.fail(missing)
                return
            if pending.get("pause"):
                self.hook.confirm_pause(gate, pending["pause"], session.pause_obligations())
            if pending.get("stop") and not session.skip:
                try:
                    self.hook.admit(gate)
                except (OSError, ValueError, KeyError, TypeError) as cause:
                    session.fail(str(cause))
                    return
            session.parent_confirmed = True
            if session.final:
                session.outcome["status"] = "PASS"
            return rejected
        if pending["role"] in ROLES:
            pending.pop("delivery", None)
            session.apply(Observation(**pending))
            return rejected
        elif pending["role"] == TESTER:
            if gate.tester_expected == agent:
                self.hook.confirm_tester(gate, agent, turn, pending["packet"])
            else:
                session.fail("Не подтверждён запуск тестировщика.")
        elif not session.workers.accepts_stop(agent, pending["role"], turn, hooks):
            session.fail("Не подтверждён запуск исполнителя.")
        else:
            self.participant(pending["role"], agent, turn, "")
            return rejected


def record_client_event(directory, session, hooks, event):
    def record(review, store):
        boundary = Hooks(review, Hook(directory, session, store))
        confirmed = boundary.client_event(hooks, event)
        return "" if confirmed else review.closed
    error = update_session(directory, session, record)
    if error:
        raise ValueError(error)


def handle_event(event: dict, directory: Path, *, tool_context: bool = True) -> dict:
    name = event["hook_event_name"]
    if name == "SessionStart":
        if event.get("source") != "compact":
            return {}
        if event.get("agent_type") in ROLES:
            return context(name, ROLE_INSTRUCTIONS[event["agent_type"]])
    key = digest(event["session_id"])

    def apply(session, store):
        return Hooks(session, Hook(directory, key, store)).handle(event)

    result = update_session(directory, key, apply, end=name == "SessionEnd")
    if not tool_context and name in {"PreToolUse", "PostToolUse"}:
        output = result.get("hookSpecificOutput", {})
        output.pop("additionalContext", None)
        if output.keys() == {"hookEventName"}:
            del result["hookSpecificOutput"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-tool-context", action="store_true")
    parser.add_argument("--status", metavar="SESSION_ID")
    args = parser.parse_args()
    os.umask(0o077)
    event = None
    try:
        if args.status:
            print(json.dumps(review_status(Path.home() / ".cache/timmy-review", digest(args.status)), ensure_ascii=False))
            return
        event = json.load(sys.stdin)
        result = handle_event(
            event, Path.home() / ".cache" / "timmy-review",
            tool_context=not args.without_tool_context,
        )
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        # A broken hook cannot reliably count automatic continuations.
        if isinstance(event, dict) and event.get("hook_event_name") == "PreToolUse":
            result = deny(UNVERIFIED)
        else:
            result = {"systemMessage": UNVERIFIED}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
