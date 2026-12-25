"""MCP calls cross the actual hook and gate store. Only the model and runner are simulated."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gate.contracts import canonical, observation
from gate.store import Store
from gate_mcp import dispatch
from review_hook import handle_event
from test_gate_end_to_end import CASES, FIXTURE, REQUIREMENTS


class GateMcpTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name).resolve()
        self.root = base / "report"
        shutil.copytree(FIXTURE, self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.directory = base / "private"
        self.directory.mkdir(mode=0o700)
        self.store = Store(self.directory)
        self.case = dict(CASES[0], adapter="report", fixture="ids")
        self.requirement = dict(REQUIREMENTS[0], stage="now", proof="process")
        profile = dict(
            root=str(self.root), entry=".", language="go", image="sha256:" + "a" * 64,
            adapter="report", fixture="ids", allowed_args=[self.case["args"]],
            required_tests=[self.requirement["regression"]], transport="mcp",
            public_interface="report export --id 9",
        )
        path = self.directory / "profile.json"
        path.write_bytes(canonical(profile))
        path.chmod(0o600)
        self.event = dict(session_id="test", turn_id="parent", cwd=str(self.root))
        self.prompt = "Keep the default JSON output for the requested ID."
        context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
        self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        self.begin = dict(action="begin", run=self.run_id,
                          data=dict(request=self.prompt, requirements=[self.requirement]))
        self.sequence = 0
        self.tester = self.mock("gate.isolated_tester.generate", self.generate)
        self.mock("gate.runner.run", self.run_checks)

    def mock(self, name, implementation):
        replacement = patch(name, side_effect=implementation)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def generate(self, request):
        self.assertEqual(request["prompt"], self.prompt)
        self.assertEqual(request["public_interface"], "report export --id 9")
        self.assertNotIn(str(self.root), canonical(request).decode())
        return dict(assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])

    def run_checks(self, tree, profile, cases, **kwargs):
        self.assertNotEqual(tree, self.root)
        self.assertEqual(cases, [self.case])
        return [
            observation("build", "PASS", "built"),
            observation("tests", "PASS", {"discovered": [self.requirement["regression"]]}),
            observation(self.case["case"], "PASS", "matched JSON"),
        ]

    def send(self, name, **fields):
        return handle_event({**self.event, "hook_event_name": name, **fields}, self.directory)

    def call(self, tool_input, tool_name="mcp__timmy__gate"):
        self.sequence += 1
        return dict(tool_name=tool_name, tool_use_id=f"call-{self.sequence}", tool_input=tool_input)

    def denied(self, response):
        self.assertEqual(response["hookSpecificOutput"]["permissionDecision"], "deny")

    def invoke(self, arguments, *, complete=True):
        call = self.call(arguments)
        self.assertEqual(self.send("PreToolUse", **call), {})
        result = dispatch(self.directory, self.root, arguments)
        if complete:
            self.send("PostToolUse", **call, tool_response={"structuredContent": result})
        return result

    def review(self):
        args = dict(agent_type="timmy_reviewer", task_name="review_first", message="[review]",
                    fork_turns="none")
        return self.send("PreToolUse", **self.call(args, "spawn_agent"))

    def test_only_parent_can_authorize_the_exact_request(self):
        call = self.call(self.begin)
        for identity in (dict(turn_id="earlier"), dict(agent_id="peer", agent_type="worker")):
            self.denied(self.send("PreToolUse", **call, **identity))
        changed = dict(self.begin, data=dict(self.begin["data"], request="A different task"))
        self.denied(self.send("PreToolUse", **self.call(changed)))
        self.assertEqual(dispatch(self.directory, self.root, self.begin)["status"], "BLOCKED")
        self.assertEqual(self.send("PreToolUse", **call), {})
        self.assertEqual(dispatch(self.directory, self.root, changed)["status"], "BLOCKED")
        self.assertEqual(dispatch(self.directory, self.root, dict(self.begin, action="freeze"))["status"],
                         "BLOCKED")
        self.tester.assert_not_called()
        self.assertNotIn("ticket", self.store.read(self.run_id))

    def test_ambiguous_source_can_be_corrected_in_the_same_turn(self):
        second = dict(self.requirement, id="C2")
        invalid = dict(self.begin, data=dict(self.begin["data"], requirements=[self.requirement, second]))
        result = self.invoke(invalid)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("source", result["reason"])
        self.assertNotIn("ticket", self.store.read(self.run_id))
        self.tester.assert_not_called()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["cases"], [self.case])

    def test_unavailable_regression_can_be_corrected_before_registration(self):
        missing = dict(self.requirement, regression="TestMissing")
        invalid = dict(self.begin, data=dict(self.begin["data"], requirements=[missing]))
        result = self.invoke(invalid)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("regression", result["reason"])
        self.assertNotIn("ticket", self.store.read(self.run_id))
        self.tester.assert_not_called()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["cases"], [self.case])

    def test_single_pre_event_cannot_authorize_two_executions(self):
        call = self.call(self.begin)
        self.assertEqual(self.send("PreToolUse", **call), {})
        self.assertEqual(dispatch(self.directory, self.root, self.begin)["status"], "PASS")
        self.assertEqual(dispatch(self.directory, self.root, self.begin)["status"], "BLOCKED")

    def test_writes_require_frozen_independent_cases(self):
        edit = self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")
        shell = self.call({"command": "echo changed > main.go"}, "Bash")
        self.denied(self.send("PreToolUse", **edit))
        self.denied(self.send("PreToolUse", **shell))
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.tester.assert_called_once()
        self.denied(self.send("PreToolUse", **edit))
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "PASS")
        self.assertEqual(self.store.read(self.run_id)["frozen"]["packet"]["cases"], [self.case])
        self.denied(self.send("PreToolUse", **shell))
        self.assertEqual(self.send("PreToolUse", **edit), {})

    def test_repeated_begin_reuses_the_recorded_packet(self):
        first = self.invoke(self.begin)
        self.assertEqual(first["status"], "PASS")
        repeated = self.invoke(self.begin)
        self.assertEqual(repeated["status"], "PASS")
        self.assertEqual(repeated["ticket"], first["ticket"])
        self.tester.assert_called_once()

    def test_freeze_cannot_replace_the_testers_packet(self):
        result = self.invoke(self.begin)
        self.assertEqual(result["status"], "PASS")
        altered = dict(self.case, reason="Substitute another packet")
        packet = dict(assignment=result["ticket"], cases=[altered], gaps=[], questions=[])
        forged = dict(action="freeze", run=self.run_id, data={"packet": packet})
        self.assertEqual(self.invoke(forged)["status"], "BLOCKED")
        self.assertFalse(self.store.read(self.run_id).get("frozen"))

    def test_status_retries_tester_before_offering_freeze(self):
        status = dict(action="status", run=self.run_id)
        self.tester.side_effect = ValueError("isolated tester used a tool")
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.assertEqual(self.invoke(status)["next"], "begin")
        self.tester.side_effect = self.generate
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(status)["next"], "freeze")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "PASS")

    def test_wrong_expected_id_requires_a_fresh_packet(self):
        freeze = dict(action="freeze", run=self.run_id)
        original = self.case
        self.case = dict(original, expect={"exit": 0, "stdout": {"op": "json", "value": {"id": 7}}})
        initial = self.invoke(self.begin)
        self.assertEqual(initial["status"], "PASS")
        failed = observation(self.case["case"], "FAIL", {"observed": {"id": 9}})
        with patch("gate.runner.run", return_value=[observation("build", "PASS", "built"), failed]):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "begin")
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        self.case = original
        replacement = self.invoke(self.begin)
        self.assertNotEqual(replacement["ticket"], initial["ticket"])
        self.assertEqual(self.tester.call_count, 2)
        self.assertEqual(self.invoke(freeze)["cases"], [original])
        state = self.store.read(self.run_id)
        self.assertEqual(len(state["freeze_history"]), 2)
        self.assertTrue(state["replaced"][0]["reason"])

    def test_rejected_packet_does_not_depend_on_requirement_order(self):
        second = dict(self.requirement, id="C2", source="request#2")
        case = dict(self.case, case="second", source=second["source"])
        self.tester.side_effect = lambda request: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case, case]
        )
        results = [
            observation("build", "PASS", "built"),
            observation(self.case["case"], "BLOCKED", {"reason": "timeout"}),
            observation(case["case"], "FAIL", {"observed": {"id": 7}}),
        ]
        for requirements in ([self.requirement, second], [second, self.requirement]):
            with self.subTest(first=requirements[0]["id"]):
                context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
                run = re.search(r"Quality Gate R=(\w+)", context)[1]
                begin = dict(action="begin", run=run, data=dict(request=self.prompt, requirements=requirements))
                first = self.invoke(begin)
                with patch("gate.runner.run", return_value=results):
                    self.assertEqual(self.invoke(dict(action="freeze", run=run))["status"], "BLOCKED")
                self.assertEqual(self.invoke(dict(action="status", run=run))["next"], "begin")
                self.assertNotEqual(self.invoke(begin)["ticket"], first["ticket"])
                self.assertEqual(len(self.store.read(run)["replaced"]), 1)
        self.assertEqual(self.tester.call_count, 4)

    def test_cleanup_failure_does_not_hide_measured_disagreement(self):
        for outcome in ("PASS", "FAIL"):
            with self.subTest(outcome=outcome):
                self.run_id = re.search(
                    r"Quality Gate R=(\w+)",
                    self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"],
                )[1]
                begin = dict(self.begin, run=self.run_id)
                first = self.invoke(begin)
                results = [
                    observation("build", "PASS", "built"),
                    observation("tests", "PASS", {"passed": []}),
                    observation(self.case["case"], outcome, {"observed": {"id": 7}}),
                ]
                for row in results:
                    row.update(candidate_status=row["status"], status="BLOCKED", cleanup_error="Docker rm failed")
                with patch("gate.runner.run", return_value=results):
                    self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")
                state = self.store.read(self.run_id)
                self.assertFalse(state.get("frozen"))
                status = self.invoke(dict(action="status", run=self.run_id))
                self.assertEqual(status["next"], "begin" if outcome == "FAIL" else "freeze")
                self.assertEqual(self.invoke(begin)["ticket"] == first["ticket"], outcome == "PASS")

    def test_unavailable_baseline_keeps_the_packet_for_retry(self):
        freeze = dict(action="freeze", run=self.run_id)
        initial = self.invoke(self.begin)
        blocked = observation(self.case["case"], "BLOCKED", {"reason": "unavailable"})
        with patch("gate.runner.run", return_value=[observation("build", "PASS", "built"), blocked]):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "freeze")
        self.assertEqual(self.invoke(self.begin)["ticket"], initial["ticket"])
        self.assertEqual(self.tester.call_count, 1)
        self.assertEqual(self.invoke(freeze)["cases"], [self.case])

    def test_unapproved_tester_case_cannot_be_frozen(self):
        original = self.case
        self.case = dict(original, args=["export", "--id", "100"])
        result = self.invoke(self.begin)
        if result["status"] == "PASS":
            result = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(self.store.read(self.run_id).get("frozen"))
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))

    def submit_candidate(self):
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        frozen = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(frozen["status"], "PASS")
        edit = self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")
        self.assertEqual(self.send("PreToolUse", **edit), {})
        (self.root / "timmy_regressions.json").write_bytes(canonical(frozen["cases"]))
        self.send("PostToolUse", **edit)
        return dict(action="check", run=self.run_id)

    def test_author_can_save_the_exact_cases_from_freeze(self):
        self.case = dict(self.case, reason="Only the tester knows this justification.")
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        self.assertEqual(self.review(), {})

    def test_missing_post_prevents_admission_even_after_a_pass(self):
        result = self.invoke(self.submit_candidate(), complete=False)
        self.assertEqual(result["status"], "PASS")
        self.denied(self.review())
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_repeated_post_for_a_different_call_cannot_confirm_a_pass(self):
        arguments = self.submit_candidate()
        call = self.call(arguments)
        self.assertEqual(self.send("PreToolUse", **call), {})
        result = dispatch(self.directory, self.root, arguments)
        self.assertEqual(result["status"], "PASS")
        foreign = dict(call, tool_use_id="another-call", tool_response={"structuredContent": result})
        for _ in range(2):
            self.send("PostToolUse", **foreign)
        self.denied(self.review())
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_external_change_invalidates_the_pass(self):
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        (self.root / "main.go").write_text("package main\n")
        response = self.review()
        self.denied(response)
        self.assertIn("mcp__timmy__gate", response["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.send("Stop")["decision"], "block")


if __name__ == "__main__":
    unittest.main()
