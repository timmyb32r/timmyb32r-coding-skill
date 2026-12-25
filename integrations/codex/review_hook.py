"""Optional local Codex turn guard. Read one event from stdin. Never parse transcripts."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gate.contracts import digest as argument_digest
from gate.hook import Hook, MCP, TESTER, Turn
from gate.store import Store

REVIEWER_ROLE = "timmy_reviewer"
ARCHITECT_ROLE = "timmy_architect"
INITIAL = "[review]"
FINAL = "[final-review]"
TASK_PREFIX = {INITIAL: "review_", FINAL: "final_review_"}
MAX_IDLE_REMINDERS = 2
UI_SKILL = (
    "Только для задач по UI или фронтенду заново открой и примени timmy-ui/SKILL.md."
)
START = (
    "Если только отвечаешь, читаешь или ищешь, не запускай автоматическое ревью. "
    "Перед изменением кода открой timmy-code-style/SKILL.md и timmy-posd/SKILL.md. "
    "После чтения сообщи об использовании скиллов и их хешах по SKILL.md. "
    "После правок обязательно выполни протокол ревью. "
    "Явную просьбу пользователя провести ревью выполни."
)
REMINDER = (
    "Для кода заново открой и примени timmy-code-style/SKILL.md и timmy-posd/SKILL.md. "
    f"{UI_SKILL} Заверши правки и дождись исполнителей. "
    "Для каждой фичи нужны автотест на результат (D51) и успешный прогон на итоговой версии. "
    "По умолчанию — green trunk. Выполни недостающие проверки сразу. "
    "При быстром прекоммите не повторяй на старте релиза обязательные проверки, "
    "уже прошедшие на той же версии в тех же значимых условиях. "
    "При смене версии, кода после слияния или значимых условий перепроверь затронутое. "
    "Переноси дорогие тесты только при измеримом замедлении обратной связи и "
    "по явному плану проекта на обязательный этап до выпуска (D52). "
    "Выполни проверки текущего этапа. Назови ревьюеру и пользователю "
    "отложенный тест и этап запуска. "
    "Устрани причину сбоя, не ослабляя тест. "
    "Открой timmy-code-style/references/review.md. "
    "Запусти параллельно двух независимых ревьюеров. "
    "Для корректности укажи agent_type=timmy_reviewer, для архитектуры agent_type=timmy_architect. "
    "Для каждого вызови spawn_agent без истории "
    "с fork_turns=none. "
    "Всегда начинай новый task_name с review_ на первом этапе "
    "и с final_review_ на финальном. Например, review_correctness_1, "
    "review_architecture_1, final_review_correctness_1, final_review_architecture_1. "
    "Автору: заверши тесты и уборку артефактов до финальной пары. "
    "После финальных PASS заверши ход без команд, способных изменить файлы. "
    "До старта каждой пары заверши свои команды. Пока идёт раунд, "
    "дождись обоих ответов без обращений к оболочке. "
    "Ревьюерам разрешено и нужно читать инструкции и файлы через оболочку. "
    f"Начни каждое message строкой {INITIAL}. Передай задачу, ограничения, все изменения, "
    "имена тестов и итоги запуска либо причину блокировки. Дождись обоих ответов. "
    "Исправь подтверждённое, повтори тесты и проверь новой парой до двух PASS на одной версии. "
    "Отдельно рассмотри упрощение, сохрани поведение и повтори тесты после правок. "
    f"Даже без упрощения вызови новую пару с первой строкой {FINAL}. "
    "При замечаниях повтори цикл. После двух раундов одной причины или трёх CHANGES "
    "сравни архитектуры и устрани общий источник. При отсутствии проверяемого прогресса "
    "заверши ход первой строкой DISPUTED, затем назови спор и риск. "
    "Без agent_type сообщи, что хук не может подтвердить ревью."
)
FOLLOWUP = {
    INITIAL: REMINDER + f" Текущий этап — {INITIAL}.",
    FINAL: REMINDER + f" Текущий этап — {FINAL}. Нужны два свежих PASS.",
}
UNVERIFIED = "Ревью не подтверждено. Автоповторы остановлены. Нужна ручная проверка."
DISPUTE_MESSAGE = (
    "Ревью не завершено. Сообщи пользователю предмет спора или помеху "
    "и что осталось непроверенным."
)
REVIEW_INSTRUCTIONS = (
    "Проверяй только чтением. Заново открой timmy-code-style/SKILL.md, "
    "timmy-posd/SKILL.md и timmy-code-style/references/review.md. "
    f"{UI_SKILL} Не делегируй. "
    "Избегай создания временных файлов (например, используй python3 -B). "
    "Первая строка ответа без разметки — PASS, CHANGES или DISPUTED."
)
ROLES = {
    REVIEWER_ROLE: REVIEW_INSTRUCTIONS,
    ARCHITECT_ROLE: REVIEW_INSTRUCTIONS
    + " Следуй timmy-code-style/references/architecture-review.md. "
    "Отдели дефекты от предложений по упрощению.",
}


# Recognize common inspections, never execute a command or scan the worktree.
READ_TOOLS = {
    "Read",
    "Glob",
    "Grep",
    "read_file",
    "list_dir",
    "grep_files",
    "view_image",
    "web_search",
    "web_search_preview",
    "list_mcp_resources",
    "list_mcp_resource_templates",
    "read_mcp_resource",
}


GIT_INSPECTIONS = frozenset(
    "status log diff show grep ls-files ls-tree rev-parse blame shortlog".split()
)
GIT_FLAGS = frozenset(
    (
        "-- --short --branch --porcelain --porcelain=v1 --porcelain=v2 --oneline --stat --name-only --name-status "
        "--cached --staged --no-color --check --numstat --show-toplevel --abbrev-ref "
        "--all --graph --no-patch --no-renames --no-ext-diff"
    ).split()
)
FIND_FLAGS = frozenset(
    "-name -iname -path -ipath -type -maxdepth -mindepth -print -print0 -o -a -not -prune -size".split()
)
RG_FLAGS = frozenset(
    (
        "-- --files --files-with-matches --hidden --no-ignore --no-heading --heading "
        "--fixed-strings --line-number --ignore-case --smart-case --count --stats "
        "--glob --type --type-not --max-count --context --color --no-config"
    ).split()
)
SIMPLE_INSPECTIONS = frozenset(
    (
        "pwd cd ls cat head tail nl wc grep cut stat du df which uname basename "
        "dirname readlink echo true false tr test sha256sum shasum"
    ).split()
)


def git_inspection(args: list[str]) -> bool:
    while args and args[0] in {"-C", "--no-pager"}:
        args = args[2:] if args[0] == "-C" else args[1:]
    if not args or args[0] not in GIT_INSPECTIONS:
        return False
    # Git accepts abbreviated long options and bundled short options, including
    # options that write files or launch a pager. Recognize only known forms.
    return all(
        not arg.startswith("-")
        or arg in GIT_FLAGS
        or re.fullmatch(r"-(?:[sbnpirElwF]+|[nUABC]?[0-9]+)", arg)
        for arg in args[1:]
    )


def inspection(words: list[str]) -> bool:
    if not words:
        return False
    name, *args = words
    if "/" in name:
        folder, _, name = name.rpartition("/")
        if folder not in {"/usr/bin", "/bin"}:
            return False
    if name == "git":
        return git_inspection(args)
    if name == "sed":
        return (
            len(args) >= 2
            and args[0] == "-n"
            and bool(
                re.fullmatch(r"\d+(?:,(?:\d+|\$))?p(?:;\d+(?:,(?:\d+|\$))?p)*", args[1])
            )
            and not any(arg.startswith("-") for arg in args[2:])
        )
    if name == "find":
        return all(not arg.startswith("-") or arg in FIND_FLAGS for arg in args)
    if name == "rg":
        return all(
            not arg.startswith("-")
            or arg.partition("=")[0] in RG_FLAGS
            or re.fullmatch(r"-([niwlsSvFHhcutTgUoeP]+|[ABCm][0-9]*)", arg)
            for arg in args
        )
    if name == "sort":
        return all(not arg.startswith("-") or arg in {"-r", "-u", "-n"} for arg in args)
    return name in SIMPLE_INSPECTIONS


def read_only_shell(command: str) -> bool:
    if not isinstance(command, str) or not command.strip() or len(command) > 16384:
        return False
    try:
        # Unwrap only literal scripts. Double quotes allow outer substitutions.
        wrapper = re.fullmatch(r"(?:/bin/)?(?:ba|z)?sh\s+-l?c\s+'([^']*)'", command)
        if wrapper:
            command = wrapper[1]
        # shlex strips quotes. A quoted or escaped separator is an argument.
        if re.search(r"""['"][;&|]+['"]|\\[;&|]""", command):
            return False
        command = re.sub(r"(?<!\S)2>/dev/null(?=\s|$)", "", command)
        # Treat single-quoted patterns as data in simple commands. Otherwise
        # stay conservative about substitutions, globbing and redirection.
        syntax = command
        if '"' not in command and "\\'" not in command:
            syntax = re.sub(r"'[^']*'", "literal", command)
        if re.search(r"[<>()`{}$*?\[\x00]", syntax):
            return False
        for line in command.split("\n"):
            if not line.strip():
                continue
            lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
            lexer.whitespace_split = True
            lexer.commenters = ""
            words = []
            for token in lexer:
                if token in {";", "&&", "||", "|", "&"}:
                    if not inspection(words):
                        return False
                    words = []
                elif token and not token.strip(";&|"):
                    return False
                else:
                    words.append(token)
            if words and not inspection(words):
                return False
    except ValueError:
        return False
    return True


def tool_name(raw: str) -> str:
    # Some Codex clients join the namespace and function without a separator.
    tool = re.split(r"[.:/]", raw)[-1]
    if tool in {"exec_command", "execcommand"}:
        return "Bash"
    action = tool.removeprefix("collaboration")
    if action in {"spawn_agent", "wait_agent", "list_agents", "close_agent", "send_message"}:
        return action
    return tool


def opaque_message(message: str) -> bool:
    return bool(re.fullmatch(r"gAAAA[A-Za-z0-9_-]{80,}={0,2}", message))


def matches_phase(args: dict, phase: str) -> bool:
    message = args.get("message")
    if not isinstance(message, str):
        return False
    # In some v2 clients the hook receives an opaque envelope instead of text.
    # The task name carries the stage. The role and verdict come from events.
    if args.get("fork_turns") == "none" and opaque_message(message):
        name = args.get("task_name")
        return isinstance(name, str) and name.startswith(TASK_PREFIX[phase])
    return message.partition("\n")[0].strip() == phase


def retry_marker(text: str) -> str:
    """Only the assignment and its verdict share this line, never SubagentStart."""
    line = text.partition("\n")[2].partition("\n")[0].strip()
    return line if re.fullmatch(r"review-id: [0-9a-f]{16}", line) else ""


def assignment_marker(args: dict, prefix: str) -> str:
    message = args["message"]
    task = args.get("task_name")
    if not isinstance(task, str) or not task.startswith(prefix):
        return ""
    # When v2 hides the assignment, SubagentStop still has to echo its ID.
    marker = "review-id: " + task.removeprefix(prefix)
    return marker if opaque_message(message) or retry_marker(message) == marker else ""


def digest(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Missing id")
    return hashlib.sha256(value.encode()).hexdigest()


def context(event: str, message: str) -> dict:
    return {
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": message}
    }


def deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


@dataclass
class Check:
    status: str = "OPEN"
    reviewer: str = ""
    ticket: str = ""
    shell_agent: str = ""

    def accepts_candidate(self, agent: str) -> bool:
        # Only the agent that used the shell can vouch for those commands.
        return not self.shell_agent or self.shell_agent == agent


@dataclass
class Review:
    gate: Turn | None = None
    turn: str = ""
    prompt_cwd: str = ""
    idle_reminders: int = 0
    completed_waits: list[str] = field(default_factory=list)
    rejected_rounds: int = 0
    pending_reminders: dict[str, int] = field(default_factory=dict)
    skip: bool = False
    disputed: bool = False
    seen: dict[str, str] = field(default_factory=dict)
    retired_agents: list[str] = field(default_factory=list)
    cancelled_starts: list[str] = field(default_factory=list)
    # Once starts overlap, a late arrival can belong to either launch. Require
    # a new assignment ID for that role until SessionEnd, even across Interrupt.
    retry_offers: dict[str, str] = field(default_factory=dict)
    # Candidates can outlive a round. A late authenticated objection still counts.
    candidates: dict[str, str] = field(default_factory=dict)
    # Reads can arrive before the start, between attempts or after a vote.
    read_turns: dict[str, list[str]] = field(default_factory=dict)
    first_pass: dict[str, str] = field(default_factory=dict)
    checks: dict[str, Check] = field(default_factory=dict)

    @classmethod
    def load(cls, data: str):
        saved = json.loads(data)
        if saved["first_pass"] and saved["first_pass"].keys() != ROLES.keys():
            raise ValueError("Incomplete review pair")
        checks = saved.pop("checks")
        if saved.get("gate"):
            saved["gate"] = Turn(**saved["gate"])
        return cls(
            **saved, checks={role: Check(**item) for role, item in checks.items()}
        )

    @property
    def phase(self):
        return FINAL if self.first_pass else INITIAL

    def discard_round(self):
        self.completed_waits.clear()
        # Before SubagentStart we cannot distinguish a failed launch from a late one.
        for role, check in self.checks.items():
            if check.status == "ARMED":
                self.cancelled_starts.append(role)
            if check.status == "CHANGES":
                self.first_pass.clear()
        self.checks.clear()

    def revoke(self):
        self.discard_round()
        self.first_pass.clear()
        if self.gate:
            self.gate.invalidate()

    def resume_check(self, role: str, agent: str) -> Check | None:
        if self.first_pass.get(role) == agent:
            # Final approvals depend on the initial pair still agreeing.
            self.discard_round()
            self.checks = {
                name: Check("PASS", reviewer)
                for name, reviewer in self.first_pass.items()
            }
            self.first_pass.clear()
        check = self.checks.get(role)
        if check and check.reviewer == agent:
            return check
        return None

    def retired(self):
        agents = set(self.retired_agents) | self.seen.keys()
        if self.gate:
            agents.update(self.gate.reviewer_turns)
            agents.update(self.gate.tester_seen)
        return sorted(agents)

    def submit(self, event: dict, turn: str, hook: Hook) -> dict:
        if event.get("agent_id") or event.get("agent_type"):
            return {}
        prompt = event.get("prompt") or ""
        self.turn = turn
        prompt_cwd = digest(event["cwd"])
        # A client can resubmit Stop's reason after a reviewer changed the phase.
        if self.prompt_cwd == prompt_cwd:
            for marker, count in self.pending_reminders.items():
                if count and prompt and digest(prompt) == marker:
                    self.pending_reminders[marker] -= 1
                    message = DISPUTE_MESSAGE if self.disputed else FOLLOWUP[self.phase]
                    if self.gate and not self.disputed:
                        message += " " + hook.instruction(self.gate)
                    return context("UserPromptSubmit", message)
        self.pending_reminders.clear()
        self.prompt_cwd = prompt_cwd
        self.idle_reminders = 0
        self.rejected_rounds = 0
        self.disputed = False
        self.retired_agents = self.retired()
        self.seen.clear()
        self.candidates.clear()
        self.read_turns.clear()
        self.revoke()
        self.skip = True
        if self.gate:
            hook.close(self.gate)
        self.gate = hook.open(event["cwd"], prompt)
        message = START
        if self.gate:
            message += " " + hook.instruction(self.gate)
        return context("UserPromptSubmit", message)

    def retry_start(self, role: str, args: dict) -> dict:
        prefix = TASK_PREFIX[self.phase] + "retry_"
        if not self.gate:
            self.skip = False
        marker = assignment_marker(args, prefix)
        if marker and digest(role + marker) == self.retry_offers.get(role):
            if role in self.cancelled_starts:
                self.cancelled_starts.remove(role)
            self.completed_waits.clear()
            self.checks[role] = Check("RECOVERING", ticket=self.retry_offers[role])
            self.retry_offers[role] = ""
            return {}

        token = secrets.token_hex(8)
        marker = "review-id: " + token
        self.retry_offers[role] = digest(role + marker)
        return deny(
            f"Запуск {role} требует подтверждения. Повтори spawn_agent без истории. "
            f"Укажи task_name={prefix}{token}. "
            f"В message первая строка {self.phase}, вторая строка ровно «{marker}». "
            "Попроси ревьюера повторить вторую строку сразу под вердиктом."
        )

    def before_tool(self, event: dict, turn: str, tool: str) -> dict:
        if event.get("agent_type") in ROLES and tool in {
            "spawn_agent",
            "Agent",
            "apply_patch",
            "Edit",
            "Write",
        }:
            return deny(ROLES[event["agent_type"]])
        # A long-running command can change files before PostToolUse arrives.
        if tool in {"Bash", "apply_patch", "Edit", "Write"}:
            return self.record_tool_use(event, tool)
        if tool not in {"spawn_agent", "Agent"}:
            return {}
        args = event.get("tool_input")
        if not isinstance(args, dict) or args.get("agent_type") not in ROLES:
            return {}
        if event.get("agent_id") or event.get("agent_type") or self.turn != turn:
            return deny("Ревью запрашивает основной агент текущего хода.")
        if args.get("fork_turns") != "none" or "fork_context" in args:
            return deny("Запусти без истории. Задай только fork_turns=none.")
        if not matches_phase(args, self.phase):
            return deny(
                f"Начни message строкой {self.phase}, а task_name "
                f"с {TASK_PREFIX[self.phase]}. Используй новую пару."
            )
        if self.gate and not str(args.get("task_name", "")).startswith(TASK_PREFIX[self.phase]):
            return deny(f"Укажи task_name с префиксом {TASK_PREFIX[self.phase]}.")
        role = args["agent_type"]
        if self.disputed:
            return deny("Остановись и сообщи пользователю о споре или помехе.")
        check = self.checks.get(role, Check())
        if check.status not in {"OPEN", "ARMED", "RECOVERING"}:
            return deny("Эта роль уже участвует в раунде. Дождись обоих ответов.")
        if check.shell_agent:
            # Replacing an unconfirmed shell user invalidates the other vote.
            self.discard_round()
            if not matches_phase(args, self.phase):
                return deny(f"Начни новую пару с {self.phase}.")
        if (
            check.status == "ARMED"
            or role in self.cancelled_starts
            or role in self.retry_offers
        ):
            return self.retry_start(role, args)
        if not self.gate:
            self.skip = False
        self.checks[role] = Check("ARMED")
        return {}

    def missing_pair(self):
        return (
            not self.gate and self.checks.keys() == ROLES.keys()
            and all(check.status == "RECOVERING" and check.ticket not in self.candidates.values()
                    for check in self.checks.values())
        )

    def note_wait(self, event):
        # wait_agent reports one completion with no role. Only diagnose a
        # missing pair, never infer an individual verdict or agent identity.
        if (event["hook_event_name"] != "PostToolUse" or event.get("agent_id")
                or event.get("agent_type") or digest(event["turn_id"]) != self.turn
                or not self.missing_pair() or len(self.completed_waits) >= len(ROLES)):
            return
        call = event.get("tool_use_id")
        if not isinstance(call, str) or not call or digest(call) in self.completed_waits:
            return
        response = event.get("tool_response")
        if isinstance(response, str):
            try:
                response = json.loads(response)
            except (ValueError, RecursionError):
                return
        if isinstance(response, dict) and response.get("timed_out") is False:
            self.completed_waits.append(digest(call))

    def record_tool_use(self, event: dict, tool: str) -> dict:
        if tool == "wait_agent":
            self.note_wait(event)
            return {}
        if tool in {
            "spawn_agent",
            "Agent",
            "wait",
            "close_agent",
            "list_agents",
            "update_plan",
        }:
            return {}
        if self.disputed:
            return {}
        role = event.get("agent_type")
        if tool == "send_message" and role in ROLES and event.get("agent_id"):
            # Reviewer progress messages do not modify the workspace. A parent
            # or worker message may assign new work, so it remains conservative.
            return {}
        reviewer_read = tool == "Bash" or tool in READ_TOOLS
        if reviewer_read and role in ROLES and event.get("agent_id"):
            agent = digest(event["agent_id"])
            check = self.checks.get(role)
            # A read may arrive before SubagentStart. Only a shell call can
            # change files, and only start_reviewer can register a candidate.
            if not self.gate:
                turn = digest(event["turn_id"])
                history = self.read_turns.setdefault(agent, [])
                if turn in history[:-1]:
                    # An event from a superseded turn cannot reopen this review.
                    return {}
                if not history or history[-1] != turn:
                    history.append(turn)
            retry = check and check.ticket and self.candidates.get(agent) == check.ticket
            pending = check and check.status in {"ARMED", "RECOVERING"} and agent not in self.seen
            if not self.gate and pending:
                retry = True
            if not retry:
                check = self.resume_check(role, agent)
            # Pure reads from an unconfirmed or superseded agent do not affect
            # the pair. A shell call can still invalidate the whole round.
            if not self.gate and tool in READ_TOOLS and (retry or not check):
                return {}
            if check:
                if self.gate and not self.gate.resume_read(agent, role, digest(event["turn_id"])):
                    # The client reused a finished turn. Only a new pair can vote.
                    self.revoke()
                elif retry:
                    if check.accepts_candidate(agent):
                        check.shell_agent = agent
                    else:
                        self.discard_round()
                else:
                    check.status = "CHECKING"
                return {}
        if self.skip:
            args = event.get("tool_input")
            if tool in READ_TOOLS or (
                tool == "Bash"
                and isinstance(args, dict)
                and read_only_shell(args.get("command"))
            ):
                return {}
            self.skip = False
            if not event.get("agent_id") and not role:
                return context(event["hook_event_name"], REMINDER)
        if self.gate:
            self.revoke()
        else:
            self.discard_round()
        return {}

    def start_reviewer(self, role: str, agent: str) -> dict:
        # A duplicate start cannot discharge a pending launch, including a
        # cancelled one whose real start can still arrive after an edit.
        if agent in self.seen or agent in self.retired_agents:
            return context("SubagentStart", ROLES[role])
        # Even rejected starts must never be reused by a later assignment.
        self.seen[agent] = ""
        check = self.checks.get(role)
        if role in self.cancelled_starts:
            self.cancelled_starts.remove(role)
            self.retry_offers.pop(role, None)
        elif check and check.ticket:
            # A start has no tool_use_id. Bind only on a matching verdict.
            self.candidates[agent] = check.ticket
            return context(
                "SubagentStart",
                ROLES[role]
                + " Если во второй строке задания есть review-id, повтори эту строку без изменений сразу под вердиктом.",
            )
        elif check and check.status == "ARMED":
            if check.accepts_candidate(agent):
                self.retry_offers.pop(role, None)
                self.seen[agent] = role
                self.checks[role] = Check("CHECKING", agent)
            else:
                self.discard_round()
        return context("SubagentStart", ROLES[role])

    def child(self, event: dict, name: str) -> dict:
        role = event.get("agent_type")
        if role not in ROLES:
            return {}
        agent = digest(event["agent_id"])
        check = self.checks.get(role)
        child_turn = event.get("turn_id")
        turn = digest(child_turn) if isinstance(child_turn, str) and child_turn else ""
        if name == "SubagentStart":
            if not self.gate and turn and agent not in self.seen:
                # The start precedes all reads, even if it is delivered later.
                history = self.read_turns.setdefault(agent, [])
                if turn in history:
                    history.remove(turn)
                history.insert(0, turn)
            if self.gate:
                self.gate.start_reviewer(agent, role, turn)
                resumed = self.resume_check(role, agent)
                if resumed:
                    resumed.status = "CHECKING"
                    return context(name, ROLES[role])
            return self.start_reviewer(role, agent)
        message = event.get("last_assistant_message") or ""
        line = message.partition("\n")[0].strip()
        candidate = self.candidates.get(agent)
        marker = retry_marker(message) if candidate else ""
        authenticated = bool(marker and digest(role + marker) == candidate)
        if self.gate and not self.gate.finish_reviewer(agent, role, turn):
            # A late objection remains relevant, but can never finish the new turn.
            if (self.seen.get(agent) == role or authenticated) and turn in self.gate.reviewer_turns.get(agent, []):
                if line == "DISPUTED":
                    self.disputed = True
                elif line == "CHANGES":
                    self.revoke()
            return {}
        if self.gate and line == "PASS" and not self.gate.answers(role, message):
            line = "OPEN"
        history = self.read_turns.get(agent)
        if line == "PASS" and history and history[-1] != turn:
            return {}
        if candidate:
            if not authenticated:
                return {}
            ticket = self.candidates.pop(agent)
            self.seen[agent] = role
            if check and check.ticket == ticket:
                if check.accepts_candidate(agent):
                    self.checks[role] = Check("CHECKING", agent)
                else:
                    self.discard_round()
        # A dispute concerns the whole task. Invalidating approvals or changing
        # phases cannot resolve it. Only a new user request can do that.
        if self.disputed or self.seen.get(agent) != role:
            return {}
        if line == "DISPUTED":
            self.disputed = True
            return {}
        if line == "PASS" and self.first_pass.get(role) == agent:
            return {}
        check = self.resume_check(role, agent)
        if check:
            if not self.gate and line == "PASS" and turn and not history:
                self.read_turns[agent] = [turn]
            check.status = line if line in {"PASS", "CHANGES"} else "OPEN"
            if check.status != "PASS":
                check.reviewer = ""
            self.complete_round()
        elif line == "CHANGES":
            # A reviewer from a superseded pair may still report a defect.
            # Only a fresh initial pair can approve the correction.
            self.discard_round()
            self.first_pass.clear()
        return {}

    def complete_round(self):
        if self.checks.keys() != ROLES.keys():
            return
        statuses = {check.status for check in self.checks.values()}
        if not statuses <= {"PASS", "CHANGES"}:
            return
        self.idle_reminders = 0
        if "CHANGES" in statuses:
            self.rejected_rounds += 1
            self.discard_round()
        elif self.phase == INITIAL:
            self.first_pass = {
                role: check.reviewer for role, check in self.checks.items()
            }
            self.discard_round()

    def stop(self, event: dict, turn: str, hook: Hook) -> dict:
        if event.get("agent_id") or event.get("agent_type"):
            return {}
        if self.turn != turn or self.prompt_cwd != digest(event["cwd"]):
            return {"systemMessage": UNVERIFIED}
        if self.disputed:
            return {"systemMessage": DISPUTE_MESSAGE}
        if self.skip and not (self.gate and self.gate.reviewers):
            return {}
        problem = ""
        if self.gate:
            try:
                if hook.pause(self.gate, event.get("last_assistant_message") or ""):
                    self.revoke()
                    self.pending_reminders.clear()
                    return {}
                if self.gate.admission:
                    hook.admit(self.gate)
                elif self.gate.loss_reason:
                    problem = self.gate.loss_reason
                elif self.gate.busy():
                    problem = "Проверь завершение всех операций и доставку событий."
                else:
                    problem = f"Проверь состояние через {self.gate.command('status')}."
                if problem:
                    self.revoke()
            except (OSError, ValueError, KeyError, TypeError) as cause:
                self.revoke()
                problem = str(cause)
        statuses = {check.status for check in self.checks.values()}
        if (
            not (self.gate and self.gate.reviewers)
            and self.phase == FINAL
            and self.checks.keys() == ROLES.keys()
            and statuses == {"PASS"}
        ):
            self.pending_reminders.clear()
            return {}
        verdict, _, explanation = (event.get("last_assistant_message") or "").partition("\n")
        if (self.rejected_rounds >= 2 and not self.checks
                and verdict.strip() == "DISPUTED" and explanation.strip()):
            self.disputed = True
            return {"systemMessage": DISPUTE_MESSAGE}
        # A marked retry is already the recovery for a missing start. Without
        # lifecycle events another pair cannot supply evidence for this one.
        if len(self.completed_waits) == len(ROLES) and self.missing_pair():
            return {"systemMessage": UNVERIFIED + " Нет SubagentStart после повторного запуска."}
        if self.idle_reminders >= MAX_IDLE_REMINDERS:
            return {"systemMessage": UNVERIFIED}
        self.idle_reminders += 1
        phase = self.phase
        reason = FOLLOWUP[phase] + (" " + problem if problem else "")
        marker = digest(reason)
        self.pending_reminders[marker] = self.pending_reminders.get(marker, 0) + 1
        return {"decision": "block", "reason": reason}

    def gate_child(self, event, hook):
        agent = digest(event["agent_id"])
        role = event.get("agent_type")
        start = event["hook_event_name"] == "SubagentStart"
        if role == TESTER:
            hook.tester_event(self.gate, start, agent, event.get("last_assistant_message") or "")
        elif start:
            if not self.gate.worker_start or self.gate.worker_start != role or agent in self.seen:
                self.gate.lose_events()
                self.revoke()
            else:
                self.gate.worker_start = ""
                self.gate.worker_call = ""
                self.gate.workers[agent] = [role, digest(event["turn_id"])]
                self.seen[agent] = role
        elif agent in self.gate.workers and self.gate.workers[agent] == [role, digest(event["turn_id"])]:
            del self.gate.workers[agent]
        return {}

    def gate_tool(self, event, turn, tool, hook):
        pre = event["hook_event_name"] == "PreToolUse"
        args = event.get("tool_input") or {}
        role = event.get("agent_type")
        actor = digest(event["agent_id"]) if event.get("agent_id") else ""
        call = event.get("tool_use_id")
        spawn = tool in {"spawn_agent", "Agent"}
        target = args.get("agent_type", "default") if spawn else ""
        reading = tool in READ_TOOLS or tool == "Bash" and read_only_shell(args.get("command"))
        if tool == MCP:
            if not self.gate.prompt_hash or actor or role or turn != self.turn:
                return deny("Quality Gate доступен только родителю текущей задачи.") if pre else {}
            if args.get("action") in ("doctor", "status"):
                return {}
            if not pre:
                hook.finish_mcp(self.gate, call, args, event.get("tool_response"))
                return {"systemMessage": self.gate.loss_reason} if self.gate.loss_reason else {}
            if self.checks or self.disputed:
                return deny("Заверши текущий раунд ревью.")
            try:
                hook.start_mcp(self.gate, call, args)
            except (OSError, ValueError, KeyError, TypeError) as cause:
                return deny(str(cause))
            self.revoke()
            self.skip = False
            return {}
        if role in ROLES or role == TESTER:
            if pre and (role == TESTER or not (reading or tool == "send_message")):
                return deny("Роль не может запускать эту операцию.")
            if role in ROLES:
                return self.record_tool_use(event, tool)
            if tool in READ_TOOLS and actor in self.retired_agents:
                return {}
            # Some tools, including view_image, have only a PostToolUse event.
            self.gate.lose_events("Тестировщик вызвал инструмент. Независимость проверки не подтверждена.")
            self.revoke()
            return {"systemMessage": self.gate.loss_reason}
        if not pre and call in self.gate.pending:
            hook.finish_write(self.gate, call, actor, tool, event.get("tool_response"))
            if self.gate.loss_reason:
                return {"systemMessage": self.gate.loss_reason}
            return {}
        if pre and self.gate.prompt_hash and target == TESTER:
            return deny("Тестировщика запускает изолированный исполнитель Quality Gate.")
        if spawn and (target in ROLES or target == TESTER):
            if not pre:
                if target == TESTER and not actor and not role and turn == self.turn:
                    hook.tester_launch_result(self.gate, call, event.get("tool_response"))
                return {}
            if actor or role or turn != self.turn:
                return deny("Запуск разрешён только родителю текущего хода.")
            try:
                if target == TESTER:
                    hook.start_tester(self.gate, args, call)
                    return {}
                # Read-only review can run before any writing tool. Its votes
                # are revoked by the first write, before the baseline is bound.
                if not self.skip:
                    hook.admit(self.gate)
            except (OSError, ValueError, KeyError, TypeError) as cause:
                self.revoke()
                return deny(str(cause))
            return self.before_tool(event, turn, tool)
        if reading and tool == "Bash":
            return {}
        if tool in READ_TOOLS or tool in {"wait", "wait_agent", "close_agent", "list_agents", "update_plan"}:
            return {}
        if pre and self.gate.prompt_hash and (tool != "apply_patch" or actor or role):
            return deny("В этом профиле правки разрешены только через apply_patch. Проверяй через MCP.")
        if pre and (self.gate.reviewers or any(check.status in {"ARMED", "CHECKING", "RECOVERING"}
                                               for check in self.checks.values())):
            return deny("Дождись завершения ревьюеров перед записью.")
        self.revoke()
        self.skip = False
        if not pre:
            self.gate.lose_events()
            return {}
        if self.disputed or (actor and self.gate.workers.get(actor) != [role, turn]) or (not actor and turn != self.turn):
            return deny("Нет действующего разрешения на запись.")
        if spawn and target not in ("worker", "explorer", "default"):
            return deny("Неизвестная роль исполнителя. Проверь регистрацию событий.")
        try:
            hook.start_write(self.gate, call, actor, tool, target)
        except (OSError, ValueError, KeyError, TypeError) as cause:
            return deny(str(cause))
        return {}

    def handle(self, event: dict, hook: Hook) -> dict:
        name = event["hook_event_name"]
        if name in {"SubagentStart", "SubagentStop"}:
            if self.gate and digest(event["agent_id"]) in self.retired_agents:
                return {}
            if self.gate and event.get("agent_type") not in ROLES:
                return self.gate_child(event, hook)
            return self.child(event, name)
        turn = digest(event["turn_id"])
        if name == "UserPromptSubmit":
            return self.submit(event, turn, hook)
        if name == "Stop":
            return self.stop(event, turn, hook)
        tool = tool_name(event["tool_name"])
        if self.gate:
            return self.gate_tool(event, turn, tool, hook)
        if name == "PreToolUse":
            return self.before_tool(event, turn, tool)
        if name == "PostToolUse":
            return self.record_tool_use(event, tool)
        return {}


def claim_mcp_call(directory, state, arguments):
    # The server runs outside the client sandbox. Only a matching parent PreToolUse
    # can authorize a mutation of this run, even if a caller knows the run ID.
    database = directory / "turns.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=2)) as db, db:
        row = db.execute("SELECT data FROM reviews WHERE key=?", (state["session"],)).fetchone()
        if not row:
            raise ValueError("No current turn")
        review = Review.load(row[0])
        turn = review.gate
        if (not turn or turn.run != state["run"] or not turn.prompt_hash or turn.loss_reason
                or turn.mcp_call.get("claimed") or turn.mcp_call.get("arguments") != argument_digest(arguments)):
            raise ValueError("No matching MCP authorization")
        turn.mcp_call["claimed"] = True
        updated = db.execute("UPDATE reviews SET data=? WHERE key=? AND data=?",
                             (json.dumps(asdict(review)), state["session"], row[0]))
        if not updated.rowcount:
            raise ValueError("Concurrent review events")


def handle_event(event: dict, directory: Path, *, tool_context: bool = True) -> dict:
    name = event["hook_event_name"]
    if name == "SessionStart":
        if event.get("source") != "compact":
            return {}
        if event.get("agent_type") in ROLES:
            return context(name, ROLES[event["agent_type"]])
    # Tool events can report the command's cwd instead of the prompt's cwd.
    key = digest(event["session_id"])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise ValueError("Private directory required")
    database = directory / "turns.sqlite3"
    if database.is_symlink():
        raise ValueError("Unexpected link")
    hook = Hook(directory, key)
    with closing(sqlite3.connect(database, timeout=2)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS reviews (key TEXT PRIMARY KEY, data TEXT)"
        )
        if name == "SessionEnd":
            with db:
                db.execute("DELETE FROM reviews WHERE key=?", (key,))
            if (directory / "gate.sqlite3").exists():
                Store(directory).cleanup(key)
            return {}
        for _ in range(3):
            row = db.execute("SELECT data FROM reviews WHERE key=?", (key,)).fetchone()
            review = Review.load(row[0]) if row else Review()
            if name == "SessionStart":
                message = START if review.skip or not review.turn else REMINDER
                if review.gate:
                    message += " " + hook.instruction(review.gate)
                return context(name, message)
            if name == "Interrupt":
                # A requested subagent can still start after its parent turn ends.
                review.discard_round()
                if review.gate:
                    hook.close(review.gate)
                review = Review(
                    retired_agents=review.retired(),
                    cancelled_starts=review.cancelled_starts,
                    retry_offers=review.retry_offers,
                )
                result = {}
            else:
                result = review.handle(event, hook)
            # Never keep a writer lock during filesystem checks. Publish only
            # against the same turn state, including all intervening votes.
            data = json.dumps(asdict(review))
            with db:
                if row:
                    saved = db.execute("UPDATE reviews SET data=? WHERE key=? AND data=?",
                                       (data, key, row[0]))
                else:
                    saved = db.execute("INSERT OR IGNORE INTO reviews VALUES (?, ?)", (key, data))
            if saved.rowcount:
                break
        else:
            raise ValueError("Concurrent review events")
        # Some Responses API providers reject context inserted between a tool
        # call and its result. Preserve decisions and the persisted review state.
        if not tool_context and name in {"PreToolUse", "PostToolUse"}:
            output = result.get("hookSpecificOutput", {})
            output.pop("additionalContext", None)
            if output.keys() == {"hookEventName"}:
                del result["hookSpecificOutput"]
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-tool-context", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    event = None
    try:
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
