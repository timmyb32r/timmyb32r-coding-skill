"""MCP calls cross the actual hook and gate store."""

from contextlib import contextmanager
from hashlib import sha256
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gate.contracts import canonical, decode, observation
from gate.isolated_tester import generate as generate_packet
from gate.persistence import receipt
from gate.project import python_module
from gate.runner import run as run_project
from gate.store import Store
from gate_mcp import dispatch
from review_hook import digest, handle_event, request_recheck
from test_gate_end_to_end import CASES, FIXTURE, REQUIREMENTS


class GateMcpTests(unittest.TestCase):
    def setUp(self, *, transport="mcp", managed=False):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name).resolve()
        self.root = base / "report"
        shutil.copytree(FIXTURE, self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.directory = base / ".cache/timmy-review"
        self.store = Store(self.directory)
        self.case = dict(CASES[0], adapter="report", fixture="ids")
        self.requirement = dict(REQUIREMENTS[0], stage="now", proof="process")
        profile = dict(
            root=str(self.root), entry=".", language="go", image="sha256:" + "a" * 64,
            adapter="report", fixture="ids", allowed_args=[self.case["args"]],
            required_tests=[self.requirement["regression"]], transport=transport,
            public_interface="report export --id 9",
        )
        path = self.directory / "profile.json"
        if managed:
            profile["managed"] = True
        path.write_bytes(canonical([profile]))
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

    def test_lost_client_binding_cannot_be_restored_mid_review(self):
        from gate.client import binding
        from gate.contracts import digest
        from review_hook import digest as session_key
        import time

        config = {"files": {}, "hooks": {}}
        path = self.directory / "installation.json"
        path.write_bytes(canonical(config))
        binding(self.directory, session_key("test")).write_bytes(canonical(
            dict(root=str(self.root), installation=digest(config), expires_monotonic=time.monotonic() + 60, hooks="verified")))
        path.write_bytes(canonical(dict(config, version=2)))
        self.denied(self.review())
        path.write_bytes(canonical(config))
        self.denied(self.review())

    def test_tester_cannot_publish_after_installation_changed(self):
        from gate.client import binding
        from gate.contracts import digest
        from review_hook import digest as session_key
        import time

        config = {"files": {}, "hooks": {}}
        path = self.directory / "installation.json"
        path.write_bytes(canonical(config))
        binding(self.directory, session_key("test")).write_bytes(canonical(
            dict(root=str(self.root), installation=digest(config), expires_monotonic=time.monotonic() + 60, hooks="verified")))
        def generate(request):
            path.write_bytes(canonical(dict(config, version=2)))
            return self.generate(request)

        self.tester.side_effect = generate
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.assertNotIn("packet_hash", self.store.read(self.run_id))
        path.write_bytes(canonical(config))
        self.denied(self.send("PreToolUse", **self.call(dict(action="freeze", run=self.run_id))))

    def test_server_uses_registered_run_root_not_its_working_directory(self):
        call = self.call(self.begin)
        self.assertEqual(self.send("PreToolUse", **call), {})
        result = dispatch(self.directory, self.directory.parent, self.begin)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(self.store.read(self.run_id)["root"], str(self.root))

    def test_managed_begin_uses_the_original_prompt_without_transcription(self):
        self.setUp(managed=True)
        with patch("gate.client.require_client", return_value="verified"):
            self.prompt = "Keep the default JSON output for the requested ID.\n\n  Include a final newline.\n"
            context = self.send("UserPromptSubmit", prompt=self.prompt, turn_id="new")["hookSpecificOutput"]
            run = re.search(r"Quality Gate R=(\w+)", context["additionalContext"])[1]
            self.event["turn_id"] = "new"
            args = dict(action="begin", run=run, data=dict(requirements=[self.requirement]))
            wrong = dict(args, data=dict(args["data"], request=self.prompt.strip()))
            self.denied(self.send("PreToolUse", **self.call(wrong)))
            self.assertEqual(self.invoke(args)["status"], "PASS")
            self.assertEqual(self.tester.call_args.args[0]["prompt"], self.prompt)

    def test_unmanaged_begin_requires_the_original_prompt(self):
        del self.begin["data"]["request"]
        self.denied(self.send("PreToolUse", **self.call(self.begin)))
        self.tester.assert_not_called()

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

    def test_misplaced_bugfix_can_be_corrected_without_changing_the_request(self):
        invalid = dict(self.begin, data=dict(self.begin["data"], bugfix=True))
        result = self.invoke(invalid)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("data.requirements", result["reason"])
        self.assertNotIn("ticket", self.store.read(self.run_id))
        self.tester.assert_not_called()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")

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
        self.assertIn(self.requirement["regression"], result["reason"])
        self.assertIn("contract.required_tests", result["reason"])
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

    def test_duplicate_post_after_recovery_preserves_the_next_call(self):
        original = self.call(self.begin)
        self.assertEqual(self.send("PreToolUse", **original), {})
        result = dispatch(self.directory, self.root, self.begin)
        post = dict(original, tool_response={"structuredContent": result})
        self.send("PostToolUse", **post)
        self.denied(self.send("PreToolUse", **original))
        freeze = self.call(dict(action="freeze", run=self.run_id))
        self.assertEqual(self.send("PreToolUse", **freeze), {})
        self.send("PostToolUse", **post)
        frozen = dispatch(self.directory, self.root, freeze["tool_input"])
        self.assertEqual(frozen["status"], "PASS")
        self.send("PostToolUse", **freeze, tool_response={"structuredContent": frozen})
        self.tester.assert_called_once()

    def test_repeated_begin_reuses_the_recorded_packet(self):
        first = self.invoke(self.begin)
        self.assertEqual(first["status"], "PASS")
        repeated = self.invoke(self.begin)
        self.assertEqual(repeated["status"], "PASS")
        self.assertEqual(repeated["ticket"], first["ticket"])
        self.tester.assert_called_once()

    def project_prompt(self, *, name="test_price.Price.test_total", prompt="Include a tax of 2 in the total.",
                       entry="price.py"):
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile.update(language="python", adapter="project", fixture="project", entry=entry,
                       public_interface=f"{python_module(entry)}.total(amount: int) -> int", allowed_args=[],
                       required_tests=[name])
        path.write_bytes(canonical([profile]))
        self.event.update(session_id="project", turn_id="first")
        self.prompt = prompt
        context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
        self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        self.requirement = dict(self.requirement, kind="add", when="amount is 7", expect="9", regression=name)
        self.begin = dict(action="begin", run=self.run_id,
                          data=dict(request=self.prompt, requirements=[self.requirement]))
        self.case = dict(self.case, adapter="project", fixture="project", args=["import price\nprint(price.total(7))"],
                         expect={"exit": 0, "stdout": {"op": "json", "value": 9}})

    def test_project_check_can_finish_a_slow_read_without_extending_the_hook_budget(self):
        from gate import snapshot
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        self.price_baseline()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id, data={"save_cases": True}))["status"],
                         "PASS")
        with self.project_edit():
            (self.root / "price.py").write_text("def total(amount): return amount + 2\n")
            (self.root / "test_price.py").write_text("""import unittest, price
class Price(unittest.TestCase):
    def test_total(self):
        self.assertEqual(price.total(7), 9)
""")
        self.mock("gate.runner.run", lambda *args, **kwargs: [
            observation("build", "PASS", "built"),
            observation("tests", "PASS", {"discovered": ["test_smoke.Smoke.test_import",
                                                           self.requirement["regression"]]}),
            observation(self.case["case"], "PASS", "matched"),
        ])
        request = dict(action="check", run=self.run_id)
        read = snapshot._read_tree
        duration = 2

        def delayed(*args, **kwargs):
            snapshot._remaining(args[1] - duration)
            return read(*args, **kwargs)

        with patch.object(snapshot, "_read_tree", side_effect=delayed):
            result = self.invoke(request)
            self.assertEqual(result["status"], "PASS", result)
            with self.assertRaisesRegex(ValueError, "snapshot time budget exceeded"):
                snapshot.copy_digest(Path(result["candidate_path"]))
            duration = 8
            failed = self.invoke(request)
            self.assertEqual(failed["status"], "BLOCKED")
            self.assertIn("snapshot time budget exceeded", failed["reason"])
        self.assertEqual(self.store.read(self.run_id)["attempt"], 1)

    def test_preview_runs_draft_tests_without_authorizing_review_or_pinning_the_fixture(self):
        self.project_prompt()
        original = self.root / "test_smoke.py"
        original.write_text("original")
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        self.price_baseline()
        preview = dict(action="preview", run=self.run_id)
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(preview)["status"], "BLOCKED")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id, data={"save_cases": True}))["status"],
                         "PASS")
        fixture = self.root / "test_price.py"
        with self.project_edit():
            fixture.write_text("draft")

        def run(tree, profile, cases, **kwargs):
            self.assertNotEqual(tree, self.root)
            self.assertEqual(cases, [])
            result = "FAIL" if (tree / fixture.name).read_text() == "draft" else "PASS"
            return [observation("build", "PASS", "built"),
                    observation("tests", result, {"discovered": [self.requirement["regression"]]})]

        with patch("gate.runner.run", side_effect=run):
            with self.project_edit():
                original.write_text("changed")
            self.assertEqual(self.invoke(preview)["status"], "BLOCKED")
            with self.project_edit():
                original.write_text("original")
            self.assertEqual(self.invoke(preview)["status"], "FAIL")
            with self.project_edit():
                fixture.write_text("corrected")
            self.assertEqual(self.invoke(preview)["status"], "PASS")

        def changed_during_preview(tree, profile, cases, **kwargs):
            fixture.write_text("changed during execution")
            return run(tree, profile, cases, **kwargs)

        with patch("gate.runner.run", side_effect=changed_during_preview):
            self.assertEqual(self.invoke(preview)["status"], "STALE")
        with self.project_edit():
            fixture.write_text("corrected")
        state = self.store.read(self.run_id)
        self.assertEqual(state["attempt"], 0)
        self.assertIsNone(state["result"])
        self.assertFalse(state.get("protected_files"))
        self.denied(self.review())
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "check")
        self.invoke(dict(action="check", run=self.run_id))
        self.assertEqual(self.store.read(self.run_id)["attempt"], 1)
        self.assertEqual(self.invoke(preview)["status"], "BLOCKED")

    def test_preview_detects_unconfirmed_declarations_before_pinning_a_test(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        self.mock("gate.runner.run", lambda *args, **kwargs: [
            observation("build", "PASS", "built"),
            observation("tests", "PASS", {"discovered": ["test_smoke.Smoke.test_import"]}),
            observation(self.case["case"], "FAIL", {"missing_symbols": ["total"]}),
        ])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        frozen = self.invoke(dict(action="freeze", run=self.run_id, data={"save_cases": True}))
        name = self.requirement["regression"]
        confirmed, = frozen["confirmed_declarations"][name]
        preview = dict(action="preview", run=self.run_id)
        fixture = self.root / "test_price.py"

        def run(tree, profile, cases, *, baseline, regressions=()):
            self.assertEqual(cases, [])
            symbols = (tree / fixture.name).read_text().split()
            replay = observation("tests", "FAIL", {"failed": [name], "missing_declarations": {name: symbols}})
            return [observation("build", "PASS", "built"),
                    observation("tests", "PASS", {"discovered": [name], "baseline_regression": replay})]

        with patch("gate.runner.run", side_effect=run) as runner:
            with self.project_edit():
                fixture.write_text(f"{confirmed} helper")
            draft = self.invoke(preview)
            self.assertEqual(draft["status"], "BLOCKED")
            self.assertEqual(draft["results"][1]["evidence"]["unconfirmed_declarations"], {name: ["helper"]})
            self.assertEqual(runner.call_args.kwargs["regressions"], [name])
            with self.project_edit():
                fixture.write_text(confirmed)
            self.assertEqual(self.invoke(preview)["status"], "PASS")
        state = self.store.read(self.run_id)
        self.assertEqual(state["attempt"], 0)
        self.assertFalse(state.get("protected_files"))
        self.denied(self.review())

    def test_freeze_saves_only_approved_project_cases_before_editing(self):
        self.project_prompt()
        bank = self.root / "timmy_regressions.json"
        previous = dict(self.case, case="previous-tax", expect={"exit": 0, "stdout": {"op": "json", "value": 8}})
        neighbor = dict(self.case, case="zero", args=["import price\nprint(price.total(0))"])
        bank.write_bytes(canonical([previous, neighbor]))
        self.requirement.update(kind="change", basis=self.prompt, replaces=[sha256(canonical(previous)).hexdigest()])
        original = self.case
        self.case = dict(original, case="previous-1")
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        first = self.invoke(self.begin)
        self.assertEqual(first["status"], "PASS")
        self.assertEqual(dispatch(self.directory, self.root, freeze)["status"], "BLOCKED")
        self.assertEqual(decode(bank.read_bytes()), [previous, neighbor])
        self.assertEqual(self.invoke(dict(freeze, data={"save_cases": True, "path": "other"}))["status"], "BLOCKED")
        self.assertEqual(decode(bank.read_bytes()), [previous, neighbor])
        self.price_baseline()
        conflict = self.invoke(freeze)
        self.assertEqual(conflict["status"], "BLOCKED", conflict)
        self.assertIn("previous-1", conflict["reason"])
        self.assertEqual(decode(bank.read_bytes()), [previous, neighbor])
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "begin")
        self.case = original
        second = self.invoke(self.begin)
        self.assertEqual(second["status"], "PASS", second)
        self.assertNotEqual(first["ticket"], second["ticket"])
        self.assertIn("previous-1", self.tester.call_args.args[0]["clarification"]["rejected_case_reason"])
        result = self.invoke(freeze)
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["saved_cases"], bank.name)
        self.assertEqual(decode(bank.read_bytes()), [neighbor, self.case])
        self.assertEqual(self.store.read(self.run_id)["frozen"]["packet"]["cases"], [self.case])
        self.assertEqual(self.invoke(freeze)["status"], "STALE")
        self.assertEqual(decode(bank.read_bytes()), [neighbor, self.case])
        self.assertEqual(self.tester.call_count, 2)

        baseline = self.store.read(self.run_id)["frozen"]["baseline_results"]
        replay = observation("previous-1", "PASS", "matched")
        candidate = [
            observation("build", "PASS", "built"),
            observation("tests", "PASS", {"discovered": ["test_smoke.Smoke.test_import", self.requirement["regression"]]}),
            observation(self.case["case"], "PASS", "matched"), replay,
        ]
        with patch("gate.runner.run", side_effect=[candidate, [*baseline, replay]]) as run:
            checked = self.invoke(dict(action="check", run=self.run_id))
        self.assertEqual(checked["status"], "PASS", checked)
        self.assertEqual(run.call_args_list[0].args[2], [self.case, dict(neighbor, case="previous-1")])

    def test_retry_after_bank_write_failure_keeps_edits_blocked(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        bank = self.root / "timmy_regressions.json"
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.price_baseline()
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "PASS")
        with patch("timmy_gate.os.replace", side_effect=OSError("bank unavailable")):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertFalse(bank.exists())
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "freeze")
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.assertEqual(decode(bank.read_bytes()), [self.case])
        self.assertEqual(self.send("PreToolUse", **self.call({}, "apply_patch")), {})
        self.tester.assert_called_once()

    def test_retry_after_database_failure_only_publishes_the_approved_tree(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        bank = self.root / "timmy_regressions.json"
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.price_baseline()
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "PASS")
        update = Store.update

        def fail_final(store, run, revision, changes):
            if changes.get("frozen"):
                raise OSError("database unavailable")
            return update(store, run, revision, changes)

        with patch.object(Store, "update", fail_final):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertEqual(decode(bank.read_bytes()), [self.case])
        status = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(status["next"], "freeze")
        self.assertEqual(status["data"], {"save_cases": True})
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "STALE")
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        extra = self.root / "unrelated.py"
        extra.write_text("changed")
        self.assertEqual(self.invoke(freeze)["status"], "STALE")
        extra.unlink()
        baseline = Path(self.store.read(self.run_id)["base_path"]) / "extra.py"
        baseline.write_text("changed")
        self.assertEqual(self.invoke(freeze)["status"], "STALE")
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        baseline.unlink()
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.assertEqual(decode(bank.read_bytes()), [self.case])
        self.assertEqual(self.send("PreToolUse", **self.call({}, "apply_patch")), {})
        self.tester.assert_called_once()

    def test_freeze_does_not_save_unverified_cases_or_overwrite_a_changed_bank(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        bank = self.root / "timmy_regressions.json"
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        with patch("gate.runner.run", return_value=[
            observation("build", "BLOCKED", {"reason": "unavailable"}),
            observation("tests", "BLOCKED", {"reason": "unavailable"}),
            observation(self.case["case"], "BLOCKED", {"reason": "unavailable"}),
        ]):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertFalse(bank.exists())
        self.price_baseline()
        bank.write_bytes(b"[]")
        self.assertEqual(self.invoke(freeze)["status"], "STALE")
        self.assertEqual(bank.read_bytes(), b"[]")

    def test_project_tester_records_each_attempt_and_reuses_the_admitted_packet(self):
        self.project_prompt()
        query = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(query["contract"]["entry"], "price.py")
        self.tester.side_effect = generate_packet
        usage = {"input_tokens": 120, "output_tokens": 51}

        def fake_cli(home, binary, prompt, **kwargs):
            inputs = decode(prompt.splitlines()[-1])
            self.assertEqual(inputs["language"], "python")
            self.assertEqual(inputs["entry"], "price.py")
            self.assertNotIn(str(self.root), prompt.decode())
            valid = dict(assignment=inputs["assignment"], gaps=[], questions=[], cases=[self.case])
            packet = dict(valid, gaps=["unresolved"]) if self.tester.call_count == 1 else valid
            message = {"type": "agent_message", "text": canonical(packet).decode()}
            events = [{"type": "thread.started"}, {"type": "turn.started"},
                      {"type": "item.completed", "item": message}, {"type": "turn.completed", "usage": usage}]
            return b"\n".join(map(canonical, events))

        with patch.dict(os.environ, {"TIMMY_TESTER_CODEX": "/usr/bin/true"}), \
                patch("gate.isolated_tester._run", side_effect=fake_cli):
            self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
            self.assertEqual(self.invoke(self.begin)["status"], "PASS")
            self.assertTrue(self.invoke(self.begin)["reuse_packet"])
        path = self.directory / "tester" / f"{self.run_id}.json"
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        attempts = decode(path.read_bytes())["attempts"]
        self.assertEqual([attempt["status"] for attempt in attempts], ["BLOCKED", "PASS"])
        self.assertEqual([attempt["usage"] for attempt in attempts], [usage, usage])
        self.assertEqual(attempts[1]["packet"], self.store.read(self.run_id)["tester_packet"])
        self.assertEqual(attempts[1]["packet_hash"], self.store.read(self.run_id)["packet_hash"])
        self.assertEqual(attempts[1]["inputs"], decode(attempts[1]["prompt"].splitlines()[-1]))
        self.send("SessionEnd")
        self.assertEqual(decode(path.read_bytes())["attempts"], attempts)

    def price_baseline(self):
        self.mock("gate.runner.run", lambda *args, **kwargs: [
            observation("build", "PASS", "built"),
            observation("tests", "PASS", {"discovered": ["test_smoke.Smoke.test_import"]}),
            observation(self.case["case"], "FAIL", {"observed": {"exit": 0, "stdout_sha256": digest("7")}}),
        ])

    def test_status_supplies_keys_to_replace_only_the_changed_case(self):
        self.project_prompt()
        bank = self.root / "timmy_regressions.json"
        previous = dict(self.case, case="previous-tax", expect={"exit": 0, "stdout": {"op": "json", "value": 8}})
        neighbor = dict(self.case, case="zero", args=["import price\nprint(price.total(0))"],
                        expect={"exit": 0, "stdout": {"op": "json", "value": 0}})
        bank.write_bytes(canonical([previous, neighbor]))
        status = dict(action="status", run=self.run_id)
        history = self.invoke(status)["contract"]["previous_cases"]
        self.assertEqual([item["case"] for item in history], ["previous-tax", "zero"])
        self.assertEqual(history[0]["expect"], previous["expect"])
        self.assertEqual(history[0]["source"], previous["source"])
        self.assertEqual(history[0]["reason"], previous["reason"])
        self.assertEqual(history[0]["key"], sha256(canonical(previous)).hexdigest())
        self.assertEqual(history[1]["key"], sha256(canonical(neighbor)).hexdigest())
        self.tester.assert_not_called()
        self.requirement.update(kind="change", basis=self.prompt, replaces=[history[0]["key"]])
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        self.price_baseline()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertNotIn("previous_cases", self.invoke(status)["contract"])
        frozen = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(frozen["status"], "PASS")
        with self.project_edit():
            bank.write_bytes(canonical(frozen["cases"]))
        check = dict(action="check", run=self.run_id)
        self.assertIn("missing permanent cases", self.invoke(check)["reason"])
        with self.project_edit():
            bank.write_bytes(canonical([neighbor, *frozen["cases"]]))
        name = self.requirement["regression"]
        baseline_results = self.store.read(self.run_id)["frozen"]["baseline_results"]

        def run(tree, profile, cases, *, baseline=None, regressions=()):
            if baseline is None:
                return [*baseline_results, observation("previous-1", "PASS", "matched")]
            self.assertEqual(regressions, [name])
            self.assertEqual(cases, [self.case, dict(neighbor, case="previous-1")])
            return [
                observation("build", "PASS", "built"),
                observation("tests", "PASS", {"discovered": ["test_smoke.Smoke.test_import", name]}),
                observation(self.case["case"], "PASS", "matched"),
                observation("previous-1", "FAIL", "zero changed"),
            ]

        self.mock("gate.runner.run", run)
        result = self.invoke(check)
        self.assertEqual(result["historical"], ["previous-1"], result)
        self.assertEqual(result["status"], "FAIL", result)

    def test_status_rejects_a_bank_outside_the_project_snapshot(self):
        self.project_prompt()
        outside = self.root.parent / "other.json"
        outside.write_bytes(canonical([self.case]))
        (self.root / "timmy_regressions.json").symlink_to(outside)
        result = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(result["status"], "BLOCKED")
        self.assertNotIn("contract", result)

    def test_status_rejects_a_changed_bank_after_baseline_binding(self):
        self.project_prompt()
        bank = self.root / "timmy_regressions.json"
        bank.write_bytes(canonical([self.case]))
        invalid = dict(self.begin, data=dict(self.begin["data"], requirements=[]))
        self.assertEqual(self.invoke(invalid)["status"], "BLOCKED")
        status = dict(action="status", run=self.run_id)
        self.assertIn("previous_cases", self.invoke(status)["contract"])
        bank.write_bytes(canonical([dict(self.case, case="changed")]))
        result = self.invoke(status)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertNotIn("contract", result)

    def test_oversized_project_packet_retries_only_with_size_feedback(self):
        self.project_prompt()
        self.begin["data"]["interface"] = "price.total(amount: int) -> int"
        oversized = dict(assignment="0" * 32, cases=[self.case], questions=[], gaps=["неясно" * 1500])
        size = len(canonical(oversized))
        feedback = {"packet_bytes": size, "max_packet_bytes": 16 * 1024}

        def generate(request, *, record):
            if self.tester.call_count == 1:
                return dict(oversized, assignment=request["assignment"])
            self.assertEqual(request, {**first_request, "clarification": feedback})
            return dict(assignment=request["assignment"], cases=[self.case], questions=[], gaps=[])

        self.tester.side_effect = generate
        blocked = self.invoke(self.begin)
        self.assertEqual(blocked["status"], "BLOCKED")
        self.assertIn("begin", blocked["reason"])
        self.assertNotIn("неясно", str(blocked))
        first_request = self.tester.call_args.args[0]
        status = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(status["next"], "begin")
        self.assertEqual({key: status[key] for key in feedback}, feedback)
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        changed = dict(self.begin["data"], requirements=[dict(self.requirement, expect="8")])
        self.assertEqual(self.invoke(dict(self.begin, data=changed))["status"], "BLOCKED")
        self.tester.assert_called_once()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.store.read(self.run_id)["requirements"], [self.requirement])
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        self.price_baseline()
        frozen = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(frozen["status"], "PASS")
        self.assertEqual(frozen["cases"], [self.case])

    def test_oversized_packets_stop_after_two_rejections(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=["я" * 8192], questions=[])
        for _ in range(3):
            result = self.invoke(self.begin)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertGreater(result["packet_bytes"], 16384)
        self.assertEqual(self.tester.call_count, 2)
        self.assertNotIn("packet_hash", self.store.read(self.run_id))

    def test_wrong_assignment_cannot_supply_size_feedback(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment="wrong", cases=[self.case], questions=[], gaps=["x" * 16384])
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        state = self.store.read(self.run_id)
        self.assertNotIn("clarification", state)
        self.assertNotIn("packet_hash", state)

    def test_project_bug_uses_the_independent_observation_without_guessing_a_case_id(self):
        self.project_prompt()
        self.requirement.update(kind="keep", bugfix=True)
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        freeze = dict(action="freeze", run=self.run_id)
        observed = {"exit": 0, "stdout_sha256": digest("7")}
        baseline = [
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
            observation(self.case["case"], "PASS", {"observed": observed}),
        ]
        with patch("gate.runner.run", return_value=baseline):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertFalse(self.store.read(self.run_id).get("frozen"))
        self.case = dict(self.case, case="second-probe")
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.price_baseline()
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        frozen = self.store.read(self.run_id)["frozen"]
        self.assertEqual(frozen["covers"][self.requirement["id"]], [self.case["case"]])
        self.assertEqual(frozen["baseline_results"][-1]["evidence"]["observed"], observed)
        self.assertEqual(frozen["baseline_results"][-1]["status"], "FAIL")

    def test_project_bug_cannot_be_proved_by_an_uncompiled_independent_client(self):
        self.project_prompt()
        self.requirement.update(kind="keep", bugfix=True)
        self.begin["data"]["interface"] = "price.total(amount: int) -> int"
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        original = self.invoke(self.begin)
        freeze = dict(action="freeze", run=self.run_id)
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
            observation(self.case["case"], "FAIL", {"missing_symbols": ["Total"]}),
        ]):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertFalse(self.store.read(self.run_id).get("frozen"))
        self.denied(self.send("PreToolUse", **self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")))
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "begin")
        self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        changed = dict(self.begin["data"], interface="price.total(amount: str) -> int")
        self.assertEqual(self.invoke(dict(self.begin, data=changed))["status"], "BLOCKED")
        self.tester.assert_called_once()
        self.case = dict(self.case, case="reproduce")
        replacement = self.invoke(self.begin)
        self.assertNotEqual(replacement["ticket"], original["ticket"])
        rejected, = self.tester.call_args.args[0]["clarification"]["rejected_cases"]
        self.assertEqual(rejected["missing_symbols"], ["Total"])
        self.assertTrue(self.invoke(self.begin)["reuse_packet"])
        self.assertEqual(self.tester.call_count, 2)
        self.price_baseline()
        self.assertEqual(self.invoke(freeze)["status"], "PASS")

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_PYTHON_IMAGE"), "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_project_bug_rejects_bad_python_calls_before_saving_cases(self):
        self.mock("gate.runner.run", run_project)
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile["image"] = os.environ["TIMMY_GATE_PYTHON_IMAGE"]
        path.write_bytes(canonical([profile]))
        (self.root / "route").mkdir()
        (self.root / "route/price.py").write_text(
            "import json\ndef total(amount, /):\n    if amount == 7: return amount + 2\n    return json.loads(amount)\n")
        (self.root / "test_price.py").write_text("import unittest\nclass Price(unittest.TestCase):\n    def test_total(self): pass\n")
        self.project_prompt(entry="route/price.py")
        self.begin["data"]["interface"] = "route.price.total(amount, /) -> int"
        self.requirement.update(kind="keep", bugfix=True, when="amount is 7 or 8", expect="amount plus 2")
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        bank = self.root / "timmy_regressions.json"
        valid = dict(self.case, args=["from route import price\nprint(price.total(8))"],
                     expect={"exit": 0, "stdout": {"op": "json", "value": 10}})
        for source in ("from route.price import calculate_fee\nprint(calculate_fee(7))",
                       "import route.price as price\nprint(price.totla(7))",
                       "from route import price\nprint(price.totla(7))",
                       "def call():\n    import route.price as price\n    return price.totla(7)\nprint(call())",
                       "from route.price import total\nprint(totla(7))",
                       "from route import price\nprint(price.total(amount=7))",
                       "import json\nfrom route import price\nprint(price.total(json.loads(7)))",
                       "import json\nfrom route import price\nprint(json.loads(price.total(7)))",
                       "from route import price\nreturn price.total(7)",
                       "from route import price\nprint(price.total(7, 0))"):
            self.case = dict(self.case, args=[source])
            self.assertEqual(self.invoke(self.begin)["status"], "PASS")
            result = self.invoke(freeze)
            self.assertEqual(result["status"], "BLOCKED", result)
            self.assertFalse(bank.exists())
            self.assertFalse(self.store.read(self.run_id).get("frozen"))
            self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
            self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "begin")
        self.case = valid
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        rejected, = self.tester.call_args.args[0]["clarification"]["rejected_cases"]
        self.assertTrue(rejected["client_call_error"])
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.assertEqual(decode(bank.read_bytes()), [valid])
        failure = self.store.read(self.run_id)["frozen"]["baseline_results"][-1]
        self.assertEqual(failure["status"], "FAIL")
        self.assertNotIn("client_call_error", failure["evidence"])

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_PYTHON_IMAGE"), "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_project_add_rejects_an_unbound_python_name(self):
        self.check_unbound_python_name("add")

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_PYTHON_IMAGE"), "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_project_change_rejects_an_unbound_python_name(self):
        self.check_unbound_python_name("change")

    def check_unbound_python_name(self, kind):
        self.mock("gate.runner.run", run_project)
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile["image"] = os.environ["TIMMY_GATE_PYTHON_IMAGE"]
        path.write_bytes(canonical([profile]))
        (self.root / "price.py").write_text("def total(amount): return amount\n")
        (self.root / "test_price.py").write_text("import unittest\nclass Price(unittest.TestCase):\n    def test_total(self): pass\n")
        bank = self.root / "timmy_regressions.json"
        if kind == "add":
            self.project_prompt(prompt="Add discount(amount) to subtract 2.")
            self.requirement.update(when="amount is 8", expect="6")
            valid = dict(self.case, args=["import price\nprint(price.discount(8))"],
                         expect={"exit": 0, "stdout": {"op": "json", "value": 6}})
            bad = "import price\nprint(discount(8))"
        else:
            self.project_prompt()
            previous = dict(self.case, case="old", expect={"exit": 0, "stdout": {"op": "json", "value": 7}})
            bank.write_bytes(canonical([previous]))
            self.requirement.update(kind="change", basis=self.prompt, replaces=[sha256(canonical(previous)).hexdigest()])
            valid = self.case
            bad = "from price import total\nprint(totla(7))"
        self.case = dict(valid, args=[bad])
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        first = self.invoke(self.begin)
        self.assertEqual(first["status"], "PASS", first)
        result = self.invoke(freeze)
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertFalse(self.store.read(self.run_id).get("frozen"))
        if kind == "add":
            self.assertFalse(bank.exists())
        else:
            self.assertEqual(decode(bank.read_bytes()), [previous])
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "begin")
        self.case = valid
        second = self.invoke(self.begin)
        self.assertNotEqual(second["ticket"], first["ticket"])
        rejected, = self.tester.call_args.args[0]["clarification"]["rejected_cases"]
        self.assertTrue(rejected["client_call_error"])
        self.assertEqual(rejected["observed"]["error"], "NameError")
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.assertEqual(decode(bank.read_bytes()), [valid])

    def test_project_bug_replay_detects_a_client_error(self):
        self.project_prompt()
        self.requirement.update(kind="keep", bugfix=True)
        previous = dict(self.case, case="zero", args=["import price\nprint(price.total(0))"])
        (self.root / "timmy_regressions.json").write_bytes(canonical([previous]))
        self.case = dict(self.case, args=["import price\nprint(price.total(7) + 1)"])
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        observed = {"exit": 1, "stdout_sha256": sha256(b"").hexdigest()}

        def run(tree, profile, cases, *, baseline=None, regressions=()):
            rows = [observation("build", "PASS", "built"),
                    observation("tests", "PASS", {"discovered": [self.requirement["regression"]]})]
            for case in cases:
                if baseline is not None or case != self.case:
                    rows.append(observation(case["case"], "PASS", "matched"))
                else:
                    evidence = {"observed": observed}
                    if len(cases) > 1:
                        evidence["client_call_error"] = True
                    rows.append(observation(case["case"], "FAIL", evidence))
            return rows

        self.mock("gate.runner.run", run)
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        result = self.invoke(dict(action="check", run=self.run_id))
        self.assertEqual(result["status"], "BLOCKED", result)
        first = self.store.read(self.run_id)["frozen"]["baseline_results"][-1]
        self.assertEqual(result["baseline_results"][2]["first_observation"], first)
        self.assertTrue(result["results"][2]["baseline_conflict"])
        self.assertEqual(result["results"][2]["candidate_status"], "PASS")

    def test_project_bug_retries_a_mismatched_observation_without_changing_the_claim(self):
        self.project_prompt()
        failure = {"case": self.case["case"], "observed": {"exit": 1}}
        self.requirement.update(kind="keep", bugfix=True, failure=failure)
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        freeze = dict(action="freeze", run=self.run_id)
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
            observation(self.case["case"], "FAIL", {"observed": {"exit": 2}}),
        ]):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertEqual(self.invoke(dict(action="status", run=self.run_id))["next"], "begin")
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        inputs = self.tester.call_args.args[0]
        self.assertEqual(inputs["requirements"][0]["failure"], failure)
        rejected, = inputs["clarification"]["rejected_cases"]
        self.assertEqual(rejected["observed"], {"exit": 2})

    def test_project_blocked_client_distinguishes_invalid_import_from_infrastructure(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        freeze = dict(action="freeze", run=self.run_id)
        status = dict(action="status", run=self.run_id)
        initial = self.invoke(self.begin)
        for reason, next_step in (("Docker unavailable", "freeze"),
                                  ("client does not import the project package", "begin")):
            with self.subTest(reason=reason), patch("gate.runner.run", return_value=[
                observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
                observation(self.case["case"], "BLOCKED", {"reason": reason}),
            ]):
                result = self.invoke(freeze)
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn(self.case["case"], result["reason"])
                self.assertIn(reason, result["reason"])
                self.assertEqual(self.invoke(status)["next"], next_step)
        self.assertNotEqual(self.invoke(self.begin)["ticket"], initial["ticket"])
        rejected, = self.tester.call_args.args[0]["clarification"]["rejected_cases"]
        self.assertEqual(rejected["reason"], "client does not import the project package")
        self.assertEqual(self.tester.call_count, 2)

    def go_project_prompt(self):
        self.project_prompt(name="example.org/rates:TestTotal")
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile.update(language="go", entry=".", public_interface="example.org/rates.Total(value int) int")
        path.write_bytes(canonical([profile]))
        self.event.update(session_id="go-project", turn_id="first")
        context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
        self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        self.begin["run"] = self.run_id

    def setup_go_rates_project(self):
        for path in self.root.glob("*.go"):
            path.unlink()
        (self.root / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
        source = self.root / "price.go"
        source.write_text("package rates\n")
        (self.root / "smoke_test.go").write_text('package rates\nimport "testing"\nfunc TestSmoke(t *testing.T) {}\n')
        profile_path = self.directory / "profile.json"
        profile, = decode(profile_path.read_bytes())
        profile["image"] = os.environ["TIMMY_GATE_GO_IMAGE"]
        profile_path.write_bytes(canonical([profile]))
        self.go_project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.mock("gate.runner.run", run_project)
        return source

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_GO_IMAGE"), "requires TIMMY_GATE_GO_IMAGE")
    def test_go_review_can_add_a_test_for_another_new_api_after_regression_proof(self):
        source = self.setup_go_rates_project()
        self.case["args"] = ["""package main
import ("fmt"; "example.org/rates")
func main() { fmt.Print(rates.Total(7)) }
"""]
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        initial = self.invoke(freeze)
        self.assertEqual(initial["status"], "PASS", initial)
        check = dict(action="check", run=self.run_id)
        regression = self.root / "total_test.go"
        with self.project_edit():
            source.write_text("package rates\nfunc Total(n int) int { return n + 2 }\n")
            regression.write_text("""package rates
import "testing"
func TestTotal(t *testing.T) { if Total(7) != 9 { t.Fatal("wrong total") } }
""")
        first = self.invoke(check)
        self.assertEqual(first["status"], "PASS", first)
        preview = dict(action="preview", run=self.run_id)
        before = self.store.read(self.run_id)
        with self.project_edit():
            source.write_text(source.read_text() + "func Quote() int { return 0 }\n")
            (self.root / "quote_test.go").write_text("""package rates
import "testing"
func TestQuote(t *testing.T) { if Quote() != 9 { t.Fatal("wrong quote") } }
""")
        draft = self.invoke(preview)
        self.assertEqual(draft["status"], "FAIL", draft)
        self.assertEqual(draft["scope"], "packages")
        self.assertIn("example.org/rates:TestQuote", draft["results"][1]["evidence"]["failures"])
        self.assertEqual(self.store.read(self.run_id), before)
        failed = self.invoke(check)
        self.assertEqual(failed["status"], "FAIL", failed)
        with self.project_edit():
            source.write_text(source.read_text().replace("return 0", "return Total(7)"))
        before = self.store.read(self.run_id)
        draft = self.invoke(preview)
        self.assertEqual(draft["status"], "PASS", draft)
        self.assertEqual(self.store.read(self.run_id), before)
        self.assertEqual(draft["results"][1]["evidence"]["baseline_regression"]["evidence"]["failed"],
                         ["example.org/rates:TestTotal"])
        passed = self.invoke(check)
        self.assertEqual(passed["status"], "PASS", passed)
        evidence = passed["results"][1]["evidence"]
        self.assertIn("example.org/rates:TestQuote", evidence["passed"])
        self.assertEqual(evidence["baseline_regression"]["evidence"]["failed"], ["example.org/rates:TestTotal"])
        self.assertEqual(passed["replay_key"], first["replay_key"])
        with self.project_edit():
            regression.unlink()
        self.assertEqual(self.invoke(preview)["status"], "BLOCKED")
        self.assertEqual(self.invoke(check)["status"], "BLOCKED")

    def test_go_declarations_require_the_same_package_for_preview_and_check(self):
        self.go_project_prompt()
        name = self.requirement["regression"]
        self.case["args"] = ['package main\nimport "example.org/rates/tax"\nfunc main(){ tax.Total(7) }']
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        key = "example.org/rates/tax:Total"
        original = observation(self.case["case"], "FAIL", {"missing_symbols": ["Total"], "declaration_keys": [key]})
        replay = {"failed": [name], "missing_declarations": {name: ["Total"]}}

        def run(tree, profile, cases, *, baseline=None, regressions=(), baseline_history=None):
            proof = {"discovered": [name], "passed": [name]}
            if baseline:
                proof["baseline_regression"] = observation("tests", "FAIL", replay)
            rows = [observation("build", "PASS", "built"), observation("tests", "PASS", proof)]
            if cases:
                rows.append(observation(self.case["case"], "PASS", "ok") if baseline else original)
            return rows

        self.mock("gate.runner.run", run)
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        freeze = self.invoke(dict(action="freeze", run=self.run_id, data={"save_cases": True}))
        self.assertEqual(freeze["status"], "PASS", freeze)
        self.assertEqual(freeze["confirmed_declarations"], {name: ["Total"]})
        preview = dict(action="preview", run=self.run_id)
        self.assertEqual(self.invoke(preview)["status"], "BLOCKED")
        replay["declaration_keys"] = {name: ["example.org/rates:Total"]}
        self.assertEqual(self.invoke(preview)["status"], "BLOCKED")
        replay["declaration_keys"] = {name: [key]}
        self.assertEqual(self.invoke(preview)["status"], "PASS")
        replay["declaration_keys"] = {name: ["example.org/rates:Total"]}
        self.assertEqual(self.invoke(dict(action="check", run=self.run_id))["status"], "BLOCKED")

    def test_go_preview_after_check_does_not_replace_the_review_snapshot(self):
        self.go_project_prompt()
        self.case["args"] = ['package main\nimport _ "example.org/rates"\nfunc main() {}']
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.price_baseline()
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        preview = dict(action="preview", run=self.run_id, data={"go_test": "caller:TestQuote"})
        self.assertEqual(self.invoke(preview)["status"], "BLOCKED")
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.invoke(dict(action="check", run=self.run_id))
        before = self.store.read(self.run_id)
        self.assertEqual(before["attempt"], 1)
        result = observation("tests", "PASS", {"passed": ["example.org/rates/caller:TestQuote"]})
        with patch("gate.runner.preview_go_test", return_value=result) as probe:
            response = self.invoke(preview)
            self.assertEqual(response["status"], "PASS", response)
            self.assertTrue(response["preview"])
            self.assertEqual(response["scope"], "selected")
            self.assertEqual(response["results"], [result])
            self.assertEqual(probe.call_args.args[-1], "caller:TestQuote")
            self.assertNotEqual(probe.call_args.args[0], self.root)
            self.assertEqual(self.store.read(self.run_id), before)
            invalid = dict(preview, data={"go_test": "caller:TestQuote", "args": ["-run=."]})
            self.assertEqual(self.invoke(invalid)["status"], "BLOCKED")
            probe.assert_called_once()

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_GO_IMAGE"), "requires TIMMY_GATE_GO_IMAGE")
    def test_go_client_field_shadowing_is_repairable_before_freeze(self):
        self.setup_go_rates_project()
        source = """package main
import ("fmt"; "example.org/rates")
type Amount interface { Amount() int }
type cart struct{ Amount }
func charge(a Amount) int { return rates.Total(a.Amount()) }
func main() { fmt.Print(charge(&cart{})) }
"""
        self.case["args"] = [source]
        freeze = dict(action="freeze", run=self.run_id, data={"save_cases": True})
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        bank = self.root / "timmy_regressions.json"
        self.assertFalse(bank.exists())
        self.case["args"] = [source.replace("struct{ Amount }", "struct{}\nfunc (*cart) Amount() int { return 7 }")]
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        rejected, = self.tester.call_args.args[0]["clarification"]["rejected_cases"]
        self.assertTrue(rejected.get("client_call_error"), rejected)
        self.assertIn("field Amount", rejected["reason"])
        self.assertNotIn("cart", rejected["reason"])
        self.assertNotIn("missing_symbols", rejected)
        self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.assertEqual(decode(bank.read_bytes()), [self.case])

    def test_go_client_import_error_replaces_only_the_bad_probe(self):
        self.go_project_prompt()
        self.case["args"] = ['package main\nimport _ "example.org/rates/prce"\nfunc main() {}']
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        initial = self.invoke(self.begin)
        freeze = dict(action="freeze", run=self.run_id)
        status = dict(action="status", run=self.run_id)
        for outcome, evidence, next_step in (
            ("BLOCKED", {"reason": "Go dependency or resource unavailable"}, "freeze"),
            ("FAIL", {"reason": "Go client imports a missing package in the project module",
                      "client_import_error": True}, "begin"),
        ):
            with self.subTest(outcome=outcome), patch("gate.runner.run", return_value=[
                observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
                observation(self.case["case"], outcome, evidence),
            ]):
                self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
                self.assertEqual(self.invoke(status)["next"], next_step)
                self.assertEqual(self.tester.call_count, 1)
        self.assertNotEqual(self.invoke(self.begin)["ticket"], initial["ticket"])
        self.assertEqual(self.tester.call_count, 2)
        rejected, = self.tester.call_args.args[0]["clarification"]["rejected_cases"]
        self.assertEqual(rejected["reason"], "Go client imports a missing package in the project module")
        self.assertEqual(rejected["args"], self.case["args"])

    def test_replacement_must_preserve_an_independent_working_client(self):
        for kind, outcome, edit in (
            ("add", "PASS", "args"),
            ("add", "FAIL", "expect"),
            ("add", "FAIL", "remove"),
            ("change", "FAIL", "expect"),
        ):
            with self.subTest(kind=kind, outcome=outcome, edit=edit):
                self.assert_working_client_preserved(kind, outcome, edit)
        for pause in (False, True):
            with self.subTest(bank_conflict=True, pause=pause):
                self.assert_working_client_survives_bank_conflict(pause)

    def assert_working_client_survives_bank_conflict(self, pause):
        self.project_prompt()
        good = dict(self.case, case="good")
        previous = dict(good, case="old", args=["import price\nprint(price.total(0))"])
        bank = self.root / "timmy_regressions.json"
        bank.write_bytes(canonical([previous]))
        bad = dict(good, case="bad", args=["import price, math\nprint(math.unknown(price.total(7)))"])
        fixed = dict(bad, args=["import price, math\nprint(math.floor(price.total(7)))"])
        packets = iter([[good, bad], [good, dict(fixed, case="previous-0")], [fixed]])
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=next(packets), gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        freeze = dict(action="freeze", run=self.run_id)
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
            observation("good", "FAIL", {"observed": {"exit": 0, "stdout_sha256": sha256(b"7").hexdigest()}}),
            observation("bad", "FAIL", {"client_call_error": True, "reason": "unknown declaration math.unknown"}),
        ]):
            self.assertIn("bad", self.invoke(freeze)["reason"])
        if pause:
            question = "Which currency?"
            data = dict(requirement="C1", question=question)
            self.assertEqual(self.invoke(dict(action="pause", run=self.run_id, data=data))["status"], "PAUSED")
            self.assertEqual(self.send("Stop", last_assistant_message=question), {})
            self.event["turn_id"] = "next"
            context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
            successor = re.search(r"Quality Gate R=(\w+)", context)[1]
            self.begin.update(run=successor, data=dict(self.begin["data"], continue_from=self.run_id))
            freeze["run"] = successor
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.tester.call_args.args[0]["clarification"]["retained_cases"], [good])
        self.assertIn("reserved historical case name: previous-0", self.invoke(freeze)["reason"])
        result = self.invoke(self.begin)
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertIn("retained_cases", result["reason"])
        self.assertEqual(self.tester.call_args.args[0]["clarification"]["retained_cases"], [good])
        self.assertFalse(self.store.read(freeze["run"]).get("packet_hash"))
        self.assertEqual(decode(bank.read_bytes()), [previous])

    def assert_working_client_preserved(self, kind, outcome, edit):
        self.go_project_prompt()
        source = """package main
import ("fmt"; "example.org/rates")
func main() { fmt.Print(rates.Total(7)) }
"""
        good = dict(self.case, case="good", args=[source])
        old_expect = {"exit": 0, "stdout": {"op": "json", "value": 7}}
        if kind == "change":
            previous = dict(good, case="previous", expect=old_expect)
            (self.root / "timmy_regressions.json").write_bytes(canonical([previous]))
            self.requirement.update(kind=kind, basis=self.prompt, replaces=[sha256(canonical(previous)).hexdigest()])
        bad = dict(good, case="bad", args=[source.replace("fmt.Print", "fmt.Unknown")])
        fixed = dict(bad, args=[source.replace("fmt.Print", "fmt.Println")])
        replacement = [fixed]
        if edit == "args":
            replacement.append(dict(good, args=[source.replace("7", "8")]))
        elif edit == "expect":
            replacement.append(dict(good, expect=old_expect))
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[good, bad] if "clarification" not in request else replacement,
            gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        value = "9" if outcome == "PASS" else "7"
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
            observation("good", outcome, {"observed": {"exit": 0, "stdout_sha256": sha256(value.encode()).hexdigest()}}),
            observation("bad", "FAIL", {"client_call_error": True, "reason": "unknown declaration fmt.Unknown"}),
        ]):
            self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")
        result = self.invoke(self.begin)
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertIn("retained_cases", result["reason"])
        clarification = self.tester.call_args.args[0]["clarification"]
        self.assertEqual(clarification["retained_cases"], [good])
        self.assertEqual([case["case"] for case in clarification["rejected_cases"]], ["bad"])
        self.assertFalse(self.store.read(self.run_id).get("packet_hash"))

    def test_project_replacement_explains_the_failed_baseline_to_the_new_tester(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        freeze = dict(action="freeze", run=self.run_id)
        original = self.invoke(self.begin)
        self.assertEqual(original["status"], "PASS")
        broken = observation(self.case["case"], "FAIL", {"reason": "client did not compile"})
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}), broken
        ]):
            rejected = self.invoke(freeze)
        self.assertEqual(rejected["status"], "BLOCKED")
        self.assertIn(self.case["case"], rejected["reason"])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        request = self.tester.call_args.args[0]
        self.assertEqual(request["prompt"], self.prompt)
        self.assertNotEqual(request["assignment"], original["ticket"])
        self.assertEqual(request["clarification"]["rejected_case_reason"],
                         "independent case failed before observing the baseline: " + self.case["case"])
        rejected, = request["clarification"]["rejected_cases"]
        self.assertEqual(rejected["reason"], "client did not compile")
        self.assertEqual(rejected["args"], self.case["args"])
        self.assertNotIn("packet", request["clarification"])
        self.assertEqual(request["requirements"][0]["source"], self.requirement["source"])

    def test_replacement_tester_can_request_an_interface_clarification(self):
        self.project_prompt()

        def generate(request, *, record):
            question = self.tester.call_count == 2
            wrong_call = dict(self.case, args=["import price\nprint(price.total(7, 0))"])
            case = wrong_call if self.tester.call_count == 1 else self.case
            return dict(assignment=request["assignment"], gaps=[],
                        questions=["What is the signature?"] if question else [],
                        cases=[] if question else [case])

        self.tester.side_effect = generate
        freeze = dict(action="freeze", run=self.run_id)
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
            observation(self.case["case"], "FAIL", {"reason": "client did not compile"}),
        ]):
            self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.assertEqual(self.invoke(self.begin)["questions"], ["What is the signature?"])
        clarified = dict(self.begin, data=dict(self.begin["data"], interface="total(int) returns int"))
        self.assertEqual(self.invoke(clarified)["status"], "PASS")
        self.assertIn("total(int) returns int", self.tester.call_args.args[0]["public_interface"])
        self.assertEqual(self.invoke(dict(clarified, data=dict(clarified["data"], interface="other")))["status"],
                         "BLOCKED")
        self.assertEqual(self.tester.call_count, 3)
        self.price_baseline()
        self.assertEqual(self.invoke(freeze)["status"], "PASS")

    def test_project_quota_stops_repeated_begin_after_a_rejected_probe(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")

        def exhausted(request, *, record):
            rejected, = request["clarification"]["rejected_cases"]
            self.assertEqual(rejected["status"], "PASS")
            record["quota_exhausted"] = True
            raise ValueError("isolated tester failed")

        self.tester.side_effect = exhausted
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.assertIn("quota", self.invoke(self.begin)["reason"])
        self.assertEqual(self.tester.call_count, 2)

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_PYTHON_IMAGE"), "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_only_a_missing_python_call_can_reclassify_keep(self):
        self.mock("gate.runner.run", run_project)
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile["image"] = os.environ["TIMMY_GATE_PYTHON_IMAGE"]
        path.write_bytes(canonical([profile]))
        (self.root / "test_price.py").write_text("import unittest\nclass Price(unittest.TestCase):\n    def test_total(self): pass\n")
        for source, expected in (("import price\ndef total(amount): return price.tax\n", "BLOCKED"),
                                 ("tax = 2\n", "PASS")):
            with self.subTest(expected=expected):
                (self.root / "price.py").write_text(source)
                self.project_prompt()
                self.requirement["kind"] = "keep"
                self.tester.side_effect = lambda request, **kwargs: dict(
                    assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
                self.assertEqual(self.invoke(self.begin)["status"], "PASS")
                self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")
                self.requirement["kind"] = "add"
                self.assertEqual(self.invoke(self.begin)["status"], expected)
                self.assertEqual(self.store.read(self.run_id)["requirements"][0]["kind"],
                                 "add" if expected == "PASS" else "keep")

    def test_wrong_go_arguments_cannot_reclassify_a_keep_requirement(self):
        self.project_prompt()
        self.requirement["kind"] = "keep"
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        wrong_call = observation(self.case["case"], "FAIL", {"missing_symbols": ["Total"]})
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}), wrong_call
        ]):
            self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")
        self.requirement["kind"] = "add"
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.assertEqual(self.store.read(self.run_id)["requirements"][0]["kind"], "keep")
        self.tester.assert_called_once()

    def test_missing_public_call_allows_only_a_kind_correction_before_freeze(self):
        self.project_prompt()
        self.requirement["kind"] = "keep"
        self.begin["data"]["interface"] = "price.total(amount)"
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        original = self.invoke(self.begin)
        freeze = dict(action="freeze", run=self.run_id)
        missing = observation(self.case["case"], "FAIL", {"missing_symbols": ["total"], "absent_symbols": ["total"]})
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}), missing
        ]):
            rejected = self.invoke(freeze)
        self.assertEqual(rejected["status"], "BLOCKED")
        self.assertIn(self.requirement["id"], rejected["reason"])
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        for change in (dict(kind="add", expect="8"), dict(kind="add", source="other"), dict(kind="add", when="other")):
            data = dict(self.begin["data"], requirements=[dict(self.requirement, **change)])
            self.assertEqual(self.invoke(dict(self.begin, data=data))["status"], "BLOCKED")
        changed = dict(self.begin["data"], interface="price.total(amount, tax)",
                       requirements=[dict(self.requirement, kind="add")])
        self.assertEqual(self.invoke(dict(self.begin, data=changed))["status"], "BLOCKED")
        self.assertEqual(self.store.read(self.run_id)["requirements"][0]["kind"], "keep")
        self.tester.assert_called_once()
        self.requirement["kind"] = "add"
        corrected = self.invoke(self.begin)
        self.assertEqual(corrected["status"], "PASS")
        self.assertNotEqual(corrected["ticket"], original["ticket"])
        self.assertEqual(self.tester.call_args.args[0]["requirements"][0]["kind"], "add")
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        with patch("gate.runner.run", return_value=[
            observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}), missing
        ]):
            self.assertEqual(self.invoke(freeze)["status"], "PASS")
        self.assertEqual(self.store.read(self.run_id)["frozen"]["requirements"], [self.requirement])

    def test_failed_behavior_is_not_a_missing_public_call(self):
        self.project_prompt()
        self.requirement["kind"] = "keep"
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        self.price_baseline()
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")
        self.requirement["kind"] = "add"
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.tester.assert_called_once()
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))

    def test_project_clarification_keeps_the_contract_and_unblocks_freeze(self):
        self.project_prompt()
        status = dict(action="status", run=self.run_id)
        freeze = dict(action="freeze", run=self.run_id)
        public = self.invoke(status)["contract"]["public_interface"]
        questions = ["How is tax configured?"]
        gaps = ["The tax rate is missing."]
        interface = "price.total(7) uses the configured tax of 2."

        def generate(request, *, record):
            self.assertEqual(request["prompt"], self.prompt)
            self.assertIn(public, request["public_interface"])
            if self.tester.call_count == 1:
                return dict(assignment=request["assignment"], gaps=gaps, questions=questions, cases=[])
            self.assertIn(interface, request["public_interface"])
            for detail in gaps + questions:
                self.assertIn(detail, canonical(request).decode())
            return dict(assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])

        self.tester.side_effect = generate
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.assertEqual(self.invoke(freeze)["status"], "BLOCKED")
        self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
        pending = self.invoke(status)
        self.assertEqual(pending["next"], "begin")
        self.assertEqual(pending["questions"], questions)
        self.assertEqual(pending["gaps"], gaps)
        clarified = dict(self.begin, data=dict(self.begin["data"], interface=interface))
        self.assertEqual(self.invoke(clarified)["status"], "PASS")
        self.assertTrue(self.invoke(clarified)["reuse_packet"])
        self.assertEqual(self.tester.call_count, 2)
        self.assertEqual(self.invoke(status)["next"], "freeze")
        self.price_baseline()
        self.assertEqual(self.invoke(freeze)["cases"], [self.case])
        self.assertEqual(self.store.read(self.run_id)["frozen"]["requirements"], [self.requirement])
        self.assertEqual(self.send("PreToolUse", **self.call({}, "apply_patch")), {})

    def test_project_clarification_cannot_change_requirements_or_a_recorded_packet(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=["Need a signature."], questions=[], cases=[])
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        original = self.store.read(self.run_id)
        data = self.begin["data"]
        updated = dict(data, interface="price.total(amount: int) -> int")
        for invalid in (dict(data, interface="  "), dict(updated, requirements=[dict(self.requirement, expect="8")])):
            self.assertEqual(self.invoke(dict(self.begin, data=invalid))["status"], "BLOCKED")
        self.assertEqual(self.store.read(self.run_id)["requirements"], original["requirements"])
        self.tester.assert_called_once()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.assertEqual(self.invoke(dict(self.begin, data=updated))["status"], "PASS")
        admitted = self.store.read(self.run_id)["tester_packet"]
        changed = dict(self.begin, data=dict(data, interface="price.total(amount: int) -> str"))
        self.assertEqual(self.invoke(changed)["status"], "BLOCKED")
        self.assertEqual(self.store.read(self.run_id)["tester_packet"], admitted)
        self.assertEqual(self.tester.call_count, 2)

    def test_project_tester_quota_refusal_prevents_a_second_paid_attempt(self):
        self.project_prompt()

        def generate(request, *, record):
            record["quota_exhausted"] = True
            raise ValueError("isolated tester failed")

        with patch("gate.isolated_tester.generate", side_effect=generate) as invoke:
            for _ in range(2):
                self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
            invoke.assert_called_once()

    def test_project_tester_never_follows_a_record_symlink(self):
        self.project_prompt()
        path = self.directory / "tester" / f"{self.run_id}.json"
        path.parent.mkdir(mode=0o700)
        other = self.root.parent / "other.json"
        other.write_bytes(b"untouched")
        path.symlink_to(other)
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        self.assertEqual(self.invoke(self.begin)["status"], "BLOCKED")
        self.assertEqual(other.read_bytes(), b"untouched")
        self.assertNotIn("packet_hash", self.store.read(self.run_id))

    def test_project_tester_sees_only_public_process_obligations(self):
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile["deferred"] = {"integration": {"stage": "release", "delay_ms": 1500}}
        profile["inspections"] = [dict(id="design", source="policy", kind="keep", when="price",
                                       expect="one owner", proof="inspection", role="timmy_reviewer", stage="now")]
        path.write_bytes(canonical([profile]))
        self.project_prompt()
        self.begin["data"]["requirements"].append(dict(
            id="load", source="policy", kind="keep", when="load", expect="bounded", proof="project",
            stage="release", regression="integration"))

        def generate(request, **kwargs):
            names = ("source", "kind", "when", "expect")
            self.assertEqual(request["requirements"], [{name: self.requirement[name] for name in names}])
            self.assertNotIn(self.requirement["regression"], canonical(request).decode())
            self.assertEqual(request["prompt"], self.prompt)
            return dict(assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])

        self.tester.side_effect = generate
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        state = self.store.read(self.run_id)
        self.assertEqual([item["id"] for item in state["requirements"]], [self.requirement["id"], "load", "design"])

    def test_project_cases_bind_to_verbatim_public_sources(self):
        self.project_prompt()
        product = dict(self.requirement, id="product", source="For non-negative integers return their product, including zero.")
        negative = dict(self.requirement, id="negative-count", source="For negative count raise ValueError.")
        self.begin["data"]["requirements"] = [product, negative]
        sources = [product["source"], negative["source"]]

        def generate(request, **kwargs):
            self.assertEqual([item["source"] for item in request["requirements"]], sources)
            self.assertTrue(all("id" not in item for item in request["requirements"]))
            checks = [dict(self.case, case=f"check-{index}", source=source)
                      for index, source in enumerate([*sources, sources[0]])]
            if self.tester.call_count == 1:
                checks[0]["source"] = product["id"]
            if self.tester.call_count == 2:
                checks[1]["source"] = negative["source"].removesuffix(".")
            return dict(assignment=request["assignment"], cases=checks, gaps=[], questions=[])

        self.tester.side_effect = generate
        for expected in ("BLOCKED", "BLOCKED", "PASS"):
            self.assertEqual(self.invoke(self.begin)["status"], expected)
        packet = self.store.read(self.run_id)["tester_packet"]
        self.assertEqual([case["source"] for case in packet["cases"]], [*sources, sources[0]])

    def test_project_requires_an_independent_difference_before_writes(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        first = self.invoke(self.begin)
        freeze = dict(action="freeze", run=self.run_id)
        result = self.invoke(freeze)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("baseline", result["reason"])
        self.denied(self.send("PreToolUse", **self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")))
        self.assertNotEqual(self.invoke(self.begin)["ticket"], first["ticket"])
        self.assertEqual(self.tester.call_count, 2)

    def test_freeze_shows_the_declarations_covered_by_the_independent_client(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        baseline = [observation("build", "PASS", "built"), observation("tests", "PASS", {"passed": []}),
                    observation(self.case["case"], "FAIL", {"missing_symbols": ["total", "total"]})]
        with patch("gate.runner.run", return_value=baseline):
            self.assertEqual(self.invoke(self.begin)["status"], "PASS")
            frozen = self.invoke(dict(action="freeze", run=self.run_id, data={"save_cases": True}))
        expected = {self.requirement["regression"]: ["total"]}
        self.assertEqual(frozen["confirmed_declarations"], expected)
        status = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(status["confirmed_declarations"], expected)
        self.assertEqual(status["next"], "check")

    def test_project_missing_declaration_must_match_the_independent_client(self):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        name = self.requirement["regression"]
        replay = observation("tests", "FAIL", {"failed": [name], "missing_declarations": {name: ["helper"]}})

        def run(tree, profile, cases, *, baseline=None, regressions=()):
            proof = {"discovered": ["test_smoke.Smoke.test_import"]}
            if baseline:
                proof.update(passed=[name], baseline_regression=replay)
                proof["discovered"].append(name)
            case = observation(self.case["case"], "PASS" if baseline else "FAIL", {"missing_symbols": ["total"]})
            return [observation("build", "PASS", "built"), observation("tests", "PASS", proof), case]

        self.mock("gate.runner.run", run)
        result = self.invoke(self.submit_candidate())
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["results"][1]["evidence"]["unconfirmed_declarations"], {name: ["helper"]})
        self.denied(self.review())

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_PYTHON_IMAGE"), "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_project_repair_receipt_and_next_change_preserve_the_independent_client(self):
        self.mock("gate.runner.run", run_project)
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], cases=[self.case], gaps=[], questions=[])
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        profile["image"] = os.environ["TIMMY_GATE_PYTHON_IMAGE"]
        path.write_bytes(canonical([profile]))
        source = self.root / "price.py"
        original = "def total(amount): return amount\n"
        source.write_text(original)
        (self.root / "test_smoke.py").write_text("""import unittest, price
class Smoke(unittest.TestCase):
    def test_zero(self):
        self.assertIn(price.total(0), (0, 2))
""")
        bank = self.root / "timmy_regressions.json"
        self.project_prompt()
        self.denied(self.send("PreToolUse", **self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")))
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        frozen = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(frozen["status"], "PASS", frozen)
        self.assertEqual(source.read_text(), original)
        check = dict(action="check", run=self.run_id)
        correct = "def total(amount): return amount + 2\n"
        broken = "def total(amount): return amount if amount == 7 else amount + 2\n"
        with self.project_edit():
            source.write_text(broken)
            (self.root / "test_price.py").write_text("""import unittest, price
class Price(unittest.TestCase):
    def test_total(self):
        self.assertEqual(price.total(3), 5)
""")
            bank.write_bytes(canonical(frozen["cases"]))
        failed = self.invoke(check)
        self.assertEqual([row["status"] for row in failed["results"]], ["PASS", "PASS", "FAIL"], failed)
        self.denied(self.review())
        with self.project_edit():
            source.write_text(correct)
        repaired = self.invoke(check)
        self.assertEqual(repaired["status"], "PASS", repaired)
        self.assertNotEqual(repaired["key"], failed["key"])
        self.assertEqual(self.invoke(check), repaired)
        self.approve_reviews()
        self.assertEqual(self.send("Stop"), {})
        self.send("SessionEnd")
        verdict = receipt(self.directory, self.root, self.run_id)
        self.assertEqual(verdict["status"], "PASS")
        self.assertEqual(len(set(verdict["reviewers"])), 4)

        self.project_prompt(name="test_discount.Price.test_discount", prompt="Add discount(amount) to subtract 2.")
        self.requirement.update(when="amount is 8", expect="6")
        self.case = dict(self.case, case="discount", args=["import price\nprint(price.discount(8))"],
                         expect={"exit": 0, "stdout": {"op": "json", "value": 6}})
        self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        second = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(second["status"], "PASS", second)
        check = dict(action="check", run=self.run_id)
        discount = "def discount(amount): return amount - 2\n"
        with self.project_edit():
            source.write_text(broken + discount)
            (self.root / "test_discount.py").write_text("""import unittest, price
class Price(unittest.TestCase):
    def test_discount(self):
        self.assertEqual(price.discount(5), 3)
""")
            bank.write_bytes(canonical(frozen["cases"] + second["cases"]))
        failed = self.invoke(check)
        self.assertEqual(failed["historical"], ["previous-0"])
        self.assertEqual([row["status"] for row in failed["results"]], ["PASS", "PASS", "PASS", "FAIL"], failed)
        with self.project_edit():
            source.write_text(correct + discount)
        final = self.invoke(check)
        self.assertEqual(final["status"], "PASS", final)
        self.approve_reviews()
        self.assertEqual(self.send("Stop"), {})
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    @contextmanager
    def project_edit(self):
        call = self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")
        self.assertEqual(self.send("PreToolUse", **call), {})
        yield
        self.send("PostToolUse", **call)

    def test_freeze_cannot_replace_the_testers_packet(self):
        result = self.invoke(self.begin)
        self.assertEqual(result["status"], "PASS")
        altered = dict(self.case, reason="Substitute another packet")
        packet = dict(assignment=result["ticket"], cases=[altered], gaps=[], questions=[])
        forged = dict(action="freeze", run=self.run_id, data={"packet": packet})
        self.assertEqual(self.invoke(forged)["status"], "BLOCKED")
        self.assertFalse(self.store.read(self.run_id).get("frozen"))

    def test_missing_requirements_are_visible_and_stop_without_review(self):
        self.tester.side_effect = lambda request: dict(self.generate(request), questions=["Which format?"])
        result = self.invoke(self.begin)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["questions"], ["Which format?"])
        self.assertNotIn("packet_hash", self.store.read(self.run_id))
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "BLOCKED")
        self.assertIn("begin", self.send("Stop")["systemMessage"])
        self.assertEqual(self.tester.call_count, 1)
        self.denied(self.review())

    def test_start_from_the_public_contract_of_this_run(self):
        path = self.directory / "profile.json"
        current, = decode(path.read_bytes())
        other = self.root.parent / "other"
        other.mkdir()
        foreign = dict(current, root=str(other), required_tests=["other-only"], public_interface="unrelated")
        path.write_bytes(canonical([foreign, current]))
        message = self.send("SessionStart", source="compact")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("references/gate.md", message)
        self.assertLess(message.index("action=status"), message.index("action=begin"))
        self.assertIn("Quality Gate R=" + self.run_id, message)
        query = dict(action="status", run=self.run_id)
        before = self.store.read(self.run_id)
        status = dispatch(self.directory, other, query)
        self.assertEqual(status["next"], "begin")
        contract = status["contract"]
        self.assertEqual(contract, {key: current[key] for key in
                                   ("language", "adapter", "fixture", "public_interface", "allowed_args", "required_tests")})
        self.assertNotIn("other-only", canonical(status).decode())
        self.assertEqual(self.store.read(self.run_id), before)
        self.tester.assert_not_called()
        requirement = dict(self.requirement, regression=contract["required_tests"][0])
        begin = dict(action="begin", run=self.run_id, data=dict(request=self.prompt, requirements=[requirement]))
        self.assertEqual(self.invoke(begin)["status"], "PASS")
        self.assertEqual(self.invoke(query)["next"], "freeze")
        frozen = self.invoke(dict(action="freeze", run=self.run_id))
        self.assertEqual(frozen["status"], "PASS")
        self.assertEqual(self.invoke(query)["cases"], frozen["cases"])
        self.tester.assert_called_once()

    def test_status_separates_deferred_checks_and_automatic_inspections(self):
        path = self.directory / "profile.json"
        profile, = decode(path.read_bytes())
        inspection = dict(id="design", source="policy", kind="add", when="export", expect="single owner",
                          proof="inspection", role="timmy_reviewer", stage="now")
        profile.update(deferred={"stress": {"stage": "release", "delay_ms": 1500}}, inspections=[inspection])
        path.write_bytes(canonical([profile]))
        context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
        run = re.search(r"Quality Gate R=(\w+)", context)[1]
        contract = self.invoke(dict(action="status", run=run))["contract"]
        self.assertEqual(contract["inspections"], [inspection])
        self.assertNotIn("stress", contract["required_tests"])
        transfer = dict(id="load", source="policy", kind="add", when="load", expect="bounded", proof="project",
                        regression="stress", stage=contract["deferred"]["stress"]["stage"])
        data = dict(request=self.prompt, requirements=[self.requirement, transfer])
        self.assertEqual(self.invoke(dict(action="begin", run=run, data=data))["status"], "PASS")
        frozen = self.invoke(dict(action="freeze", run=run))
        self.assertEqual(frozen["status"], "PASS")
        (self.root / "timmy_regressions.json").write_bytes(canonical(frozen["cases"]))
        result = self.invoke(dict(action="check", run=run))
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["inspection"], [inspection])
        self.assertEqual(result["deferred"], [{"test": "stress", "stage": "release", "delay_ms": 1500}])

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

    def test_lost_write_identifies_pending_call_and_requires_new_check(self):
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        command = self.call({"command": "*** Begin Patch\n*** End Patch"}, "apply_patch")
        self.assertEqual(self.send("PreToolUse", **command), {})
        (self.root / "note.txt").write_text("new version")
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertTrue(status["busy"])
        self.assertIn(digest(command["tool_use_id"])[:12], status["reason"])
        self.denied(self.review())
        self.assertEqual(self.send("Stop")["decision"], "block")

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
        stop = self.send("Stop")
        self.assertNotIn("decision", stop)
        self.assertIn("Не подтверждено завершение вызова Quality Gate", stop["systemMessage"])
        self.assertEqual(self.send("Stop"), stop)

    def bind_client(self):
        from gate.client import binding
        from gate.contracts import digest
        from review_hook import digest as session_key
        import time

        config = {"files": {}, "hooks": {}}
        (self.directory / "installation.json").write_bytes(canonical(config))
        path = binding(self.directory, session_key(self.event["session_id"]))
        path.write_bytes(canonical(dict(root=str(self.root), installation=digest(config),
                                        expires_monotonic=time.monotonic() + 60, hooks="verified")))
        return path

    def client_event(self, kind, *, hooks="verified", **fields):
        from review_hook import digest, record_client_event

        record_client_event(self.directory, digest(self.event["session_id"]), hooks, dict(kind=kind, **fields))

    def confirm(self, response, child=None, *, hooks="verified", request=1):
        self.assertNotEqual(response.get("decision"), "block")
        self.assertRegex(response["systemMessage"], r"\Atimmy-stop/1 [0-9a-f]{32}\Z")
        self.client_event("stop", agent=child["agent_id"] if child else "same-thread",
                          turn=(child or self.event)["turn_id"], parent=child is None, hooks=hooks,
                          **({} if child else {"request": request}),
                          marker=response["systemMessage"].split(" ")[1])

    def run_client(self, run, *, answer=None):
        from gate.client import run_session

        config = {"files": {}, "hooks": {}}
        (self.directory / "installation.json").write_bytes(canonical(config))
        with patch("gate.client.subprocess"), patch("gate.client.Client") as factory:
            client = factory.return_value
            client.thread = "same-thread"
            client.start.return_value = (client.thread, self.event["session_id"])
            client.bind.return_value = "verified"
            client._check_hooks.return_value = "verified"
            client.run.side_effect = run
            return run_session(self.directory, self.root, "/codex", self.prompt, answer=answer)

    def test_client_rejects_missing_events_and_changed_hooks_after_stop(self):

        def finish(thread, prompt, *, continue_from):
            context = self.send("UserPromptSubmit", prompt=prompt)["hookSpecificOutput"]["additionalContext"]
            self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
            self.begin.update(run=self.run_id)
            self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
            missing = "final_review_timmy_architect" if fault == "child" else None
            self.approve_reviews(client=True, missing=missing)
            stop = self.send("Stop")
            self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")
            if fault == "child":
                self.assertEqual(stop["decision"], "block")
            elif fault != "parent":
                self.confirm(stop, hooks="changed" if fault == "hooks" else "verified")
            return ["done"]

        for fault in ("hooks", "child", "parent", "none"):
            with self.subTest(fault=fault):
                self.event.update(turn_id="turn-" + fault, session_id="session-" + fault)
                expected = "PASS" if fault == "none" else "BLOCKED"
                if fault == "hooks":
                    with self.assertRaises(ValueError):
                        self.run_client(finish)
                else:
                    self.assertEqual(self.run_client(finish)["status"], expected)
                self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], expected)
                (self.root / "timmy_regressions.json").unlink()

    def test_read_only_review_cannot_hide_objections_as_an_answer(self):
        def run(thread, prompt, *, continue_from):
            context = self.send("UserPromptSubmit", prompt=prompt)["hookSpecificOutput"]["additionalContext"]
            self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
            if verdict != "CHANGES":
                if verdict != "ANSWER":
                    self.approve_reviews(client=True)
                stop = self.send("Stop")
                if confirm_parent:
                    self.confirm(stop)
            if verdict in ("CHANGES", "DISPUTED"):
                for role in ("timmy_reviewer", "timmy_architect"):
                    name = "review_" + role
                    child = dict(agent_type=role, agent_id=name, turn_id=name)
                    if verdict == "CHANGES":
                        args = dict(agent_type=role, task_name=name, message="[review]", fork_turns="none")
                        call = self.call(args, "spawn_agent")
                        self.assertEqual(self.send("PreToolUse", **call), {})
                        self.client_event("launch", call=call["tool_use_id"], agent=name,
                                          parent_turn=self.event["turn_id"])
                        self.send("SubagentStart", **child)
                        self.send("PostToolUse", **call, tool_response={"agent_id": name})
                    self.confirm(self.send("SubagentStop", **child, last_assistant_message=verdict), child)
                self.send("Stop")
            return []

        for verdict in ("ANSWER", "REVIEWED", "CHANGES", "DISPUTED"):
            for confirm_parent in (False, True):
                with self.subTest(verdict=verdict, confirmed=confirm_parent):
                    self.event["session_id"] = f"{verdict}-{confirm_parent}"
                    expected = verdict if confirm_parent and verdict in ("ANSWER", "REVIEWED") else "BLOCKED"
                    self.assertEqual(self.run_client(run)["status"], expected)

    def test_pause_must_be_confirmed_before_reading_the_answer(self):
        question = "Should the default remain JSON?"

        def run(thread, prompt, *, continue_from):
            context = self.send("UserPromptSubmit", prompt=prompt)["hookSpecificOutput"]["additionalContext"]
            self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
            self.begin.update(run=self.run_id)
            self.invoke(self.submit_candidate())
            pause = dict(action="pause", run=self.run_id, data={"requirement": "C1", "question": question})
            self.assertEqual(self.invoke(pause)["status"], "PAUSED")
            stop = self.send("Stop", last_assistant_message=question)
            self.assertIn("systemMessage", stop)
            self.assertFalse(self.store.read(self.run_id)["pause_confirmed"])
            return [question]

        result = self.run_client(run, answer=lambda _: self.fail("unconfirmed pause"))
        self.assertEqual(result["status"], "BLOCKED")

    def test_client_resumes_paused_request_in_the_same_thread(self):
        question = "Should the default remain JSON?"
        replies = []

        def run(thread, prompt, *, continue_from):
            self.assertEqual(thread, "same-thread")
            replies.append(prompt)
            self.event["turn_id"] = str(len(replies))
            context = self.send("UserPromptSubmit", prompt=prompt)["hookSpecificOutput"]["additionalContext"]
            previous = self.run_id
            self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
            self.begin.update(run=self.run_id)
            if len(replies) == 1:
                self.invoke(self.submit_candidate())
                pause = dict(action="pause", run=self.run_id, data={"requirement": "C1", "question": question})
                self.assertEqual(self.invoke(pause)["status"], "PAUSED")
                self.confirm(self.send("Stop", last_assistant_message=question))
                return [question]
            self.assertEqual(continue_from, previous)
            self.assertIn("continue_from=" + previous, context)
            for invalid in (None, "other"):
                args = dict(self.begin, data=dict(self.begin["data"], continue_from=invalid))
                self.denied(self.send("PreToolUse", **self.call(args)))
                self.assertIsNone(self.store.read(self.run_id)["baseline"])
            self.begin["data"].update(request=prompt, continue_from=previous)
            self.assertEqual(self.invoke(self.begin)["status"], "PASS")
            self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["cases"], [self.case])
            self.assertEqual(self.store.read(self.run_id)["baseline"], self.store.read(previous)["baseline"])
            self.assertEqual(self.invoke(dict(action="check", run=self.run_id))["status"], "PASS")
            self.approve_reviews(client=True)
            self.confirm(self.send("Stop"), request=2)
            return ["done"]

        self.event["session_id"] = "resume"
        result = self.run_client(run, answer=lambda q: self.prompt)
        self.assertEqual(replies, [self.prompt, self.prompt])
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["messages"], [question, "done"])
        self.tester.assert_called_once()

    def test_pause_keeps_objections_and_progress_only_for_the_successor(self):
        first, second = self.reported_defects()
        answer = f"PASS\n{first}: checked CLI\n{second}: checked exit code"
        self.strict_vote("[review]", "timmy_architect", answer)
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.client_event("resume", agent="same-thread", parent=True, turn=self.event["turn_id"])

        previous = self.run_id
        question = "Should the default remain JSON?"
        pause = dict(action="pause", run=previous, data={"requirement": "C1", "question": question})
        self.assertEqual(self.invoke(pause)["status"], "PAUSED")
        self.confirm(self.send("Stop", last_assistant_message=question))
        self.bind_client()
        self.event["turn_id"] = "resume"
        context = self.send("UserPromptSubmit", prompt="Yes")["hookSpecificOutput"]["additionalContext"]
        self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        status = dict(action="status", run=self.run_id)
        self.assertEqual(self.invoke(status)["review"]["findings"], [])
        args = dict(self.begin, run=self.run_id, data=dict(self.begin["data"], request="Yes", continue_from=previous))
        self.assertEqual(self.invoke(args)["status"], "PASS")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["status"], "PASS")
        check = dict(action="check", run=self.run_id)
        self.assertEqual(self.invoke(check)["status"], "PASS")
        review = self.invoke(status)["review"]
        self.assertEqual((review["initial"], review["final"]), (0, 0))
        self.strict_vote("[review]", "timmy_reviewer", "PASS")
        self.assertEqual(self.invoke(status)["review"]["initial"], 0)
        self.assertEqual(review["findings"], [first, second])
        self.assertEqual(review["reminders"], 1)

        self.assertEqual(self.invoke(check)["status"], "PASS")
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                context = self.strict_vote(phase, role, answer)
                self.assertIn(first, context)
                self.assertIn(second, context)
        self.confirm(self.send("Stop"), request=2)
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

        self.event["turn_id"] = "unrelated"
        context = self.send("UserPromptSubmit", prompt="Other task")["hookSpecificOutput"]["additionalContext"]
        other = re.search(r"Quality Gate R=(\w+)", context)[1]
        review = self.invoke(dict(action="status", run=other))["review"]
        self.assertEqual((review["findings"], review["initial"], review["final"]), ([], 0, 0))

    def test_resume_rejects_a_different_interface_before_claiming_the_pause(self):
        self.check_paused_interface(frozen=True)

    def test_resume_preserves_a_changed_bank_instead_of_overwriting_it(self):
        self.check_paused_interface(frozen=True, changed_bank=True)

    def test_resume_before_freeze_keeps_the_accepted_interface_and_packet(self):
        self.check_paused_interface(frozen=False)

    def test_resume_before_freeze_replaces_a_packet_that_passed_on_the_baseline(self):
        self.check_paused_interface(frozen=False, replace=True)

    def check_paused_interface(self, *, frozen, replace=False, changed_bank=False):
        self.project_prompt()
        self.tester.side_effect = lambda request, **kwargs: dict(
            assignment=request["assignment"], gaps=[], questions=[], cases=[self.case])
        if replace:
            original = self.case
            self.case = dict(original, args=["import price\nprint(price.total(9))"])
        else:
            self.price_baseline()
        self.begin["data"]["interface"] = "price.total(amount: int) -> int"
        if frozen:
            self.submit_candidate()
            bank = self.root / "timmy_regressions.json"
            if changed_bank:
                bank.write_bytes(b"[]")
        else:
            self.assertEqual(self.invoke(self.begin)["status"], "PASS")
        question = "Which currency?"
        pause = dict(action="pause", run=self.run_id, data={"requirement": "C1", "question": question})
        self.assertEqual(self.invoke(pause)["status"], "PAUSED")
        self.assertEqual(self.send("Stop", last_assistant_message=question), {})
        self.event["turn_id"] = "next"
        context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
        successor = re.search(r"Quality Gate R=(\w+)", context)[1]
        data = dict(self.begin["data"], continue_from=self.run_id)
        changed = dict(data, interface="price.total(amount: int) -> str")
        self.assertEqual(self.invoke(dict(self.begin, run=successor, data=changed))["status"], "BLOCKED")
        self.assertFalse(self.store.read(self.run_id)["continued_by"])
        begin = dict(self.begin, run=successor, data=data)
        accepted = self.invoke(begin)
        self.assertTrue(accepted["reuse_packet"])
        self.tester.assert_called_once()
        freeze = dict(action="freeze", run=successor)
        if frozen:
            freeze["data"] = {"save_cases": True}
            if changed_bank:
                self.assertEqual(self.invoke(freeze)["status"], "STALE")
                self.assertEqual(bank.read_bytes(), b"[]")
                self.denied(self.send("PreToolUse", **self.call({}, "apply_patch")))
                return
        if replace:
            blocked = self.invoke(freeze)
            self.assertEqual(blocked["status"], "BLOCKED")
            self.assertIn("did not distinguish the baseline", blocked["reason"])
            self.denied(self.send("PreToolUse", **self.call({"patch": "*** Begin Patch\n*** End Patch"}, "apply_patch")))
            self.case = original
            self.price_baseline()
            self.assertNotEqual(self.invoke(begin)["ticket"], accepted["ticket"])
            self.assertEqual(self.tester.call_count, 2)
        self.assertEqual(self.invoke(freeze)["cases"], [self.case])

    def test_pause_resume_reuses_packet_and_original_baseline(self):
        self.invoke(self.submit_candidate())
        before = self.store.read(self.run_id)
        question = "Should the default remain JSON?"
        pause = dict(action="pause", run=self.run_id, data={"requirement": "C1", "question": question})
        self.assertEqual(self.invoke(pause)["status"], "PAUSED")
        self.assertEqual(self.send("Stop", last_assistant_message=question), {})
        self.event["turn_id"] = "next"
        context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("continue_from=" + self.run_id, context)
        self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        args = dict(self.begin, run=self.run_id, data=dict(self.begin["data"], continue_from=before["run"]))
        self.assertEqual(self.invoke(args)["status"], "PASS")
        self.assertEqual(self.invoke(dict(action="freeze", run=self.run_id))["cases"], [self.case])
        self.assertEqual(self.store.read(self.run_id)["baseline"], before["baseline"])
        self.tester.assert_called_once()

    def approve_candidate(self):
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")

        self.approve_reviews()

    def approve_reviews(self, *, client=False, missing=None):
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                name = phase.strip("[]").replace("-", "_") + "_" + role
                args = dict(agent_type=role, task_name=name, message=phase, fork_turns="none")
                call = self.call(args, "spawn_agent")
                self.assertEqual(self.send("PreToolUse", **call), {})
                child = dict(agent_id=name, agent_type=role, turn_id=name)
                if client:
                    self.client_event("launch", call=call["tool_use_id"], agent=name,
                                      parent_turn=self.event["turn_id"])
                self.send("SubagentStart", **child)
                self.send("PostToolUse", **call, tool_response={"agent_id": name})
                stop = self.send("SubagentStop", **child, last_assistant_message="PASS")
                if client and name != missing:
                    self.confirm(stop, child)
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(status["final"], 1 if missing else 2)

    def test_app_server_correlates_task_name_with_the_actual_agent(self):
        self.bind_client()
        for role in ("timmy_reviewer", "timmy_architect"):
            name = "review_" + role
            args = dict(agent_type=role, task_name=name, message="[review]", fork_turns="none")
            call = self.call(args, "spawn_agent")
            self.assertEqual(self.send("PreToolUse", **call), {})
            self.client_event("launch", call=call["tool_use_id"], agent=name, parent_turn="parent")
            child = dict(agent_id=name, agent_type=role, turn_id=name)
            if role == "timmy_reviewer":
                self.send("SubagentStart", **child)
            self.send("PostToolUse", **call, tool_response={"task_name": "/team/" + name})
            if role == "timmy_architect":
                self.send("SubagentStart", **child)
            stop = self.send("SubagentStop", **child, last_assistant_message="PASS")
            before = self.invoke(dict(action="status", run=self.run_id))["review"]
            self.assertEqual(before["initial"], 0 if role == "timmy_reviewer" else 1)
            self.confirm(stop, child)
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(status["initial"], 2)

    def test_client_confirmation_and_explicit_launch_response_must_agree(self):
        from review_hook import digest, review_status
        for first in ("client", "post"):
            with self.subTest(first=first):
                self.event["session_id"] = first
                self.bind_client()
                self.send("UserPromptSubmit", prompt=self.prompt)
                args = dict(agent_type="timmy_reviewer", task_name="review_first",
                            message="[review]", fork_turns="none")
                call = self.call(args, "spawn_agent")
                self.assertEqual(self.send("PreToolUse", **call), {})

                def confirm_launch():
                    self.client_event("launch", call=call["tool_use_id"], agent="actual", parent_turn="parent")

                if first == "client":
                    confirm_launch()
                self.send("PostToolUse", **call, tool_response={"agent_id": "different"})
                if first == "post":
                    with self.assertRaises(ValueError):
                        confirm_launch()
                status = review_status(self.directory, digest(first))
                self.assertTrue(status["closed"])
                self.assertEqual(status["initial"], 0)

    def strict_vote(self, phase, role, message):
        name = phase.strip("[]").replace("-", "_") + "_" + str(self.sequence)
        args = dict(agent_type=role, task_name=name, message=phase, fork_turns="none")
        call = self.call(args, "spawn_agent")
        self.assertEqual(self.send("PreToolUse", **call), {})
        self.client_event("launch", call=call["tool_use_id"], agent=name, parent_turn=self.event["turn_id"])
        child = dict(agent_id=name, agent_type=role, turn_id=name)
        context = self.send("SubagentStart", **child)["hookSpecificOutput"]["additionalContext"]
        self.send("PostToolUse", **call, tool_response={"agent_id": name})
        self.confirm(self.send("SubagentStop", **child, last_assistant_message=message), child)
        return context

    def reported_defects(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        context = self.strict_vote("[review]", "timmy_reviewer", "CHANGES\nMissing check\nWrong return")
        self.assertIn("Один дефект на строку", context)
        self.assertIn("без заголовков", context)
        self.assertIn("Успешные inspection перечисляй только при PASS", context)
        self.strict_vote("[review]", "timmy_architect", "PASS")
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(status["initial"], 0)
        self.assertEqual(len(status.get("findings", [])), 2)
        return status["findings"]

    def test_status_recovers_full_review_text_after_a_truncated_brief(self):
        self.bind_client()
        check = self.submit_candidate()
        self.assertEqual(self.invoke(check)["status"], "PASS")
        notes = ["Missing check " + "x" * 4500, "Wrong return on empty input"]
        self.strict_vote("[review]", "timmy_reviewer", "CHANGES\n" + "\n".join(notes))
        self.strict_vote("[review]", "timmy_architect", "PASS")
        self.assertEqual(self.invoke(check)["status"], "PASS")
        status = dict(action="status", run=self.run_id)
        review = self.invoke(status)["review"]
        self.assertEqual(review["finding_details"], dict(zip(review["findings"], notes, strict=True)))
        self.assertEqual(self.invoke(status)["review"], review)
        self.strict_vote("[review]", "timmy_reviewer", "PASS")
        self.assertEqual(self.invoke(status)["review"]["initial"], 0)

    def test_new_check_carries_an_objection_from_an_incomplete_pair(self):
        self.bind_client()
        request = self.submit_candidate()
        self.assertEqual(self.invoke(request)["status"], "PASS")
        self.strict_vote("[review]", "timmy_reviewer", "CHANGES\nMissing check")
        self.assertEqual(self.invoke(request)["status"], "PASS")
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(len(status["findings"]), 1)
        context = self.strict_vote("[review]", "timmy_reviewer", "PASS")
        self.assertIn(status["findings"][0], context)
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(status["initial"], 0)
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_new_version_requires_both_fresh_pairs_after_a_split_verdict(self):
        self.bind_client()
        request = self.submit_candidate()
        first = self.invoke(request)
        self.assertEqual(first["status"], "PASS")
        self.strict_vote("[review]", "timmy_reviewer", "CHANGES\nMissing check")
        self.strict_vote("[review]", "timmy_architect", "PASS")
        status = dict(action="status", run=self.run_id)
        finding, = self.invoke(status)["review"]["findings"]
        self.assertEqual(self.send("Stop")["decision"], "block")
        with self.project_edit():
            (self.root / "fix.txt").write_text("new version")
        second = self.invoke(request)
        self.assertEqual(second["status"], "PASS")
        self.assertNotEqual(first["key"], second["key"])
        self.assertEqual(self.invoke(status)["review"]["initial"], 0)
        for phase in ("[review]", "[final-review]"):
            self.strict_vote(phase, "timmy_reviewer", f"PASS\n{finding}: verified the fix")
            self.assertEqual(self.send("Stop")["decision"], "block")
            self.strict_vote(phase, "timmy_architect", f"PASS\n{finding}: verified the fix")
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def test_cancelling_the_second_role_preserves_the_objection(self):
        self.bind_client()
        request = self.submit_candidate()
        self.assertEqual(self.invoke(request)["status"], "PASS")
        self.strict_vote("[review]", "timmy_reviewer", "CHANGES\nMissing check")
        name = "review_cancel"
        args = dict(agent_type="timmy_architect", task_name=name, message="[review]", fork_turns="none")
        call = self.call(args, "spawn_agent")
        self.assertEqual(self.send("PreToolUse", **call), {})
        self.client_event("launch", call=call["tool_use_id"], agent=name, parent_turn="parent")
        self.send("SubagentStart", agent_type="timmy_architect", agent_id=name, turn_id=name)
        self.send("PostToolUse", **call, tool_response={"agent_id": name})
        self.send("PostToolUse", **self.call(dict(id=name), "close_agent"), tool_response={"status": "closed"})
        self.assertEqual(self.invoke(request)["status"], "PASS")
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(len(status["findings"]), 1)
        self.assertIn(status["findings"][0], self.strict_vote("[review]", "timmy_reviewer", "PASS"))

    def test_skill_activation_lines_are_not_findings(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        message = ("CHANGES\nusing timmy-code-style sha256=123456abcdef\nusing timmy-posd sha256=unknown\n"
                   "using timmy-ui sha256=abcdef123456\n"
                   "`using timmy-code-style sha256=abcdef123456`\n"
                   "- `using timmy-posd sha256=123456abcdef`\n"
                   "* using timmy-ui sha256=unknown\n"
                   "Missing flag\nusing timmy-posd failed\n"
                   "`using timmy-code-style sha256=abcdef123456`: wrong version")
        self.strict_vote("[review]", "timmy_reviewer", message)
        self.strict_vote("[review]", "timmy_architect", "PASS")
        report = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(len(report["findings"]), 3)
        context = self.strict_vote("[review]", "timmy_reviewer", "PASS")
        self.assertEqual(context.count("sha256="), 1)
        self.assertIn(f"{report['findings'][0]}: Missing flag", context)
        self.assertIn(f"{report['findings'][1]}: using timmy-posd failed", context)
        self.assertIn(f"{report['findings'][2]}: `using timmy-code-style sha256=abcdef123456`: wrong version",
                      context)

    def test_malformed_launch_cannot_reserve_a_slot_before_codex_rejects_it(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        args = dict(agent_type="timmy_reviewer", task_name="review_first", message="[review]", fork_turns="none")
        for field in ("target", "unexpected"):
            call = self.call({**args, field: "reviewer"}, "collaborationspawn_agent")
            denial = self.send("PreToolUse", **call)
            self.denied(denial)
            self.assertIn(field, denial["hookSpecificOutput"]["permissionDecisionReason"])
            status = self.invoke(dict(action="status", run=self.run_id))["review"]
            self.assertEqual(status["roles"]["timmy_reviewer"], "OPEN")
            self.assertFalse(status["busy"])
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                self.strict_vote(phase, role, "PASS")
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def test_strict_verdict_needs_a_check_for_each_objection(self):
        first, second = self.reported_defects()
        context = self.strict_vote("[review]", "timmy_reviewer", "PASS")
        self.assertIn("ID: исправлено", context)
        self.assertIn(f"{first}: Missing check", context)
        self.assertIn(f"{second}: Wrong return", context)
        self.strict_vote("[review]", "timmy_architect", f"PASS\n{first}: verified the CLI")
        status = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertEqual(status["initial"], 0)
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_strict_reconsideration_on_unchanged_version_needs_two_fresh_pairs(self):
        first, second = self.reported_defects()
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                context = self.strict_vote(phase, role, f"PASS\n{first}: checked CLI\n{second}: checked exit code")
                self.assertIn(f"{first}: Missing check", context)
                self.assertIn(f"{second}: Wrong return", context)
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def edit_and_recheck(self, name, before, after):
        source = self.root / name
        contents = source.read_text()
        self.assertIn(before, contents)
        patch = f"*** Begin Patch\n*** Update File: {name}\n@@\n-{before}\n+{after}\n*** End Patch"
        edit = self.call({"command": patch}, "apply_patch")
        self.assertEqual(self.send("PreToolUse", **edit), {})
        source.write_text(contents.replace(before, after, 1))
        self.send("PostToolUse", **edit, tool_response={"status": "completed"})
        self.assertEqual(self.invoke(dict(action="check", run=self.run_id))["status"], "PASS")

    def test_strict_review_credits_jointly_verified_fix_even_with_new_findings(self):
        first, second = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id")',
                              'flags.Int("id", 0, "report id (7 or 9)")')
        answers = f"{first}: checked the flag description\n{second}: checked the returned code"
        self.strict_vote("[review]", "timmy_reviewer", "PASS\n" + answers)
        self.strict_vote("[review]", "timmy_architect",
                         "CHANGES\n" + answers.replace(": ", ": исправлено ") + "\nNew problem in parsing")
        review = self.invoke(status)["review"]
        self.assertEqual(review["initial"], 0)
        self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id (7 or 9)")',
                              'flags.Int("id", 0, "report id (7 or 9, decimal)")')
        answers = "\n".join(f"{name}: verified {text}" for name, text in review["finding_details"].items())
        self.strict_vote("[review]", "timmy_architect", "PASS\n" + answers)
        self.strict_vote("[review]", "timmy_reviewer",
                         "CHANGES\n" + answers.replace(": ", ": исправлено ") + "\nMissing error message")
        review = self.invoke(status)["review"]
        self.assertEqual(review["rejected_rounds"], 3)
        self.assertEqual(review["completion"], "WAITING")
        self.assertCountEqual(review["finding_details"].values(),
                              ["Missing check", "Wrong return", "New problem in parsing", "Missing error message"])
        self.assertEqual(self.send("Stop")["decision"], "block")
        answers = "\n".join(f"{name}: verified {text}" for name, text in review["finding_details"].items())
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                self.strict_vote(phase, role, "PASS\n" + answers)
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def test_review_uses_the_same_id_for_plain_and_inline_code_answers(self):
        first, second = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id")',
                              'flags.Int("id", 0, "report id (7 or 9)")')
        self.strict_vote("[review]", "timmy_reviewer",
                         f"CHANGES\n{first}: исправлено. Проверил описание флага\n{second}: ошибка возврата")
        self.strict_vote("[review]", "timmy_architect",
                         f"CHANGES\n`{first}`: исправлено. Проверил описание флага\n`{second}`: пустой ввод падает")
        review = self.invoke(status)["review"]
        self.assertEqual(review["findings"], [first, second])
        self.assertIn("пустой ввод падает", review["finding_details"][second])
        self.assertEqual(review["initial"], 0)
        self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id (7 or 9)")',
                              'flags.Int("id", 0, "report id (7 or 9, decimal)")')
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                self.strict_vote(phase, role, f"PASS\n`{first}`: checked flag\n`{second}`: checked exit")
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def test_strict_review_counts_corrections_in_markdown_lists(self):
        fixed, open_issue = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        old = 'flags.Int("id", 0, "report id")'
        for attempt in range(3):
            new = f'flags.Int("id", 0, "report id {attempt}")'
            self.edit_and_recheck("main.go", old, new)
            old = new
            self.strict_vote("[review]", "timmy_reviewer",
                             f"CHANGES\n- {fixed}: исправлено. Проверил описание флага\n- {open_issue}: ошибка возврата")
            self.strict_vote("[review]", "timmy_architect",
                             f"CHANGES\n* `{fixed}`: исправлено. Проверил описание флага\n* `{open_issue}`: пустой ввод падает")
            review = self.invoke(status)["review"]
            self.assertEqual(review["findings"], [fixed, open_issue])
            self.assertEqual(review["completion"], "BLOCKED" if attempt == 2 else "WAITING")

    def test_strict_review_accepts_pass_answers_in_markdown_lists(self):
        fixed, other = self.reported_defects()
        self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id")',
                              'flags.Int("id", 0, "report id (7 or 9)")')
        answers = f"PASS\n- {fixed}: checked the flag description\n+ `{other}`: checked the exit code"
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                self.strict_vote(phase, role, answers)
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def test_strict_review_distinguishes_confirmed_and_partial_fixes(self):
        first, second = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id")',
                              'flags.Int("id", 0, "report id (7 or 9)")')
        self.strict_vote("[review]", "timmy_reviewer",
                         f"PASS\n{first}: checked the flag description\n{second}: checked the returned code")
        partial = f"{second}: исправлено частично, пустой ввод ещё падает"
        self.strict_vote("[review]", "timmy_architect",
                         f"CHANGES\n{first}: исправлено, как проверено по описанию флага\n{partial}")
        report = self.invoke(status)["review"]
        self.assertEqual(report["findings"], [first, second])
        self.assertEqual(report["finding_details"][first], "Missing check")
        self.assertEqual(report["finding_details"][second].splitlines(),
                         ["Wrong return", partial.partition(": ")[2]])
        self.assertEqual(report["rejected_rounds"], 2)
        self.assertEqual(report["initial"], 0)

    def test_strict_review_keeps_one_question_for_repeated_objections(self):
        first, second = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        old = 'flags.Int("id", 0, "report id")'
        for attempt in range(2):
            new = f'flags.Int("id", 0, "report id {attempt}")'
            self.edit_and_recheck("main.go", old, new)
            old = new
            for role, example in (("timmy_reviewer", "empty input"), ("timmy_architect", "negative id")):
                context = self.strict_vote("[review]", role,
                                           f"CHANGES\n{first}: still fails on {example}\n{second}: wrong exit code")
                if attempt:
                    self.assertIn("empty input", context)
                    self.assertIn("negative id", context)
            report = self.invoke(status)["review"]
            self.assertEqual(report["findings"], [first, second])
            details = report["finding_details"]
            self.assertIn("Missing check", details[first])
            self.assertIn("empty input", details[first])
            self.assertIn("negative id", details[first])
            self.assertEqual(details[first].count("empty input"), 1)
            self.assertIn("Wrong return", details[second])
            self.assertIn("wrong exit code", details[second])
            self.assertEqual(report["initial"], 0)
        self.assertEqual(report["completion"], "BLOCKED")

    def test_strict_review_counts_each_jointly_verified_fix_once(self):
        fixed, open_issue = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        old = 'flags.Int("id", 0, "report id")'
        for attempt in range(3):
            new = f'flags.Int("id", 0, "report id {attempt}")'
            self.edit_and_recheck("main.go", old, new)
            old = new
            confirmed = f"{fixed}: исправлено. Проверил описание флага"
            unresolved = f"{open_issue}: ошибка возврата на пустом входе"
            for role in ("timmy_reviewer", "timmy_architect"):
                self.strict_vote("[review]", role, f"CHANGES\n{confirmed}\n{unresolved}")
            report = self.invoke(status)["review"]
            self.assertEqual(report["initial"], 0)
            self.assertIn(open_issue, report["findings"])
            self.assertNotIn(confirmed, report["finding_details"].values())
            self.assertEqual(report["completion"], "BLOCKED" if attempt == 2 else "WAITING")

    def test_strict_review_does_not_credit_a_conflicting_answer(self):
        fixed, other = self.reported_defects()
        status = dict(action="status", run=self.run_id)
        old = 'flags.Int("id", 0, "report id")'
        for attempt in range(2):
            new = f'flags.Int("id", 0, "report id {attempt}")'
            self.edit_and_recheck("main.go", old, new)
            old = new
            confirmed = f"{fixed}: исправлено проверкой флага"
            unresolved = f"{fixed}: при пустом вводе проверка всё ещё отсутствует"
            self.strict_vote("[review]", "timmy_reviewer", f"CHANGES\n{confirmed}\n{unresolved}")
            self.strict_vote("[review]", "timmy_architect", f"CHANGES\n{confirmed}\n{other}: ошибка возврата")
        report = self.invoke(status)["review"]
        self.assertEqual(report["findings"], [fixed, other])
        self.assertIn(unresolved.partition(": ")[2], report["finding_details"][fixed].splitlines())
        self.assertEqual(report["completion"], "BLOCKED")

    def test_strict_new_objections_do_not_earn_credit_without_a_joint_fix_on_a_new_version(self):
        self.reported_defects()
        status = dict(action="status", run=self.run_id)
        for attempt in range(2):
            previous = self.invoke(status)["review"]
            answers = "\n".join(f"{name}: исправлено проверкой {text}"
                                for name, text in previous["finding_details"].items())
            if attempt:
                self.edit_and_recheck("main.go", 'flags.Int("id", 0, "report id")',
                                      'flags.Int("id", 0, "report id (7 or 9)")')
            self.strict_vote("[review]", "timmy_reviewer", "CHANGES\n" + answers + f"\nIssue {attempt}")
            peer = "PASS\n" + answers if not attempt else "CHANGES\nStill broken"
            self.strict_vote("[review]", "timmy_architect", peer)
        review = self.invoke(status)["review"]
        self.assertEqual(review["rejected_rounds"], 3)
        self.assertEqual(review["completion"], "BLOCKED")
        self.denied(self.review())

    def test_strict_unrelated_green_checks_cannot_extend_a_stalled_review(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        status = dict(action="status", run=self.run_id)
        self.assertEqual(self.send("Stop")["decision"], "block")
        answer = "PASS"
        before = "module example.org/report"
        for attempt in range(3):
            self.strict_vote("[review]", "timmy_reviewer", "CHANGES\n--id help omits allowed values")
            self.assertEqual(self.invoke(status)["review"]["reminders"], attempt)
            self.strict_vote("[review]", "timmy_architect", answer)
            finding, = self.invoke(status)["review"]["findings"]
            answer = f"PASS\n{finding}: checked the flag description"
            if attempt < 2:
                self.assertEqual(self.send("Stop")["decision"], "block")
            after = f"module example.org/report // unrelated comment {attempt}"
            self.edit_and_recheck("go.mod", before, after)
            before = after
        from timmy_gate import run_status
        before = self.invoke(status)
        self.assertEqual(before, run_status(self.directory, self.root, self.run_id))
        self.assertEqual(before["review"]["completion"], "BLOCKED")
        self.assertIn("DISPUTED", before["review"]["reason"])
        self.assertNotIn("next", before)
        with self.assertRaises(ValueError):
            request_recheck(self.directory, digest(self.event["session_id"]))
        refusal = self.review()
        self.denied(refusal)
        self.assertIn("DISPUTED", refusal["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.invoke(status), before)
        self.assertEqual(self.invoke(status)["review"]["reminders"], 2)

    def test_strict_correction_needs_both_answers_and_counts_only_once(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        status = dict(action="status", run=self.run_id)
        objection = "CHANGES\n--id help omits allowed values"
        self.strict_vote("[review]", "timmy_reviewer", "PASS")
        self.strict_vote("[review]", "timmy_architect", "PASS")
        self.strict_vote("[final-review]", "timmy_reviewer", objection)
        self.strict_vote("[final-review]", "timmy_architect", "PASS")
        finding, = self.invoke(status)["review"]["findings"]
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.edit_and_recheck("main.go", '\tid := flags.Int("id", 0, "report id")',
                              '\tid := flags.Int("id", 0, "report id (7 or 9)")')

        answer = f"PASS\n{finding}: --id help now lists 7 and 9"
        for attempt in range(3):
            self.strict_vote("[review]", "timmy_reviewer", answer)
            self.assertEqual(self.invoke(status)["review"]["reminders"], 1)
            self.strict_vote("[review]", "timmy_architect", answer)
            if attempt == 0:
                self.assertEqual(self.invoke(status)["review"]["reminders"], 0)
                self.assertEqual(self.send("Stop")["decision"], "block")
            self.strict_vote("[final-review]", "timmy_reviewer", objection)
            self.strict_vote("[final-review]", "timmy_architect", answer)
        self.denied(self.review())

    def test_redelivered_block_does_not_remove_a_newer_approval(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        before = self.send("Stop", hook_run_id="first")
        self.assertEqual(before["decision"], "block")
        self.approve_reviews(client=True)
        self.confirm(self.send("Stop", hook_run_id="second"))
        approved = receipt(self.directory, self.root, self.run_id)
        self.assertEqual(approved["status"], "PASS")
        duplicate = self.send("Stop", hook_run_id="first")
        self.assertEqual(duplicate["decision"], "block")
        self.assertEqual(duplicate["reason"], before["reason"])
        self.assertNotEqual(duplicate["systemMessage"], before["systemMessage"])
        self.assertEqual(receipt(self.directory, self.root, self.run_id), approved)
        current = self.invoke(dict(action="status", run=self.run_id))["review"]
        self.assertTrue(current["parent_confirmed"])

    def test_public_status_reports_completion_boundary(self):
        self.approve_candidate()
        status = dict(action="status", run=self.run_id)
        self.assertEqual(self.invoke(status)["review"]["completion"], "READY")
        self.assertEqual(self.send("Stop"), {})
        self.assertEqual(self.invoke(status)["review"]["completion"], "PASS")

    def test_status_distinguishes_a_new_attempt_from_the_reviewed_one(self):
        self.approve_candidate()
        state = self.store.read(self.run_id)
        self.store.begin(self.run_id, state["revision"], state["key"])
        report = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(report["next"], "check")
        self.assertEqual(report["review"]["completion"], "STALE")
        self.assertEqual(report["review"]["historical"], "READY")

    def test_replacing_the_attempt_during_status_cannot_combine_two_revisions(self):
        from gate.persistence import review_status

        self.approve_candidate()

        def supersede(*args):
            review = review_status(*args)
            state = self.store.read(self.run_id)
            self.store.begin(self.run_id, state["revision"], state["key"])
            return review

        with patch("gate.persistence.review_status", side_effect=supersede):
            report = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(report["status"], "STALE")
        self.assertNotIn("review", report)

    def test_receipt_requires_stop_and_survives_session_end(self):
        self.approve_candidate()
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")
        self.assertEqual(self.send("Stop"), {})
        self.send("SessionEnd")
        result = receipt(self.directory, self.root, self.run_id)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(len(set(result["reviewers"])), 4)
        (self.root / "main.go").write_text("package main\n")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")

    def test_receipt_cannot_outlive_a_replaced_attempt(self):
        self.approve_candidate()
        self.assertEqual(self.send("Stop"), {})
        state = self.store.read(self.run_id)
        self.store.begin(self.run_id, state["revision"], state["key"])
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")
        self.send("SessionEnd")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")

    def test_confirmed_receipt_and_review_status_follow_both_active_copies(self):
        self.bind_client()
        result = self.invoke(self.submit_candidate())
        self.assertEqual(result["status"], "PASS")
        self.approve_reviews(client=True)
        self.confirm(self.send("Stop"))
        approved = receipt(self.directory, self.root, self.run_id)
        self.assertEqual(approved["status"], "PASS")
        status = dict(action="status", run=self.run_id)
        copies = [Path(result[key]) for key in ("baseline_path", "candidate_path")]
        for path in copies:
            source = path / "main.go"
            original = source.read_bytes()
            source.write_bytes(original + b"\n")
            with self.subTest(path=path):
                current = dispatch(self.directory, self.root, status)
                self.assertEqual(current["status"], "STALE")
                verdict = receipt(self.directory, self.root, self.run_id)
                self.assertEqual((current["review"]["completion"], verdict["status"]), ("STALE", "STALE"))
                self.assertEqual(current["review"]["historical"], "PASS")
            source.write_bytes(original)
            self.assertEqual(receipt(self.directory, self.root, self.run_id), approved)
        self.send("SessionEnd")
        self.assertFalse(any(path.exists() for path in copies))
        self.assertEqual(receipt(self.directory, self.root, self.run_id), approved)

    def test_session_end_cannot_restore_pass_after_review_copy_disappears(self):
        self.approve_candidate()
        self.assertEqual(self.send("Stop"), {})
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")
        result = self.store.read(self.run_id)["result"]
        shutil.rmtree(result["candidate_path"])
        current = dispatch(self.directory, self.root, dict(action="status", run=self.run_id))
        self.assertEqual((current["status"], current["review"]["completion"]), ("STALE", "STALE"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")
        self.send("SessionEnd")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")

    def test_receipt_rechecks_stop_after_reading_the_copies(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        self.approve_reviews(client=True)
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

        def resume(state):
            self.client_event("resume", agent="same-thread", turn=self.event["turn_id"], parent=True)
            return True

        with patch("gate.snapshot.review_copies_match", side_effect=resume):
            self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")

    def test_client_cannot_confirm_stop_after_candidate_copy_changed(self):
        self.assert_changed_copy_blocks_confirmation("candidate_path")

    def test_client_cannot_confirm_stop_after_baseline_copy_changed(self):
        self.assert_changed_copy_blocks_confirmation("baseline_path")

    def assert_changed_copy_blocks_confirmation(self, path_key):
        self.bind_client()
        result = self.invoke(self.submit_candidate())
        self.assertEqual(result["status"], "PASS")
        self.approve_reviews(client=True)
        stop = self.send("Stop", hook_run_id="parent-stop")
        status = dict(action="status", run=self.run_id)
        self.assertEqual(dispatch(self.directory, self.root, status)["review"]["completion"], "PENDING")

        copy = Path(result[path_key]) / "main.go"
        original = copy.read_bytes()
        copy.write_bytes(original + b"\n")
        self.assertEqual(dispatch(self.directory, self.root, status)["status"], "STALE")
        with self.assertRaisesRegex(ValueError, "Снимок ревью изменился"):
            self.confirm(stop)
        copy.write_bytes(original)
        with self.assertRaises(ValueError):
            self.confirm(stop)
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")
        self.send("SessionEnd")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")

    def test_client_must_confirm_stop_before_receipt_is_visible(self):

        path = self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        self.approve_reviews(client=True)
        name = "final_review_timmy_architect"
        resumed = dict(agent_type="timmy_architect", agent_id=name, turn_id="new-turn")
        self.client_event("resume", agent=name, turn="new-turn", parent=False)
        self.send("SubagentStart", **resumed)
        verdict = dict(resumed, last_assistant_message="PASS", hook_run_id="verdict")
        child_stop = self.send("SubagentStop", **verdict)
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")
        self.confirm(child_stop, resumed)
        stop = self.send("Stop", hook_run_id="parent-stop")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")
        with self.assertRaises(ValueError):
            self.confirm(stop, hooks="different")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")
        self.confirm(stop)
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")
        path.unlink()
        self.send("SubagentStop", **verdict)
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")
        self.send("Stop", hook_run_id="parent-stop")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")
        self.send("SessionEnd")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")
        (self.directory / "installation.json").write_bytes(canonical({"files": {}, "hooks": {}, "version": 2}))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "STALE")

    def test_client_can_observe_resumption_after_the_new_stop_hook(self):
        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        self.approve_reviews(client=True)
        name = "final_review_timmy_architect"
        resumed = dict(agent_type="timmy_architect", agent_id=name, turn_id="new-turn")
        self.send("SubagentStart", **resumed)
        latest = self.send("SubagentStop", **resumed, last_assistant_message="PASS")
        self.client_event("resume", agent=name, turn="new-turn", parent=False)
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.confirm(latest, resumed)
        self.confirm(self.send("Stop"))
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")

    def test_previous_parent_marker_cannot_replace_the_final_stop(self):

        self.bind_client()
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        self.approve_reviews(client=True)
        previous = self.send("Stop")
        current = self.send("Stop")
        self.assertNotEqual(current["systemMessage"], previous["systemMessage"])
        with self.assertRaises(ValueError):
            self.confirm(previous)
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")

    def test_old_turn_and_stale_child_marker_cannot_confirm_pass(self):
        for fault in ("turn", "marker", "agent", "none"):
            with self.subTest(fault=fault):
                self.event["session_id"] = "case-" + fault
                self.bind_client()
                context = self.send("UserPromptSubmit", prompt=self.prompt)["hookSpecificOutput"]["additionalContext"]
                self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
                role = "timmy_reviewer"
                child = dict(agent_type=role, agent_id="review_first", turn_id="reviewer-turn")
                args = dict(agent_type=role, task_name="review_first", message="[review]", fork_turns="none")
                call = self.call(args, "spawn_agent")
                self.assertEqual(self.send("PreToolUse", **call), {})
                self.send("SubagentStart", **child)
                self.client_event("launch", call=call["tool_use_id"], agent="review_first", parent_turn="parent")
                previous = self.send("SubagentStop", **child, last_assistant_message="PASS")
                current = self.send("SubagentStop", **child, last_assistant_message="PASS")
                self.assertNotEqual(current["systemMessage"], previous["systemMessage"])
                if fault == "none":
                    self.confirm(current, child)
                else:
                    target = dict(child)
                    if fault == "turn":
                        target["turn_id"] = "old"
                    if fault == "agent":
                        target["agent_id"] = "foreign"
                    with self.assertRaises(ValueError):
                        self.confirm(previous if fault == "marker" else current, target)
                self.send("PostToolUse", **call, tool_response={"task_name": "/team/review_first"})
                status = self.invoke(dict(action="status", run=self.run_id))["review"]
                self.assertEqual(status["initial"], 1 if fault == "none" else 0)

    def test_new_start_after_stop_invalidates_receipt_before_confirmation(self):

        self.approve_candidate()
        self.assertEqual(self.send("Stop"), {})
        self.send("SubagentStart", agent_type="timmy_reviewer", agent_id="late", turn_id="late")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")

    def test_stale_status_keeps_both_pairs_without_granting_approval(self):
        from review_hook import digest, review_status

        self.approve_candidate()
        session = digest(self.event["session_id"])
        self.assertEqual(review_status(self.directory, session)["completion"], "READY")
        (self.root / "main.go").write_text("package main\n")
        direct = review_status(self.directory, session)
        self.assertEqual(direct["completion"], "STALE")
        self.assertEqual(direct["historical"], "READY")
        result = self.invoke(dict(action="status", run=self.run_id))
        self.assertEqual(result["status"], "STALE")
        self.assertEqual(result["next"], "check")
        self.assertEqual(result["review"]["completion"], "STALE")
        self.assertEqual(result["review"]["historical"], "READY")
        self.assertEqual((result["review"]["initial"], result["review"]["final"]), (2, 2))
        self.assertEqual(self.send("Stop")["decision"], "block")

    def test_lost_binding_on_child_start_preserves_the_failure_after_restoration(self):
        path = self.bind_client()
        self.assertEqual(self.review(), {})
        original = path.read_bytes()
        path.unlink()
        child = dict(agent_type="timmy_reviewer", agent_id="first", turn_id="first")
        self.assertIn("конфигурация", self.send("SubagentStart", **child)["systemMessage"])
        path.write_bytes(original)
        self.denied(self.review())
        stop = self.send("Stop")
        self.assertIn("конфигурация", stop["systemMessage"])
        self.assertEqual(self.send("Stop"), stop)

    def test_close_after_changed_configuration_invalidates_approval(self):
        from gate.client import binding
        from gate.contracts import digest
        from review_hook import digest as session_key
        import time

        config = {"files": {}, "hooks": {}}
        path = self.directory / "installation.json"
        path.write_bytes(canonical(config))
        binding(self.directory, session_key("test")).write_bytes(canonical(
            dict(root=str(self.root), installation=digest(config), expires_monotonic=time.monotonic() + 60, hooks="verified")))
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        self.assertEqual(self.review(), {})
        child = dict(agent_type="timmy_reviewer", agent_id="first", turn_id="first")
        self.send("SubagentStart", **child)
        path.write_bytes(canonical(dict(config, version=2)))
        self.send("PostToolUse", **self.call({"id": "first"}, "close_agent"), tool_response={"status": "closed"})
        path.write_bytes(canonical(config))
        self.denied(self.review())
        stop = self.send("Stop")
        self.assertNotIn("decision", stop)
        self.assertIn("конфигурация", stop["systemMessage"])
        self.assertEqual(self.send("Stop"), stop)

    def test_corrupt_receipt_cannot_be_accepted(self):

        self.approve_candidate()
        self.assertEqual(self.send("Stop"), {})
        with self.store._transaction(write=True) as db:
            row = db.execute("SELECT * FROM receipts").fetchone()
        for mutation in ("expires=expires+86400", "data=replace(data, 'PASS', 'PENDING')"):
            with self.store._transaction(write=True) as db:
                db.execute("INSERT OR REPLACE INTO receipts VALUES (?, ?, ?, ?)", row)
                db.execute("UPDATE receipts SET " + mutation)
            with self.assertRaises(ValueError):
                receipt(self.directory, self.root, self.run_id)

    def test_redelivery_preserves_receipt_but_late_objection_revokes_it(self):
        self.approve_candidate()
        self.assertEqual(self.send("Stop"), {})
        name = "final_review_timmy_reviewer"
        child = dict(agent_id=name, agent_type="timmy_reviewer", turn_id=name)
        self.send("SubagentStop", **child, last_assistant_message="PASS")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "PASS")
        self.send("SubagentStop", **child, last_assistant_message="CHANGES")
        self.assertEqual(receipt(self.directory, self.root, self.run_id)["status"], "BLOCKED")

    def test_external_change_invalidates_the_pass(self):
        self.assertEqual(self.invoke(self.submit_candidate())["status"], "PASS")
        (self.root / "main.go").write_text("package main\n")
        response = self.review()
        self.denied(response)
        self.assertIn("mcp__timmy__gate", response["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.send("Stop")["decision"], "block")


if __name__ == "__main__":
    unittest.main()
