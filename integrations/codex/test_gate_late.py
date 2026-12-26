"""Both objections from one pair count together, even across a resumed review."""

import subprocess
import unittest

import test_gate_mcp
import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER, ARCHITECT = test_hooks.ROLES


class LateObjectionsTests(unittest.TestCase):
    def fixture(self):
        hooks = test_hooks.HookTests()
        hooks.setUp()
        self.addCleanup(hooks.doCleanups)
        project = hooks.directory / "fixture"
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        source = project / "app.py"
        source.write_text("value = 0\n")
        hooks.root["cwd"] = str(project)
        hooks.send("UserPromptSubmit", prompt="fix export")

        return hooks, source

    def reject_final(self, resume_after):
        hooks, source = self.fixture()
        first, _ = hooks.complete_pair(INITIAL, identified=True)
        pair = hooks.launch_pair(FINAL)
        commands = ["python3 -m unittest test_export", "python3 -m unittest test_import"]
        replies = [(agent, f"CHANGES\nCase {index} fails\nreview-check: app.py | {commands[index]}")
                   for index, agent in enumerate(pair)]
        resumed = dict(first, turn_id="resumed")
        replies.insert(resume_after, (resumed, "PASS"))
        for agent, verdict in replies:
            if agent == resumed:
                hooks.send("SubagentStart", **agent)
            hooks.finish(verdict, **agent)
        return hooks, source, commands

    def test_one_rejection_leaves_two_more_rounds_in_any_delivery_order(self):
        for resume_after in (0, 1, 2):
            with self.subTest(resume_after=resume_after):
                hooks, _, _ = self.reject_final(resume_after)
                hooks.complete_pair(INITIAL, "CHANGES")
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_either_check_can_prove_a_fix_after_late_delivery(self):
        for index in (0, 1):
            with self.subTest(index=index):
                hooks, source, commands = self.reject_final(0)
                hooks.assert_blocked()
                hooks.verified_fix(source, 1, commands[index])
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertEqual(status["reminders"], 0)

    def test_resuming_the_same_reviewer_cannot_credit_the_same_finding_twice(self):
        hooks, source = self.fixture()
        command = "python3 -m unittest test_export"
        objection = f"CHANGES\nMissing case\nreview-check: app.py | {command}"
        first, _ = hooks.complete_pair(INITIAL, objection, identified=True)
        hooks.assert_blocked()
        hooks.verified_fix(source, 1, command)
        key = digest(hooks.root["session_id"])
        self.assertEqual(review_status(hooks.directory, key)["reminders"], 0)

        source.write_text("value = 0\n")
        resumed = dict(first, turn_id="resumed")
        hooks.send("SubagentStart", **resumed)
        hooks.finish(objection, **resumed)
        hooks.assert_blocked()
        hooks.verified_fix(source, 2, command)
        self.assertEqual(review_status(hooks.directory, key)["reminders"], 1)

    def test_second_objection_reopens_review_and_joins_the_next_brief(self):
        hooks = test_gate_mcp.GateMcpTests()
        hooks.setUp()
        self.addCleanup(hooks.doCleanups)
        hooks.bind_client()
        self.assertEqual(hooks.invoke(hooks.submit_candidate())["status"], "PASS")
        hooks.strict_vote(INITIAL, REVIEWER, "CHANGES\nMissing case")
        child = dict(agent_type=ARCHITECT, agent_id="review_peer", turn_id="first")
        args = dict(agent_type=ARCHITECT, task_name="review_peer", message=INITIAL, fork_turns="none")
        call = hooks.call(args, "spawn_agent")
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        hooks.client_event("launch", call=call["tool_use_id"], agent="review_peer", parent_turn="parent")
        hooks.send("SubagentStart", **child)
        hooks.send("PostToolUse", **call, tool_response=child)
        hooks.confirm(hooks.send("SubagentStop", **child, last_assistant_message="PASS"), child)

        status = dict(action="status", run=hooks.run_id)
        first, = hooks.invoke(status)["review"]["findings"]
        hooks.strict_vote(INITIAL, REVIEWER, f"PASS\n{first}: checked CLI")
        self.assertEqual(hooks.invoke(status)["review"]["initial"], 1)
        hooks.confirm(hooks.send("SubagentStop", **child, last_assistant_message="CHANGES\nWrong return"), child)
        review = hooks.invoke(status)["review"]
        self.assertEqual(review["initial"], 0)
        self.assertIn(first, review["findings"])
        self.assertEqual(len(review["findings"]), 2)
        context = hooks.strict_vote(INITIAL, REVIEWER, f"PASS\n{first}: checked CLI")
        for finding in review["findings"]:
            self.assertIn(finding, context)
        self.assertEqual(hooks.invoke(status)["review"]["initial"], 0)
