"""CLI and MCP must resume the same review after a confirmed clarification."""

import os
import re
import site
import subprocess
import sys
import unittest
from pathlib import Path

import test_gate_mcp
import test_hooks
from gate.contracts import canonical, decode
from timmy_gate import execute, run_status


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        hooks = test_gate_mcp.GateMcpTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp(transport="cli")
        hooks.bind_client()
        self.hooks = hooks
        self.requirements = [hooks.requirement]
        self.previous = hooks.run_id
        self.check(self.cli("begin", requirements=self.requirements))
        hooks.strict_vote("[review]", "timmy_reviewer", "CHANGES\nMissing check")
        hooks.strict_vote("[review]", "timmy_architect", "PASS")
        self.finding, = self.review()["findings"]
        question = "Keep the default JSON output?"
        self.assertEqual(self.cli("pause", requirement="C1", question=question)["status"], "PAUSED")
        hooks.confirm(hooks.send("Stop", last_assistant_message=question))
        self.assertTrue(hooks.store.read(self.previous)["pause_confirmed"])
        self.assertIn("continue_from=" + self.previous, self.submit("answer"))

    def submit(self, turn):
        hooks = self.hooks
        hooks.event["turn_id"] = turn
        context = hooks.send("UserPromptSubmit", prompt="Yes")["hookSpecificOutput"]["additionalContext"]
        hooks.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        return context

    def review(self):
        hooks = self.hooks
        return run_status(hooks.directory, hooks.root, hooks.run_id)["review"]

    def cli(self, action, **data):
        hooks = self.hooks
        command = ["timmy-gate", action, "--run", hooks.run_id]
        call = hooks.call(dict(command=" ".join(command)), "Bash")
        if action != "receipt":
            self.assertEqual(hooks.send("PreToolUse", **call), {})
        if action in ("freeze", "check"):
            # Only the runner is simulated. It must see the real snapshots.
            result = execute(hooks.directory, hooks.root, action, hooks.run_id, data)
            self.assertEqual(result["status"], "PASS")
            code = 0
        else:
            process = subprocess.run([sys.executable, "-B", Path(__file__).with_name("timmy_gate.py"), *command[1:]],
                                     cwd=hooks.root, input=canonical(data), capture_output=True,
                                     env=dict(os.environ, HOME=str(hooks.root.parent),
                                              PYTHONUSERBASE=site.getuserbase()))
            result = decode(process.stdout)
            code = process.returncode
            self.assertEqual(code, {"PASS": 0, "BLOCKED": 2, "PAUSED": 5}.get(result["status"]), result)
        if action != "receipt":
            hooks.send("PostToolUse", **call, tool_response={"exit_code": code})
        return result

    def check(self, registration):
        hooks = self.hooks
        self.assertFalse(registration["reuse_packet"])
        ticket = registration["ticket"]
        packet = dict(assignment=ticket, gaps=[], questions=[], cases=[hooks.case])
        args = dict(agent_type="timmy_tester", task_name="tester_" + ticket, fork_turns="none")
        call = hooks.call(args, "spawn_agent")
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        child = dict(agent_type="timmy_tester", agent_id=ticket, turn_id=ticket)
        hooks.client_event("launch", call=call["tool_use_id"], agent=ticket, parent_turn=hooks.event["turn_id"])
        hooks.send("SubagentStart", **child)
        hooks.send("PostToolUse", **call, tool_response=child)
        hooks.confirm(hooks.send("SubagentStop", **child, last_assistant_message=canonical(packet).decode()), child)
        self.cli("freeze", packet=packet, requirements=self.requirements)
        (hooks.root / "timmy_regressions.json").write_bytes(canonical(packet["cases"]))
        self.cli("check")

    def approve(self, message, *, request=2):
        hooks = self.hooks
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                context = hooks.strict_vote(phase, role, message)
                if request == 2:
                    self.assertIn(f"{self.finding}: Missing check", context)
                else:
                    self.assertNotIn("Missing check", context)
        stop = hooks.send("Stop")
        self.assertEqual(self.review()["completion"], "PENDING")
        hooks.client_event("stop", agent="same-thread", parent=True, request=request, turn=hooks.event["turn_id"],
                           marker=stop["systemMessage"].split()[1], continue_from=self.previous)

    def assert_receipt(self, status):
        before = self.cli("receipt")["status"]
        self.hooks.send("SessionEnd")
        self.assertEqual((before, self.cli("receipt")["status"]), (status, status))

    def test_missing_continuation_does_not_start_a_new_baseline(self):
        result = self.cli("begin", requirements=self.requirements)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("continue_from", result["reason"])
        self.assertNotIn("ticket", self.hooks.store.read(self.hooks.run_id))
        self.hooks.denied(self.hooks.review())
        self.assert_receipt("BLOCKED")

    def test_replacing_the_successor_cannot_confirm_the_interactive_answer(self):
        result = self.cli("begin", requirements=self.requirements, continue_from=self.previous)
        self.assertTrue(result["reuse_packet"])
        self.submit("unrelated")
        self.check(self.cli("begin", requirements=self.requirements))
        with self.assertRaisesRegex(ValueError, "продолжение"):
            self.approve("PASS", request=3)
        self.assert_receipt("BLOCKED")

    def test_continuation_keeps_original_objections_and_can_complete(self):
        wrong = self.cli("begin", requirements=self.requirements, continue_from="wrong")
        self.assertEqual(wrong["status"], "BLOCKED")
        result = self.cli("begin", requirements=self.requirements, continue_from=self.previous)
        self.assertTrue(result["reuse_packet"])
        context = self.hooks.send("SessionStart", source="compact")["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"timmy-gate status --run {self.hooks.run_id}", context)
        report = self.cli("status")
        self.assertEqual(report["next"], "freeze")
        self.assertIn("data", report)
        self.assertEqual(set(report["data"]), {"packet", "requirements", "covers"})
        self.assertEqual(report["data"]["covers"], {"C1": [self.hooks.case["case"]]})
        self.cli("freeze", **report["data"])
        self.assertEqual(self.cli("status")["next"], "check")
        self.cli("check")
        self.assertEqual(self.review()["findings"], [self.finding])
        self.approve(f"PASS\n{self.finding}: checked CLI")
        self.assert_receipt("PASS")

    def test_continuation_cannot_offer_a_packet_for_another_registration(self):
        registration = self.cli("begin", requirements=self.requirements, continue_from=self.previous)
        self.assertTrue(registration["reuse_packet"])
        hooks = self.hooks
        original = hooks.store.read(hooks.run_id)
        for field, value in (("packet_hash", "wrong"), ("ticket", "other"),
                             ("requirements", [dict(hooks.requirement, expect="other")])):
            with self.subTest(field=field):
                current = hooks.store.read(hooks.run_id)
                changed = hooks.store.update(hooks.run_id, current["revision"], {field: value})
                report = self.cli("status")
                hooks.store.update(hooks.run_id, changed["revision"], {field: original[field]})
                self.assertEqual(report["status"], "BLOCKED")
                self.assertNotIn("next", report)
                self.assertNotIn("data", report)
                self.assertIn("packet", report["reason"])


class ContinuationAdmissionTests(unittest.TestCase):
    def test_passing_checks_without_a_claim_cannot_admit_review(self):
        hooks = test_hooks.GateHookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        hooks.publish()
        hooks.write("PostToolUse")
        state = hooks.store.read(hooks.run_id)
        hooks.store.pause(hooks.run_id, state["revision"], "C1", "Which format?", state["baseline"])
        self.assertEqual(hooks.send("Stop", last_assistant_message="Which format?"), {})
        hooks.event["turn_id"] = "answer"
        hooks.run_id = hooks.submit()
        hooks.publish()
        hooks.write("PostToolUse")
        self.assertIn("continue_from", hooks.denied_launch("timmy_reviewer", "[review]"))
