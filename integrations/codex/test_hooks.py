"""Replay local Codex events without loading hooks or calling any model."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import closing
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "review_hook.py"
sys.path.insert(0, str(HERE))
from review_hook import handle_event
AGENT = {"agent_type": "timmy_reviewer", "agent_id": "review-a", "turn_id": "child-1"}


ARCHITECT = {
    "agent_type": "timmy_architect",
    "agent_id": "arch-a",
    "turn_id": "child-2",
}
ROLES = ("timmy_reviewer", "timmy_architect")


class ReviewHookTestCase(unittest.TestCase):
    def assert_closed(self, reason):
        response = self.send("Stop")
        self.assertIn(reason, response["systemMessage"])
        self.assertNotIn("decision", response)
        self.assertEqual(self.send("Stop"), response)

    def launch_call(self, role, phase, *, identified=False, marker="", opaque=False):
        self.sequence += 1
        prefix = "review_" if phase == "[review]" else "final_review_"
        task = "retry_" + marker.split()[1] if marker else str(self.sequence)
        message = phase + "\n" + marker if marker else phase
        args = dict(agent_type=role, message="gAAAA" + "x" * 100 if opaque else message,
                    fork_turns="none", task_name=prefix + task)
        call = dict(tool_name="spawn_agent", tool_input=args)
        if identified:
            call["tool_use_id"] = f"launch-{self.sequence}"
        return call

    def pending_launch(self, role, phase, **options):
        call = self.launch_call(role, phase, **options)
        self.assertEqual(self.send("PreToolUse", **call), {})
        return call

    def denied_launch(self, role, phase):
        response = self.send("PreToolUse", **self.launch_call(role, phase))["hookSpecificOutput"]
        self.assertEqual(response["permissionDecision"], "deny")
        return response["permissionDecisionReason"]

    def assert_no_replacement(self, role, phase):
        self.assertNotIn("review-id:", self.denied_launch(role, phase))

    def failed_launch(self, role, phase):
        call = self.pending_launch(role, phase, identified=True)
        self.assert_no_replacement(role, phase)
        self.send("PostToolUse", **call, tool_response={"status": "failed"})

    def failed_marked_launch(self, role, phase):
        marker = self.retry_marker(role, phase)
        call = self.pending_launch(role, phase, identified=True, marker=marker)
        self.send("PostToolUse", **call, tool_response={"status": "failed"})
        return marker

    def retry_marker(self, role, phase):
        reason = self.denied_launch(role, phase)
        match = re.search(r"review-id: [0-9a-f]{16}", reason)
        self.assertIsNotNone(match, reason)
        return match[0]

    def retry(self, role, phase, *, opaque=False, origin=None):
        marker = self.retry_marker(role, phase)
        launch = self.pending_launch(role, phase, marker=marker, opaque=opaque, identified=origin is not None)
        if origin:
            self.send("PostToolUse", **launch, tool_response=origin)
        return marker


class HookTests(ReviewHookTestCase):
    def setUp(self):
        self.sequence = 0
        self.tool_context = True
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.directory = Path(workspace.name)
        self.root = {"session_id": "session-a", "turn_id": "turn-1", "cwd": "project-a"}
        self.send("UserPromptSubmit", prompt="test intent")

    def send(self, name, **values):
        event = {**self.root, "hook_event_name": name, **values}
        return handle_event(event, self.directory, tool_context=self.tool_context)

    def spawn(self, **args):
        return self.send(
            "PreToolUse",
            tool_name="spawn_agent",
            tool_input={
                "agent_type": "timmy_reviewer",
                "message": "[final-review]\nreview",
                **args,
            },
        )

    def new_agent(self, role):
        self.sequence += 1
        return dict(
            agent_type=role, agent_id=f"review-{self.sequence}", turn_id="child"
        )

    def launch(self, agent, phase="[review]", *, start_id=None, **args):
        fork = args or {"fork_turns": "none", "task_name": agent["agent_id"]}
        self.assertEqual(
            self.spawn(
                agent_type=agent["agent_type"], message=phase + "\nreview", **fork
            ),
            {},
        )
        if start_id:
            return self.send("SubagentStart", **agent, hook_run_id=start_id)
        return self.send("SubagentStart", **agent)

    def launch_pair(self, phase, *, first_start_id=None, identified=False, new_task=False):
        pair = [self.new_agent(role) for role in ROLES]
        if identified:
            for agent in pair:
                launch = self.pending_launch(agent["agent_type"], phase, identified=True)
                self.send("PostToolUse", **launch, tool_response=agent)
                self.send("SubagentStart", **agent)
        else:
            first = {"task_name": "review_new_" + pair[0]["agent_id"], "fork_turns": "none"} if new_task else {}
            self.launch(pair[0], phase, start_id=first_start_id, **first)
            self.launch(pair[1], phase)
        return pair

    def complete_pair(self, phase, verdict="PASS", *, first_start_id=None, identified=False, new_task=False):
        first, second = self.launch_pair(phase, first_start_id=first_start_id, identified=identified, new_task=new_task)
        self.finish(verdict, **first)
        self.finish(**second)
        return first, second

    def complete_marked_pair(self, role, phase):
        marker = self.retry(role, phase)
        current = self.new_agent(role)
        self.send("SubagentStart", **current)
        other = self.new_agent(ROLES[1 - ROLES.index(role)])
        self.launch(other, phase)
        self.finish("PASS\n" + marker, **current)
        self.finish(**other)
        return marker

    def start(self, agent=AGENT):
        # Exercise the original single-role edge cases on the last outstanding review.
        self.complete_pair("[review]")
        self.launch_architect()
        return self.launch(agent, "[final-review]")

    def launch_architect(self):
        architect = self.new_agent("timmy_architect")
        self.launch(architect, "[final-review]")
        self.finish(**architect)

    def finish(self, verdict="PASS", **values):
        self.send("SubagentStop", **{**AGENT, **values}, last_assistant_message=verdict)

    def assert_blocked(self):
        self.assertEqual(self.send("Stop").get("decision"), "block")

    def assert_skill_instructions(self, message):
        self.assertIn("timmy-code-style/SKILL.md", message)
        self.assertIn("timmy-posd/SKILL.md", message)
        self.assertIn(
            "Только для задач по UI или фронтенду заново открой и примени timmy-ui/SKILL.md.",
            message,
        )

    def test_gate_is_part_of_author_and_reviewer_context_without_starting_a_run_for_questions(self):
        start = self.send("UserPromptSubmit", prompt="How does this work?")
        question = start["hookSpecificOutput"]["additionalContext"]
        self.assertIn("references/gate.md", question)
        self.assertNotIn("Quality Gate R=", question)
        self.assertEqual(self.send("Stop"), {})
        self.send("UserPromptSubmit", prompt="Change a function.")
        write = self.send("PostToolUse", tool_name="apply_patch")
        self.assertIn("Quality Gate", write["hookSpecificOutput"]["additionalContext"])
        self.assertIn("Quality Gate", self.send("Stop")["reason"])
        for role in ROLES:
            instructions = self.launch(self.new_agent(role))["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Quality Gate", instructions)
            profile = tomllib.loads((HERE / f"{role}.toml").read_text())["developer_instructions"]
            self.assertIn("Quality Gate", profile)
            self.assertIn("по одной команде чтения", profile)
            self.assertIn("review.finding_details", profile)

    def test_registered_events_and_profile(self):
        registration = json.loads((HERE / "hooks.json").read_text())["hooks"]
        profile = tomllib.loads((HERE / "timmy_reviewer.toml").read_text())
        self.assertEqual(profile["name"], AGENT["agent_type"])
        self.assert_skill_instructions(profile["developer_instructions"])
        self.assertIn(
            "PASS подтверждает только проверенный этап",
            profile["developer_instructions"],
        )
        self.assertNotIn("matcher", registration["PreToolUse"][0])
        for event in (
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "SubagentStart",
            "SubagentStop",
            "Stop",
            "SessionStart",
            "Interrupt",
            "SessionEnd",
        ):
            handler = registration[event][0]["hooks"][0]
            self.assertEqual(handler["type"], "command")
            self.assertIn(SCRIPT.name, handler["command"])
            self.assertFalse(handler.get("async"))
            if event in {"Interrupt", "SessionEnd"}:
                self.assertIn(handler["timeout"], range(1, 4), event)

    def test_worker_launch_requires_both_lifecycle_handlers(self):
        registration = json.loads((HERE / "hooks.json").read_text())["hooks"]
        for role in ("custom_builder", "timmy_reviewer_other", "worker", "explorer", "default"):
            with self.subTest(role=role):
                args = dict(tool_name="spawn_agent", tool_input={"agent_type": role}, tool_use_id=role)
                admission = self.send("PreToolUse", **args)
                lifecycle = ("SubagentStart", "SubagentStop")
                observed = [event for event in lifecycle if re.search(registration[event][0]["matcher"], role)]
                if len(observed) < len(lifecycle):
                    self.assertEqual(admission["hookSpecificOutput"]["permissionDecision"], "deny")
                else:
                    self.assertEqual(admission, {})
                    child = self.new_agent(role)
                    self.send("PostToolUse", **args, tool_response={"agent_id": child["agent_id"]})
                    for event in observed:
                        self.send(event, **child)
                self.assertEqual(self.send("Stop"), {})
                self.send("UserPromptSubmit", prompt="another question")
                self.assertEqual(self.send("Stop"), {})

    def test_architect_profile_and_dispatch(self):
        hooks = json.loads((HERE / "hooks.json").read_text())["hooks"]
        for event in ("SubagentStart", "SubagentStop"):
            matcher = hooks[event][0]["matcher"]
            for role in ROLES:
                self.assertRegex(role, matcher)
                self.assertNotRegex(role + "_other", matcher)
        profile = tomllib.loads((HERE / "timmy_architect.toml").read_text())
        self.assertEqual(profile["name"], "timmy_architect")
        for event, fields in (
            ("PostToolUse", {"tool_name": "apply_patch"}),
            ("SessionStart", {"source": "compact"}),
        ):
            reminder = self.send(event, **fields)["hookSpecificOutput"][
                "additionalContext"
            ]
            for word in (*ROLES, "[review]", "[final-review]", "упрощение", "проверенный результат", "DISPUTED"):
                self.assertIn(word, reminder)
        context = self.launch(ARCHITECT)["hookSpecificOutput"]["additionalContext"]
        for message in (context, profile["developer_instructions"]):
            self.assert_skill_instructions(message)
            self.assertIn("architecture-review.md", message)

    def test_both_verdicts_at_both_stages_in_either_order(self):
        for roles in (ROLES, ROLES[::-1]):
            self.send("UserPromptSubmit", prompt="task")
            for phase in ("[review]", "[final-review]"):
                first, last = (self.new_agent(role) for role in roles)
                self.launch(first, phase)
                self.launch(last, phase)
                for agent in (first, last):
                    self.send("PreToolUse", **agent, tool_name="Bash", tool_input={"command": "git diff"})
                    self.send("PostToolUse", **agent, tool_name="Bash", tool_input={"command": "git diff"})
                self.finish(**first)
                self.assert_blocked()
                self.finish(**last)
                if phase == "[review]":
                    self.assert_blocked()
            self.assertEqual(self.send("Stop"), {})

    def test_two_review_rounds_allow_stop_in_all_response_orders(self):
        for initial_reverse in (False, True):
            for final_reverse in (False, True):
                with self.subTest(initial_reverse=initial_reverse, final_reverse=final_reverse):
                    self.send("UserPromptSubmit", prompt="change a fixture")
                    self.send("PostToolUse", tool_name="apply_patch")
                    for phase, reverse in (("[review]", initial_reverse), ("[final-review]", final_reverse)):
                        self.assertIn(f"Текущий этап — {phase}.", self.send("Stop")["reason"])
                        pair = self.launch_pair(phase)
                        first, second = pair[::-1] if reverse else pair
                        self.finish(**first)
                        self.assert_blocked()
                        self.send("PostToolUse", **second, tool_name="collaborationsend_message")
                        self.finish(**second)
                    self.assertEqual(self.send("Stop"), {})

    def test_lost_start_duplicate_stop_and_marked_recovery_across_rounds(self):
        for phase, role, identified in product(("[review]", "[final-review]"), ROLES, (False, True)):
            with self.subTest(phase=phase, role=role, identified=identified):
                self.root["session_id"] = f"lost-{phase}-{role}-{identified}"
                self.send("UserPromptSubmit", prompt="change a fixture")
                self.send("PostToolUse", tool_name="apply_patch")
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                stale = self.new_agent(role)
                launch = self.pending_launch(role, phase, identified=identified)
                other = self.new_agent(ROLES[1 - ROLES.index(role)])
                self.launch(other, phase)
                self.finish(**other)
                self.assert_no_replacement(role, phase)
                if not identified:
                    self.assert_blocked()
                    continue
                self.send("PostToolUse", **launch, tool_response={"status": "failed"})
                marker = self.retry(role, phase)
                current = self.new_agent(role)
                self.send("SubagentStart", **current)
                self.finish(**stale)
                self.finish(**stale)
                self.assert_blocked()
                self.send("PostToolUse", **current, tool_name="collaborationsend_message")
                self.finish("PASS\n" + marker, **current)
                if phase == "[review]":
                    self.complete_marked_pair(role, "[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_edit_between_final_verdicts_rejects_late_pass_and_tracks_tree(self):
        project = self.directory / "project"
        project.mkdir()
        source = project / "main.py"

        def fingerprint():
            contents = {
                path.relative_to(project).as_posix(): path.read_bytes().hex()
                for path in project.rglob("*") if path.is_file()
            }
            return hashlib.sha256(json.dumps(contents, sort_keys=True).encode()).hexdigest()

        source.write_text("value = 1\n")
        self.send("PostToolUse", tool_name="apply_patch")
        initial = fingerprint()
        self.complete_pair("[review]")
        for role in ROLES:
            with self.subTest(first=role):
                self.send("UserPromptSubmit", prompt="adjust fixture")
                self.send("PostToolUse", tool_name="apply_patch")
                self.complete_pair("[review]")
                pair = self.launch_pair("[final-review]")
                first, other = pair[ROLES.index(role)], pair[1 - ROLES.index(role)]
                reviewed = fingerprint()
                self.finish(**first)
                self.send("PreToolUse", tool_name="apply_patch")
                source.write_text(f"value = {2 + ROLES.index(role)}\n")
                self.send("PostToolUse", tool_name="apply_patch")
                self.finish(**other)
                self.finish(**first)
                blocked = self.send("Stop")
                self.assertEqual(blocked.get("decision"), "block")
                self.assertIn("Текущий этап — [review].", blocked["reason"])
                self.assertNotEqual(reviewed, fingerprint())
                submitted = fingerprint()
                self.complete_pair("[review]")
                self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})
                self.assertEqual(fingerprint(), submitted)
        self.assertNotEqual(fingerprint(), initial)

        # A file changed by an external editor does not produce a hook event.
        reviewed = fingerprint()
        source.write_text("value = 99\n")
        self.assertEqual(self.send("Stop"), {})
        self.assertNotEqual(fingerprint(), reviewed)

    def test_interrupt_during_recovery_rejects_old_marker_then_allows_new_pairs(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.root["session_id"] = f"recovery-{role}"
                self.send("UserPromptSubmit", prompt="first change")
                self.complete_pair("[review]")
                self.failed_launch(role, "[final-review]")
                old_marker = self.retry(role, "[final-review]")
                old_agent = self.new_agent(role)
                self.send("SubagentStart", **old_agent)
                self.send("Interrupt")
                self.root["turn_id"] = f"next-{role}"
                warning = self.send("Stop")
                self.assertIn("Ревью не подтверждено", warning.get("systemMessage", ""))
                self.assertNotIn("decision", warning)
                self.send("UserPromptSubmit", prompt="new change")
                self.send("PostToolUse", tool_name="apply_patch")

                self.assert_no_replacement(role, "[review]")
                self.send("PostToolUse", tool_name="close_agent", tool_input={"id": old_agent["agent_id"]},
                          tool_response={"status": "closed"})
                marker = self.retry(role, "[review]")
                self.assertNotEqual(marker, old_marker)
                current = self.new_agent(role)
                self.send("SubagentStart", **current)
                other = self.new_agent(ROLES[1 - ROLES.index(role)])
                self.launch(other)
                self.finish(**other)
                self.finish("PASS\n" + old_marker, **old_agent)
                self.finish("PASS\n" + old_marker, **old_agent)
                self.assert_blocked()
                self.assert_blocked()
                warning = self.send("Stop")
                self.assertIn("Ревью не подтверждено", warning.get("systemMessage", ""))
                self.assertNotIn("decision", warning)
                self.finish("PASS\n" + marker, **current)
                self.assertEqual(self.send("Stop"), warning)
                self.send("UserPromptSubmit", prompt="resume explicitly")
                self.send("PostToolUse", tool_name="close_agent", tool_input={"id": current["agent_id"]},
                          tool_response={"status": "closed"})
                self.complete_marked_pair(role, "[review]")
                marker = self.retry(role, "[final-review]")
                current = self.new_agent(role)
                self.send("SubagentStart", **current)
                other = self.new_agent(ROLES[1 - ROLES.index(role)])
                self.launch(other, "[final-review]")
                self.finish("PASS\n" + marker, **current)
                self.finish(**other)
                self.assertEqual(self.send("Stop"), {})

                with closing(sqlite3.connect(self.directory / "review.sqlite3")) as db, db:
                    rows = db.execute("SELECT key, data FROM reviews").fetchall()
                private_values = (old_marker.split()[1], marker.split()[1], old_agent["agent_id"],
                                  current["agent_id"], "new change", "first change", self.root["session_id"])
                for raw in (value for row in rows for value in row):
                    for value in private_values:
                        self.assertNotIn(value, raw)

    def test_no_final_review_before_both_pass(self):
        self.launch(AGENT)
        self.finish()
        self.launch(ARCHITECT)
        self.finish("CHANGES", **ARCHITECT)
        result = self.spawn(fork_turns="none")
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assert_blocked()

    def test_no_cross_role_or_cross_phase_reuse(self):
        self.launch(AGENT)
        self.finish()
        same_id = {**ARCHITECT, "agent_id": AGENT["agent_id"]}
        launch = self.pending_launch(ROLES[1], "[review]", identified=True)
        self.send("SubagentStart", **same_id)
        self.finish(**same_id)
        premature = self.spawn(fork_turns="none")
        self.assertEqual(premature["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assert_blocked()
        self.send("PreToolUse", tool_name="apply_patch")
        # The reused ID was never a valid start for the architect. A fresh
        # launch must be marked because the original start could still arrive.
        previous = self.new_agent(ROLES[0])
        self.launch(previous)
        self.finish(**previous)
        self.assert_no_replacement(ROLES[1], "[review]")
        self.send("PostToolUse", **launch, tool_response={"status": "failed"})
        marker = self.retry(ROLES[1], "[review]")
        other = self.new_agent(ROLES[1])
        self.send("SubagentStart", **other)
        self.finish("PASS\n" + marker, **other)
        # A fresh delivery of the previous reviewer's start reopens its old
        # turn. Neither the repeated verdict nor a new final launch can pass.
        self.launch(previous, "[final-review]")
        self.finish(**previous)
        self.assert_no_replacement(ROLES[1], "[final-review]")
        self.assert_blocked()

        # With an exact duplicate the initial vote stands. A genuine vote
        # from the other final reviewer still cannot make this agent reusable.
        self.root["session_id"] = "duplicate-final"
        self.send("UserPromptSubmit", prompt="review")
        previous, _ = self.complete_pair("[review]", first_start_id="previous")
        self.launch(previous, "[final-review]", start_id="previous")
        self.finish(**previous)
        self.launch_architect()
        self.assert_blocked()

    def test_repeated_fixes_do_not_exhaust_idle_reminders(self):
        # Replay the original notifications without any evidence of a fix.
        for phase in ("[review]", "[final-review]"):
            if phase == "[final-review]":
                self.complete_pair("[review]")
            self.complete_pair(phase, "CHANGES")
            self.assert_blocked()
            self.send("PostToolUse", tool_name="apply_patch")
        self.complete_pair("[review]", "CHANGES")
        warning = self.send("Stop")
        self.assertIn("systemMessage", warning)
        self.assertEqual(self.send("Stop"), warning)

        project = self.directory / "fixture"
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        source = project / "app.py"
        source.write_text("value = 0\n")
        self.root["cwd"] = str(project)
        self.send("UserPromptSubmit", prompt="fix the failing cases")
        # A real red/green transition without a corresponding review check is still ambiguous.
        for version, phase in enumerate(("[review]", "[final-review]"), start=1):
            if phase == "[final-review]":
                self.complete_pair("[review]")
            self.complete_pair(phase, "CHANGES")
            self.assert_blocked()
            self.verified_fix(source, version, "python3 -m unittest")
        self.complete_pair("[review]", "CHANGES")
        self.assert_closed("Автоповторы остановлены")

        source.write_text("value = 0\n")
        self.root["turn_id"] = "reviewed-cases"
        self.send("UserPromptSubmit", prompt="fix each reviewed case")
        version = 0
        for _ in range(5):
            for phase in ("[review]", "[final-review]"):
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                version += 1
                command = f"python3 -B -m unittest test_case_{version}"
                verdict = f"CHANGES\nCase {version} fails\nreview-check: app.py | {command}"
                self.complete_pair(phase, verdict, new_task=version == 1)
                self.assert_blocked()
                self.verified_fix(source, version, command)
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_one_objection_cannot_keep_replenishing_the_budget(self):
        project = self.directory / "fixture"
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        source = project / "app.py"
        self.root["cwd"] = str(project)
        self.send("UserPromptSubmit", prompt="fix export")
        command = "python3 -m unittest test_export"
        source.write_text("value = 0\n")
        self.complete_pair("[review]", f"CHANGES\nExport loses a row\nreview-check: app.py | {command}")
        self.assert_blocked()
        self.verified_fix(source, 1, command)
        self.assert_blocked()
        self.assert_blocked()
        source.write_text("value = 0\n")
        (project / "log").write_text("unrelated change")
        self.verified_fix(source, 2, command)
        self.assert_closed("Автоповторы остановлены")

    def verified_fix(self, source, version, command, *, reminder=False):
        def report_tests(exit_code):
            call = dict(tool_name="Bash", tool_input={"command": command},
                        tool_use_id=f"check-{version}-{exit_code}")
            self.assertEqual(self.send("PreToolUse", **call), {})
            self.send("PostToolUse", **call, tool_response={"exit_code": exit_code})

        report_tests(1)
        patch = ("*** Begin Patch\n*** Update File: app.py\n@@\n"
                 f"-{source.read_text().strip()}\n+value = {version}\n*** End Patch")
        edit = dict(tool_name="apply_patch", tool_input={"command": patch}, tool_use_id=f"edit-{version}")
        result = self.send("PreToolUse", **edit)
        if reminder:
            context = result["hookSpecificOutput"]
            self.assertIn("Отклонённых пар", context["additionalContext"])
            self.assertNotEqual(context.get("permissionDecision"), "deny")
        else:
            self.assertEqual(result, {})
        source.write_text(f"value = {version}\n")
        self.send("PostToolUse", **edit, tool_response={"status": "completed"})
        report_tests(0)

    def test_author_can_report_stalled_review_without_claiming_approval(self):
        self.complete_pair("[review]", "CHANGES")
        message = "DISPUTED\nOwnership contract still fails; compare the two designs."
        self.assertEqual(self.send("Stop", last_assistant_message=message)["decision"], "block")
        self.complete_pair("[review]", "CHANGES")
        self.assertEqual(self.send("Stop", last_assistant_message="DISPUTED")["decision"], "block")
        result = self.send("Stop", last_assistant_message=message)
        self.assertIn("systemMessage", result)
        self.assertNotIn("decision", result)
        self.assertIn("systemMessage", self.send("Stop"))
        self.send("UserPromptSubmit", prompt="Resolve the ownership contract")
        self.send("PostToolUse", tool_name="apply_patch")
        self.launch_pair("[review]", new_task=True)
        self.assertEqual(self.send("Stop", last_assistant_message=message)["decision"], "block")

    def test_architect_cannot_inherit_context_delegate_or_edit(self):
        result = self.spawn(
            agent_type="timmy_architect", fork_context=True, message="[review]"
        )
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.launch(ARCHITECT)
        for tool in ("spawn_agent", "Agent", "apply_patch", "Edit", "Write"):
            reply = self.send("PreToolUse", **ARCHITECT, tool_name=tool)
            self.assertEqual(reply["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_simplification_and_later_edits_need_a_new_pair(self):
        self.complete_pair("[review]")
        self.send("PreToolUse", tool_name="apply_patch")
        self.send("PostToolUse", tool_name="Bash")
        self.complete_pair("[review]")
        _, architect = self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.send("PreToolUse", tool_name="apply_patch")
        self.complete_pair("[review]")
        self.launch(AGENT, "[final-review]")
        self.finish()
        self.finish(**architect)
        self.assert_blocked()
        self.launch_architect()
        self.assertEqual(self.send("Stop"), {})

    def test_dispute_prevents_new_writes_and_launches_until_the_next_request(self):
        for phase in ("[review]", "[final-review]"):
            with self.subTest(phase=phase):
                self.root["session_id"] = phase
                self.send("UserPromptSubmit", prompt="review this")
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                first, peer = self.launch_pair(phase)
                reminder = self.send("Stop")["reason"]
                self.finish("DISPUTED", **first)
                for turn in ("same", "reminder"):
                    if turn == "reminder":
                        self.send("UserPromptSubmit", prompt=reminder)
                    for tool, args in (("apply_patch", {}), ("Bash", {"cmd": "make"}),
                                       ("spawn_agent", {"agent_type": "worker"})):
                        response = self.send("PreToolUse", tool_name=tool, tool_input=args)
                        self.assertEqual(response.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
                    self.assertIn("systemMessage", self.send("Stop"))
                self.finish(**peer)
                self.send("UserPromptSubmit", prompt="resolved")
                self.assertNotEqual(self.send("PreToolUse", tool_name="apply_patch")
                                    .get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
                self.send("PostToolUse", tool_name="apply_patch")
                self.complete_pair("[review]")
                self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_dispute_revokes_dual_pass(self):
        _, architect = self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.finish("DISPUTED", **architect, stop_hook_active=True)
        self.assertIn("systemMessage", self.send("Stop"))

    def test_synthetic_request_keeps_stage_but_new_request_resets_it(self):
        self.complete_pair("[review]")
        reply = self.send("Stop")
        self.send("UserPromptSubmit", prompt=reply["reason"], turn_id="turn-2")
        self.root["turn_id"] = "turn-2"
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.send("UserPromptSubmit", prompt="another task")
        self.send("PostToolUse", tool_name="apply_patch")
        result = self.spawn(fork_turns="none")
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assert_blocked()

    def test_delayed_reminders_from_both_stages_cannot_resolve_dispute(self):
        for index, role in enumerate(ROLES):
            for reverse in (False, True):
                with self.subTest(role=role, reverse=reverse):
                    self.send("UserPromptSubmit", prompt="task")
                    pair = self.launch_pair("[review]")
                    self.finish(**pair[index])
                    initial = self.send("Stop")["reason"]
                    self.finish(**pair[1 - index])
                    final = self.send("Stop")["reason"]
                    self.finish("DISPUTED", **pair[index], stop_hook_active=True)
                    reminders = (final, initial) if reverse else (initial, final)
                    for turn, reason in enumerate(reminders, start=2):
                        self.root["turn_id"] = f"turn-{turn}"
                        self.send("UserPromptSubmit", prompt=reason)
                        self.assertIn("systemMessage", self.send("Stop"))
                        for phase in ("[review]", "[final-review]"):
                            attempt = self.spawn(
                                agent_type=role, message=phase, fork_turns="none"
                            )
                            self.assertEqual(
                                attempt["hookSpecificOutput"]["permissionDecision"],
                                "deny",
                            )
                    self.send("UserPromptSubmit", prompt="resolved")
                    self.complete_pair("[review]")
                    self.complete_pair("[final-review]")
                    self.assertEqual(self.send("Stop"), {})

    def test_consumed_reminder_cannot_resolve_dispute_on_a_new_turn(self):
        for phase in ("[review]", "[final-review]"):
            with self.subTest(phase=phase):
                self.root["session_id"] = phase
                self.send("UserPromptSubmit", prompt="review this")
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                first, peer = self.launch_pair(phase)
                self.finish(**peer)
                reminder = self.send("Stop")["reason"]
                self.root["turn_id"] = "continued"
                self.send("UserPromptSubmit", prompt=reminder)
                self.finish("DISPUTED", **first)
                self.root["turn_id"] = "stale"
                reply = self.send("UserPromptSubmit", prompt=reminder)
                self.assertIn("спора", reply["hookSpecificOutput"]["additionalContext"])
                self.assert_no_replacement(ROLES[0], "[review]")
                self.assertIn("systemMessage", self.send("Stop"))
                self.send("UserPromptSubmit", prompt="resolved")
                self.complete_pair("[review]")
                self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_delayed_final_reminder_after_changes_cannot_reset_dispute(self):
        self.complete_pair("[review]")
        first, other = self.launch_pair("[final-review]")
        self.finish("CHANGES", **first)
        reminder = self.send("Stop")["reason"]
        self.finish(**other)
        self.finish("DISPUTED", **other, stop_hook_active=True)
        self.root["turn_id"] = "turn-2"
        self.send("UserPromptSubmit", prompt=reminder)
        self.assertIn("systemMessage", self.send("Stop"))

    def test_duplicate_reminder_cannot_restart_a_round(self):
        self.send("PostToolUse", tool_name="apply_patch")
        reason = self.send("Stop")["reason"]
        self.complete_pair("[review]")
        for _ in range(2):
            self.send("UserPromptSubmit", prompt=reason)
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_launch_cannot_be_claimed_by_an_unrelated_start(self):
        for timing in ("before_start", "before_vote", "after_vote", "after_reminder", "missing"):
            self.root["session_id"] = timing
            self.send("UserPromptSubmit", prompt="review")
            first = self.new_agent(ROLES[0])
            event = dict(tool_name="spawn_agent", tool_use_id="launch",
                         tool_input=dict(agent_type=ROLES[0], message="[review]", fork_turns="none"))
            self.send("PreToolUse", **event)
            other = self.new_agent(ROLES[1])
            self.launch(other)
            self.finish(**other)
            if timing == "before_start":
                self.send("PostToolUse", **event, tool_response={"agent_id": "actual"})
            self.send("SubagentStart", **first)
            if timing == "before_vote":
                self.send("PostToolUse", **event, tool_response={"agent_id": "actual"})
            self.finish(**first)
            if timing == "after_reminder":
                reminder = self.send("Stop")["reason"]
                self.root["turn_id"] = "continuation"
                self.send("UserPromptSubmit", prompt=reminder)
                self.send("PostToolUse", **event, turn_id="turn-1", tool_response={"agent_id": "actual"})
            if timing == "after_vote":
                self.send("PostToolUse", **event, tool_response={"agent_id": "actual"})
            self.assertIn("permissionDecision", self.spawn(fork_turns="none")["hookSpecificOutput"])

    def test_reviewer_shell_write_cannot_preserve_a_pair(self):
        self.complete_pair("[review]")
        first, second = self.launch_pair("[final-review]")
        self.finish(**first)
        event = dict(second, tool_name="Bash", tool_input={"command": "echo x > main.go"})
        self.assertEqual(self.send("PreToolUse", **event)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.send("PostToolUse", **event)
        self.finish(**second)
        self.assert_blocked()

    def test_new_delivery_of_old_reviewer_turn_invalidates_approval(self):
        for phase in ("[review]", "[final-review]"):
            self.root["session_id"] = phase
            self.send("UserPromptSubmit", prompt="review")
            first = self.complete_pair("[review]")
            final = self.complete_pair("[final-review]")
            agent = (first if phase == "[review]" else final)[0]
            self.assertEqual(self.send("Stop"), {})
            self.send("SubagentStart", **agent, hook_run_id="new-delivery")
            self.finish(**agent)
            self.assert_blocked()

    def test_consumed_reminder_cannot_transfer_votes_to_another_prompt(self):
        self.send("PostToolUse", tool_name="apply_patch")
        reason = self.send("Stop")["reason"]
        self.complete_pair("[review]")
        self.send("UserPromptSubmit", prompt=reason)
        self.root["turn_id"] = "new-turn"
        self.send("UserPromptSubmit", prompt=reason)
        request = self.spawn(fork_turns="none")
        self.assertIn("[review]", request["hookSpecificOutput"]["permissionDecisionReason"])

    def test_parent_shell_after_start_revokes_votes_without_resetting_budget(self):
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git status"})
        self.assert_blocked()

    def test_live_launch_without_start_needs_confirmed_cancellation(self):
        for phase in ("[review]", "[final-review]"):
            self.root["session_id"] = phase
            self.send("UserPromptSubmit", prompt="review")
            if phase == "[final-review]":
                self.complete_pair("[review]")
            args = dict(agent_type=ROLES[0], message=phase, fork_turns="none")
            event = dict(tool_name="spawn_agent", tool_input=args, tool_use_id="launch")
            self.assertEqual(self.send("PreToolUse", **event), {})
            denied = self.spawn(**args)
            self.assertNotIn("review-id:", denied["hookSpecificOutput"]["permissionDecisionReason"])
            self.send("PostToolUse", **event, tool_response={"agent_id": "running", "status": "running"})
            other = self.new_agent(ROLES[1])
            self.launch(other, phase)
            self.finish(**other)
            denied = self.spawn(**args)
            self.assertNotIn("review-id:", denied["hookSpecificOutput"]["permissionDecisionReason"])
            self.send("PostToolUse", tool_name="close_agent", tool_input={"id": "running"},
                      tool_response={"status": "closed"})
            marker = self.retry(ROLES[0], phase)
            child = self.new_agent(ROLES[0])
            self.send("SubagentStart", **child)
            self.finish("PASS\n" + marker, **child)
            if phase == "[review]":
                self.complete_marked_pair(ROLES[0], "[final-review]")
            self.assertEqual(self.send("Stop"), {})

    def test_repeated_rejections_without_edits_stop_requesting_new_pairs(self):
        for _ in range(2):
            self.complete_pair("[review]", "CHANGES")
            self.assert_blocked()
            for name in ("PreToolUse", "PostToolUse"):
                self.send(name, tool_name="Bash", tool_input={"command": "git status"})
                self.send(name, tool_name="Bash", tool_input={"command": "go test ./..."})
                self.send(name, tool_name="apply_patch", tool_use_id="failed", tool_response={"status": "failed"})
        self.complete_pair("[review]", "CHANGES")
        refusal = self.send("Stop")
        self.assertIn("systemMessage", refusal)
        self.assertEqual(self.send("Stop"), refusal)

    def test_old_stop_cannot_approve_new_work_in_the_same_turn(self):
        for phase in ("[review]", "[final-review]"):
            self.root["session_id"] = phase
            self.send("UserPromptSubmit", prompt="review")
            first = self.complete_pair("[review]")
            final = self.complete_pair("[final-review]")
            agent = (first if phase == "[review]" else final)[0]
            self.send("PostToolUse", **agent, tool_name="Bash", tool_use_id="new",
                      tool_input={"command": "git diff"})
            self.finish(**agent)
            self.assert_blocked()

    def test_duplicate_read_does_not_reopen_a_finished_review(self):
        first, second = self.launch_pair("[review]")
        read = dict(first, tool_name="Bash", tool_input={"command": "git status"}, tool_use_id="read")
        self.send("PostToolUse", **read)
        self.finish(**first)
        self.finish(**second)
        self.complete_pair("[final-review]")
        self.send("PostToolUse", **read)
        self.assertEqual(self.send("Stop"), {})

    def test_new_reviewer_turn_needs_a_fresh_verdict(self):
        for phase in ("[review]", "[final-review]"):
            for identified in (False, True):
                with self.subTest(phase=phase, identified=identified):
                    self.root["session_id"] = f"start-{phase}-{identified}"
                    self.send("UserPromptSubmit", prompt="review")
                    start = "delivery" if identified else None
                    initial, _ = self.complete_pair("[review]", first_start_id=start if phase == "[review]" else None)
                    final, _ = self.complete_pair("[final-review]", first_start_id=start if phase == "[final-review]" else None)
                    agent = initial if phase == "[review]" else final
                    if not identified:
                        self.send("SubagentStart", **agent)
                        self.assert_blocked()
                        continue
                    self.send("SubagentStart", **agent, hook_run_id=start)
                    self.assertEqual(self.send("Stop"), {})
                    self.send("SubagentStart", **dict(agent, turn_id="resumed"))
                    self.finish(**agent)
                    self.assert_blocked()

    def test_missing_turn_cannot_approve_a_role(self):
        agent = self.new_agent(ROLES[0])
        self.launch(dict(agent, turn_id=None))
        self.send("PostToolUse", **agent, tool_name="Bash", tool_input={"command": "git diff"}, tool_use_id="read")
        self.finish(**agent)
        second = self.new_agent(ROLES[1])
        self.launch(second)
        self.finish(**second)
        self.assert_blocked()
        self.assertIn("Subagent", self.send("Stop")["reason"])

    def test_duplicate_objection_does_not_reopen_corrected_version(self):
        first, _ = self.complete_pair("[review]", "CHANGES")
        self.send("PostToolUse", tool_name="apply_patch")
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.finish("CHANGES", **first)
        self.assertEqual(self.send("Stop"), {})

    def test_identified_stop_is_counted_once(self):
        self.send("PostToolUse", tool_name="apply_patch")
        first = self.send("Stop", hook_run_id="stop-one")
        self.assertEqual(first["decision"], "block")
        for _ in range(2):
            self.assertEqual(self.send("Stop", hook_run_id="stop-one"), first)
        self.assert_blocked()
        self.assertIn("systemMessage", self.send("Stop", hook_run_id="stop-three"))

    def test_delayed_initial_reminder_preserves_new_phase_and_is_consumed_once(self):
        self.send("PostToolUse", tool_name="apply_patch")
        reminder = self.send("Stop")["reason"]
        self.complete_pair("[review]")
        self.send("UserPromptSubmit", prompt=reminder)
        self.complete_pair("[final-review]")
        self.send("UserPromptSubmit", prompt=reminder)
        self.send("PostToolUse", tool_name="apply_patch")
        self.assert_blocked()

    def test_compacted_reviewer_keeps_role_and_cannot_delegate(self):
        for agent in (AGENT, ARCHITECT):
            context = self.send("SessionStart", source="compact", **agent)
            message = context["hookSpecificOutput"]["additionalContext"]
            self.assertNotIn("spawn_agent", message)
            self.assertIn("Не делегируй", message)

    def test_edit_before_other_verdict_cannot_skip_confirmed_changes(self):
        self.complete_pair("[review]")
        first, last = self.launch_pair("[final-review]")
        self.finish("CHANGES", **first)
        self.send("PreToolUse", tool_name="apply_patch")
        self.finish(**last)
        result = self.spawn(fork_turns="none")
        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_original_prompt_cannot_reuse_old_approval_by_pasting_a_reminder(self):
        self.complete_pair("[review]")
        reason = self.send("Stop")["reason"]
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.send("UserPromptSubmit", prompt=reason)
        self.send("PostToolUse", tool_name="apply_patch")
        self.assert_blocked()

    def test_repeated_dispute_never_requests_an_automatic_correction(self):
        self.complete_pair("[review]")
        self.complete_pair("[final-review]", "DISPUTED")
        self.send("PreToolUse", tool_name="Bash")
        self.assertIn("systemMessage", self.send("Stop"))

    def test_negative_vote_survives_replacement_until_the_other_reviewer_finishes(self):
        for role in ROLES:
            for verdict in ("CHANGES", "DISPUTED"):
                with self.subTest(role=role, verdict=verdict):
                    self.send("UserPromptSubmit", prompt="task")
                    self.complete_pair("[review]")
                    pair = self.launch_pair("[final-review]")
                    first = pair[ROLES.index(role)]
                    other = pair[1 - ROLES.index(role)]
                    self.finish(verdict, **first)
                    replacement = self.new_agent(role)
                    attempt = self.spawn(agent_type=role, fork_turns="none")
                    # Replay even unpaired events arriving after a denied spawn.
                    self.send("SubagentStart", **replacement)
                    self.finish(**replacement)
                    self.finish(**other)
                    result = self.send("Stop")
                    if verdict == "CHANGES":
                        self.assertEqual(result.get("decision"), "block")
                        self.complete_pair("[review]")
                        self.complete_pair("[final-review]")
                        self.assertEqual(self.send("Stop"), {})
                    else:
                        self.assertIn("systemMessage", result)
                    self.assertEqual(
                        attempt["hookSpecificOutput"]["permissionDecision"], "deny"
                    )

    def test_dispute_survives_delayed_revocation_from_initial_pair(self):
        earlier, _ = self.complete_pair("[review]")
        self.complete_pair("[final-review]", "DISPUTED")
        self.finish("CHANGES", **earlier, stop_hook_active=True)
        self.assertIn("systemMessage", self.send("Stop"))

    def test_dispute_outlives_final_request_for_changes(self):
        for initial in (0, 1):
            for final in (0, 1):
                for read in (False, True):
                    with self.subTest(initial=initial, final=final, read=read):
                        self.root["session_id"] = f"{initial}-{final}-{read}"
                        self.send("UserPromptSubmit", prompt="task")
                        reviewer = self.complete_pair("[review]")[initial]
                        pair = self.launch_pair("[final-review]")
                        self.finish("CHANGES", **pair[final])
                        if read:
                            for event in ("PreToolUse", "PostToolUse"):
                                self.send(event, **reviewer, tool_name="Bash", tool_input={"command": "git diff"})
                        self.finish("DISPUTED", **reviewer, stop_hook_active=True)
                        self.finish(**pair[1 - final])
                        self.assertIn("systemMessage", self.send("Stop"))
                        for phase in ("[review]", "[final-review]"):
                            attempt = self.spawn(message=phase, fork_turns="none")
                            self.assertEqual(
                                attempt["hookSpecificOutput"]["permissionDecision"],
                                "deny",
                            )

    def test_resumed_initial_pass_cannot_undo_final_request_for_changes(self):
        for (index, role), identified in product(enumerate(ROLES), (False, True)):
            with self.subTest(role=role, identified=identified):
                self.root["session_id"] = f"{role}-{identified}"
                self.send("UserPromptSubmit", prompt="task")
                earlier = self.complete_pair("[review]", identified=identified)[index]
                first, other = self.launch_pair("[final-review]")
                self.finish("CHANGES", **first)
                self.send("PreToolUse", **earlier, tool_name="Bash", tool_input={"command": "git diff"})
                self.send("PostToolUse", **earlier, tool_name="Bash", tool_input={"command": "git diff"})
                self.finish(**earlier, stop_hook_active=True)
                self.finish(**other)
                self.assert_blocked()
                fresh = dict(earlier, turn_id="confirmed")
                self.send("SubagentStart", **fresh)
                self.finish(**fresh)
                if not identified:
                    self.assert_no_replacement(role, "[review]")
                    continue
                self.complete_pair("[review]")
                self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_final_verdict_arrives_after_initial_review_resumes(self):
        for index, role in enumerate(ROLES):
            for verdict, identified in product(("PASS", "CHANGES", "DISPUTED"), (False, True)):
                with self.subTest(role=role, verdict=verdict, identified=identified):
                    self.root["session_id"] = f"{role}-{verdict}-{identified}"
                    self.send("UserPromptSubmit", prompt="task")
                    earlier = self.complete_pair("[review]", identified=identified)[index]
                    final = self.launch_pair("[final-review]")
                    earlier = dict(earlier, turn_id="resumed")
                    self.send("PreToolUse", **earlier, tool_name="Bash", tool_input={"command": "git diff"})
                    self.send("PostToolUse", **earlier, tool_name="Bash", tool_input={"command": "git diff"})
                    self.finish(verdict, **final[index])
                    if identified:
                        self.send("SubagentStart", **earlier)
                    self.finish(**earlier, stop_hook_active=True)
                    self.finish(**final[1 - index])
                    if verdict == "DISPUTED":
                        self.assertIn("systemMessage", self.send("Stop"))
                        continue
                    self.assert_blocked()
                    if not identified:
                        self.assert_no_replacement(role, "[review]" if verdict == "CHANGES" else "[final-review]")
                        continue
                    if verdict == "CHANGES":
                        self.complete_pair("[review]")
                    self.complete_pair("[final-review]")
                    self.assertEqual(self.send("Stop"), {})

    def test_dispute_requires_an_admitted_reviewer_in_the_same_role_and_turn(self):
        earlier, _ = self.complete_pair("[review]")
        self.send("UserPromptSubmit", prompt="task")
        current, _ = self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.finish("DISPUTED", **earlier)
        self.finish("DISPUTED", **{**current, "agent_type": "timmy_architect"})
        self.finish("DISPUTED", agent_id="unknown")
        self.assertEqual(self.send("Stop"), {})

    def test_synthetic_continuation_does_not_transfer_approval_to_another_cwd(self):
        self.complete_pair("[review]")
        first, other = self.launch_pair("[final-review]")
        self.finish(**first)
        reminder = self.send("Stop")["reason"]
        self.root.update(turn_id="turn-2", cwd="project-b")
        self.send("UserPromptSubmit", prompt=reminder)
        self.send("PostToolUse", tool_name="apply_patch")
        self.finish(**other)
        self.assert_blocked()
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_pending_reviewer_cannot_be_replaced_before_their_verdict(self):
        self.complete_pair("[review]")
        first, other = self.launch_pair("[final-review]")
        attempt = self.spawn(fork_turns="none")
        replacement = self.new_agent(first["agent_type"])
        self.send("SubagentStart", **replacement)
        self.finish(**replacement)
        self.finish("CHANGES", **first)
        self.finish(**other)
        self.assert_closed("Несколько агентов")
        self.assertEqual(attempt["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_incomplete_state_cannot_certify_review(self):
        with closing(sqlite3.connect(self.directory / "review.sqlite3")) as db, db:
            row = db.execute("SELECT data FROM reviews").fetchone()
            saved = json.loads(row[0])
            del saved["assignments"]
            db.execute("UPDATE reviews SET data=?", (json.dumps(saved),))
        with self.assertRaises(ValueError):
            self.send("Stop")

    def test_explicit_no_history(self):
        args = {"task_name": "final_review_1", "fork_turns": "none"}
        tools = ("wait_agent", "list_agents")
        self.send("UserPromptSubmit", prompt="another task")
        self.complete_pair("[review]")
        self.launch_architect()
        self.assertEqual(self.spawn(**args), {})
        self.send("SubagentStart", **AGENT)
        self.send("UserPromptSubmit", **AGENT, prompt="review")
        self.assertEqual(self.send("PreToolUse", **AGENT, tool_name="Bash", tool_input={"command": "git diff"}), {})
        self.send("PostToolUse", **AGENT, tool_name="Bash", tool_input={"command": "git diff"})
        self.finish("PASS\nclean")
        for tool in tools:
            self.send("PostToolUse", tool_name=tool)
        self.assertEqual(self.send("Stop"), {})

    def test_task_name_alone_does_not_select_reviewer(self):
        self.send("PostToolUse", tool_name="apply_patch")
        self.send(
            "PreToolUse",
            tool_name="spawn_agent",
            tool_input={
                "task_name": "timmy_reviewer",
                "message": "review",
                "fork_turns": "none",
            },
        )
        self.send("SubagentStart", **{**AGENT, "agent_type": "default"})
        self.finish(agent_type="default")
        self.assert_blocked()

    def test_implicit_or_inherited_history_not_accepted(self):
        self.send("PostToolUse", tool_name="apply_patch")
        for args in (
            {},
            {"fork_turns": "all"},
            {"fork_context": False},
            {"fork_context": True},
            {"fork_turns": "none", "fork_context": True},
        ):
            result = self.spawn(message="[review]", **args)
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.send("SubagentStart", **AGENT)
        self.finish()
        self.assert_blocked()

    def test_parent_cannot_report_own_success(self):
        self.send("PostToolUse", tool_name="apply_patch")
        result = self.send("Stop", last_assistant_message="PASS")
        self.assertEqual(result["decision"], "block")

    def test_unrelated_agent_or_wrong_role(self):
        self.start()
        self.finish(agent_id="other")
        self.finish(agent_type="worker")
        self.assert_blocked()

    def test_continued_reviewer_can_revoke_pass(self):
        self.start()
        self.finish()
        self.finish("CHANGES", stop_hook_active=True)
        self.assert_blocked()

    def test_continued_reviewer_reads_before_updating_verdict(self):
        for index, role in enumerate(ROLES):
            for verdict, identified in product(("CHANGES", "DISPUTED", "PASS"), (False, True)):
                with self.subTest(role=role, verdict=verdict, identified=identified):
                    self.root["session_id"] = f"{role}-{verdict}-{identified}"
                    self.send("UserPromptSubmit", prompt="task")
                    self.complete_pair("[review]")
                    pair = self.complete_pair("[final-review]", identified=identified)
                    reviewer = dict(pair[index], turn_id="resumed")
                    for event in ("PreToolUse", "PostToolUse"):
                        self.send(event, **reviewer, tool_name="Bash", tool_input={"command": "git diff"})
                    self.assert_blocked()
                    self.finish(**pair[index])
                    self.assert_blocked()
                    if identified:
                        self.send("SubagentStart", **reviewer)
                    self.finish(verdict, **reviewer, stop_hook_active=True)
                    if not identified:
                        self.assert_no_replacement(role, "[review]")
                        self.assert_closed("порядка ходов")
                    elif verdict == "DISPUTED":
                        self.assertIn("systemMessage", self.send("Stop"))
                    elif verdict == "CHANGES":
                        attempt = self.spawn(agent_type=role, fork_turns="none")
                        self.assertEqual(
                            attempt["hookSpecificOutput"]["permissionDecision"], "deny"
                        )
                        self.complete_pair("[review]")
                        self.complete_pair("[final-review]")
                        self.assertEqual(self.send("Stop"), {})
                    else:
                        self.assertEqual(self.send("Stop"), {})

    def test_initial_reviewer_resumes_before_or_after_final_pair(self):
        for index, role in enumerate(ROLES):
            for completed in (False, True):
                for verdict, identified in product(("CHANGES", "DISPUTED", "PASS"), (False, True)):
                    with self.subTest(role=role, completed=completed, verdict=verdict, identified=identified):
                        self.root["session_id"] = f"{role}-{completed}-{verdict}-{identified}"
                        self.send("UserPromptSubmit", prompt="task")
                        reviewer = self.complete_pair("[review]", identified=identified)[index]
                        if completed:
                            self.complete_pair("[final-review]")
                        reviewer = dict(reviewer, turn_id="resumed")
                        for event in ("PreToolUse", "PostToolUse"):
                            self.send(event, **reviewer, tool_name="Bash", tool_input={"command": "git diff"})
                        attempt = self.spawn(agent_type=role, fork_turns="none")
                        self.assertEqual(
                            attempt["hookSpecificOutput"]["permissionDecision"], "deny"
                        )
                        self.assert_blocked()
                        if identified:
                            self.send("SubagentStart", **reviewer)
                        self.finish(verdict, **reviewer, stop_hook_active=True)
                        if not identified:
                            self.assert_blocked()
                            self.assert_no_replacement(role, "[review]")
                            continue
                        if verdict == "DISPUTED":
                            self.assertIn("systemMessage", self.send("Stop"))
                            continue
                        if verdict == "CHANGES":
                            self.complete_pair("[review]")
                        self.assert_blocked()
                        self.complete_pair("[final-review]")
                        self.assertEqual(self.send("Stop"), {})

    def test_late_start_after_edit_cannot_claim_new_assignment(self):
        for role in ROLES:
            for phase in ("[review]", "[final-review]"):
                with self.subTest(role=role, phase=phase):
                    self.send("UserPromptSubmit", prompt="task")
                    if phase == "[final-review]":
                        self.complete_pair("[review]")
                    stale = self.new_agent(role)
                    args = dict(agent_type=role, message=phase, fork_turns="none")
                    self.assertEqual(self.spawn(**args), {})
                    for event in ("PreToolUse", "PostToolUse"):
                        self.send(event, tool_name="apply_patch")
                    attempt = self.spawn(**args)
                    self.assertEqual(
                        attempt["hookSpecificOutput"]["permissionDecision"], "deny"
                    )
                    self.send("SubagentStart", **stale)
                    self.assert_no_replacement(role, "[review]")
                    self.finish(**stale)
                    active = self.new_agent(role)
                    self.launch(active)
                    self.finish(**stale)
                    self.finish("CHANGES", **active)
                    other = self.new_agent(next(name for name in ROLES if name != role))
                    self.launch(other)
                    self.finish(**other)
                    self.assert_blocked()
                    self.complete_pair("[review]")
                    self.complete_pair("[final-review]")
                    self.assertEqual(self.send("Stop"), {})

    def test_earlier_reviewer_resuming_cancels_pending_final_assignment(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                self.root["session_id"] = str(identified)
                self.send("UserPromptSubmit", prompt="task")
                self.check_pending_final_assignment(identified)

    def check_pending_final_assignment(self, identified):
        earlier, _ = self.complete_pair("[review]", identified=identified)
        self.assertEqual(self.spawn(fork_turns="none"), {})
        earlier = dict(earlier, turn_id="resumed")
        self.send("PreToolUse", **earlier, tool_name="Bash", tool_input={"command": "git diff"})
        if identified:
            self.send("SubagentStart", **earlier)
        self.finish(**earlier, stop_hook_active=True)
        attempt = self.spawn(fork_turns="none")
        self.assertEqual(attempt["hookSpecificOutput"]["permissionDecision"], "deny")
        self.send("SubagentStart", **AGENT)
        self.finish()
        self.assert_blocked()
        if not identified:
            self.assert_no_replacement(ROLES[0], "[final-review]")
            return
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_new_prompt_cannot_inherit_an_unstarted_assignment(self):
        args = dict(message="[review]", fork_turns="none")
        self.assertEqual(self.spawn(**args), {})
        self.root["turn_id"] = "turn-2"
        self.send("UserPromptSubmit", prompt="another task")
        attempt = self.spawn(**args)
        self.assertEqual(attempt["hookSpecificOutput"]["permissionDecision"], "deny")
        self.send("SubagentStart", **AGENT)
        self.finish()
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_unrelated_agent_cannot_revoke_pass(self):
        self.start()
        self.finish()
        self.finish("CHANGES", agent_id="other", stop_hook_active=True)
        self.assertEqual(self.send("Stop"), {})

    def test_repeated_pass_does_not_cover_later_edits(self):
        self.start()
        self.finish()
        self.send("PostToolUse", tool_name="apply_patch")
        self.finish(stop_hook_active=True)
        self.assert_blocked()

    def test_fresh_agent_after_corrections(self):
        self.start()
        self.finish("CHANGES\nfix the call")
        self.assert_blocked()
        self.send("PostToolUse", tool_name="apply_patch")
        self.finish()
        self.assert_blocked()
        self.complete_pair("[review]")
        self.launch_architect()
        self.spawn(task_name="review_2", fork_turns="none")
        self.send("SubagentStart", **{**AGENT, "agent_id": "review-b"})
        self.finish(agent_id="review-b")
        self.assertEqual(self.send("Stop", stop_hook_active=True), {})

    def test_edit_during_or_after_review(self):
        for name in ("Bash", "apply_patch", "mcp__plugin__write"):
            for during in (True, False):
                self.send("UserPromptSubmit", prompt="another task")
                reviewer = self.new_agent(ROLES[0])
                self.start(reviewer)
                if not during:
                    self.finish(**reviewer)
                self.send("PostToolUse", tool_name=name, agent_type="worker")
                if during:
                    self.finish(**reviewer)
                self.assert_blocked()

    def test_joined_tool_names_and_opaque_messages(self):
        for prefix in ("review_", "final_review_"):
            pair = [self.new_agent(role) for role in ROLES]
            for agent in pair:
                tool = "collaborationspawn_agent"
                args = dict(
                    agent_type=agent["agent_type"],
                    task_name=prefix + agent["agent_id"],
                    message="gAAAA" + "x" * 100,
                    fork_turns="none",
                )
                reply = self.send("PreToolUse", tool_name=tool, tool_input=args)
                self.assertEqual(reply, {})
                self.send("PostToolUse", tool_name=tool, tool_input=args)
                self.send("SubagentStart", **agent)
                self.send("PostToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **agent)
            self.finish(**pair[0])
            self.send("PostToolUse", tool_name="collaborationwait_agent")
            self.assert_blocked()
            self.finish(**pair[1])
            self.send("PostToolUse", tool_name="collaborationwait_agent")
        self.assertEqual(self.send("Stop"), {})

    def test_reviewer_progress_messages_preserve_both_rounds(self):
        # Live Codex v2 sends status messages as joined PostToolUse names.
        for phase in ("[review]", "[final-review]"):
            first, second = self.launch_pair(phase)
            for tool in ("collaborationsend_message", "collaboration.send_message", "send_message"):
                self.send("PostToolUse", **first, tool_name=tool)
                self.send("PostToolUse", **second, tool_name=tool)
            self.finish(**first)
            self.send("PostToolUse", **second, tool_name="collaborationsend_message")
            self.send("PostToolUse", tool_name="collaborationwait_agent")
            self.finish(**second)
        self.assertEqual(self.send("Stop"), {})

    def test_nonreviewer_messages_can_invalidate_an_active_round(self):
        for sender in ({}, {"agent_type": "worker", "agent_id": "worker-1"}):
            with self.subTest(sender=sender):
                self.send("UserPromptSubmit", prompt="next task")
                self.complete_pair("[review]")
                first, second = self.launch_pair("[final-review]")
                self.finish(**first)
                self.send("PostToolUse", tool_name="collaborationsend_message", **sender)
                self.finish(**second)
                self.assert_blocked()

    def test_opaque_launch_still_needs_a_stage_and_clean_context(self):
        self.send("PostToolUse", tool_name="apply_patch")
        args = dict(
            agent_type="timmy_reviewer",
            task_name="review_1",
            message="gAAAA" + "x" * 100,
            fork_turns="none",
        )
        for changes in (
            dict(task_name="final_review_1"),
            dict(task_name="reviewer"),
            dict(message="[final-review]"),
            dict(message=""),
            dict(fork_turns="all"),
        ):
            reply = self.send(
                "PreToolUse",
                tool_name="collaborationspawn_agent",
                tool_input={**args, **changes},
            )
            self.assertEqual(reply["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assert_blocked()

    def test_registered_tool_prefixes(self):
        for separator in (".", ":", "/"):
            with self.subTest(separator=separator):
                self.send("UserPromptSubmit", prompt="another task")
                self.complete_pair("[review]")
                self.launch_architect()
                self.send(
                    "PreToolUse",
                    tool_name="collaboration" + separator + "spawn_agent",
                    tool_input={
                        "agent_type": "timmy_reviewer",
                        "task_name": "review",
                        "fork_turns": "none",
                        "message": "[final-review]\nreview",
                    },
                )
                reviewer = self.new_agent(ROLES[0])
                self.send("SubagentStart", **reviewer)
                patch_name = "ns" + separator + "apply_patch"
                result = self.send("PreToolUse", **reviewer, tool_name=patch_name)
                self.assertEqual(
                    result["hookSpecificOutput"]["permissionDecision"], "deny"
                )
                self.finish(**reviewer)
                self.assertEqual(self.send("Stop"), {})
                self.send("PreToolUse", tool_name=patch_name)
                self.assert_blocked()

    def test_long_session_requires_a_fresh_verdict_each_turn(self):
        for turn in range(1, 101):
            with self.subTest(turn=turn):
                self.root["turn_id"] = f"turn-{turn}"
                message = self.send("UserPromptSubmit", prompt="task")
                self.assertIn("additionalContext", message["hookSpecificOutput"])
                self.send("PostToolUse", tool_name="apply_patch")
                self.assert_blocked()
                if turn % 5 == 0:
                    reminder = self.send("SessionStart", source="compact")
                    self.assertIn("additionalContext", reminder["hookSpecificOutput"])
                    self.complete_pair("[review]", "CHANGES")
                    self.send("PostToolUse", tool_name="apply_patch")
                self.complete_pair("[review]")
                self.complete_pair("[final-review]")
                if turn % 4 == 0:
                    self.send("PreToolUse", tool_name="Bash", cwd="project-a/pkg")
                    self.assertEqual(
                        self.send("Stop", stop_hook_active=True).get("decision"),
                        "block",
                    )
                    self.complete_pair("[review]")
                    self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop", stop_hook_active=True), {})

    def test_command_invalidates_review_before_completion(self):
        for tool in ("Bash", "apply_patch"):
            with self.subTest(tool=tool):
                self.send("UserPromptSubmit", prompt="another task")
                reviewer = self.new_agent(ROLES[0])
                self.start(reviewer)
                self.finish(**reviewer)
                self.assertEqual(self.send("PreToolUse", tool_name=tool), {})
                self.assert_blocked()

    def test_shell_from_another_reviewer_invalidates_review(self):
        self.start()
        other = {**AGENT, "agent_id": "other"}
        self.send("PreToolUse", **other, tool_name="Bash", tool_input={"command": "git diff"})
        self.finish()
        self.assert_closed("Чтение выполнял другой агент")

    def test_shell_in_subdirectory_invalidates_session_review(self):
        self.start()
        self.finish()
        for event in ("PreToolUse", "PostToolUse"):
            self.send(event, tool_name="Bash", cwd="project-a/pkg")
        self.assert_blocked()

    def test_reviewer_read_in_subdirectory_keeps_review(self):
        self.start()
        for event in ("PreToolUse", "PostToolUse"):
            self.send(event, **AGENT, tool_name="Bash", tool_input={"command": "git diff"}, cwd="project-a/pkg")
        self.finish()
        self.assertEqual(self.send("Stop"), {})

    def test_turn_session_and_workspace_isolation(self):
        self.start()
        self.finish()
        self.send("PostToolUse", session_id="other", tool_name="Bash")
        for attributes in (
            {"session_id": "other"},
            {"cwd": "other"},
            {"turn_id": "other"},
        ):
            self.assertIn("systemMessage", self.send("Stop", **attributes))
        self.assertEqual(self.send("Stop"), {})
        self.send("UserPromptSubmit", prompt="new instruction")
        self.send("PostToolUse", tool_name="apply_patch")
        self.assert_blocked()

    def test_unresolved_choice_is_visible(self):
        self.start()
        self.finish("DISPUTED\nneeds a policy")
        self.assertIn("systemMessage", self.send("Stop"))

    def test_two_continuations_in_one_turn(self):
        self.send("PostToolUse", tool_name="apply_patch")
        self.assert_blocked()
        result = self.send("Stop", stop_hook_active=True)
        self.assertEqual(result["decision"], "block")
        self.assertIn("systemMessage", self.send("Stop", stop_hook_active=True))

    def test_two_continuations_even_if_synthetic_prompt_creates_new_turn(self):
        self.send("PostToolUse", tool_name="apply_patch")
        for turn in ("turn-2", "turn-3"):
            result = self.send("Stop")
            self.assertEqual(result["decision"], "block")
            self.root["turn_id"] = turn
            self.send("UserPromptSubmit", prompt=result["reason"])
        self.assertIn("systemMessage", self.send("Stop", stop_hook_active=True))
        self.root["turn_id"] = "turn-4"
        self.send("UserPromptSubmit", prompt=result["reason"])
        self.assertIn("systemMessage", self.send("Stop"))

    def test_questions_and_lookup_need_no_marker_or_review(self):
        for prompt in ("Как работает поиск?", "Explain", "[no-changes]\nQuestion"):
            with self.subTest(prompt=prompt):
                result = self.send("UserPromptSubmit", prompt=prompt)
                text = result["hookSpecificOutput"]["additionalContext"]
                self.assertNotIn("spawn_agent", text)
                self.assertEqual(self.send("Stop"), {})
                for command in (
                    "pwd; ls -la",
                    "cd src && cat parser.py | head -40",
                    "rg -n 'parse|read' .; sed -n '1,30p' README.md",
                    "/bin/zsh -lc 'git status -sb && git diff --stat'",
                    "git -C repo log -1 --oneline\ngit show HEAD:main.go",
                    "git grep -n main | wc -l",
                    "rg --files --hidden -g '*.py' | sort",
                    "rg --line-number -C3 --glob='*.py' main",
                    "git status --porcelain=v1",
                    "echo '***'; git status -sb",
                    "rg 'def total[(]' -g '*.py' src",
                    "git diff --cached --name-only && git status --short",
                    "find . -name '*.go' -print | sort",
                    "head -20 main.go 2>/dev/null",
                    "sha256sum SKILL.md",
                    "shasum -a 256 SKILL.md",
                ):
                    for event in ("PreToolUse", "PostToolUse"):
                        self.assertEqual(
                            self.send(
                                event, tool_name="Bash", tool_input={"command": command}
                            ),
                            {},
                            command,
                        )
                for name in ("web_search", "read_file", "view_image", "update_plan"):
                    self.send("PostToolUse", tool_name=name)
                refresh = self.send("SessionStart", source="compact")
                self.assertNotIn(
                    "spawn_agent", refresh["hookSpecificOutput"]["additionalContext"]
                )
                self.assertEqual(self.send("Stop"), {})

    def test_shell_writes_and_uncertain_commands_require_review(self):
        for command in (
            "echo hi > main.go",
            "ls && git checkout -- src",
            "git status\nrm main.go",
            "cat file | tee copy",
            "git diff --output=changes.patch",
            "git diff --{output=patch,stat}",
            "git diff --${flag:-output}=foo.py",
            "git diff --ou=changes.patch",
            "git grep -nO'sed -i s/a/b/' pattern",
            "git grep --open=echo pattern",
            "find cache -name '*.py' -${action:-delete}",
            "find . -{print,delete}",
            "rg $OPTIONS query",
            "rg --hostname-bin=./generate --color=always --hyperlink-format=default -H text AGENTS.md",
            "rg --hostname-bin ./generate -n word",
            "find src -execdir rewrite {} +",
            "sort -o result file",
            "git grep '|' head -nOeditor",
            """sh -c "cat '$(touch changed)'" """,
            "sed -i '' 's/a/b/' file",
            "sed -n '1w output' file",
            "rg --pre ./rewrite pattern",
            "find . -delete",
            "cat $(touch marker)",
            "sha256sum SKILL.md > hashes",
            "shasum -a 256 $(touch marker)",
            "echo `touch marker`",
            "/bin/zsh -lc 'ls; echo test >> log'",
            'python3 -c \'open("result", "w")\'',
            "cat 'unterminated",
            "",
            None,
        ):
            with self.subTest(command=command):
                self.send("UserPromptSubmit", prompt="Just a question?")
                self.send(
                    "PreToolUse", tool_name="Bash", tool_input={"command": command}
                )
                self.assert_blocked()

    def test_write_latches_until_a_new_prompt_even_after_read_and_compaction(self):
        for event in ("PreToolUse", "PostToolUse"):
            for tool in ("apply_patch", "Write", "Edit", "Bash"):
                with self.subTest(event=event, tool=tool):
                    self.send("UserPromptSubmit", prompt="[no-changes]\nExplain")
                    write = self.send(
                        event, tool_name=tool, tool_input={"command": "touch changed"}
                    )
                    self.assertIn(
                        "timmy_architect",
                        write["hookSpecificOutput"]["additionalContext"],
                    )
                    self.send(
                        "PostToolUse", tool_name="Bash", tool_input={"command": "cat a"}
                    )
                    self.assertIn(
                        "timmy_reviewer",
                        self.send("SessionStart", source="compact")[
                            "hookSpecificOutput"
                        ]["additionalContext"],
                    )
                    self.assert_blocked()
                    self.complete_pair("[review]")
                    self.assert_blocked()
                    self.complete_pair("[final-review]")
                    self.assertEqual(self.send("Stop"), {})
                    self.send(
                        "UserPromptSubmit", prompt="What changed?", turn_id="next"
                    )
                    self.assertEqual(self.send("Stop", turn_id="next"), {})

    def test_deepseek_compatible_tool_events_keep_review_state(self):
        self.tool_context = False
        for event in ("PreToolUse", "PostToolUse"):
            with self.subTest(event=event):
                prompt = self.send("UserPromptSubmit", prompt="Fix the bug")
                self.assertIn("additionalContext", prompt["hookSpecificOutput"])
                self.assertEqual(self.send("Stop"), {})
                self.assertEqual(self.send(event, tool_name="apply_patch"), {})
                self.assert_blocked()
                denied = self.spawn(fork_turns="all")
                self.assertEqual(
                    denied["hookSpecificOutput"]["permissionDecision"], "deny"
                )
                for role in ROLES:
                    agent = self.new_agent(role)
                    start = self.launch(agent, "[review]")
                    self.assert_skill_instructions(
                        start["hookSpecificOutput"]["additionalContext"]
                    )
                    self.finish(**agent)
                self.assert_blocked()
                self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})
                self.send(
                    "PreToolUse",
                    tool_name="Bash",
                    tool_input={"command": "rm -rf __pycache__"},
                )
                self.assert_blocked()
                self.complete_pair("[review]")
                self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_documented_deepseek_setup_preserves_all_hook_registrations(self):
        expression = r's/review_hook\.py\\"/review_hook.py\\" --without-tool-context/g'
        instructions = (HERE / "README.md").read_text()
        self.assertIn(f"sed '{expression}'", instructions)
        result = subprocess.run(
            ["sed", expression, str(HERE / "hooks.json")],
            text=True,
            capture_output=True,
            check=True,
        )
        expected = json.loads((HERE / "hooks.json").read_text())
        for groups in expected["hooks"].values():
            for group in groups:
                for handler in group["hooks"]:
                    handler["command"] += " --without-tool-context"
        actual = json.loads(result.stdout)
        self.assertEqual(actual, expected)

    def test_tool_context_cli_option(self):
        for options in ([], ["--without-tool-context"]):
            with self.subTest(options=options):
                for event, fields in (
                    ("UserPromptSubmit", {"prompt": "Fix the bug"}),
                    ("PreToolUse", {"tool_name": "apply_patch"}),
                    ("Stop", {}),
                ):
                    result = subprocess.run(
                        [sys.executable, "-I", "-B", str(SCRIPT), *options],
                        input=json.dumps({**self.root, "hook_event_name": event, **fields}),
                        text=True,
                        capture_output=True,
                        check=True,
                        env={**os.environ, "HOME": str(self.directory)},
                    )
                    output = json.loads(result.stdout)
                    if event == "Stop":
                        self.assertEqual(output["decision"], "block")
                        self.assertIn("финальн", output["reason"])
                        self.assertIn("уборк", output["reason"])
                    elif event == "PreToolUse" and options:
                        self.assertEqual(output, {})
                    else:
                        self.assertIn("additionalContext", output["hookSpecificOutput"])

    def test_worker_write_and_unknown_tool_cannot_skip_review(self):
        for tool in ("apply_patch", "mcp__plugin__write", "unknown"):
            self.send("UserPromptSubmit", prompt="Question")
            self.send("PostToolUse", tool_name=tool, agent_id="a", agent_type="worker")
            self.assert_blocked()

    def test_prompt_marker_cannot_suppress_an_unknown_command(self):
        self.send("UserPromptSubmit", prompt="[no-changes]\nQuestion")
        self.assertEqual(self.send("Stop"), {})
        self.send("PostToolUse", tool_name="Bash")
        self.assert_blocked()

    def test_no_recursive_review(self):
        self.start()
        for tool in ("spawn_agent", "apply_patch", "close_agent"):
            blocked = self.send("PreToolUse", **AGENT, tool_name=tool)
            self.assertEqual(
                blocked["hookSpecificOutput"]["permissionDecision"], "deny"
            )
        self.assertEqual(self.send("Stop", **AGENT), {})
        self.finish()
        self.assertEqual(self.send("Stop"), {})

    def test_skill_instructions_for_author_and_reviewer(self):
        for event, fields in (
            ("PreToolUse", {"tool_name": "apply_patch"}),
            ("PostToolUse", {"tool_name": "apply_patch"}),
            ("SessionStart", {"source": "compact"}),
        ):
            with self.subTest(event=event, fields=fields):
                if event != "SessionStart":
                    self.send("UserPromptSubmit", prompt="task")
                output = self.send(event, **fields)["hookSpecificOutput"]
                self.assert_skill_instructions(output["additionalContext"])

        self.assert_skill_instructions(self.send("Stop")["reason"])
        reviewer = self.start()["hookSpecificOutput"]
        self.assert_skill_instructions(reviewer["additionalContext"])

    def test_first_write_and_compaction_request_feature_test_evidence(self):
        for event, fields in (
            ("PostToolUse", {"tool_name": "apply_patch"}),
            ("SessionStart", {"source": "compact"}),
        ):
            with self.subTest(event=event):
                output = self.send(event, **fields)["hookSpecificOutput"]
                self.assertEqual(output["hookEventName"], event)
                reminder = output["additionalContext"]
                self.assertIn("автотест на результат (D51)", reminder)
                self.assertIn("По умолчанию — green trunk", reminder)
                self.assertIn(
                    "При быстром прекоммите не повторяй на старте релиза "
                    "обязательные проверки, уже прошедшие на той же версии "
                    "в тех же значимых условиях",
                    reminder,
                )
                self.assertIn(
                    "При смене версии, кода после слияния или значимых условий "
                    "перепроверь затронутое",
                    reminder,
                )
                self.assertIn(
                    "Переноси дорогие тесты только при измеримом замедлении "
                    "обратной связи и по явному плану проекта на обязательный "
                    "этап до выпуска (D52)",
                    reminder,
                )
                self.assertIn("Выполни проверки текущего этапа", reminder)
                self.assertIn("отложенный тест и этап запуска", reminder)
                self.assertIn("успешный прогон на итоговой версии", reminder)
                self.assertIn("не ослабляя тест", reminder)
                self.assertIn("имена тестов и итоги запуска", reminder)

        chat = self.send("UserPromptSubmit", prompt="[no-changes]\nQuestion")
        self.assertNotIn("timmy-ui", chat["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("D51", chat["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("D52", chat["hookSpecificOutput"]["additionalContext"])

    def test_compact_refresh_keeps_review(self):
        self.start()
        self.finish()
        output = self.send("SessionStart", source="compact")
        self.assertIn(
            "timmy_reviewer", output["hookSpecificOutput"]["additionalContext"]
        )
        self.assertEqual(self.send("Stop"), {})

    def test_interrupted_start_cannot_claim_the_next_turn(self):
        for role in ROLES:
            for phase in ("[review]", "[final-review]"):
                with self.subTest(role=role, phase=phase):
                    self.root["session_id"] = f"session-{role}-{phase}"
                    self.send("UserPromptSubmit", prompt="task")
                    if phase == "[final-review]":
                        self.complete_pair("[review]")
                    stale = self.new_agent(role)
                    args = dict(agent_type=role, message=phase, fork_turns="none")
                    self.assertEqual(self.spawn(**args), {})
                    self.send("Interrupt")
                    self.send("Interrupt")
                    self.root["turn_id"] = f"next-{role}-{phase}"
                    self.send("UserPromptSubmit", prompt="another task")
                    attempt = self.spawn(**{**args, "message": "[review]"})
                    self.assertEqual(
                        attempt["hookSpecificOutput"]["permissionDecision"], "deny"
                    )
                    self.send("SubagentStart", **stale)
                    self.assert_no_replacement(role, "[review]")
                    self.finish(**stale)
                    active = self.launch_pair("[review]")
                    self.finish(**stale)
                    for agent in active:
                        verdict = "CHANGES" if agent["agent_type"] == role else "PASS"
                        self.finish(verdict, **agent)
                    self.assert_blocked()
                    self.complete_pair("[review]")
                    self.complete_pair("[final-review]")
                    self.assertEqual(self.send("Stop"), {})

    def test_only_confirmed_cancellation_allows_replacing_a_missing_stop(self):
        first, second = self.launch_pair("[review]")
        self.finish(**first)
        args = dict(tool_name="close_agent", tool_input={"id": second["agent_id"]})
        self.send("PostToolUse", **args, tool_response={"status": "pending"})
        denied = self.spawn(agent_type=second["agent_type"], message="[review]", fork_turns="none")
        self.assertIn("уже участвует", denied["hookSpecificOutput"]["permissionDecisionReason"])
        self.send("PostToolUse", **args, tool_response={"status": "closed"})
        unrelated = self.new_agent(second["agent_type"])
        self.send("SubagentStart", **unrelated)
        self.finish(**unrelated)
        self.assert_blocked()
        marker = self.retry(second["agent_type"], "[review]")
        replacement = self.new_agent(second["agent_type"])
        self.send("SubagentStart", **replacement)
        self.finish(**second)
        self.assert_blocked()
        self.finish("PASS\n" + marker, **replacement)
        self.complete_marked_pair(second["agent_type"], "[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_expired_role_cannot_be_revived_by_late_stop(self):
        from unittest.mock import patch
        with patch("time.time", return_value=100):
            first, second = self.launch_pair("[review]")
            self.finish(**first)
        with patch("time.time", return_value=1900):
            self.finish(**second)
            self.assertIn("Срок", self.send("Stop")["systemMessage"])

    def test_missing_events_without_waits_cannot_reopen_after_exhaustion(self):
        for phase in ("[review]", "[final-review]"):
            self.root["session_id"] = phase
            self.send("UserPromptSubmit", prompt="change")
            self.send("PostToolUse", tool_name="apply_patch")
            if phase == "[final-review]":
                self.complete_pair("[review]")
            for role in ROLES:
                self.failed_launch(role, phase)
            missed = [(self.new_agent(role), self.retry(role, phase)) for role in ROLES]
            for _ in range(2):
                reply = self.send("Stop")
                self.assertIn("SubagentStart", reply["reason"])
                self.send("UserPromptSubmit", prompt=reply["reason"])
            warning = self.send("Stop")
            self.assertIn("SubagentStart", warning["systemMessage"])
            for agent, marker in missed:
                self.send("SubagentStart", **agent)
                self.finish("PASS\n" + marker, **agent)
            self.assertEqual(self.send("Stop"), warning)
            self.assertEqual(self.spawn(agent_type=ROLES[0], message=phase,
                                        fork_turns="none")["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_missing_reviewer_events_after_marked_retry_stop_the_loop(self):
        for phase in ("[review]", "[final-review]"):
            with self.subTest(phase=phase):
                self.root["session_id"] = phase
                self.send("UserPromptSubmit", prompt="change a fixture")
                self.send("PostToolUse", tool_name="apply_patch")
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                calls = [self.pending_launch(role, phase, identified=True) for role in ROLES]
                self.assert_blocked()
                pair = []
                for role, tool, launch in zip(ROLES, ("read_file", "Bash"), calls):
                    self.assert_no_replacement(role, phase)
                    self.send("PostToolUse", **launch, tool_response={"status": "failed"})
                    marker = self.retry(role, phase)
                    self.send("PostToolUse", tool_name="collaborationspawn_agent")
                    agent = self.new_agent(role)
                    self.send("PostToolUse", tool_name=tool, tool_input={"command": "git diff"}, **agent)
                    self.finish("PASS\n" + marker, **agent)
                    pair.append((agent, marker))
                self.send("PostToolUse", tool_name="collaborationwait_agent",
                          tool_response='{"message":"Wait timed out.","timed_out":true}')
                self.assert_blocked()
                for call in ("first", "second"):
                    self.send("PostToolUse", tool_name="collaborationwait_agent", tool_use_id=call,
                              tool_response='{"message":"Wait completed.","timed_out":false}')
                result = self.send("Stop", stop_hook_active=True)
                self.assertNotIn("decision", result)
                self.assertIn("не подтверждено", result["systemMessage"])
                self.assertIn("SubagentStart", result["systemMessage"])
                self.assertIn("systemMessage", self.send("Stop"))
                for agent, marker in pair:
                    self.send("SubagentStart", **agent)
                    self.finish("PASS\n" + marker, **agent)
                self.assertEqual(self.send("Stop"), result)

    def test_read_before_start_preserves_other_vote_without_admitting_reader(self):
        for tool in ("read_file", "Bash"):
            with self.subTest(tool=tool):
                self.send("UserPromptSubmit", prompt="review this")
                self.complete_pair("[review]")
                self.launch_architect()
                self.assertEqual(self.spawn(fork_turns="none"), {})
                current = self.new_agent(ROLES[0])
                self.send("PostToolUse", tool_name=tool, tool_input={"command": "git diff"}, **current)
                self.finish(**current)
                self.assert_blocked()
                self.send("SubagentStart", **current)
                self.finish(**current)
                self.assertEqual(self.send("Stop"), {})

    def test_stale_read_cannot_claim_a_marked_retry(self):
        self.complete_pair("[review]")
        self.launch_architect()
        self.failed_launch(ROLES[0], "[final-review]")
        marker = self.retry(ROLES[0], "[final-review]")
        stale, current = [self.new_agent(ROLES[0]) for _ in range(2)]
        self.send("PostToolUse", tool_name="read_file", **stale)
        self.send("PostToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **current)
        self.send("SubagentStart", **current)
        self.finish("PASS\n" + marker, **current)
        self.assertEqual(self.send("Stop"), {})
        self.send("PostToolUse", tool_name="read_file", **stale)
        self.assertEqual(self.send("Stop"), {})
        self.send("PostToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **stale)
        self.assert_closed("Чтение выполнял другой агент")

    def test_unconfirmed_shell_user_cannot_be_replaced_by_another_start(self):
        self.complete_pair("[review]")
        self.launch_architect()
        self.assertEqual(self.spawn(fork_turns="none"), {})
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **AGENT)
        other = self.new_agent(ROLES[0])
        self.send("SubagentStart", **other)
        self.finish(**other)
        self.assert_closed("Несколько агентов")

    def test_duplicate_start_cannot_consume_an_unconfirmed_launch(self):
        for tool in ("read_file", "Bash"):
            with self.subTest(tool=tool):
                self.root["session_id"] = tool
                self.send("UserPromptSubmit", prompt="review this")
                old, _ = self.complete_pair("[review]", first_start_id="old")
                self.launch_architect()
                launch = self.pending_launch(ROLES[0], "[final-review]", identified=True)
                stale = self.new_agent(ROLES[0])
                self.send("PostToolUse", tool_name=tool, tool_input={"command": "git diff"}, **stale)
                self.send("SubagentStart", **old, hook_run_id="old")
                self.assert_no_replacement(ROLES[0], "[final-review]")
                self.send("PostToolUse", **launch, tool_response={"status": "failed"})
                marker = self.retry(ROLES[0], "[final-review]")
                self.send("SubagentStart", **stale)
                self.finish(**stale)
                self.assert_blocked()
                fresh = self.new_agent(ROLES[0])
                self.send("SubagentStart", **fresh)
                self.finish("PASS\n" + marker, **fresh)
                if tool == "Bash":
                    self.assert_blocked()
                    self.launch_architect()
                self.assertEqual(self.send("Stop"), {})

    def test_duplicate_start_cannot_release_cancelled_launch_after_edit(self):
        old, _ = self.complete_pair("[review]", first_start_id="old")
        launch = self.pending_launch(ROLES[0], "[final-review]", identified=True)
        self.send("PreToolUse", tool_name="apply_patch")
        self.send("SubagentStart", **old, hook_run_id="old")
        self.assert_no_replacement(ROLES[0], "[review]")
        self.send("PostToolUse", **launch, tool_response={"status": "failed"})
        obsolete = self.failed_marked_launch(ROLES[0], "[review]")
        marker = self.retry(ROLES[0], "[review]")
        other = self.new_agent(ROLES[1])
        self.launch(other)
        self.finish(**other)
        stale = self.new_agent(ROLES[0])
        self.send("SubagentStart", **stale)
        self.finish(**stale)
        self.assert_blocked()
        fresh = self.new_agent(ROLES[0])
        self.send("SubagentStart", **fresh)
        self.finish("PASS\n" + marker, **fresh)
        # A second start is unresolved until its old marker arrives.
        self.assert_no_replacement(ROLES[1], "[final-review]")
        self.assert_blocked()
        unknown = "review-id: 0000000000000000"
        self.assertNotIn(unknown, (obsolete, marker))
        self.finish("PASS\n" + unknown, **stale)
        self.assert_no_replacement(ROLES[1], "[final-review]")
        self.finish("PASS\n" + obsolete, **stale)
        self.complete_marked_pair(ROLES[0], "[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_resumed_review_requires_a_verdict_from_the_new_turn(self):
        for phase, identified in product(("[review]", "[final-review]"), (False, True)):
            with self.subTest(phase=phase, identified=identified):
                self.root["session_id"] = f"{phase}-{identified}"
                self.send("UserPromptSubmit", prompt="review this")
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                reviewer, other = self.launch_pair(phase, identified=identified)
                self.send("PostToolUse", tool_name="read_file", **reviewer)
                self.finish(**reviewer)
                self.finish(**other)
                resumed = {**reviewer, "turn_id": "resumed"}
                self.send("PostToolUse", tool_name="read_file", **resumed)
                self.send("PostToolUse", tool_name="read_file", **reviewer)
                self.finish(**reviewer)
                self.assert_blocked()
                if identified:
                    self.send("SubagentStart", **resumed)
                self.finish(**resumed)
                if not identified:
                    self.assert_blocked()
                    continue
                if phase == "[review]":
                    self.complete_pair("[final-review]")
                self.send("PostToolUse", tool_name="read_file", **reviewer)
                self.assertEqual(self.send("Stop"), {})

    def test_marked_retry_requires_a_verdict_from_the_new_turn(self):
        for tool, identified in product(("Read", "Bash"), (False, True)):
            with self.subTest(tool=tool, identified=identified):
                self.root["session_id"] = f"{tool}-{identified}"
                self.send("UserPromptSubmit", prompt="review this")
                self.complete_pair("[review]")
                self.launch_architect()
                self.failed_launch(ROLES[0], "[final-review]")
                first = self.new_agent(ROLES[0])
                marker = self.retry(ROLES[0], "[final-review]", origin=first if identified else None)
                resumed = {**first, "turn_id": "resumed"}
                self.send("SubagentStart", **first)
                self.send("PostToolUse", tool_name=tool, tool_input={"command": "git diff"}, **resumed)
                self.send("PostToolUse", tool_name=tool, tool_input={"command": "git diff"}, **first)
                self.finish("PASS\n" + marker, **first)
                self.assert_blocked()
                if identified:
                    self.send("SubagentStart", **resumed)
                self.finish("PASS\n" + marker, **resumed)
                if not identified:
                    self.assert_blocked()
                    continue
                self.assertEqual(self.send("Stop"), {})

    def test_read_before_start_binds_the_verdict_to_the_reader_turn(self):
        flags = (False, True)
        cases = product(("[review]", "[final-review]"), ("read_file", "Bash"), flags, flags, flags)
        for phase, tool, marked, reverse, identified in cases:
            with self.subTest(phase=phase, tool=tool, marked=marked, reverse=reverse, identified=identified):
                self.root["session_id"] = f"{phase}-{tool}-{marked}-{reverse}-{identified}"
                self.send("UserPromptSubmit", prompt="review this")
                if phase == "[final-review]":
                    self.complete_pair("[review]")
                other = self.new_agent(ROLES[1])
                self.launch(other, phase)
                self.finish(**other)
                marker = ""
                if marked:
                    self.failed_launch(ROLES[0], phase)
                    marker = self.retry_marker(ROLES[0], phase)
                launch = self.pending_launch(ROLES[0], phase, identified=identified, marker=marker)
                verdict = "PASS\n" + marker if marked else "PASS"
                first = self.new_agent(ROLES[0])
                resumed = dict(first, turn_id="resumed")
                for reader in ((resumed, first) if reverse else (first, resumed)):
                    self.send("PostToolUse", tool_name=tool, tool_input={"command": "git diff"}, **reader)
                self.send("SubagentStart", **first)
                if identified:
                    origin = dict(agent_id=first["agent_id"], turn_id=first["turn_id"])
                    self.send("PostToolUse", **launch, tool_response=origin)
                self.finish(verdict, **first)
                self.assert_blocked()
                if phase == "[review]":
                    self.assert_no_replacement(ROLES[1], "[final-review]")
                self.finish(verdict, **resumed)
                self.assert_blocked()
                if phase == "[review]":
                    self.assert_no_replacement(ROLES[1], "[final-review]")
                if not identified:
                    # Two early reads do not establish which turn is latest.
                    continue
                self.send("SubagentStart", **resumed)
                if phase == "[review]":
                    if marked:
                        self.complete_marked_pair(ROLES[0], "[final-review]")
                    else:
                        self.complete_pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_start_conflicting_with_shell_is_not_reusable(self):
        self.complete_pair("[review]")
        self.launch_architect()
        self.assertEqual(self.spawn(fork_turns="none"), {})
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **AGENT)
        conflict = self.new_agent(ROLES[0])
        self.send("SubagentStart", **conflict)
        self.send("SubagentStart", **AGENT)
        self.assert_closed("Несколько агентов")
        self.assert_no_replacement(ROLES[0], "[final-review]")
        self.send("SubagentStart", **conflict)
        self.finish(**conflict)
        self.assert_closed("Несколько агентов")

    def test_wait_for_one_reviewer_does_not_close_the_other(self):
        self.complete_pair("[review]")
        phase = "[final-review]"
        for role in ROLES:
            self.failed_launch(role, phase)
        first, second = [self.new_agent(role) for role in ROLES]
        first_marker, second_marker = [self.retry(role, phase) for role in ROLES]
        self.send("SubagentStart", **first)
        self.finish("PASS\n" + first_marker, **first)
        self.send("PostToolUse", tool_name="collaborationwait_agent", tool_use_id="first",
                  tool_response={"timed_out": False})
        self.assert_blocked()
        self.send("SubagentStart", **second)
        self.finish("PASS\n" + second_marker, **second)
        self.assertEqual(self.send("Stop"), {})

    def test_only_current_parent_wait_can_end_recovery(self):
        self.complete_pair("[review]")
        for role in ROLES:
            self.failed_launch(role, "[final-review]")
            self.retry(role, "[final-review]")
        for sender in ({"agent_type": "worker", "agent_id": "helper"}, {"turn_id": "old"}):
            self.send("PostToolUse", tool_name="collaborationwait_agent", tool_use_id="foreign",
                      tool_response={"timed_out": False}, **sender)
        for call in ("first", "first"):
            self.send("PostToolUse", tool_name="collaborationwait_agent", tool_use_id=call,
                      tool_response={"timed_out": False})
        self.assert_blocked()
        self.send("PostToolUse", tool_name="collaborationwait_agent", tool_use_id="second",
                  tool_response={"timed_out": False})
        self.assertIn("SubagentStart", self.send("Stop")["systemMessage"])

    def test_marked_pair_with_both_verdicts_can_finish(self):
        self.complete_pair("[review]")
        phase = "[final-review]"
        for role in ROLES:
            self.failed_launch(role, phase)
        self.assert_blocked()
        pair = []
        for role in ROLES:
            marker = self.retry(role, phase)
            agent = self.new_agent(role)
            self.send("SubagentStart", **agent)
            self.send("PostToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **agent)
            self.send("PostToolUse", tool_name="read_file", **agent)
            pair.append((agent, marker))
        for agent, marker in reversed(pair):
            self.finish("PASS\n" + marker, **agent)
            self.send("PostToolUse", tool_name="collaborationwait_agent",
                      tool_response={"timed_out": False})
        self.assertEqual(self.send("Stop", stop_hook_active=True), {})

    def test_missing_start_can_recover_in_same_session(self):
        for role, cause, proof in product(ROLES, ("missing", "edit", "prompt", "interrupt"), ("none", "failure", "order")):
            with self.subTest(role=role, cause=cause, proof=proof):
                identified = proof != "none"
                self.root["session_id"] = f"{role}-{cause}-{proof}"
                self.send("UserPromptSubmit", prompt="task")
                parent_turn = self.root["turn_id"]
                launch = self.pending_launch(role, "[review]", identified=identified)
                if cause == "edit":
                    self.send("PreToolUse", tool_name="apply_patch")
                if cause == "interrupt":
                    self.send("Interrupt")
                    self.send("Interrupt")
                if cause in ("prompt", "interrupt"):
                    self.root["turn_id"] += "x"
                    self.send("UserPromptSubmit", prompt="new")
                self.assert_no_replacement(role, "[review]")
                if not identified:
                    self.assert_blocked()
                    continue
                self.send("PostToolUse", **launch, turn_id=parent_turn, tool_response={"status": "failed"})
                for phase in ("[review]", "[final-review]"):
                    active = self.new_agent(role)
                    marker = self.retry(
                        role,
                        phase,
                        opaque=cause == "prompt",
                        origin=active if proof == "order" else None,
                    )
                    other = self.new_agent(
                        next(name for name in ROLES if name != role)
                    )
                    self.launch(other, phase)
                    self.finish(**other)
                    self.finish("PASS\n" + marker, **active)
                    self.assert_blocked()
                    self.send("SubagentStart", **active)
                    for event in ("PreToolUse", "PostToolUse"):
                        self.send(event, tool_name="Bash", tool_input={"command": "git diff"}, **active)
                    self.finish("PASS\n" + marker + "\nchecked", **active)
                    if phase == "[review]":
                        self.assert_no_replacement(other["agent_type"], "[final-review]")
                    else:
                        self.assert_blocked()
                    resumed = dict(active, turn_id="confirmed")
                    self.send("SubagentStart", **resumed)
                    self.finish("PASS\n" + marker + "\nchecked", **resumed)
                    if proof != "order":
                        self.assert_no_replacement(role, "[final-review]")
                        break
                else:
                    self.assertEqual(self.send("Stop"), {})

    def test_only_matching_retry_can_approve_even_with_delayed_starts(self):
        for late_first in (True, False):
            with self.subTest(late_first=late_first):
                self.root["session_id"] = str(late_first)
                self.send("UserPromptSubmit", prompt="task")
                self.complete_pair("[review]")
                self.assertEqual(self.spawn(fork_turns="none"), {})
                self.send("PostToolUse", tool_name="apply_patch")
                other = self.new_agent(ROLES[1])
                self.launch(other)
                self.finish(**other)
                role = ROLES[0]
                self.assert_no_replacement(role, "[review]")
                self.assert_blocked()

                # Even a confirmed failure of the retry cannot grant a third
                # attempt in this phase after an edit.
                self.root["session_id"] = f"exhausted-{late_first}"
                self.send("UserPromptSubmit", prompt="task")
                self.failed_launch(role, "[review]")
                obsolete = self.retry_marker(role, "[review]")
                retry = self.pending_launch(role, "[review]", identified=True, marker=obsolete)
                self.send("PostToolUse", tool_name="apply_patch")
                other = self.new_agent(ROLES[1])
                self.launch(other)
                self.finish(**other)
                self.assert_no_replacement(role, "[review]")
                self.send("PostToolUse", **retry, tool_response={"status": "failed"})
                self.assert_no_replacement(role, "[review]")

                # One permitted retry, with the old and current starts in both orders.
                self.root["session_id"] = f"permitted-{late_first}"
                self.send("UserPromptSubmit", prompt="task")
                self.complete_pair("[review]")
                self.failed_launch(role, "[final-review]")
                self.complete_marked_pair(role, "[final-review]")
                self.send("PostToolUse", tool_name="apply_patch")
                obsolete = self.failed_marked_launch(role, "[review]")
                other = self.new_agent(ROLES[1])
                self.launch(other)
                self.finish(**other)
                marker = self.retry(role, "[review]")
                self.assertNotEqual(obsolete, marker)
                active, stale = self.new_agent(role), self.new_agent(role)
                for agent in [stale, active] if late_first else [active, stale]:
                    self.send("SubagentStart", **agent)
                self.finish("PASS\n" + obsolete, **stale)
                self.finish("PASS", **stale)
                self.assert_blocked()
                self.finish("PASS\n" + marker, **active)
                self.complete_marked_pair(role, "[final-review]")
                self.assertEqual(self.send("Stop"), {})

                # If both candidates present the current marker, neither can vote.
                self.root["session_id"] = f"conflict-{late_first}"
                self.send("UserPromptSubmit", prompt="task")
                self.failed_launch(role, "[review]")
                other = self.new_agent(ROLES[1])
                self.launch(other)
                self.finish(**other)
                marker = self.retry(role, "[review]")
                for agent in [stale, active] if late_first else [active, stale]:
                    self.send("SubagentStart", **agent)
                self.finish("PASS\n" + marker, **active)
                self.assert_no_replacement(ROLES[1], "[final-review]")
                self.assert_blocked()
                self.finish("PASS\n" + marker, **stale)
                self.assert_closed("Метка")

    def test_rejected_unmarked_retry_cannot_silently_skip_review(self):
        self.assertEqual(self.spawn(fork_turns="none", message="[review]"), {})
        self.send("UserPromptSubmit", prompt="review this")
        response = self.spawn(fork_turns="none", message="[review]")
        self.assertEqual(response["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assert_blocked()

    def test_recovery_preserves_reviewer_disputes(self):
        self.failed_launch(ROLES[0], "[review]")
        marker = self.retry(ROLES[0], "[review]")
        self.send("SubagentStart", **AGENT)
        self.finish("DISPUTED\n" + marker)
        self.assertIn("systemMessage", self.send("Stop"))

    def test_retry_cannot_cover_a_different_candidates_shell(self):
        for both_read in (False, True):
            with self.subTest(both_read=both_read):
                self.root["session_id"] = str(both_read)
                self.send("UserPromptSubmit", prompt="task")
                self.complete_pair("[review]")
                self.launch_architect()
                self.failed_launch(ROLES[0], "[final-review]")
                marker = self.retry(ROLES[0], "[final-review]")
                stale = self.new_agent(ROLES[0])
                for candidate in (stale, AGENT):
                    self.send("SubagentStart", **candidate)
                self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **stale)
                if both_read:
                    self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **AGENT)
                self.finish("PASS\n" + marker)
                self.assert_closed("Чтение" if both_read else "Метка")
                self.assert_no_replacement(ROLES[0], "[final-review]")

                self.root["session_id"] = f"single-reader-{both_read}"
                self.send("UserPromptSubmit", prompt="task")
                self.complete_pair("[review]")
                self.failed_launch(ROLES[0], "[final-review]")
                fresh = self.new_agent(ROLES[0])
                next_marker = self.retry(ROLES[0], "[final-review]")
                self.send("SubagentStart", **fresh)
                self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **fresh)
                self.finish("PASS\n" + next_marker, **fresh)
                self.assert_blocked()
                self.launch_architect()
                self.assertEqual(self.send("Stop"), {})

    def test_live_marked_reviewer_cannot_be_replaced_after_reading(self):
        for phase in ("[review]", "[final-review]"):
            self.root["session_id"] = phase
            self.send("UserPromptSubmit", prompt="review")
            if phase == "[final-review]":
                self.complete_pair("[review]")
            self.failed_launch(ROLES[0], phase)
            marker = self.retry(ROLES[0], phase)
            child = self.new_agent(ROLES[0])
            self.send("SubagentStart", **child)
            self.send("PreToolUse", **child, tool_name="Bash", tool_input={"command": "git status"})
            denied = self.spawn(fork_turns="none", message=phase)
            self.assertNotIn("review-id:", denied["hookSpecificOutput"]["permissionDecisionReason"])
            self.finish("PASS\n" + marker, **child)
            other = self.new_agent(ROLES[1])
            self.launch(other, phase)
            self.finish(**other)
            if phase == "[review]":
                self.complete_marked_pair(ROLES[0], "[final-review]")
            self.assertEqual(self.send("Stop"), {})

    def test_replacing_unconfirmed_shell_user_requires_a_fresh_pair(self):
        self.complete_pair("[review]")
        self.launch_architect()
        self.failed_launch(ROLES[0], "[final-review]")
        self.retry(ROLES[0], "[final-review]")
        self.send("SubagentStart", **AGENT)
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **AGENT)
        self.finish("OPEN")
        unconfirmed = self.spawn(message="[final-review]", fork_turns="none")
        self.assertNotIn("review-id:", unconfirmed["hookSpecificOutput"]["permissionDecisionReason"])
        self.send("PostToolUse", tool_name="close_agent", tool_input={"id": AGENT["agent_id"]},
                  tool_response={"status": "closed"})
        self.send("PostToolUse", tool_name="apply_patch")
        self.assert_closed("уже использован")
        self.assert_no_replacement(ROLES[0], "[review]")

        # A completed review with changes permits fresh assignments on the new version.
        self.root["session_id"] = "completed"
        self.send("UserPromptSubmit", prompt="review")
        self.complete_pair("[review]")
        self.launch_architect()
        self.failed_launch(ROLES[0], "[final-review]")
        old = self.retry(ROLES[0], "[final-review]")
        self.send("SubagentStart", **AGENT)
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git diff"}, **AGENT)
        self.finish("CHANGES\n" + old)
        self.send("PostToolUse", tool_name="apply_patch")
        self.complete_marked_pair(ROLES[0], "[review]")
        marker = self.retry(ROLES[0], "[final-review]")
        fresh = self.new_agent(ROLES[0])
        self.send("SubagentStart", **fresh)
        self.finish("PASS\n" + marker, **fresh)
        self.assert_blocked()
        self.launch_architect()
        self.assertEqual(self.send("Stop"), {})

    def test_retry_cannot_suppress_late_objections(self):
        for verdict in ("CHANGES", "DISPUTED"):
            with self.subTest(verdict=verdict):
                self.root["session_id"] = verdict
                self.send("UserPromptSubmit", prompt="task")
                self.complete_pair("[review]")
                self.failed_launch(ROLES[0], "[final-review]")
                marker = self.retry(ROLES[0], "[final-review]")
                self.send("SubagentStart", **AGENT)
                denied = self.send("PreToolUse", **AGENT, tool_name="apply_patch")
                self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
                self.send("PreToolUse", tool_name="apply_patch")
                self.assert_no_replacement(ROLES[0], "[review]")
                self.finish("PASS\n" + marker, **AGENT)
                self.send("PostToolUse", tool_name="apply_patch")
                next_marker = self.retry(ROLES[0], "[review]")
                fresh = self.new_agent(ROLES[0])
                self.send("SubagentStart", **fresh)
                self.finish("PASS\n" + next_marker, **fresh)
                other = self.new_agent(ROLES[1])
                self.launch(other)
                self.finish(**other)
                self.complete_marked_pair(ROLES[0], "[final-review]")
                self.assertEqual(self.send("Stop"), {})
                self.finish(verdict + "\n" + marker, **AGENT)
                result = self.send("Stop")
                if verdict == "CHANGES":
                    self.assertIn(
                        "[review].", result["reason"].split("Текущий этап — ")[1]
                    )
                else:
                    self.assertIn("systemMessage", result)

    def test_recovery_requires_fresh_role_and_matching_marker(self):
        self.complete_pair("[review]")
        self.launch_architect()
        self.failed_launch(ROLES[0], "[final-review]")
        marker = self.retry(ROLES[0], "[final-review]")
        self.send("SubagentStart", **AGENT)
        self.finish("PASS\n" + marker, **{**AGENT, "agent_type": ROLES[1]})
        self.finish("PASS\nwrong-id")
        self.finish("PASS")
        self.assert_blocked()
        self.finish("PASS\n" + marker)
        self.assertEqual(self.send("Stop"), {})
        with closing(sqlite3.connect(self.directory / "review.sqlite3")) as db, db:
            saved = db.execute("SELECT data FROM reviews").fetchone()[0]
        self.assertNotIn(marker.split()[1], saved)
        self.send("Interrupt")
        self.send("UserPromptSubmit", prompt="another task")
        self.assertEqual(
            self.spawn(message="[review]", fork_turns="none")["hookSpecificOutput"][
                "permissionDecision"
            ],
            "deny",
        )
        self.send("SessionEnd")
        self.send("UserPromptSubmit", prompt="fresh session")
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_session_end_discards_interrupted_starts(self):
        for role in ROLES:
            self.assertEqual(
                self.spawn(agent_type=role, message="[review]", fork_turns="none"), {}
            )
        self.send("Interrupt")
        self.send("SessionEnd")
        self.send("UserPromptSubmit", prompt="new session")
        self.complete_pair("[review]")
        self.complete_pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_session_cleanup_ignores_working_directory(self):
        for event in ("Interrupt", "SessionEnd"):
            with self.subTest(event=event):
                self.send("UserPromptSubmit", prompt="another task")
                self.start()
                self.finish()
                self.send(event, cwd="project-a/pkg")
                self.assertIn("systemMessage", self.send("Stop"))

    def test_protocol_and_no_transcripts_in_storage(self):
        for raw in (
            "oops",
            "{}",
            json.dumps(
                {
                    **self.root,
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "private request",
                }
            ),
        ):
            result = subprocess.run(
                [sys.executable, "-I", "-B", str(SCRIPT)],
                input=raw,
                text=True,
                capture_output=True,
                check=True,
                env={**os.environ, "HOME": str(self.directory)},
            )
            message = json.loads(result.stdout)
            self.assertIn(
                "systemMessage" if raw in ("oops", "{}") else "hookSpecificOutput",
                message,
            )
        self.start()
        self.finish("PASS\nprivate findings")
        self.send(
            "PostToolUse", tool_name="Bash", tool_input={"command": "private command"}
        )
        for path in self.directory.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for word in (
                    b"private",
                    b"test intent",
                    b"review-a",
                    b"session-a",
                    b"project-a",
                    b"project-a",
                ):
                    self.assertNotIn(word, data)


class GateHookTests(ReviewHookTestCase):
    def setUp(self):
        from gate import contracts, snapshot
        from gate.store import Store

        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve() / "project"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.file = self.root / "app"
        self.file.write_text("before")
        self.directory = self.root.with_name("private")
        self.store = Store(self.directory)
        self.contracts = contracts
        self.snapshot = snapshot
        self.profile = self.directory / "profile.json"
        self.profile.touch(mode=0o600)
        self.profile.write_text(json.dumps([{"root": str(self.root), "required_tests": ["trial"]}]))
        self.event = {"session_id": "session", "turn_id": "parent", "cwd": str(self.root)}
        self.run_id = self.submit()
        self.sequence = 0
        self.write_sequence = 0

    def send(self, name, **fields):
        return handle_event({**self.event, "hook_event_name": name, **fields}, self.directory)

    def submit(self):
        message = self.send("UserPromptSubmit", prompt="task")["hookSpecificOutput"]["additionalContext"]
        return re.search("R=([a-f0-9]{32})", message)[1]

    def write(self, name="PreToolUse", **fields):
        if name == "PreToolUse":
            self.write_sequence += 1
        else:
            fields.setdefault("tool_response", {"exit_code": 0})
        return self.send(name, tool_name="exec_command", tool_use_id=f"check-{self.write_sequence}",
                         tool_input={"command": "timmy-gate check"}, **fields)

    def publish(self, inspection=()):
        self.assertEqual(self.write(), {})
        state = self.store.read(self.run_id)
        if not state.get("frozen"):
            frozen = {"requirements": list(inspection), "packet": {"cases": []}}
            state = self.store.update(self.run_id, state["revision"], {"frozen": frozen})
        candidate = self.snapshot.fingerprint(self.root)
        environment = state["environment"]
        key = self.contracts.check_key(state, candidate, environment)
        attempt = self.store.begin(self.run_id, state["revision"], key)
        required = ["build", "tests"]
        result = dict(status="PASS", attempt=attempt["attempt"], key=key, required=required,
                      inputs={"candidate": candidate, "environment": environment},
                      results=[self.contracts.observation(name, "PASS", "ok") for name in required],
                      inspection=list(inspection))
        self.store.finish(self.run_id, attempt["revision"], attempt["attempt"], key, result)

    def launch(self, role, phase="[review]"):
        self.sequence += 1
        args = {"agent_type": role, "fork_turns": "none", "message": phase,
                "task_name": phase.strip("[]").replace("-", "_") + "_" + str(self.sequence)}
        return self.send("PreToolUse", tool_name="spawn_agent", tool_input=args)

    def start(self, role, phase="[review]", *, identified=False):
        if identified:
            launch = self.pending_launch(role, phase, identified=True)
        else:
            self.assertEqual(self.launch(role, phase), {})
        child = {"agent_id": str(self.sequence), "agent_type": role, "turn_id": "child"}
        if identified:
            self.send("PostToolUse", **launch, tool_response=child)
        self.send("SubagentStart", **child)
        return child

    def finish(self, child, verdict="PASS"):
        self.send("SubagentStop", **child, last_assistant_message=verdict)

    def pair(self, phase="[review]"):
        for role in ROLES:
            self.finish(self.start(role, phase))

    def denied(self, response):
        self.assertEqual(response["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_lost_reviewer_stop_preserves_reason_and_blocks_late_approval(self):
        self.publish()
        self.write("PostToolUse")
        self.pair()
        first = self.start(ROLES[0], "[final-review]")
        second = self.start(ROLES[1], "[final-review]")
        self.finish(first)
        for _ in range(2):
            self.assertIn("SubagentStop", self.send("Stop")["reason"])
        warning = self.send("Stop")
        self.assertIn(ROLES[1], warning["systemMessage"])
        self.finish(second)
        self.assertEqual(self.send("Stop"), warning)

    def test_questions_and_reading_do_not_take_a_baseline(self):
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git status"})
        self.assertEqual(self.send("Stop"), {})
        self.assertIsNone(self.store.read(self.run_id)["baseline"])

    def test_explicit_read_only_review_does_not_authorize_implementation(self):
        self.send("UserPromptSubmit", prompt="Review this code")
        self.finish(self.start(ROLES[0]))
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.finish(self.start(ROLES[1]))
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.assertEqual(self.write(), {})
        self.write("PostToolUse")
        self.denied(self.launch(ROLES[0], "[final-review]"))
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_missing_run_allows_next_prompt_but_corrupt_run_blocks_it(self):
        state = self.store.read(self.run_id)
        self.store.cleanup(state["session"])
        self.assertNotEqual(self.submit(), self.run_id)
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("UPDATE runs SET checksum='invalid'")
        with self.assertRaisesRegex(ValueError, "Corrupt"):
            self.submit()

    def test_expired_run_allows_next_prompt(self):
        from unittest.mock import patch

        with patch("gate.store.time.time", return_value=10**12):
            self.assertNotEqual(self.submit(), self.run_id)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.store.read(self.run_id)

    def test_missed_pre_cannot_recover_baseline_after_edit(self):
        self.file.write_text("external")
        self.write("PostToolUse")
        self.denied(self.write())
        self.assertIsNone(self.store.read(self.run_id)["baseline"])
        self.assert_closed("доставку событий")

    def test_compaction_and_reminder_retain_run_but_interrupt_closes_it(self):
        self.write()
        self.write("PostToolUse")
        reason = self.send("Stop")["reason"]
        self.event.update(turn_id="retry")
        for reply in (self.send("SessionStart", source="compact"),
                      self.send("UserPromptSubmit", prompt=reason)):
            self.assertIn(self.run_id, reply["hookSpecificOutput"]["additionalContext"])
        self.send("Interrupt")
        with self.assertRaises(ValueError):
            self.store.read(self.run_id)
        self.assertNotEqual(self.submit(), self.run_id)

    def test_patch_in_registered_project_requires_an_active_gate(self):
        patch = f"*** Begin Patch\n*** Update File: {self.file}\n@@\n-before\n+after\n*** End Patch"
        call = dict(tool_name="apply_patch", tool_input={"command": patch})
        self.send("Interrupt")
        self.denied(self.send("PreToolUse", **call))
        self.event.update(turn_id="next", cwd=str(self.root.parent))
        self.send("UserPromptSubmit", prompt="Question")
        self.denied(self.send("PreToolUse", **call))
        self.assertEqual(self.send("Stop"), {})

    def test_profile_change_and_unfinished_write_block_approval(self):
        self.publish()
        self.write("PostToolUse", tool_response={"session_id": "running"})
        self.denied(self.launch(ROLES[0]))
        self.run_id = self.submit()
        for handle in ("other", "running"):
            self.denied(self.launch(ROLES[0]))
            poll = dict(tool_name="write_stdin", tool_use_id="poll-" + handle,
                        tool_input={"session_id": handle, "chars": ""})
            self.assertEqual(self.send("PreToolUse", **poll), {})
            self.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        self.publish()
        self.write("PostToolUse")
        self.pair()
        self.profile.write_text(json.dumps([{"root": str(self.root), "required_tests": ["changed"]}]))
        self.denied(self.launch(ROLES[0], "[final-review]"))

    def test_tester_cannot_start_after_edit(self):
        self.write()
        self.write("PostToolUse")
        state = self.store.read(self.run_id)
        self.store.update(self.run_id, state["revision"], {"ticket": "token"})
        self.file.write_text("edited")
        args = {"agent_type": "timmy_tester", "fork_turns": "none", "task_name": "tester_token"}
        self.denied(self.send("PreToolUse", tool_name="spawn_agent", tool_input=args, tool_use_id="spawn"))

    def test_worker_refusal_revokes_the_previous_check_until_rechecked(self):
        for response in ("collab spawn failed: agent thread limit reached", '{"status":"failed"}', {"success": False}):
            with self.subTest(response=response):
                self.run_id = self.submit()
                self.publish()
                self.write("PostToolUse")
                launch = self.pending_launch("worker", "[review]", identified=True)
                self.send("PostToolUse", **launch, tool_response=response)
                self.assertIsNone(self.store.read(self.run_id)["result"])
                self.denied(self.launch(ROLES[0]))
                self.publish()
                self.write("PostToolUse")
                self.pair()
                self.pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_rejected_worker_can_retry(self):
        def event(name, call):
            return self.send(name, tool_name="spawn_agent", tool_use_id=call,
                             tool_input={"agent_type": "worker"}, tool_response={"error": "unavailable"})
        self.assertEqual(event("PreToolUse", "one"), {})
        self.assertEqual(event("PostToolUse", "one"), {})
        self.assertEqual(event("PreToolUse", "two"), {})

    def test_check_result_survives_post_but_requires_both_pairs(self):
        self.publish()
        self.denied(self.launch(ROLES[0]))
        self.write("PostToolUse")
        self.pair()
        for event in ("PreToolUse", "PostToolUse"):
            self.assertEqual(self.send(event, tool_name="Bash", tool_input={"command": "git diff"}), {})
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.file.write_text("external")
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.denied(self.launch(ROLES[0], "[final-review]"))

    def test_shell_output_alone_is_not_proof_of_process_completion(self):
        for response in ("", "partial output\n", "Process exited with code 0", None, {"stdout": ""},
                         "Process exited with code 137", "Error: denied", {"exit_code": "1"},
                         {"status": "error", "error": "execution failed"}, {"success": False}):
            with self.subTest(response=response):
                self.run_id = self.submit()
                self.publish()
                reply = self.write("PostToolUse", tool_response=response)
                self.assertIn("код завершения Bash", reply["systemMessage"])
                self.denied(self.launch(ROLES[0]))
                self.denied(self.write())
                self.assert_closed("код завершения Bash")
                self.assertIsNone(self.store.read(self.run_id)["result"])

    def test_failed_command_cannot_admit_published_pass(self):
        for response in ({"exit_code": 137}, {"exitCode": 1}):
            with self.subTest(response=response):
                self.publish()
                self.write("PostToolUse", tool_response=response)
                self.denied(self.launch(ROLES[0]))
                self.assertIsNone(self.store.read(self.run_id)["result"])
        self.publish()
        self.write("PostToolUse", tool_response={"exit_code": 0})
        self.pair()
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_reviewer_reads_preserve_pair_and_require_fresh_verdict_after_pass(self):
        for reverse, identified in product((False, True), (False, True)):
            with self.subTest(reverse=reverse, identified=identified):
                self.event["session_id"] = f"reads-{reverse}-{identified}"
                self.run_id = self.submit()
                self.publish()
                self.write("PostToolUse")
                for role, tool in zip(ROLES, ("Read", "read_file")):
                    child = self.start(role)
                    for event in ("PreToolUse", "PostToolUse"):
                        self.assertEqual(self.send(event, **child, tool_name=tool), {})
                    self.finish(child)
                final = [self.start(role, "[final-review]", identified=identified) for role in ROLES]
                for child in final:
                    self.finish(child)
                self.assertEqual(self.send("Stop"), {})

                readers = list(zip(final, ("read_file", "Read")))
                if reverse:
                    readers.reverse()
                for index, (child, tool) in enumerate(readers):
                    resumed = dict(child, turn_id="new-read")
                    self.send("PostToolUse", **resumed, tool_name=tool)
                    if identified:
                        self.send("SubagentStart", **resumed)
                    if index:
                        # Restoring a vote does not replenish the request's two reminders.
                        self.assert_closed("SubagentStop")
                        self.finish(child)
                        self.finish(resumed)
                        self.assert_closed("SubagentStop")
                        continue
                    self.assertEqual(self.send("Stop")["decision"], "block")
                    self.finish(child)
                    self.assertEqual(self.send("Stop")["decision"], "block")
                    self.finish(resumed)
                    if not identified:
                        self.assert_closed("порядка ходов")
                        break
                    self.assertEqual(self.send("Stop"), {})

    def test_read_without_fresh_turn_cannot_restore_an_old_vote(self):
        self.publish()
        self.write("PostToolUse")
        self.pair()
        child = self.start(ROLES[0], "[final-review]")
        self.finish(child)
        self.finish(self.start(ROLES[1], "[final-review]"))
        self.send("PostToolUse", **child, tool_name="Read")
        self.finish(child)
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_initial_read_in_new_turn_invalidates_old_pass(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                self.event["session_id"] = f"read-{identified}"
                self.run_id = self.submit()
                self.check_initial_read(identified)

    def check_initial_read(self, identified):
        self.publish()
        self.write("PostToolUse")
        child = self.start(ROLES[0], identified=identified)
        self.finish(child)
        self.finish(self.start(ROLES[1]))
        resumed = dict(child, turn_id="new-read")
        for event in ("PreToolUse", "PostToolUse"):
            self.send(event, **resumed, tool_name="Bash", tool_input={"command": "git diff"})
        self.finish(child)
        self.denied(self.launch(ROLES[0], "[final-review]"))
        self.finish(resumed)
        self.denied(self.launch(ROLES[0], "[final-review]"))
        if not identified:
            return
        self.send("SubagentStart", **resumed)
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_writes_wait_for_both_reviewers_without_losing_votes(self):
        self.publish()
        self.write("PostToolUse")
        first = self.start(ROLES[0])
        second = self.start(ROLES[1])
        self.denied(self.send("PreToolUse", tool_name="apply_patch", tool_use_id="patch"))
        self.finish(first)
        pause = dict(tool_name="Bash", tool_use_id="pause", tool_input={"command": "timmy-gate pause"})
        self.denied(self.send("PreToolUse", **pause))
        self.finish(second)
        self.assertEqual(self.send("PreToolUse", **pause), {})
        self.send("PostToolUse", **pause, tool_response={"exit_code": 0})
        self.denied(self.launch(ROLES[0], "[final-review]"))
        self.pair()
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_restarted_reviewer_reopens_dependent_approvals(self):
        for restart_final, identified in product((True, False), (False, True)):
            with self.subTest(restart_final=restart_final, identified=identified):
                self.event["session_id"] = f"restart-{restart_final}-{identified}"
                self.run_id = self.submit()
                self.publish()
                self.write("PostToolUse")
                initial = self.start(ROLES[0], identified=identified)
                self.finish(initial)
                self.finish(self.start(ROLES[1]))
                final = self.start(ROLES[0], "[final-review]", identified=identified)
                self.finish(final)
                self.finish(self.start(ROLES[1], "[final-review]"))
                self.assertEqual(self.send("Stop"), {})
                if restart_final:
                    resumed = {**final, "turn_id": "final-retry"}
                    self.send("SubagentStart", **resumed)
                    self.send("SubagentStart", **final)
                    self.finish(final)
                    self.finish({**final, "turn_id": None})
                    self.denied(self.write())
                    self.assertEqual(self.send("Stop")["decision"], "block")
                    self.finish(resumed)
                    if not identified:
                        self.assertEqual(self.send("Stop")["decision"], "block")
                        continue
                    self.assertEqual(self.send("Stop"), {})
                resumed = {**initial, "turn_id": "initial-retry"}
                self.send("SubagentStart", **resumed)
                self.assertEqual(self.send("Stop")["decision"], "block")
                self.finish(resumed)
                if restart_final:
                    self.assert_closed("Автоповторы остановлены")
                    self.denied(self.launch(ROLES[0], "[final-review]"))
                    continue
                self.assertEqual(self.send("Stop")["decision"], "block")
                if not identified:
                    self.denied(self.launch(ROLES[0], "[final-review]"))
                    continue
                self.pair("[final-review]")
                self.assertEqual(self.send("Stop"), {})

    def test_retry_candidate_read_binds_new_turn_before_verdict(self):
        for verdict, identified in product(("PASS", "CHANGES"), (False, True)):
            with self.subTest(verdict=verdict, identified=identified):
                self.event["session_id"] = f"{verdict}-{identified}"
                self.run_id = self.submit()
                self.publish()
                self.write("PostToolUse")
                role = ROLES[0]
                self.failed_launch(role, "[review]")
                first = dict(agent_type=role, agent_id="retry", turn_id="a")
                marker = self.retry(role, "[review]", origin=first if identified else None)
                second = dict(first, turn_id="b")
                self.send("SubagentStart", **first)
                self.finish(self.start(ROLES[1]))
                self.send("PostToolUse", **second, tool_name="Read")
                self.finish(first, "PASS\n" + marker)
                self.denied(self.launch(role, "[final-review]"))
                self.finish(second, verdict + "\n" + marker)
                self.denied(self.launch(ROLES[1], "[final-review]"))
                if not identified:
                    continue
                self.send("SubagentStart", **second)
                if verdict == "PASS":
                    self.assertEqual(self.launch(ROLES[1], "[final-review]"), {})
                else:
                    self.denied(self.launch(ROLES[1], "[final-review]"))
                    self.assertEqual(self.launch(ROLES[1]), {})

    def test_retry_candidate_authenticates_only_late_objections(self):
        for verdict, identified in product(("DISPUTED", "CHANGES", "PASS"), (False, True)):
            with self.subTest(verdict=verdict, identified=identified):
                self.event["session_id"] = f"{verdict}-{identified}"
                self.run_id = self.submit()
                self.publish()
                self.write("PostToolUse")
                role = ROLES[0]
                self.failed_launch(role, "[review]")
                marker = self.retry_marker(role, "[review]")
                launch = self.pending_launch(role, "[review]", identified=identified, marker=marker)
                first = dict(agent_type=role, agent_id="retry", turn_id="a")
                second = {**first, "turn_id": "b"}
                self.send("SubagentStart", **first)
                self.send("SubagentStart", **second)
                if identified:
                    self.send("PostToolUse", **launch, tool_response={"agent_id": "retry", "turn_id": "a"})
                self.finish(self.start(ROLES[1]))
                self.finish(first, "DISPUTED")
                self.finish({**first, "agent_type": ROLES[1]}, "DISPUTED\n" + marker)
                self.finish(first, verdict + "\n" + marker)
                self.denied(self.write())
                self.denied(self.launch(ROLES[0], "[final-review]"))
                self.finish(second, "PASS\n" + marker)
                if verdict == "DISPUTED":
                    self.assertIn("systemMessage", self.send("Stop"))
                elif verdict == "CHANGES" or not identified:
                    self.denied(self.launch(ROLES[1], "[final-review]"))
                else:
                    self.assertEqual(self.launch(ROLES[1], "[final-review]"), {})

    def test_old_objection_survives_reviewer_restart_without_closing_active_turn(self):
        for verdict, identified in product(("CHANGES", "DISPUTED"), (False, True)):
            with self.subTest(verdict=verdict, identified=identified):
                self.event["session_id"] = f"old-{verdict}-{identified}"
                self.run_id = self.submit()
                self.publish()
                self.write("PostToolUse")
                self.pair()
                child = self.start(ROLES[0], "[final-review]", identified=identified)
                self.finish(child)
                self.finish(self.start(ROLES[1], "[final-review]"))
                resumed = {**child, "turn_id": "retry"}
                self.send("SubagentStart", **resumed)
                self.finish({**child, "turn_id": "unknown"}, "DISPUTED")
                self.finish(child, verdict)
                self.denied(self.write())
                self.finish(resumed)
                stopped = self.send("Stop")
                if verdict == "DISPUTED":
                    self.assertIn("systemMessage", stopped)
                else:
                    self.assertEqual(stopped["decision"], "block")
                    self.denied(self.launch(ROLES[0], "[final-review]"))
                    if identified:
                        self.assertEqual(self.write(), {})
                    else:
                        self.denied(self.write())

    def test_parent_message_has_paired_events_and_revokes_votes(self):
        self.publish()
        self.write("PostToolUse")
        self.pair()
        message = dict(tool_name="collaborationsend_message", tool_use_id="message")
        self.assertEqual(self.send("PreToolUse", **message), {})
        self.send("PostToolUse", **message)
        self.denied(self.launch(ROLES[0], "[final-review]"))
        self.pair()
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_duplicate_active_start_keeps_the_original_assignment(self):
        self.publish()
        self.write("PostToolUse")
        child = self.start(ROLES[0])
        self.send("SubagentStart", **child)
        self.finish(child)
        self.finish(self.start(ROLES[1]))
        self.start(ROLES[0], "[final-review]")

    def test_identified_duplicate_start_after_vote_preserves_pair(self):
        self.publish()
        self.write("PostToolUse")
        self.pair()
        child = self.start(ROLES[0], "[final-review]")
        self.send("SubagentStart", **child, hook_run_id="delivery")
        self.finish(child)
        self.finish(self.start(ROLES[1], "[final-review]"))
        self.assertEqual(self.send("Stop"), {})
        self.send("SubagentStart", **child, hook_run_id="delivery")
        self.assertEqual(self.send("Stop"), {})

    def test_repeated_start_without_fresh_turn_cannot_restore_pass(self):
        self.publish()
        self.write("PostToolUse")
        self.pair()
        child = self.start(ROLES[0], "[final-review]")
        self.finish(child)
        self.finish(self.start(ROLES[1], "[final-review]"))
        self.assertEqual(self.send("Stop"), {})
        self.send("SubagentStart", **child)
        self.finish(child)
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.denied(self.write())

    def test_stale_admission_keeps_reviewer_active_until_matching_stop(self):
        self.publish()
        self.write("PostToolUse")
        first = self.start(ROLES[0])
        self.file.write_text("external")
        self.denied(self.launch(ROLES[1]))
        self.denied(self.write())
        self.finish({**first, "agent_type": ROLES[1]})
        self.denied(self.write())
        self.finish(first)
        self.assertEqual(self.write(), {})
        self.write("PostToolUse")
        self.denied(self.launch(ROLES[1]))

    def test_edit_between_votes_and_new_attempt_revoke_first_pair(self):
        self.publish()
        self.write("PostToolUse")
        self.finish(self.start(ROLES[0]))
        self.file.write_text("external")
        self.denied(self.launch(ROLES[1]))
        self.publish()
        self.write("PostToolUse")
        self.pair()
        self.publish()
        self.write("PostToolUse")
        self.denied(self.launch(ROLES[0], "[final-review]"))
        self.pair()
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_inspection_requires_answer_from_assigned_role(self):
        self.publish([{"role": ROLES[1], "id": "A1", "proof": "inspection"}])
        self.write("PostToolUse")
        self.finish(self.start(ROLES[0]), "PASS\nA1: evidence")
        self.finish(self.start(ROLES[1]), "PASS\nA1: ")
        self.denied(self.launch(ROLES[0], "[final-review]"))
        self.finish(self.start(ROLES[1]), "PASS\nA1: evidence")
        self.assertEqual(self.launch(ROLES[0], "[final-review]"), {})

    def test_previous_request_cannot_supply_a_new_reviewer_vote(self):
        self.publish()
        self.write("PostToolUse")
        old = self.start(ROLES[0])
        self.finish(old)
        self.finish(self.start(ROLES[1]))
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})
        self.event["turn_id"] = "next"
        self.run_id = self.submit()
        self.publish()
        self.write("PostToolUse")
        self.assertEqual(self.launch(ROLES[0]), {})
        self.send("SubagentStart", **old)
        self.finish(old)
        self.finish(self.start(ROLES[1]))
        self.denied(self.launch(ROLES[1], "[final-review]"))
        fresh = dict(old, agent_id="fresh", turn_id="fresh")
        self.send("SubagentStart", **fresh)
        self.finish(fresh)
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_worker_must_finish_in_its_own_role_and_turn(self):
        self.publish()
        self.write("PostToolUse")
        launch = dict(tool_name="spawn_agent", tool_use_id="worker", tool_input={"agent_type": "worker"})
        self.assertEqual(self.send("PreToolUse", **launch), {})
        worker = dict(agent_type="worker", agent_id="worker", turn_id="child")
        self.send("SubagentStart", **worker)
        self.send("PostToolUse", **launch)
        for mismatch in (dict(worker, turn_id="other"), dict(worker, agent_type="explorer")):
            self.finish(mismatch)
            self.denied(self.launch(ROLES[0]))
        self.finish(worker)
        self.pair()
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_interrupted_unconfirmed_pause_cannot_be_resumed(self):
        self.publish()
        self.write("PostToolUse")
        state = self.store.read(self.run_id)
        self.store.pause(self.run_id, state["revision"], "C1", "Which?", state["baseline"])
        self.assertEqual(self.send("Stop", last_assistant_message="PAUSED")["decision"], "block")
        self.send("Interrupt")
        self.event["turn_id"] = "next"
        successor = self.submit()
        self.assertEqual(self.write(), {})
        self.assertEqual(self.store.paused(state["session"], self.root), [])
        with self.assertRaises(ValueError):
            self.store.continue_from(self.run_id, state["session"], self.root, state["baseline"], run=successor)

    def test_pause_question_and_resumption(self):
        self.publish()
        self.write("PostToolUse")
        state = self.store.read(self.run_id)
        self.store.pause(self.run_id, state["revision"], "C1", "Which?", state["baseline"])
        self.assertEqual(self.send("Stop", last_assistant_message="PAUSED")["decision"], "block")
        self.assertEqual(self.send("Stop", last_assistant_message="Details\n Which? \n"), {})
        self.event["turn_id"] = "next"
        successor = self.submit()
        self.assertNotEqual(successor, self.run_id)
        self.assertEqual(self.write(), {})
        self.store.continue_from(self.run_id, state["session"], self.root, state["baseline"], run=successor)
        self.assertEqual(self.store.read(successor)["baseline"], state["baseline"])
        self.send("SessionEnd")
        with self.assertRaises(ValueError):
            self.store.read(successor)

    def start_tester(self):
        self.write()
        self.write("PostToolUse")
        state = self.store.read(self.run_id)
        self.store.update(self.run_id, state["revision"], {"ticket": "token", "requirements": []})
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git status"})
        args = {"agent_type": "timmy_tester", "fork_turns": "none", "task_name": "tester_token"}
        for missing in (None, "", " "):
            self.denied(self.send("PreToolUse", tool_name="spawn_agent", tool_input=args, tool_use_id=missing))
        self.assertEqual(self.send("PreToolUse", tool_name="spawn_agent", tool_input=args, tool_use_id="spawn"), {})
        tester = {"agent_type": "timmy_tester", "agent_id": "child"}
        self.send("SubagentStart", **tester)
        return tester

    def test_failed_spawn_releases_only_matching_unstarted_tester(self):
        from timmy_gate import execute

        requirements = [{"id": "C1", "source": "request", "when": "run", "expect": "output",
                         "kind": "add", "proof": "process", "stage": "now"}]
        data = {"requirements": requirements}
        self.write()
        ticket = execute(self.directory, self.root, "begin", self.run_id, data)["ticket"]
        self.write("PostToolUse")
        args = {"agent_type": "timmy_tester", "fork_turns": "none", "task_name": "tester_" + ticket}
        launch = dict(tool_name="spawn_agent", tool_use_id="spawn", tool_input=args)
        self.assertEqual(self.send("PreToolUse", **launch), {})
        failure = {"error": "agent unavailable"}
        self.send("PostToolUse", **{**launch, "tool_use_id": "other"}, tool_response=failure)
        self.denied(self.write())
        self.send("PostToolUse", **launch, tool_response=failure)
        self.assertEqual(self.store.read(self.run_id)["failed_ticket"], ticket)
        self.denied(self.send("PreToolUse", **launch))
        self.assertEqual(self.write(), {})
        data.update(replace_ticket=ticket, reason="agent unavailable")
        replacement = execute(self.directory, self.root, "begin", self.run_id, data)["ticket"]
        self.assertNotEqual(ticket, replacement)
        self.write("PostToolUse")
        args["task_name"] = "tester_" + replacement
        launch["tool_use_id"] = "another"
        self.assertEqual(self.send("PreToolUse", **launch), {})
        tester = {"agent_type": "timmy_tester", "agent_id": "child"}
        self.send("SubagentStart", **tester)
        self.send("PostToolUse", **launch, tool_response=failure)
        self.finish(tester, json.dumps({"assignment": replacement, "cases": []}))
        self.assertTrue(self.store.read(self.run_id)["packet_hash"])

    def test_new_tester_response_after_replacing_ticket(self):
        tester = self.start_tester()
        self.finish(tester, json.dumps({"assignment": "token", "cases": []}))
        state = self.store.read(self.run_id)
        self.store.update(self.run_id, state["revision"], {
            "ticket": "replacement", "packet_hash": None, "packet_agent": None,
        })
        args = {"agent_type": "timmy_tester", "fork_turns": "none", "task_name": "tester_replacement"}
        self.assertEqual(self.send("PreToolUse", tool_name="spawn_agent", tool_input=args, tool_use_id="new"), {})
        new_tester = {**tester, "agent_id": "replacement-agent"}
        self.send("SubagentStart", **new_tester)
        packet = {"assignment": "replacement", "cases": ["new"]}
        self.finish(tester, json.dumps(packet))
        self.assertIsNone(self.store.read(self.run_id)["packet_hash"])
        self.finish(new_tester, json.dumps(packet))
        self.assertEqual(self.store.read(self.run_id)["packet_hash"], self.contracts.digest(packet))

    def test_redelivery_after_turn_commit_conflict(self):
        tester = self.start_tester()
        packet = json.dumps({"assignment": "token", "cases": []})
        with closing(sqlite3.connect(self.directory / "review.sqlite3")) as db, db:
            before = db.execute("SELECT data, checksum FROM reviews").fetchone()
            self.finish(tester, packet)
            accepted = self.store.read(self.run_id)
            # Only the packet commit survived the conflicting turn update.
            db.execute("UPDATE reviews SET data=?, checksum=?", before)
        with self.assertRaisesRegex(ValueError, "уже использован"):
            self.finish(tester, json.dumps({"assignment": "token", "cases": [1]}))
        self.finish(tester, packet)
        self.assertEqual(self.store.read(self.run_id), accepted)
        self.assertEqual(self.write(), {})

    def test_retired_tester_read_does_not_invalidate_next_turn(self):
        tester = self.start_tester()
        self.event["turn_id"] = "next"
        self.run_id = self.submit()
        self.publish()
        self.write("PostToolUse")
        self.send("PostToolUse", **tester, tool_name="view_image", tool_use_id="image",
                  tool_input={"path": "sample.png"}, tool_response="image")
        self.pair()
        self.pair("[final-review]")
        self.assertEqual(self.send("Stop"), {})

    def test_tester_post_only_access_rejects_the_packet(self):
        for tool, args, result in (
            ("view_image", {"path": "sample.png"}, "image"),
            ("close_agent", {"id": "other"}, {"status": "closed"}),
            ("spawn_agent", {"agent_type": "worker"}, {"agent_id": "other"}),
            ("unknown", {}, {}),
        ):
            with self.subTest(tool=tool):
                self.event["session_id"] = tool
                self.run_id = self.submit()
                tester = self.start_tester()
                call = f"check-{self.write_sequence}" if tool == "unknown" else tool
                reply = self.send("PostToolUse", **tester, tool_name=tool, tool_use_id=call,
                                  tool_input=args, tool_response=result)
                self.finish(tester, json.dumps({"assignment": "token", "cases": []}))
                state = self.store.read(self.run_id)
                self.assertFalse(state.get("packet_hash"))
                self.assertEqual(state["failed_ticket"], "token")
                self.assertIn("Тестировщик вызвал инструмент", reply["systemMessage"])
                self.denied(self.write())
                self.assert_closed("Тестировщик вызвал инструмент")

    def test_tester_prevention_survives_an_interrupted_or_closed_request(self):
        tester = self.start_tester()
        self.send("PostToolUse", **tester, tool_name="view_image")
        self.assert_closed("Тестировщик вызвал инструмент")
        for tool in ("view_image", "mcp__timmy__gate"):
            self.denied(self.send("PreToolUse", **tester, tool_name=tool, tool_input={"action": "status"}))
        self.send("Interrupt")
        self.denied(self.send("PreToolUse", **tester, tool_name="close_agent", tool_input={"id": "a"}))

    def test_denied_tools_do_not_invalidate_the_tester_packet(self):
        tester = self.start_tester()
        for tool in ("Bash", "write_stdin", "apply_patch", "spawn_agent", "collaborationspawn_agent",
                     "send_message", "collaboration.send_message", "collaborationsend_message",
                     "view_image", "close_agent", "mcp__timmy__gate", "unknown"):
            with self.subTest(tool=tool):
                self.denied(self.send("PreToolUse", **tester, tool_name=tool, tool_use_id=tool))
        packet = {"assignment": "token", "cases": []}
        self.finish(tester, json.dumps(packet))
        self.assertEqual(self.store.read(self.run_id)["packet_hash"], self.contracts.digest(packet))

    def test_tester_only_trusted_packet_hash(self):
        tester = self.start_tester()
        packet = {"assignment": "token", "cases": []}
        self.finish({**tester, "agent_id": "other"}, json.dumps(packet))
        self.assertNotIn("packet_hash", self.store.read(self.run_id))
        self.denied(self.write())
        self.finish(tester, json.dumps(packet))
        self.finish(tester, json.dumps({**packet, "cases": [1]}))
        self.assertEqual(self.store.read(self.run_id)["packet_hash"], self.contracts.digest(packet))


if __name__ == "__main__":
    unittest.main()
