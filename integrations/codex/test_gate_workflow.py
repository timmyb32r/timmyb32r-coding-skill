import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gate import snapshot
from gate.contracts import accepted, canonical, digest, observation, environment_hash
from gate.hook import Hook, Turn
from gate.store import Conflict, Store
from timmy_gate import execute

IMAGE = os.environ.get("TIMMY_GATE_GO_IMAGE")
FIXTURE = Path(__file__).parent / "fixtures" / "report"


class Workflow(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.directory = Path(workspace.name) / "private"
        self.root = Path(workspace.name).resolve() / "report"
        shutil.copytree(FIXTURE, self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.store = Store(self.directory)
        self.hook = Hook(self.directory, "session", self.store)
        self.profile = dict(root=str(self.root), entry=".", language="go", image=IMAGE,
                            adapter="report", fixture="ids", required_tests=["example.org/report:TestDefaultJSON", "example.org/report:TestInvalidFormat", "example.org/report:TestYAML"],
                            allowed_args=[["export", "--id", "7", "--format", "yaml"]])
        path = self.directory / "profile.json"
        path.write_bytes(canonical([self.profile]))
        path.chmod(0o600)
        self.new_run()
        self.requirements = [dict(id="C1", source="request#1", kind="add", when="id 7",
                                  expect="YAML", proof="process", stage="now", regression="example.org/report:TestYAML")]

    def new_run(self):
        self.run_id = self.store.create("session", self.root)
        self.store.update(self.run_id, 0, {"environment": environment_hash(self.profile)})
        self.store.bind_baseline(self.run_id, 1, snapshot.fingerprint(self.root))

    def cli(self, action, **data):
        return execute(self.directory, self.root, action, self.run_id, data)

    def register_packet(self):
        ticket = self.cli("begin", requirements=self.requirements)["ticket"]
        case = dict(case="yaml", source="request#1", adapter="report", fixture="ids",
                    args=self.profile["allowed_args"][0], reason="preserve type",
                    expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}})
        packet = dict(assignment=ticket, cases=[case], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})
        return packet

    def freeze(self, *, persist=True):
        packet = self.register_packet()
        with self.assertRaises(ValueError):
            self.cli("freeze", packet=dict(packet, gaps=["changed"]), requirements=self.requirements)
        with self.assertRaisesRegex(ValueError, "permanent regression"):
            self.cli("freeze", packet=packet, requirements=[dict(self.requirements[0], regression="missing")])
        self.cli("freeze", packet=packet, requirements=self.requirements)
        if persist:
            (self.root / "timmy_regressions.json").write_bytes(canonical(packet["cases"]))

    def test_ambiguous_source_and_wrong_bug(self):
        from timmy_gate import coverage, check_baseline
        item = self.requirements[0]
        cases = [{"source": item["source"], "case": "yaml"}]
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            coverage([item, dict(item, id="C2")], cases, None)
        with self.assertRaisesRegex(ValueError, "shared"):
            coverage([item, dict(item, id="C2")], cases, {"C1": ["yaml"], "C2": ["yaml"]})
        bug = dict(item, bugfix=True, failure={"case": "yaml", "observed": {"exit": 2}})
        frozen = dict(requirements=[bug], covers={"C1": ["yaml"]}, packet={"cases": cases})
        outcomes = [observation("build", "PASS", "ok"), observation("yaml", "FAIL", {"observed": {"exit": 1}})]
        with patch("gate.runner.run", return_value=outcomes):
            with self.assertRaisesRegex(ValueError, "not reproduced"):
                check_baseline({"base_path": self.root}, self.profile, frozen)
            outcomes[-1]["evidence"]["observed"]["exit"] = 2
            self.assertEqual(check_baseline({"base_path": self.root}, self.profile, frozen)[0], outcomes)

    def test_missing_python_module_does_not_reproduce_a_bug(self):
        from types import SimpleNamespace
        from gate import python_cli, runner

        self.profile.update(language="python", entry="report.py", required_tests=["test_report.Export.test_default"])
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        self.new_run()
        case = dict(case="yaml", source="request#1", adapter="report", fixture="ids",
                    args=self.profile["allowed_args"][0], reason="missing format",
                    expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}})
        result = SimpleNamespace(stdout=b"", stderr=b"ModuleNotFoundError: No module named 'format'\n", returncode=1)
        sandbox = SimpleNamespace(execute=lambda command, **options: result)
        outcome = runner._case(python_cli, sandbox, "report.py", case)
        self.assertEqual(outcome["status"], "BLOCKED")
        result.stderr = b"ImportError: missing name\nModuleNotFoundError: No module named 'format'\n"
        chained = runner._case(python_cli, sandbox, "report.py", case)
        self.assertEqual(chained["status"], "BLOCKED")
        self.assertEqual(chained["evidence"]["observed"]["error"], "ModuleNotFoundError")
        bug = dict(self.requirements[0], regression=self.profile["required_tests"][0], bugfix=True,
                   failure={"case": "yaml", "observed": outcome["evidence"]["observed"]})
        ticket = self.cli("begin", requirements=[bug])["ticket"]
        packet = dict(assignment=ticket, cases=[case], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})
        with patch("gate.runner.run", return_value=[observation("build", "PASS", "ok"), outcome]):
            with self.assertRaisesRegex(ValueError, "not reproduced"):
                self.cli("freeze", packet=packet, requirements=[bug])

    def test_unapproved_transfer_and_weakened_regression(self):
        self.freeze(persist=False)
        state = self.store.read(self.run_id)
        deferred = dict(id="C2", source="request#2", kind="keep", when="load",
                        expect="bounded", proof="project", stage="release", regression="stress")
        with self.assertRaisesRegex(ValueError, "unapproved"):
            self.cli("freeze", packet=state["frozen"]["packet"], requirements=[*self.requirements, deferred])
        (self.root / "main_test.go").write_text("package main\n")
        with self.assertRaisesRegex(ValueError, "existing test changed"):
            self.cli("check")

    def test_renaming_an_original_test_file_still_blocks_the_same_test_names(self):
        self.freeze()
        (self.root / "main_test.go").rename(self.root / "renamed_test.go")
        with self.assertRaisesRegex(ValueError, "existing test changed.*main_test.go"):
            self.cli("check")

    def test_approved_transfer_is_visible(self):
        self.profile["deferred"] = {"stress": {"stage": "release", "delay_ms": 1500}}
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        self.new_run()
        self.assertEqual(self.cli("status")["contract"]["deferred"], self.profile["deferred"])
        self.requirements.append(dict(id="C2", source="request#2", kind="add", when="load",
                                      expect="bounded", proof="project", stage="release", regression="stress"))
        self.freeze()
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests", "yaml")]
        with patch("gate.runner.run", return_value=outcomes):
            self.assertEqual(self.cli("check")["deferred"], [{"test": "stress", "stage": "release", "delay_ms": 1500}])
            self.assertEqual(self.cli("status")["obligations"]["C2"]["stage"], "release")

    def approve_inspection(self):
        question = dict(id="C2", source="request#2", kind="add", when="export",
                        expect="one owner for format selection", proof="inspection", role="timmy_architect", stage="now")
        self.profile["inspections"] = [question]
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        self.new_run()
        return question

    def test_project_inspections_remain_mandatory_after_cleanup(self):
        inspection = self.approve_inspection()
        self.assertEqual(self.cli("status")["contract"]["inspections"], [inspection])
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        with patch("gate.runner.run", return_value=good):
            for _ in range(2):
                self.freeze()
                result = self.cli("check")
                self.assertEqual(result["inspection"], [inspection])
                turn = Turn(self.run_id, str(self.root))
                self.hook.admit(turn)
                self.assertFalse(turn.answers("timmy_architect", "PASS"))
                self.assertTrue(turn.answers("timmy_architect", "PASS\nC2: format selection has one owner"))
                self.store.cleanup("session")
                self.new_run()

    def test_project_question_must_be_assigned_to_a_reviewer(self):
        inspection = self.approve_inspection()
        self.profile["inspections"] = [dict(inspection, role="worker")]
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        self.new_run()
        with self.assertRaisesRegex(ValueError, "unknown inspection role"):
            self.cli("begin", requirements=self.requirements)

    def test_project_and_inspection_without_process_cases(self):
        item = dict(self.requirements[0], kind="keep", proof="project")
        inspection = self.approve_inspection()
        with self.assertRaisesRegex(ValueError, "unapproved inspection"):
            self.cli("begin", requirements=[dict(inspection, expect="YAML")])
        requirements = [item, inspection]
        ticket = self.cli("begin", requirements=requirements)["ticket"]
        packet = dict(assignment=ticket, cases=[], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests")]
        with patch("gate.runner.run", return_value=outcomes):
            self.cli("freeze", packet=packet, requirements=requirements)
            result = self.cli("check")
            self.assertEqual(result["status"], "PASS")
            self.assertEqual(result["inspection"], [inspection])
            self.assertEqual(result["obligations"]["C1"]["regression"], item["regression"])
            with self.assertRaises(ValueError):
                self.cli("freeze", packet=packet, requirements=[*requirements, dict(self.requirements[0], id="C3")])

    def test_coverage_cannot_move_between_requirements(self):
        item = self.requirements[0]
        requirements = [item, dict(item, id="C2")]
        ticket = self.cli("begin", requirements=requirements)["ticket"]
        case = dict(case="yaml", source="request#1", adapter="report", fixture="ids",
                    args=self.profile["allowed_args"][0], reason="preserve type",
                    expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}})
        packet = dict(assignment=ticket, cases=[case, dict(case, case="other")], gaps=[], questions=[])
        state = self.store.read(self.run_id)
        self.store.update(self.run_id, state["revision"], {"packet_hash": digest(packet)})
        data = dict(packet=packet, requirements=requirements, covers={"C1": ["yaml"], "C2": ["other"]})
        original = self.cli("freeze", **data)
        with self.assertRaisesRegex(ValueError, "reassigned"):
            self.cli("freeze", **dict(data, covers={"C1": ["other"], "C2": ["yaml"]}))
        self.assertEqual(self.cli("freeze", **data), original)

    def test_permanent_cases_and_unstable_result(self):
        from timmy_gate import permanent_cases
        self.freeze()
        bank = self.root / "timmy_regressions.json"
        cases = self.store.read(self.run_id)["frozen"]["packet"]["cases"]
        with self.assertRaisesRegex(ValueError, "missing permanent"):
            permanent_cases(self.root, self.root, [dict(cases[0], case="new")], self.profile)
        self.assertEqual(permanent_cases(self.root, self.root, [], self.profile)[0]["case"], "previous-0")
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests", "yaml")]
        red = [*outcomes[:2], observation("yaml", "FAIL", {"reason": "wrong"})]
        with patch("gate.runner.run", side_effect=[red, red, outcomes, red]):
            first = self.cli("check")
            self.assertTrue(first["results"][-1]["also_failed_on_baseline"])
            second = self.cli("check")
            self.assertEqual(second["status"], "BLOCKED")
            self.assertEqual(second["prior_failure"], first)
        bank.unlink()

    def test_change_needs_a_prior_case_and_executable_replacement(self):
        prior = dict(case="yaml", source="request#1", adapter="report", fixture="ids",
                     args=self.profile["allowed_args"][0], reason="preserve type",
                     expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}})
        bank = self.root / "timmy_regressions.json"
        bank.write_bytes(canonical([prior]))
        self.new_run()
        change = dict(self.requirements[0], kind="change", basis="remove YAML", expect="exit 2, empty stdout")
        for invalid in (change, dict(change, replaces=[]), dict(change, replaces=["a" * 64]),
                        dict(change, replaces=[digest(prior)], proof="inspection", role="timmy_architect")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.cli("begin", requirements=[invalid])
        change["replaces"] = [digest(prior)]
        ticket = self.cli("begin", requirements=[change])["ticket"]
        new = dict(prior, expect={"exit": 2, "stdout": {"op": "empty"}})
        packet = dict(assignment=ticket, cases=[new], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})
        with self.assertRaises(ValueError):
            self.cli("freeze", packet=packet, requirements=[dict(change, replaces=["b" * 64])])
        self.cli("freeze", packet=packet, requirements=[change])
        bank.write_bytes(canonical([new]))
        from timmy_gate import permanent_cases
        self.assertEqual(permanent_cases(Path(current["base_path"]), self.root, [new], self.profile, [change]), [])

    def test_retirement_cannot_silently_discard_new_obligations(self):
        prior = {"case": "legacy"}
        (self.root / "timmy_regressions.json").write_bytes(canonical([prior]))
        self.new_run()
        old = dict(id="C1", source="request#1", kind="retire", when="legacy flag",
                   basis="remove legacy flag", stage="now", replaces=[digest(prior)])
        with self.assertRaisesRegex(ValueError, "use change"):
            self.cli("begin", requirements=[dict(old, proof="process", expect="exit 2, empty stdout")])
        ticket = self.cli("begin", requirements=[old])["ticket"]
        packet = dict(assignment=ticket, cases=[], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})
        self.cli("freeze", packet=packet, requirements=[old])

    def test_change_requires_the_new_rejection_even_when_the_old_case_is_removed(self):
        from gate import cases
        from timmy_gate import coverage, validate_requirements

        requirement = dict(self.requirements[0], kind="change", basis="remove YAML", expect="exit 2, empty stdout",
                           replaces=["a" * 64])
        validate_requirements([requirement])
        case = dict(case="invalid", source="request#1", adapter="report", fixture="ids",
                    args=self.profile["allowed_args"][0], reason="reject retired format",
                    expect={"exit": 2, "stdout": {"op": "empty"}})
        packet = dict(assignment="ticket", cases=[], gaps=[], questions=[])
        with self.assertRaisesRegex(ValueError, "missing process coverage"):
            cases.validate(packet, "ticket", [requirement], self.profile)
        packet["cases"].append(case)
        checks = cases.validate(packet, "ticket", [requirement], self.profile)
        self.assertEqual(coverage([requirement], checks, None), {"C1": ["invalid"]})
        self.assertFalse(cases.compare(case["expect"], 0, b"id: 7\n"))
        self.assertTrue(cases.compare(case["expect"], 2, b""))

    def test_change_requires_explicit_retirement_and_preserves_types(self):
        from timmy_gate import permanent_cases
        self.freeze()
        case = self.store.read(self.run_id)["frozen"]["packet"]["cases"][0]
        case["expect"]["stdout"]["value"] = {"id": 1}
        bank = self.root / "timmy_regressions.json"
        bank.write_bytes(canonical([case]))
        old = self.directory / "old"
        shutil.copytree(self.root, old)
        case["expect"]["stdout"]["value"] = {"id": True}
        bank.write_bytes(canonical([case]))
        with self.assertRaisesRegex(ValueError, "missing permanent"):
            permanent_cases(old, self.root, [case], self.profile)
        prior = self.store.read(self.run_id)["frozen"]["packet"]["cases"][0]
        prior["expect"]["stdout"]["value"] = {"id": 1}
        retired = {"kind": "retire", "replaces": [digest(prior)], "basis": "new output contract"}
        self.assertEqual(permanent_cases(old, self.root, [case], self.profile, [retired]), [])
        with self.assertRaises(ValueError):
            permanent_cases(old, self.root, [case], self.profile, [dict(retired, basis="")])

    def test_repeated_baseline_and_disappearing_test(self):
        from timmy_gate import compare_baseline
        before = [observation("tests", "PASS", {"discovered": ["a", "b"]}),
                  observation("case", "PASS", {"exit": 0})]
        results = [observation("tests", "PASS", {"discovered": ["a"]}),
                   observation("case", "PASS", {"exit": 0})]
        compare_baseline(before, results, [observation("case", "FAIL", {"exit": 2})])
        self.assertEqual(results[0]["missing_tests"], ["b"])
        self.assertTrue(results[1]["baseline_conflict"])
        self.assertEqual([r["status"] for r in results], ["BLOCKED", "BLOCKED"])

    def test_begin_recovers_after_interrupted_publication(self):
        with patch.object(Store, "update", side_effect=Conflict("busy")):
            with self.assertRaisesRegex(Conflict, "busy"):
                self.cli("begin", requirements=self.requirements)
        self.assertFalse(self.store.read(self.run_id).get("ticket"))
        orphan = self.directory / f"base-{self.run_id}-{'a' * 32}"
        snapshot.capture(self.root, orphan)
        first = self.cli("begin", requirements=self.requirements)
        self.assertEqual(self.cli("begin", requirements=self.requirements), first)
        state = self.store.read(self.run_id)
        self.assertEqual(state["baseline"], snapshot.fingerprint(self.root))
        base = Path(state["base_path"])
        self.assertNotEqual(base, orphan)
        self.assertEqual(state["base_copy"], snapshot.copy_digest(base))
        self.store.discard(self.run_id, state["revision"])
        self.assertFalse(base.exists())
        self.assertFalse(orphan.exists())

    def test_concurrent_begin_cannot_remove_the_winning_snapshot(self):
        from timmy_gate import begin

        initial = self.store.read(self.run_id)
        data = {"requirements": self.requirements}
        original = Store.update
        winner = []

        def publish(store, run, revision, fields):
            with patch.object(Store, "update", original):
                winner.append(self.cli("begin", **data))
            return original(store, run, revision, fields)

        with patch.object(Store, "update", publish), self.assertRaises(Conflict):
            begin(self.store, initial, self.root, data)
        state = self.store.read(self.run_id)
        base = Path(state["base_path"])
        self.assertEqual(state["base_copy"], snapshot.copy_digest(base))
        self.assertEqual(self.cli("begin", **data), winner[0])
        self.assertEqual(list(self.directory.glob("base-*")), [base])

    def test_truncated_tester_response_allows_a_fresh_assignment(self):
        turn = Turn(self.run_id, str(self.root))
        ticket = self.cli("begin", requirements=self.requirements)["ticket"]
        self.hook.start_tester(turn, {"task_name": "tester_" + ticket, "fork_turns": "none"}, "call", "parent")
        self.hook.tester_event(turn, True, "first", "first-turn", "")
        self.hook.tester_event(turn, False, "first", "first-turn", '{"assignment":')
        self.assertEqual(self.store.read(self.run_id)["failed_ticket"], ticket)
        self.hook.start_write(turn, "retry")
        fresh = self.cli("begin", requirements=self.requirements, replace_ticket=ticket, reason="truncated")
        self.hook.finish_write(turn, "Bash", {"exit_code": 0})
        self.assertNotEqual(fresh["ticket"], ticket)
        self.hook.start_tester(turn, {"task_name": "tester_" + fresh["ticket"], "fork_turns": "none"}, "retry-2", "parent")
        self.hook.tester_event(turn, True, "second", "second-turn", "")
        case = dict(case="yaml", source="request#1", adapter="report", fixture="ids",
                    args=self.profile["allowed_args"][0], reason="preserve type",
                    expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}})
        packet = dict(assignment=fresh["ticket"], cases=[case], gaps=[], questions=[])
        old = dict(packet, assignment=ticket)
        self.hook.tester_event(turn, False, "first", "first-turn", canonical(old).decode())
        self.hook.tester_event(turn, False, "second", "first-turn", canonical(packet).decode())
        self.assertIsNone(self.store.read(self.run_id)["packet_hash"])
        self.hook.tester_event(turn, False, "second", "second-turn", canonical(packet).decode())
        with self.assertRaisesRegex(ValueError, "recorded response"):
            self.cli("freeze", packet=old, requirements=self.requirements)
        self.cli("freeze", packet=packet, requirements=self.requirements)

    def test_replace_ticket_before_edit(self):
        self.approve_inspection()
        self.freeze(persist=False)
        old = self.store.read(self.run_id)
        extra = self.profile["inspections"][0]
        data = dict(requirements=[*self.requirements, extra], replace_ticket=old["ticket"], reason="new gap")
        new = self.cli("begin", **data)
        self.assertNotEqual(new["ticket"], old["ticket"])
        state = self.store.read(self.run_id)
        self.assertIsNone(state["packet_hash"])
        self.assertEqual(state["previous_frozen"], old["frozen"])
        with self.assertRaisesRegex(ValueError, "freeze before check"):
            self.cli("check")
        self.assertEqual(state["replaced"][0]["packet"], old["packet_hash"])
        turn = Turn(self.run_id, str(self.root))
        self.hook.start_tester(turn, {"task_name": "tester_" + new["ticket"], "fork_turns": "none"}, "call", "parent")
        self.hook.tester_event(turn, True, "agent", "turn", "")
        packet = dict(old["frozen"]["packet"], assignment=new["ticket"])
        self.hook.tester_event(turn, False, "agent", "turn", canonical(packet).decode())
        self.cli("freeze", packet=packet, requirements=data["requirements"])
        self.assertIn(extra, self.store.read(self.run_id)["frozen"]["requirements"])
        (self.root / "other").write_text("edited")
        with self.assertRaises(Conflict):
            self.cli("begin", **dict(data, replace_ticket=new["ticket"]))

    def test_successful_tests_survive_failed_attempt(self):
        self.freeze()
        def results(names):
            return [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": names}),
                    observation("yaml", "PASS", "ok")]
        before = results(["a"])
        good = results(["a", "b"])
        failed = results(["a", "b"])
        failed[0]["status"] = "FAIL"
        with patch("gate.runner.run", side_effect=[good, before, failed, before, results(["a"]), before]):
            self.assertEqual(self.cli("check")["status"], "PASS")
            (self.root / "other").write_text("1")
            self.assertEqual(self.cli("check")["status"], "FAIL")
            (self.root / "other").write_text("2")
            result = self.cli("check")
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["results"][1]["missing_tests"], ["b"])

    def test_measured_output_limit_cannot_be_hidden_by_retry(self):
        from types import SimpleNamespace
        from gate import go_cli, runner

        self.freeze()
        case = self.store.read(self.run_id)["frozen"]["packet"]["cases"][0]
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        import sys

        def overflow(stream):
            command = [sys.executable, "-I", "-B", "-c", f"import sys; sys.{stream}.write('x' * 2097152)"]
            with self.assertRaises(runner.Blocked) as caught:
                runner._capture(command)
            return caught.exception

        for failure, expected in ((runner.Blocked("Docker unavailable"), "PASS"),
                                  (subprocess.CompletedProcess([], 0, b"x" * 65537, b""), "BLOCKED"),
                                  (runner.Blocked("inspect failed", stdout=b"x" * 65537), "BLOCKED"),
                                  (overflow("stdout"), "BLOCKED"), (overflow("stderr"), "BLOCKED")):
            with self.subTest(expected=expected, cause=type(failure).__name__):
                def execute_command(*args, **kwargs):
                    if isinstance(failure, Exception):
                        raise failure
                    return failure

                sandbox = SimpleNamespace(execute=execute_command)
                rejected = runner._case(go_cli, sandbox, ".", case)
                self.assertEqual(rejected["status"], "BLOCKED")
                with patch("gate.runner.run", side_effect=[[*good[:2], rejected], good, good, good]):
                    first = self.cli("check")
                    second = self.cli("check")
                    self.assertEqual(second["status"], expected)
                    if expected == "BLOCKED":
                        self.assertEqual(second["prior_failure"], first)
                        with self.assertRaises(ValueError):
                            self.hook.admit(Turn(self.run_id, str(self.root)))
                self.new_run()
                self.freeze()

    def test_inspect_failure_preserves_received_test_results(self):
        from gate import python_cli, runner

        sandbox = runner._Sandbox(IMAGE, self.root, cleanup=None, source="source")
        output = subprocess.CompletedProcess([], 1, b'{"start":"case"}\n{"fail":"case"}\n', b"")
        with patch.object(sandbox, "_create", return_value="container"), \
                patch("gate.runner._capture", return_value=output), \
                patch("gate.runner._control", side_effect=runner.Blocked("inspect failed")):
            report = runner._tests(python_cli, sandbox, [])
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["evidence"]["failures"], ["case"])
        self.assertEqual(report["evidence"]["observed_tests"], ["case"])
        self.freeze()
        extra = self.root / "extra_test.go"
        extra.write_text("package main")
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        with patch("gate.runner.run", side_effect=[[good[0], report, good[2]], good, good, good]):
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            extra.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_partial_failures_survive_retries_on_all_paths(self):
        for phase in ("freeze", "baseline", "regression", "candidate"):
            for observed in (False, True):
                with self.subTest(phase=phase, observed=observed):
                    self.new_run()
                    self.requirements[0]["kind"] = "keep" if phase == "freeze" else "add"
                    self.check_partial_failure(phase, observed)

    def check_partial_failure(self, phase, observed):
        def good():
            return [observation("build", "PASS", "ok"),
                    observation("tests", "PASS", {"discovered": ["a"], "passed": ["a"]}),
                    observation("yaml", "PASS", "ok")]

        partial = observation("tests", "BLOCKED", {"reason": "timeout", "failures": ["a"] if observed else [],
                                                   "observed_tests": ["a"] if observed else []})
        first = good()
        first[1] = partial
        if phase == "freeze":
            runs = [first, good(), good()]
        elif phase == "baseline":
            runs = [good(), first, good(), good()]
        elif phase == "regression":
            first[1] = observation("tests", "BLOCKED", {**good()[1]["evidence"], "baseline_regression": partial})
            second = good()
            second[1]["evidence"]["baseline_regression"] = observation("tests", "FAIL", {"failures": ["a"]})
            runs = [first, good(), second, good()]
        else:
            runs = [first, good(), good(), good()]
        with patch("gate.runner.run", side_effect=runs):
            self.freeze()
            if phase != "freeze":
                self.assertEqual(self.cli("check")["status"], "BLOCKED")
            result = self.cli("check")
            self.assertEqual(result["status"], "BLOCKED" if observed else "PASS")
            if observed and phase in ("freeze", "baseline"):
                self.assertEqual(result["baseline_results"][1]["first_observation"], partial)
                self.assertTrue(result["results"][1]["baseline_conflict"])

    def test_interrupted_go_tests_cannot_be_removed(self):
        from types import SimpleNamespace
        from gate import go_cli, runner

        self.freeze()
        extra = self.root / "extra_test.go"
        extra.write_text("package main")
        events = [
            {"Action": "start", "Package": "report"},
            {"Action": "run", "Package": "report", "Test": "TestExtra"},
            {"Action": "fail", "Package": "report", "Test": "TestExtra"},
            {"Action": "run", "Package": "report", "Test": "TestNext"},
        ]
        prefix = b"\n".join(map(canonical, events)) + b"\n"
        for reason in ("container timeout", "container output limit exceeded"):
            with self.subTest(reason=reason):
                def execute_test(command):
                    if command[1] == "list":
                        return SimpleNamespace(stdout=b"report\t/project\n", returncode=0)
                    raise runner.Blocked(reason, stdout=prefix)

                report = runner._tests(go_cli, SimpleNamespace(execute=execute_test), [])
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["evidence"]["observed_tests"], ["report:TestExtra", "report:TestNext"])
                self.assertEqual(report["evidence"]["failures"], ["report:TestExtra"])
                good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                        observation("yaml", "PASS", "ok")]
                with patch("gate.runner.run", side_effect=[[good[0], report, good[2]], good, good, good]):
                    self.assertEqual(self.cli("check")["status"], "BLOCKED")
                    extra.unlink()
                    with self.assertRaisesRegex(ValueError, "existing test changed"):
                        self.cli("check")
                    extra.write_text("package main")

    def test_go_build_error_cannot_hide_a_test_in_another_package(self):
        from types import SimpleNamespace
        from gate import go_cli, runner

        self.freeze()
        extra = self.root / "extra_test.go"
        extra.write_text("package main")
        events = [
            {"Action": "build-fail", "ImportPath": "report/broken"},
            {"Action": "start", "Package": "report"},
            {"Action": "run", "Package": "report", "Test": "TestExtra"},
            {"Action": "fail", "Package": "report", "Test": "TestExtra"},
            {"Action": "fail", "Package": "report"},
        ]
        output = SimpleNamespace(stdout=b"\n".join(map(canonical, events)), stderr=b"", returncode=1)
        locations = SimpleNamespace(stdout=b"report\t/project\nreport/broken\t/project/broken\n", returncode=0)
        sandbox = SimpleNamespace(execute=lambda command: locations if command[1] == "list" else output)
        report = runner._tests(go_cli, sandbox, [])
        broken = self.root / "broken" / "new_test.go"
        broken.parent.mkdir()
        broken.write_text("invalid")
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        fixed = [good[0], observation("tests", "PASS", {"discovered": ["a", "report:TestExtra"]}), good[2]]
        with patch("gate.runner.run", side_effect=[[good[0], report, good[2]], good, fixed, good]):
            self.assertEqual(self.cli("check")["status"], "FAIL")
            broken.write_text("package broken")
            self.assertEqual(self.cli("check")["status"], "PASS")
            extra.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_python_discovery_error_can_be_repaired_in_the_same_run(self):
        import sys
        from types import SimpleNamespace
        from gate import python_cli

        self.profile.update(language="python", entry="report.py", required_tests=["test_report.Export.test_default"])
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        (self.root / "test_report.py").write_text(
            "import unittest\nclass Export(unittest.TestCase):\n    def test_default(self): pass\n")
        self.new_run()
        self.requirements[0].update(kind="keep", proof="project", regression=self.profile["required_tests"][0])
        ticket = self.cli("begin", requirements=self.requirements)["ticket"]
        packet = dict(assignment=ticket, cases=[], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})

        def run(tree, profile, cases, **kwargs):
            def invoke(command):
                return subprocess.run([sys.executable, *command[1:]], cwd=tree, capture_output=True, timeout=5)

            report = python_cli.tests(SimpleNamespace(execute=invoke), profile["required_tests"])
            return [observation("build", "PASS", "ok"), report]

        with patch("gate.runner.run", side_effect=run):
            self.cli("freeze", packet=packet, requirements=self.requirements)
            extra = self.root / "test_extra.py"
            test = "import unittest\nclass Export(unittest.TestCase):\n    def test_extra(self): pass\n"
            extra.write_text("import unavailable_dependency\n" + test)
            result = self.cli("check")
            self.assertEqual(result["status"], "BLOCKED")
            state = self.store.read(self.run_id)
            self.assertEqual(state["protected_tests"], self.profile["required_tests"])
            self.assertNotIn(extra.name, state["protected_files"])
            extra.write_text(test)
            self.assertEqual(self.cli("check")["status"], "PASS")
            extra.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_python_early_exit_cannot_hide_a_failed_test(self):
        import sys
        from types import SimpleNamespace
        from gate import python_cli

        self.profile.update(language="python", entry="report.py", required_tests=["test_report.Export.test_default"])
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        (self.root / "test_report.py").write_text(
            "import unittest\nclass Export(unittest.TestCase):\n    def test_default(self): pass\n")
        self.new_run()
        self.requirements[0].update(kind="keep", proof="project", regression=self.profile["required_tests"][0])
        ticket = self.cli("begin", requirements=self.requirements)["ticket"]
        packet = dict(assignment=ticket, cases=[], gaps=[], questions=[])
        current = self.store.read(self.run_id)
        self.store.update(self.run_id, current["revision"], {"packet_hash": digest(packet)})

        def run(tree, profile, cases, **kwargs):
            def invoke(command):
                return subprocess.run([sys.executable, *command[1:]], cwd=tree, capture_output=True, timeout=5)

            report = python_cli.tests(SimpleNamespace(execute=invoke), profile["required_tests"])
            return [observation("build", "PASS", "ok"), report]

        with patch("gate.runner.run", side_effect=run):
            self.cli("freeze", packet=packet, requirements=self.requirements)
            extra = self.root / "test_extra.py"
            extra.write_text("""
import os
import unittest
class Export(unittest.TestCase):
    def test_a(self): self.fail()
    def test_b(self): os._exit(0)
""")
            result = self.cli("check")
            self.assertEqual(result["status"], "BLOCKED")
            proof = result["results"][1]["evidence"]
            self.assertEqual(proof["observed_tests"], ["test_extra.Export.test_a", "test_extra.Export.test_b"])
            self.assertEqual(proof["failures"], ["test_extra.Export.test_a"])
            extra.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_mixed_dependency_failure_preserves_blocking_outcomes(self):
        from copy import deepcopy
        from gate import python_cli

        for outcome in ("skipped", "expected_failures", "unexpected_successes", None):
            with self.subTest(outcome=outcome):
                report = dict(passed=[], failed=[], errors=1, errored=["b"], missing_dependencies=["b"],
                              skips=int(outcome == "skipped"), count=1 + int(bool(outcome)), started=["b"])
                events = [{"start": "b"}, {"error": "b"}]
                if outcome:
                    report[outcome] = ["a"]
                    report["started"].append("a")
                    events.append({"start": "a"})
                raw = b"\n".join(map(canonical, [*events, report]))
                blocked = observation("tests", *python_cli.test_report(raw, []))
                if outcome:
                    self.assertEqual(blocked["evidence"][outcome], ["a"])
                good = [observation("build", "PASS", "ok"),
                        observation("tests", "PASS", {"discovered": ["a", "b"], "passed": ["a", "b"]}),
                        observation("yaml", "PASS", "ok")]
                for baseline in (False, True):
                    self.new_run()
                    self.freeze()
                    failed = [good[0], blocked, good[2]]
                    runs = [good, failed] if baseline else [failed, good]
                    with patch("gate.runner.run", side_effect=[deepcopy(run) for run in (*runs, good, good)]):
                        self.assertEqual(self.cli("check")["status"], "BLOCKED")
                        self.assertEqual(self.cli("check")["status"], "BLOCKED" if outcome else "PASS")

    def test_expected_failure_cannot_be_retried_until_green(self):
        from gate import python_cli

        self.freeze()
        raw = b'{"start":"a"}\n' + canonical(dict(passed=[], failed=[], skips=0, errors=0, count=1,
                                                  started=["a"], expected_failures=["a"]))
        blocked = observation("tests", *python_cli.test_report(raw, []))
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        with patch("gate.runner.run", side_effect=[[good[0], blocked, good[2]], good, good, good]):
            first = self.cli("check")
            second = self.cli("check")
            self.assertEqual(first["status"], "BLOCKED")
            self.assertEqual(second["status"], "BLOCKED")
            self.assertEqual(second["prior_failure"], first)

    def test_python_expected_failures_cannot_be_hidden_by_disabling_discovery(self):
        from types import SimpleNamespace
        from gate import python_cli

        self.profile.update(language="python", entry="report.py", required_tests=["test_report.Export.test_default"])
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        self.requirements[0].update(kind="keep", proof="project", regression=self.profile["required_tests"][0])
        package = self.root / "tests"
        package.mkdir()
        (package / "test_extra.py").write_text("import unittest")
        marker = package / "__init__.py"
        name = "tests.test_extra.Export.test_extra"
        for outcome in ("expected_failures", "unexpected_successes"):
            with self.subTest(outcome=outcome):
                self.new_run()
                ticket = self.cli("begin", requirements=self.requirements)["ticket"]
                packet = dict(assignment=ticket, cases=[], gaps=[], questions=[])
                state = self.store.read(self.run_id)
                self.store.update(self.run_id, state["revision"], {"packet_hash": digest(packet)})

                def run(tree, profile, cases, **kwargs):
                    enabled = (tree / "tests/__init__.py").exists()
                    additional = [name] if enabled else []
                    started = profile["required_tests"] + additional
                    report = dict(passed=profile["required_tests"], failed=[], skipped=[], skips=0,
                                  errors=0, count=len(started), started=started, **{outcome: additional})
                    raw = b"\n".join(map(canonical, [*({"start": test} for test in started), report]))
                    exit_code = int(enabled and outcome == "unexpected_successes")
                    sandbox = SimpleNamespace(execute=lambda command: SimpleNamespace(stdout=raw, returncode=exit_code))
                    return [observation("build", "PASS", "ok"), python_cli.tests(sandbox, profile["required_tests"])]

                with patch("gate.runner.run", side_effect=run):
                    self.cli("freeze", packet=packet, requirements=self.requirements)
                    marker.touch()
                    self.assertNotEqual(self.cli("check")["status"], "PASS")
                    marker.unlink()
                    result = self.cli("check")
                    self.assertEqual(result["status"], "BLOCKED")
                    self.assertEqual(result["results"][1]["missing_tests"], [name])

    def test_python_exception_cannot_be_hidden_by_deleting_the_test(self):
        for subtests in (False, True):
            with self.subTest(subtests=subtests):
                self.check_python_exception(subtests)

    def check_python_exception(self, subtests):
        import sys
        from types import SimpleNamespace
        from gate import python_cli

        self.profile.update(language="python", entry="report.py", required_tests=["test_report.Export.test_default"])
        (self.directory / "profile.json").write_bytes(canonical([self.profile]))
        (self.root / "test_report.py").write_text(
            "import unittest\nclass Export(unittest.TestCase):\n    def test_default(self): pass\n")
        self.new_run()
        self.requirements[0].update(kind="keep", proof="project", regression=self.profile["required_tests"][0])
        ticket = self.cli("begin", requirements=self.requirements)["ticket"]
        packet = dict(assignment=ticket, cases=[], gaps=[], questions=[])
        state = self.store.read(self.run_id)
        self.store.update(self.run_id, state["revision"], {"packet_hash": digest(packet)})
        extra = self.root / "test_extra.py"

        def run(tree, profile, cases, **kwargs):
            def invoke(command):
                return subprocess.run([sys.executable, *command[1:]], cwd=tree, capture_output=True, timeout=5)

            report = python_cli.tests(SimpleNamespace(execute=invoke), profile["required_tests"])
            return [observation("build", "PASS", "ok"), report]

        with patch("gate.runner.run", side_effect=run):
            self.cli("freeze", packet=packet, requirements=self.requirements)
            body = "with self.subTest(): raise RuntimeError" if subtests else "raise RuntimeError"
            extra.write_text("import unittest\nclass Export(unittest.TestCase):\n"
                             f"    def test_extra(self):\n        {body}\n")
            result = self.cli("check")
            self.assertEqual(result["status"], "FAIL")
            self.assertNotIn("failed", result["results"][1]["evidence"])
            state = self.store.read(self.run_id)
            self.assertIn("test_extra.Export.test_extra", state["protected_tests"])
            self.assertIn(extra.name, state["protected_files"])
            extra.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_mixed_test_results_distinguish_new_failures_from_existing_ones(self):
        from gate import go_cli, python_cli
        from timmy_gate import compare_baseline

        def go(failed, skipped):
            events = [dict(Package="report", Action="start")]
            for name, action in ((failed, "fail"), (skipped, "skip")):
                events.append(dict(Package="report", Test=name, Action="run"))
                message = dict(Package="report", Test=name, Action="output", Output="stock_test.go:9: missing\n")
                if action == "fail":
                    message["OutputType"] = "error"
                events.append(message)
                events.append(dict(Package="report", Test=name, Action=action))
            events.append(dict(Package="report", Action="fail"))
            return go_cli.test_report(b"\n".join(map(canonical, events)), [])

        def python(failed, skipped):
            report = dict(passed=[], failed=[failed], skipped=[skipped], skips=1, errors=0, count=2,
                          started=[failed, skipped])
            raw = b"\n".join(map(canonical, [{"start": failed}, {"fail": failed}, {"start": skipped}, report]))
            return python_cli.test_report(raw, [])

        for adapter in (go, python):
            with self.subTest(adapter=adapter.__name__):
                before = [observation("tests", *adapter("TestA", "TestB"))]
                same = [observation("tests", *adapter("TestA", "TestB"))]
                swapped = [observation("tests", *adapter("TestB", "TestA"))]
                compare_baseline(before, same, None)
                compare_baseline(before, swapped, None)
                self.assertTrue(same[0]["also_failed_on_baseline"])
                self.assertNotIn("also_failed_on_baseline", swapped[0])
                self.assertEqual(swapped[0]["status"], "FAIL")
                self.assertEqual(swapped[0]["evidence"]["failures"][0].split(":")[-1], "TestB")
                self.assertEqual(swapped[0]["evidence"]["skipped"][0].split(":")[-1], "TestA")

    def test_red_and_skipped_tests_cannot_be_hidden(self):
        self.freeze()
        test = self.root / "extra_test.go"
        test.write_text("before")
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests", "yaml")]
        red = [outcomes[0], observation("tests", "BLOCKED", {"reason": "test skipped", "passed": [], "discovered": ["example.org/report:TestYAML"]}), outcomes[2]]
        with patch("gate.runner.run", side_effect=[red, outcomes, outcomes, outcomes]):
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            test.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_test_data_is_pinned_to_the_observed_regression(self):
        self.freeze()
        fixture = self.root / "testdata" / "value.txt"
        fixture.parent.mkdir()
        fixture.write_text("first")
        fixture.chmod(0o600)
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        with patch("gate.runner.run", return_value=good):
            self.assertEqual(self.cli("check")["status"], "PASS")
            fixture.chmod(0o700)
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")
            fixture.chmod(0o600)
            fixture.write_text("different")
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_new_test_contents_are_protected(self):
        self.freeze()
        test = self.root / "extra_test.go"
        test.write_text("before")
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests", "yaml")]
        with patch("gate.runner.run", return_value=outcomes):
            self.assertEqual(self.cli("check")["status"], "PASS")
            test.write_text("weakened")
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_infrastructure_retry_and_lost_failing_test(self):
        self.freeze()
        good = [observation("build", "PASS", "ok"),
                observation("tests", "PASS", {"discovered": ["a"], "passed": ["a"]}),
                observation("yaml", "PASS", "ok")]
        unavailable = [good[0], observation("tests", "BLOCKED", {"reason": "baseline replay unavailable",
                                                                  "discovered": ["a"]}), good[2]]
        with patch("gate.runner.run", side_effect=[unavailable, good, good, good]):
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            self.assertEqual(self.cli("check")["status"], "PASS")
        from timmy_gate import compare_baseline
        before = [observation("tests", "FAIL", {"discovered": ["a", "b"], "passed": ["a"]})]
        compare_baseline(before, good, None)
        self.assertEqual(good[1]["missing_tests"], ["b"])

    def test_baseline_outage_can_recover_but_contradiction_blocks(self):
        self.freeze()
        def good():
            return [observation("build", "PASS", "ok"),
                    observation("tests", "PASS", {"discovered": ["a"], "passed": ["a"]}),
                    observation("yaml", "PASS", "ok")]
        unavailable = good()
        unavailable[1] = observation("tests", "BLOCKED", {"reason": "Docker unavailable"})
        inconsistent = good()
        inconsistent[1] = observation("tests", "FAIL", {"discovered": ["a"], "passed": []})
        with patch("gate.runner.run", side_effect=[good(), unavailable, good(), good(), good(), inconsistent,
                                                  good(), good()]):
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            self.assertEqual(self.cli("check")["status"], "PASS")
            (self.root / "other").write_text("different candidate")
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            (self.root / "other").write_text("another candidate")
            self.assertEqual(self.cli("check")["status"], "BLOCKED")

    def test_incomplete_freeze_retries_baseline(self):
        self.requirements[0]["kind"] = "keep"
        good = [observation("build", "PASS", "ok"),
                observation("tests", "PASS", {"discovered": ["a"], "passed": ["a"]}),
                observation("yaml", "PASS", "ok")]
        unavailable = [good[0], observation("tests", "BLOCKED", {"reason": "timeout"}), good[2]]
        with patch("gate.runner.run", side_effect=[unavailable, good, good]):
            self.freeze()
            self.assertEqual(self.cli("check")["status"], "PASS")

    def test_repeated_freeze_cannot_hide_red_baseline(self):
        self.requirements[0]["kind"] = "keep"
        good = [observation("build", "PASS", "ok"),
                observation("tests", "PASS", {"discovered": ["a"], "passed": ["a"]}),
                observation("yaml", "PASS", "ok")]
        red = [*good[:2], observation("yaml", "FAIL", "wrong")]
        with patch("gate.runner.run", side_effect=[red, good]):
            with self.assertRaisesRegex(ValueError, "retained guarantee"):
                self.freeze()
            with self.assertRaisesRegex(ValueError, "observations disagree"):
                self.freeze()

    def test_freeze_rejects_changed_baseline(self):
        good = [observation(name, "PASS", {"reason": "ok"}) for name in ("build", "tests", "yaml")]
        fingerprint = snapshot.fingerprint
        for phase in ("before-run", "during-run", "without-run"):
            with self.subTest(phase=phase):
                self.new_run()
                self.requirements[0]["kind"] = "add" if phase == "without-run" else "keep"
                data = {"packet": self.register_packet(), "requirements": self.requirements}
                state = self.store.read(self.run_id)
                path = Path(state["base_path"]) / "extra"

                def run(*args, **kwargs):
                    path.write_text("changed")
                    return good

                def read_live_tree(*args, **kwargs):
                    current = fingerprint(*args, **kwargs)
                    if phase == "without-run":
                        path.write_text("changed")
                    return current

                if phase == "before-run":
                    path.write_text("changed")
                with (patch("gate.runner.run", side_effect=run) as runner,
                      patch.object(snapshot, "fingerprint", side_effect=read_live_tree)):
                    with self.assertRaisesRegex(Conflict, "baseline snapshot changed"):
                        self.cli("freeze", **data)
                    self.assertEqual(runner.call_count, int(phase == "during-run"))
                self.assertEqual(self.store.read(self.run_id), state)
                path.unlink()
                with patch("gate.runner.run", return_value=good):
                    self.assertEqual(self.cli("freeze", **data)["status"], "PASS")

    def test_identical_freeze_reuses_only_an_intact_baseline(self):
        self.requirements[0]["kind"] = "keep"
        good = [observation(name, "PASS", {"reason": "ok"}) for name in ("build", "tests", "yaml")]
        with patch("gate.runner.run", return_value=good):
            self.freeze(persist=False)
        state = self.store.read(self.run_id)
        data = {"packet": state["frozen"]["packet"], "requirements": self.requirements}
        path = Path(state["base_path"]) / "extra"
        fingerprint = snapshot.fingerprint

        def read_live_tree(*args, **kwargs):
            current = fingerprint(*args, **kwargs)
            path.write_text("changed")
            return current

        with patch("gate.runner.run") as runner:
            self.assertEqual(self.cli("freeze", **data)["tests"], digest(state["frozen"]))
            self.assertEqual(self.store.read(self.run_id), state)
            with (patch.object(snapshot, "fingerprint", side_effect=read_live_tree),
                  self.assertRaisesRegex(Conflict, "baseline snapshot changed")):
                self.cli("freeze", **data)
            with self.assertRaisesRegex(Conflict, "baseline snapshot changed"):
                self.cli("begin", requirements=self.requirements)
            path.unlink()
            self.assertEqual(self.cli("freeze", **data)["tests"], digest(state["frozen"]))
            runner.assert_not_called()
        self.assertEqual(self.store.read(self.run_id), state)

    def test_unavailable_baseline_has_safe_error(self):
        self.freeze()
        state = self.store.read(self.run_id)
        base = Path(state["base_path"])
        moved = base.rename(base.with_suffix(".moved"))
        with self.assertRaisesRegex(ValueError, "^baseline snapshot unavailable$"):
            self.cli("check")
        base.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "^baseline snapshot unavailable$"):
            self.cli("check")
        self.assertEqual(self.store.read(self.run_id), state)

    def test_check_does_not_publish_observations_after_baseline_change(self):
        self.requirements[0]["kind"] = "keep"
        good = [observation("build", "PASS", "ok"),
                observation("tests", "PASS", {"discovered": ["a"], "passed": ["a"]}),
                observation("yaml", "PASS", "ok")]
        with patch("gate.runner.run", return_value=good):
            self.freeze()
        state = self.store.read(self.run_id)
        path = Path(state["base_path"]) / "main.go"
        original = path.read_bytes()
        fingerprint = snapshot.fingerprint

        with patch("gate.runner.run", return_value=good) as runner:
            def read_live_tree(*args, **kwargs):
                current = fingerprint(*args, **kwargs)
                if runner.called:
                    path.write_bytes(original + b"\n// Changed during check\n")
                return current

            with (patch.object(snapshot, "fingerprint", side_effect=read_live_tree),
                  self.assertRaisesRegex(Conflict, "baseline snapshot changed")):
                self.cli("check")
            runner.assert_called_once()
        aborted = self.store.read(self.run_id)
        self.assertIsNone(aborted["result"])
        for field in ("frozen", "freeze_history", "baseline_history"):
            self.assertEqual(aborted[field], state[field])

        path.write_bytes(original)
        with patch("gate.runner.run", return_value=good):
            self.assertEqual(self.cli("check")["status"], "PASS")

    def test_baseline_cleanup_and_free_diagnostics(self):
        from timmy_gate import compare_baseline
        def row(size):
            return observation("case", "FAIL", {"observed": {"exit": 2, "stderr_bytes": size}})
        before = [row(3)]
        compare_baseline(before, [], [row(8)])
        self.assertEqual(before[0]["status"], "FAIL")
        before = [dict(row(3), status="BLOCKED", cleanup_error="timeout", candidate_status="FAIL")]
        compare_baseline(before, [], [observation("case", "PASS", "ok")])
        self.assertIn("first_observation", before[0])

    def test_compound_failure_preserves_candidate_status(self):
        from timmy_gate import compare_baseline
        before = [observation("case", "BLOCKED", "timeout")]
        result = dict(observation("case", "BLOCKED", "cleanup"), candidate_status="FAIL")
        compare_baseline(before, [result], None)
        self.assertEqual(result["candidate_status"], "FAIL")

    def test_replaced_ticket_invalidates_inflight_freeze(self):
        self.requirements[0]["kind"] = "keep"
        original = self.store.update
        def update(run, revision, fields):
            saved = original(run, revision, fields)
            if "freeze_history" in fields:
                self.cli("begin", requirements=self.requirements, replace_ticket=saved["ticket"], reason="new gap")
            return saved
        good = [observation(name, "PASS", {"reason": "ok"}) for name in ("build", "tests", "yaml")]
        with patch("gate.runner.run", return_value=good), patch.object(Store, "update", side_effect=update):
            with self.assertRaises(Conflict):
                self.freeze()
        self.assertFalse(self.store.read(self.run_id).get("frozen"))

    def test_conflicting_regression_after_unrelated_change(self):
        self.freeze()
        def report(status):
            tests = observation("tests", status, {"discovered": ["a"], "passed": ["a"]})
            return [observation("build", "PASS", "ok"), tests, observation("yaml", "PASS", "ok")]
        first = report("BLOCKED")
        first[1]["evidence"]["baseline_regression"] = observation("tests", "PASS", {"passed": ["a"]})
        second = report("PASS")
        second[1]["evidence"]["baseline_regression"] = observation("tests", "FAIL", {"passed": []})
        with patch("gate.runner.run", side_effect=[first, report("PASS"), second, report("PASS")]):
            self.assertEqual(self.cli("check")["status"], "BLOCKED")
            (self.root / "README.md").write_text("new")
            self.assertEqual(self.cli("check")["status"], "BLOCKED")

    def test_observations_do_not_change_key(self):
        from gate.contracts import check_key
        self.freeze()
        state = self.store.read(self.run_id)
        key = check_key(state, "candidate", state["environment"])
        state["frozen"]["baseline_results"] = [{"stdout": "diagnostics"}]
        self.assertEqual(key, check_key(state, "candidate", state["environment"]))
        state["frozen"]["requirements"][0]["expect"] = "different"
        self.assertNotEqual(key, check_key(state, "candidate", state["environment"]))

    def test_weak_project_only_test_does_not_authorize_new_behavior(self):
        item = dict(self.requirements[0], proof="project")
        with self.assertRaisesRegex(ValueError, "independent process"):
            self.cli("begin", requirements=[item])

    def test_uncompiled_test_can_be_fixed(self):
        self.freeze()
        test = self.root / "extra_test.go"
        test.write_text("invalid")
        ok = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
              observation("yaml", "PASS", "ok")]
        broken = [ok[0], observation("tests", "FAIL", {"reason": "compile"}), ok[2]]
        with patch("gate.runner.run", side_effect=[broken, ok, ok, ok]):
            self.assertEqual(self.cli("check")["status"], "FAIL")
            test.write_text("fixed")
            self.assertEqual(self.cli("check")["status"], "PASS")
            test.unlink()
            with self.assertRaisesRegex(ValueError, "existing test changed"):
                self.cli("check")

    def test_change_invalidates_approval(self):
        self.freeze()
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests", "yaml")]
        with patch("gate.runner.run", return_value=outcomes) as invoked:
            self.assertEqual(self.cli("check")["status"], "PASS")
            self.cli("check")
            self.assertEqual(invoked.call_count, 2)
            state = self.store.read(self.run_id)
            self.assertTrue(accepted(state, snapshot.fingerprint(self.root), environment_hash(self.profile)))
            (self.root / "new.go").write_text("package main\n")
            self.assertFalse(accepted(state, snapshot.fingerprint(self.root), environment_hash(self.profile)))
            with self.assertRaises(Conflict):
                self.cli("status")
            invoked.return_value = outcomes[:-1]
            with self.assertRaises(ValueError):
                self.cli("check")
            self.assertIsNone(self.store.read(self.run_id)["result"])

    def test_new_attempt_during_copy_verification_invalidates_every_reader(self):
        self.freeze()
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok")]
        turn = Turn(self.run_id, str(self.root))
        original = snapshot.review_copies_match

        def supersede(state):
            self.assertTrue(original(state))
            self.store.begin(self.run_id, state["revision"], state["key"])
            return True

        with patch("gate.runner.run", return_value=good):
            for read in (lambda: self.cli("status"), lambda: self.cli("check"), lambda: self.hook.admit(turn)):
                with self.subTest(read=read):
                    self.assertEqual(self.cli("check")["status"], "PASS")
                    with patch("gate.snapshot.review_copies_match", side_effect=supersede):
                        with self.assertRaises(Conflict):
                            read()
                    self.assertIsNone(self.store.read(self.run_id)["result"])

    def test_snapshot_cleanup_and_stale_review_material(self):
        self.freeze()
        outcomes = [observation(name, "PASS", {"reason": "ok", "discovered": ["example.org/report:TestYAML"], "passed": ["example.org/report:TestYAML"]}) for name in ("build", "tests", "yaml")]
        with patch("gate.runner.run", return_value=outcomes):
            first = self.cli("check")
            (Path(first["candidate_path"]) / "extra").write_text("different")
            with self.assertRaises(Conflict):
                self.cli("status")
            second = self.cli("check")
            self.assertGreater(second["attempt"], first["attempt"])
            (Path(first["baseline_path"]) / "extra").write_text("different")
            with self.assertRaises(Conflict):
                self.cli("status")
            with self.assertRaises(Conflict):
                self.cli("check")
        self.store.cleanup("session")
        for path in (first["baseline_path"], first["candidate_path"], second["candidate_path"]):
            self.assertFalse(Path(path).exists())
        self.assertTrue(self.root.is_dir())

    def test_pause_keeps_original_tree(self):
        old = dict(case="previous", source="request#1", adapter="report", fixture="ids",
                   args=self.profile["allowed_args"][0], reason="preserve output",
                   expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}})
        (self.root / "timmy_regressions.json").write_bytes(canonical([old]))
        inspection = self.approve_inspection()
        self.freeze(persist=False)
        cases = self.store.read(self.run_id)["frozen"]["packet"]["cases"]
        (self.root / "timmy_regressions.json").write_bytes(canonical([old, *cases]))
        (self.root / "first").write_text("first")
        with self.assertRaisesRegex(ValueError, "unknown requirement"):
            self.cli("pause", requirement="C99", question="Which format?")
        self.assertIsNone(self.store.read(self.run_id)["pause"])
        self.cli("pause", requirement="C1", question="Which format?")
        self.hook.pause(Turn(self.run_id, str(self.root)), "Which format?")
        previous = self.run_id
        parent = self.store.read(previous)
        self.new_run()
        with self.assertRaisesRegex(ValueError, "isolated tester"):
            self.cli("begin", requirements=[dict(self.requirements[0], expect="JSON", kind="change",
                                                 basis="clarification", replaces=[digest(old)])], continue_from=previous)
        self.assertIn(previous, self.store.paused("session", self.root))
        extra = Path(parent["base_path"]) / "extra"
        extra.write_text("changed")
        with self.assertRaisesRegex(Conflict, "baseline snapshot changed"):
            self.cli("begin", requirements=self.requirements, continue_from=previous)
        self.assertIn(previous, self.store.paused("session", self.root))
        extra.unlink()
        resumed = self.cli("begin", requirements=self.requirements, continue_from=previous)
        self.assertTrue(resumed["reuse_packet"])
        self.assertEqual(self.store.read(self.run_id)["base_copy"], parent["base_copy"])
        packet = parent["frozen"]["packet"]
        (self.root / "second").write_text("second")
        with self.assertRaises(Conflict):
            self.cli("freeze", packet=packet, requirements=self.requirements)
        (self.root / "second").unlink()
        self.cli("freeze", packet=packet, requirements=self.requirements)
        (self.root / "second").write_text("second")
        base = Path(self.store.read(self.run_id)["base_path"])
        self.assertFalse((base / "first").exists())
        self.assertFalse((base / "second").exists())
        self.assertIn(inspection, self.store.read(self.run_id)["frozen"]["requirements"])
        good = [observation("build", "PASS", "ok"), observation("tests", "PASS", {"discovered": ["a"]}),
                observation("yaml", "PASS", "ok"), observation("previous-0", "PASS", "ok")]
        with patch("gate.runner.run", return_value=good):
            result = self.cli("check")
        self.assertEqual(result["inspection"], [inspection])
        turn = Turn(self.run_id, str(self.root))
        self.hook.admit(turn)
        self.assertFalse(turn.answers("timmy_architect", "PASS"))
        self.assertTrue(turn.answers("timmy_architect", "PASS\nC2: one owner"))

    @unittest.skipUnless(IMAGE, "requires local Go image")
    def test_real_go(self):
        source = self.root / "main.go"
        good = source.read_text()
        source.write_text(good.replace('case "yaml":', 'case "other":'))
        self.new_run()
        self.freeze()
        source.write_text(good.replace("id: %d", "other: %d"))
        result = self.cli("check")
        self.assertEqual(result["status"], "FAIL", result)
        self.assertEqual(result["results"][-1]["status"], "FAIL")
        source.write_text(good)
        result = self.cli("check")
        self.assertEqual(result["status"], "PASS", result)
