"""Replay local Codex events without loading hooks or calling any model."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "review_hook.py"
HANDLE = runpy.run_path(str(SCRIPT))["handle_event"]
AGENT = {"agent_type": "timmy_reviewer", "agent_id": "review-a", "turn_id": "child-1"}


class HookTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.directory = Path(workspace.name)
        self.root = {"session_id": "session-a", "turn_id": "turn-1", "cwd": "project-a"}
        self.send("UserPromptSubmit", prompt="test intent")

    def send(self, name, **values):
        event = {**self.root, "hook_event_name": name, **values}
        return HANDLE(event, self.directory)

    def spawn(self, **args):
        return self.send(
            "PreToolUse",
            tool_name="spawn_agent",
            tool_input={"agent_type": "timmy_reviewer", "message": "review", **args},
        )

    def start(self):
        self.assertEqual(self.spawn(task_name="review_1", fork_turns="none"), {})
        return self.send("SubagentStart", **AGENT)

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

    def test_registered_events_and_profile(self):
        registration = json.loads((HERE / "hooks.json").read_text())["hooks"]
        profile = tomllib.loads((HERE / "timmy_reviewer.toml").read_text())
        self.assertEqual(profile["name"], AGENT["agent_type"])
        self.assert_skill_instructions(profile["developer_instructions"])
        self.assertIn(
            "PASS подтверждает только проверенный этап",
            profile["developer_instructions"],
        )
        matcher = registration["PreToolUse"][0]["matcher"]
        for tool in ("Bash", "apply_patch", "spawn_agent"):
            self.assertRegex(tool, matcher)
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

    def test_explicit_no_history_both_protocols(self):
        for args, tools in (
            (
                {"task_name": "review_1", "fork_turns": "none"},
                ("wait_agent", "list_agents"),
            ),
            (
                {"fork_context": False},
                ("multi_agent_v1wait_agent", "multi_agent_v1close_agent"),
            ),
        ):
            self.assertEqual(self.spawn(**args), {})
            self.send("SubagentStart", **AGENT)
            self.send("UserPromptSubmit", **AGENT, prompt="review")
            self.assertEqual(self.send("PreToolUse", **AGENT, tool_name="Bash"), {})
            self.send("PostToolUse", **AGENT, tool_name="Bash")
            self.finish("PASS\nclean")
            for tool in tools:
                self.send("PostToolUse", tool_name=tool)
            self.assertEqual(self.send("Stop"), {})

    def test_task_name_alone_does_not_select_reviewer(self):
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
        for args in (
            {},
            {"fork_turns": "all"},
            {"fork_context": True},
            {"fork_turns": "none", "fork_context": True},
        ):
            result = self.spawn(**args)
            self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
        self.send("SubagentStart", **AGENT)
        self.finish()
        self.assert_blocked()

    def test_parent_cannot_report_own_success(self):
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
        self.spawn(task_name="review_2", fork_turns="none")
        self.send("SubagentStart", **{**AGENT, "agent_id": "review-b"})
        self.finish(agent_id="review-b")
        self.assertEqual(self.send("Stop", stop_hook_active=True), {})

    def test_edit_during_or_after_review(self):
        for name in ("Bash", "apply_patch", "mcp__plugin__write"):
            for during in (True, False):
                self.send("UserPromptSubmit", prompt="another task")
                self.start()
                if not during:
                    self.finish()
                self.send("PostToolUse", tool_name=name, agent_type="worker")
                if during:
                    self.finish()
                self.assert_blocked()

    def test_registered_tool_prefixes(self):
        for separator in (".", ":", "/"):
            with self.subTest(separator=separator):
                self.send("UserPromptSubmit", prompt="another task")
                self.send(
                    "PreToolUse",
                    tool_name="collaboration" + separator + "spawn_agent",
                    tool_input={
                        "agent_type": "timmy_reviewer",
                        "task_name": "review",
                        "fork_turns": "none",
                        "message": "review",
                    },
                )
                self.send("SubagentStart", **AGENT)
                patch_name = "ns" + separator + "apply_patch"
                result = self.send("PreToolUse", **AGENT, tool_name=patch_name)
                self.assertEqual(
                    result["hookSpecificOutput"]["permissionDecision"], "deny"
                )
                self.finish()
                self.assertEqual(self.send("Stop"), {})
                self.send("PreToolUse", tool_name=patch_name)
                self.assert_blocked()

    def test_long_session_requires_a_fresh_verdict_each_turn(self):
        def review(name, verdict):
            agent = dict(AGENT, agent_id=name, turn_id=f"child-{name}")
            self.assertEqual(self.spawn(task_name=name, fork_turns="none"), {})
            self.send("SubagentStart", **agent)
            self.send("SubagentStop", **agent, last_assistant_message=verdict)

        for turn in range(1, 101):
            with self.subTest(turn=turn):
                self.root["turn_id"] = f"turn-{turn}"
                message = self.send("UserPromptSubmit", prompt="task")
                self.assertIn("additionalContext", message["hookSpecificOutput"])
                self.assert_blocked()
                if turn % 5 == 0:
                    reminder = self.send("SessionStart", source="compact")
                    self.assertIn("additionalContext", reminder["hookSpecificOutput"])
                    review(f"first_{turn}", "CHANGES")
                    self.send("PostToolUse", tool_name="apply_patch")
                review(f"review_{turn}", "PASS")
                if turn % 4 == 0:
                    self.send("PreToolUse", tool_name="Bash", cwd="project-a/pkg")
                    self.assertEqual(
                        self.send("Stop", stop_hook_active=True).get("decision"),
                        "block",
                    )
                    review(f"last_{turn}", "PASS")
                self.assertEqual(self.send("Stop", stop_hook_active=True), {})

    def test_command_invalidates_review_before_completion(self):
        for tool in ("Bash", "apply_patch"):
            with self.subTest(tool=tool):
                self.send("UserPromptSubmit", prompt="another task")
                self.start()
                self.finish()
                self.assertEqual(self.send("PreToolUse", tool_name=tool), {})
                self.assert_blocked()

    def test_shell_from_another_reviewer_invalidates_review(self):
        self.start()
        other = {**AGENT, "agent_id": "other"}
        self.send("PreToolUse", **other, tool_name="Bash")
        self.finish()
        self.assert_blocked()

    def test_shell_in_subdirectory_invalidates_session_review(self):
        self.start()
        self.finish()
        for event in ("PreToolUse", "PostToolUse"):
            self.send(event, tool_name="Bash", cwd="project-a/pkg")
        self.assert_blocked()

    def test_reviewer_read_in_subdirectory_keeps_review(self):
        self.start()
        for event in ("PreToolUse", "PostToolUse"):
            self.send(event, **AGENT, tool_name="Bash", cwd="project-a/pkg")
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
        self.assert_blocked()

    def test_unresolved_choice_is_visible(self):
        self.start()
        self.finish("DISPUTED\nneeds a policy")
        self.assertIn("systemMessage", self.send("Stop"))

    def test_two_continuations_in_one_turn(self):
        self.assert_blocked()
        result = self.send("Stop", stop_hook_active=True)
        self.assertEqual(result["decision"], "block")
        self.assertIn("systemMessage", self.send("Stop", stop_hook_active=True))

    def test_two_continuations_even_if_synthetic_prompt_creates_new_turn(self):
        for turn in ("turn-2", "turn-3"):
            result = self.send("Stop")
            self.assertEqual(result["decision"], "block")
            self.root["turn_id"] = turn
            self.send("UserPromptSubmit", prompt=result["reason"])
        self.assertIn("systemMessage", self.send("Stop", stop_hook_active=True))

    def test_skip_only_for_marked_chat_without_tools(self):
        self.send("UserPromptSubmit", prompt="[no-changes]\nQuestion")
        self.assertEqual(self.send("Stop"), {})
        self.send("PostToolUse", tool_name="Bash")
        self.assert_blocked()

    def test_no_recursive_review(self):
        self.start()
        for tool in ("spawn_agent", "apply_patch"):
            blocked = self.send("PreToolUse", **AGENT, tool_name=tool)
            self.assertEqual(
                blocked["hookSpecificOutput"]["permissionDecision"], "deny"
            )
        self.assertEqual(self.send("Stop", **AGENT), {})
        self.finish()
        self.assertEqual(self.send("Stop"), {})

    def test_skill_instructions_for_author_and_reviewer(self):
        for event, fields in (
            ("UserPromptSubmit", {"prompt": "Fix the parser"}),
            ("UserPromptSubmit", {"prompt": "Fix the UI"}),
            ("SessionStart", {"source": "compact"}),
        ):
            with self.subTest(event=event, fields=fields):
                output = self.send(event, **fields)["hookSpecificOutput"]
                self.assert_skill_instructions(output["additionalContext"])

        self.assert_skill_instructions(self.send("Stop")["reason"])
        reviewer = self.start()["hookSpecificOutput"]
        self.assert_skill_instructions(reviewer["additionalContext"])

    def test_prompt_and_compaction_request_feature_test_evidence(self):
        for event, fields in (
            ("UserPromptSubmit", {"prompt": "Add a feature"}),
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


if __name__ == "__main__":
    unittest.main()
