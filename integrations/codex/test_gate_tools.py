"""Replay tool events through the regular and project-bound review hooks."""

import unittest

import test_hooks
from gate.tools import ToolEffect, tool_effect, tool_name


CLOCK_NAMES = ("clock__curr_time", "clockcurr_time", "clock.curr_time")


class ToolEffectTests(unittest.TestCase):
    def test_only_known_namespaces_can_identify_reads_and_controls(self):
        for name in (*CLOCK_NAMES, "Read", "read_file", "functions.view_image"):
            self.assertIs(tool_effect(tool_name(name), {}), ToolEffect.READ, name)
        for name in ("wait", "wait_agent", "collaborationlist_agents", "update_plan",
                     "collaboration.spawn_agent", "Agent", "collaboration:close_agent"):
            self.assertIs(tool_effect(tool_name(name), {}), ToolEffect.CONTROL, name)
        for name in ("curr_time", "mcp__foo__clock__curr_time", "mcp__foo.clock__curr_time",
                     "foreign.clock.curr_time", "other/clockcurr_time", "other:read_file",
                     "mcp__foo.wait_agent", "other.exec_command", "collaborationsend_message",
                     "apply_patch", "Edit", "Write", "unknown"):
            self.assertIs(tool_effect(tool_name(name), {"command": "git diff"}), ToolEffect.MAY_WRITE, name)

    def test_shell_command_fields_must_agree(self):
        tool = tool_name("functions.exec_command")
        self.assertIs(tool_effect(tool, {"cmd": "git diff"}), ToolEffect.READ)
        for args in ({"command": "git diff", "cmd": "touch changed"},
                     {"cmd": "git diff", "command": None}, {"cmd": ["git", "diff"]}):
            self.assertIs(tool_effect(tool, args), ToolEffect.MAY_WRITE, args)

    def test_only_a_proven_shell_inspection_is_a_read(self):
        for name in ("Bash", "execcommand", "exec_command", "functions.exec_command"):
            with self.subTest(name=name):
                tool = tool_name(name)
                self.assertEqual(tool, "Bash")
                self.assertIs(tool_effect(tool, {"command": "git diff --stat"}), ToolEffect.READ)
                for args in (None, {}, [], {"command": None}, {"command": "git diff --output=result"},
                             {"command": "custom-check"}, {"command": "git diff && touch changed"}):
                    self.assertIs(tool_effect(tool, args), ToolEffect.MAY_WRITE, args)


class ToolEventTests(unittest.TestCase):
    def session(self, fixture):
        hooks = fixture()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        return hooks

    def test_clock_does_not_turn_a_question_into_a_change(self):
        for fixture in (test_hooks.HookTests, test_hooks.GateHookTests):
            with self.subTest(mode=fixture.__name__):
                hooks = self.session(fixture)
                for tool in CLOCK_NAMES:
                    for event in ("PreToolUse", "PostToolUse"):
                        self.assertEqual(hooks.send(event, tool_name=tool, tool_input={}), {}, tool)
                self.assertEqual(hooks.send("Stop"), {})
                if fixture is test_hooks.GateHookTests:
                    self.assertIsNone(hooks.store.read(hooks.run_id)["baseline"])

    def test_clock_post_without_pre_preserves_the_other_vote(self):
        for phase in ("[review]", "[final-review]"):
            for tool in CLOCK_NAMES:
                with self.subTest(phase=phase, tool=tool):
                    hooks = self.session(test_hooks.HookTests)
                    if phase == "[final-review]":
                        hooks.complete_pair("[review]")
                    reviewer, other = hooks.launch_pair(phase)
                    hooks.finish(**other)
                    self.assertEqual(hooks.send("PostToolUse", **reviewer, tool_name=tool), {})
                    hooks.finish(**reviewer)
                    if phase == "[review]":
                        hooks.complete_pair("[final-review]")
                    self.assertEqual(hooks.send("Stop"), {})

    def test_literal_cli_status_keeps_the_attempt_and_both_pairs(self):
        from review_hook import digest, review_status

        hooks = self.session(test_hooks.GateHookTests)
        command = f"timmy-gate status --run {hooks.run_id}"
        key = digest(hooks.event["session_id"])

        def inspect(label, expected, *, wrapped=False):
            before = review_status(hooks.directory, key)
            self.assertEqual((before["initial"], before["final"]), expected)
            attempt = hooks.store.read(hooks.run_id)
            args = {"cmd": f"/bin/zsh -lc '{command}'"} if wrapped else {"command": command}
            query = dict(tool_name="functions.exec_command" if wrapped else "Bash",
                         tool_use_id=label, tool_input=args)
            self.assertEqual(hooks.send("PreToolUse", **query), {})
            self.assertEqual(hooks.send("PostToolUse", **query, tool_response={"exit_code": 2}), {})
            self.assertEqual(review_status(hooks.directory, key), before)
            self.assertEqual(hooks.store.read(hooks.run_id), attempt)

        inspect("before-begin", (0, 0))
        hooks.publish()
        hooks.write("PostToolUse")
        for index, phase in enumerate(("[review]", "[final-review]")):
            first, second = [hooks.start(role, phase) for role in test_hooks.ROLES]
            hooks.finish(first)
            inspect("waiting" + phase, (2, 1) if index else (1, 0))
            hooks.finish(second)
            hooks.send("SessionStart", source="compact")
            inspect("both" + phase, (2, 2) if index else (2, 0), wrapped=True)
        self.assertEqual(review_status(hooks.directory, key)["completion"], "READY")
        self.assertEqual(hooks.send("Stop"), {})

    def test_other_shell_commands_cannot_borrow_the_gate_status_exemption(self):
        hooks = self.session(test_hooks.GateHookTests)
        hooks.publish()
        hooks.write("PostToolUse")
        reviewer = hooks.start(test_hooks.ROLES[0])
        base = f"timmy-gate status --run {hooks.run_id}"
        for index, command in enumerate((base + " && generate", base + " >out", "my-" + base, base + "\ngenerate",
                                         base.replace("status", "check"), base.replace(hooks.run_id, "0" * 32),
                                         'timmy-gate status --run "$R"', f"/bin/zsh -lc '{base}' && generate")):
            with self.subTest(command=command):
                hooks.denied(hooks.send("PreToolUse", tool_name="Bash", tool_use_id=f"other-{index}",
                                        tool_input={"command": command}))
        hooks.denied(hooks.send("PreToolUse", tool_name="Bash", tool_use_id="mixed",
                                tool_input={"command": base, "cmd": "generate"}))
        hooks.finish(reviewer)
        hooks.finish(hooks.start(test_hooks.ROLES[1]))
        hooks.pair("[final-review]")
        self.assertEqual(hooks.send("Stop"), {})

    def test_gate_allows_clock_during_both_rounds(self):
        hooks = self.session(test_hooks.GateHookTests)
        hooks.publish()
        hooks.write("PostToolUse")
        for phase in ("[review]", "[final-review]"):
            reviewer, other = [hooks.start(role, phase) for role in test_hooks.ROLES]
            hooks.finish(other)
            for tool in CLOCK_NAMES:
                for event in ("PreToolUse", "PostToolUse"):
                    self.assertEqual(hooks.send(event, **reviewer, tool_name=tool, tool_input={}), {}, tool)
            hooks.finish(reviewer)
        self.assertEqual(hooks.send("Stop"), {})

    def test_writes_and_unknown_tools_revoke_votes_even_without_pre(self):
        for tool in ("apply_patch", "unknown", "mcp__foo__clock__curr_time", "mcp__foo.read_file"):
            with self.subTest(tool=tool):
                hooks = self.session(test_hooks.HookTests)
                hooks.start()
                hooks.send("PostToolUse", **test_hooks.AGENT, tool_name=tool)
                hooks.finish()
                hooks.assert_blocked()

    def test_interrupted_reviewer_can_turn_a_new_question_into_a_change(self):
        for tool in ("view_image", "unknown"):
            with self.subTest(tool=tool):
                hooks = self.session(test_hooks.HookTests)
                hooks.start()
                hooks.send("Interrupt")
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="Question")
                hooks.send("PostToolUse", **test_hooks.AGENT, tool_name=tool)
                hooks.finish()
                if tool == "unknown":
                    hooks.assert_blocked()
                    hooks.complete_pair("[review]")
                    hooks.assert_blocked()
                    hooks.complete_pair("[final-review]")
                self.assertEqual(hooks.send("Stop"), {})

    def test_parent_call_id_does_not_hide_another_agents_write(self):
        worker = dict(agent_type="worker", agent_id="worker", turn_id="child")
        for actor in (test_hooks.AGENT, worker):
            with self.subTest(role=actor["agent_type"]):
                hooks = self.session(test_hooks.HookTests)
                call = dict(tool_name="apply_patch", tool_use_id="patch")
                hooks.send("PreToolUse", **call)
                hooks.send("PostToolUse", **call)
                hooks.start()
                hooks.send("PostToolUse", **actor, **call)
                hooks.finish()
                hooks.assert_blocked()

    def test_gate_denies_unknown_tool_and_keeps_votes_only_if_it_did_not_run(self):
        hooks = self.session(test_hooks.GateHookTests)
        hooks.publish()
        hooks.write("PostToolUse")
        hooks.pair()
        reviewer, other = [hooks.start(role, "[final-review]") for role in test_hooks.ROLES]
        hooks.finish(other)
        call = dict(reviewer, tool_name="mcp__foo__clock__curr_time", tool_input={})
        hooks.denied(hooks.send("PreToolUse", **call))
        hooks.finish(reviewer)
        self.assertEqual(hooks.send("Stop"), {})
        hooks.send("PostToolUse", **call)
        # A reported write after a denial is evidence of lost events. A fresh
        # review cannot restore trust in this request, so do not prompt again.
        hooks.assert_closed("доставку событий")

    def test_parent_shell_still_invalidates_a_regular_review(self):
        for event in ("PreToolUse", "PostToolUse"):
            with self.subTest(event=event):
                hooks = self.session(test_hooks.HookTests)
                hooks.start()
                hooks.send(event, tool_name="Bash", tool_input={"command": "git diff"})
                hooks.finish()
                hooks.assert_blocked()

    def test_missing_reviewer_command_is_not_a_proven_read(self):
        hooks = test_hooks.HookTests()
        hooks.setUp()
        self.addCleanup(hooks.doCleanups)
        hooks.start()
        intent = dict(test_hooks.AGENT, tool_name="Bash")
        verdict = hooks.send("PreToolUse", **intent)
        self.assertEqual(verdict["hookSpecificOutput"]["permissionDecision"], "deny")
        hooks.send("PostToolUse", **intent)
        hooks.finish()
        hooks.assert_blocked()


if __name__ == "__main__":
    unittest.main()
