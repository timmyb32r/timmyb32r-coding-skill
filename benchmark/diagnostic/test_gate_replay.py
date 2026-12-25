import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import gate_metrics
import gate_m_portfolio
import gate_replay


def pair():
    return dict(dataset="new", task_id="task", checkpoint=1, profile="p", repeat=1,
                input=dict(draft_files={"main.py": "pass"}, draft_invalid=False, requirements=["public"]),
                prior_specs=[], task=dict(id="task", name="example", stages=1), asset_roots=[])


def bank():
    contract = gate_replay.gate_portfolio.contract("task", 1, ["public"])
    extras = {component: [dict(status="accepted", check=component, witness={"id": component}, required_labels=[])]
              for component in gate_replay.EXTRAS}
    return {"task": {"1": {"contract": contract, "extras": extras}}}


def replay_plan(run_id, *datasets, **inputs):
    descriptors = [dict(row, evaluation_role="development") for row in datasets]
    return {"run_id": run_id, "datasets": descriptors, **inputs,
            "coverage_registration": gate_replay.gate_portfolio.registration(descriptors)}


def summarize(output, planned, observations, grades):
    plan = replay_plan("test", {"id": "new", "kind": "new"})
    bundle = dict(planned=planned, observations=observations, auxiliary={}, blocked={}, calibration={},
                  readiness={"datasets": {}})
    return gate_replay._summary(output, planned, observations, grades, {}, plan=plan, bundle=bundle)


def transition():
    material = {"protected": [], "changes": [], "checks": [], "before": {}, "after": {}}
    fingerprint = gate_replay.feedback_run.fingerprint
    return {"id": "transition", "chain_id": "original-run", "task_id": "task", "profile": "p",
            "repeat": 1, "stage": 1, "attempt": 1, "input": material,
            "input_sha256": fingerprint(material), "bank_sha256": fingerprint([]),
            "policy_sha256": fingerprint({"strict": True}),
            "history_sha256": fingerprint({key: material[key] for key in ("protected", "changes", "checks")}),
            "expected": False}


def fake_observation(identity):
    return {**identity, "properties": {}, "status": "ok", "observed": False, "signals": [],
            "seconds": 1, "executions": 1}


class GateReplayTest(unittest.TestCase):
    def test_calibration_requires_lists_of_scenarios(self):
        stage = {"extras": {"component": {"check": "probe", "status": "inconclusive"}}}
        with self.assertRaisesRegex(ValueError, "scenario list"):
            gate_replay._calibration_summary({"task": {"1": stage}})

    def test_foreign_observation_and_attempt_rejected_without_execution(self):
        source = pair()
        changed = copy.deepcopy(source)
        changed["input"]["draft_files"]["main.py"] = "print(2)"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b = root / "a", root / "b"
            for output, material in ((a, source), (b, changed)):
                gate_replay.capture_population(output, [material], bank(),
                                               capture=lambda identity, *_: fake_observation(identity))
            identity, _, _ = next(gate_replay._work(source, bank()["task"]["1"]))
            key = gate_replay.feedback_run.fingerprint(gate_metrics.row_key(identity))
            first = a / "rows" / key
            second = b / "rows" / key
            (second / "observation.json").write_bytes((first / "observation.json").read_bytes())
            def unavailable(*_):
                raise AssertionError("Unexpected execution")
            with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                gate_replay.capture_population(b, [changed], bank(), capture=unavailable)
            with patch.object(gate_replay.feedback_inputs, "public_feedback", return_value={"commands": []}):
                gate_replay._capture_base(identity, source, first)
            (second / "attempt-1.json").write_bytes((first / "attempt-1.json").read_bytes())
            with patch.object(gate_replay.feedback_inputs, "public_feedback", side_effect=unavailable):
                with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                    gate_replay._capture_base(identity, changed, second)

    def test_compositions_use_three_executions_and_resume_completed(self):
        source = pair()
        original = copy.deepcopy(source)
        calls = []

        def capture(identity, *_):
            calls.append(gate_metrics.row_key(identity))
            return fake_observation(identity)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            plan, observations = gate_replay.capture_population(output, [source], bank(), capture=capture)
            self.assertEqual(3, len(calls))
            self.assertEqual((plan, observations), gate_replay.capture_population(
                output, [source], bank(), capture=capture))
            grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                       "grade": dict(status="tested", passed=1, total=1)}]
            report = summarize(output, plan, observations, grades)
            self.assertTrue(set(gate_replay.EXTRAS) <= report["datasets"]["new"]["components"].keys())
            self.assertEqual(3, len(calls))
            self.assertEqual(source, original)
            changed = copy.deepcopy(source)
            changed["input"]["draft_files"]["main.py"] = "print(2)"
            with self.assertRaises(ValueError):
                gate_replay.capture_population(output, [changed], bank(), capture=capture)

    def test_resume_only_missing_row(self):
        calls = []

        def capture(identity, *_):
            key = identity["component"]
            calls.append(key)
            if key == "Q4.count":
                raise RuntimeError("environment failure")
            return fake_observation(identity)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            plan, first = gate_replay.capture_population(output, [pair()], bank(), capture=capture)
            self.assertEqual(2, len(first))
            plan2, second = gate_replay.capture_population(
                output, [pair()], bank(), capture=lambda identity, *_: (
                    calls.append(identity["component"]) or fake_observation(identity)))
            self.assertEqual(plan, plan2)
            self.assertEqual(3, len(second))
            self.assertEqual(["public", "Q4.count", "Q5.resume", "Q4.count"], calls)

    def test_method_resume_reuses_first_attempt(self):
        source = pair()
        witness = {"id": "M08", "requirement": "public", "code": "check"}
        suite = bank()
        suite["task"]["1"].update(method_witnesses=[witness], extras={})
        first = {"status": "semantic", "seconds": 1.0, "evidence": "detail", "observations": [
            {"kind": "operation", "step": 1, "label": "request", "input": [1]},
            {"kind": "comparison", "step": 1, "label": "value", "expected": 1, "observed": 2,
             "matched": False}]}
        second = {**first, "seconds": 2.0}
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(gate_replay.feedback_inputs, "public_feedback", return_value={}),
              patch.object(gate_replay.feedback_inputs, "draft_context", return_value={}),
              patch.object(gate_replay.witness_methods_execution, "execute_once",
                             side_effect=[first, RuntimeError("Docker"), second]) as execute):
            output = Path(directory)
            plan, incomplete = gate_replay.capture_population(output, [source], suite)
            self.assertFalse(any(row["component"] == "M08" for row in incomplete))
            current_plan, complete = gate_replay.capture_population(output, [source], suite)
            self.assertEqual(plan, current_plan)
            method, = (row for row in complete if row["component"] == "M08")
            self.assertEqual("semantic", method["status"])
            self.assertEqual([first, second], method["trace"]["attempts"])
            self.assertEqual("M08", method["trace"]["method"])
            self.assertEqual(3.0, method["seconds"])
            self.assertEqual(2, method["executions"])
            self.assertEqual((plan, complete), gate_replay.capture_population(output, [source], suite))
            self.assertEqual(3, execute.call_count)

    def test_ordinary_reference_resume_reuses_first_attempt(self):
        task = {"id": "task", "stages": 1}
        descriptor = {"id": "new", "kind": "new"}
        witness = {"id": "check", "code": "valid", "requirement": "public", "description": "check"}
        inputs = {"task": {"1": {"public_sha256": gate_replay.witness_methods_bank.digest(["public"]),
                                 "witnesses": [witness]}}}
        passed = {"id": "check", "status": "ok"}
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(gate_replay.slop, "load_tasks", return_value=[task]),
              patch.object(gate_replay.gate_inputs, "public_history", return_value={"task": {"1": []}}),
              patch.object(gate_replay.gate_inputs, "load_bank", return_value={"inputs": inputs}),
              patch.object(gate_replay.slop, "stage", return_value={"requirement": "public"}),
              patch.object(gate_replay.public_witness_bank, "validate_witness"),
              patch.object(gate_replay.public_witness_bank, "reference_context", return_value={}),
              patch.object(gate_replay.public_witness_bank, "reference_files", return_value={}),
              patch.object(gate_replay.public_witness, "evaluate",
                             side_effect=[[passed], RuntimeError("Docker"), [passed]]) as evaluate):
            output = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "Docker"):
                gate_replay._screen_bank(descriptor, output)
            screened = gate_replay._screen_bank(descriptor, output)
            self.assertEqual([witness], screened["task"]["1"]["witnesses"])
            self.assertEqual(screened, gate_replay._screen_bank(descriptor, output))
            self.assertEqual(3, evaluate.call_count)

    def test_extra_calibration_resume_reuses_numbered_variant_receipts(self):
        witness = {"id": "check", "code": "check", "requirement": "public", "description": "check"}
        correct = {"main.py": "same implementation"}
        mutations = [{"id": name, "files": {"main.py": name}, "explanation": "wrong result",
                      "fact": {"phase": "semantic", "label": "value", "expected": 1,
                               "observed": observed, "complete": True}}
                     for name, observed in (("first", 2), ("second", 3))]
        case = {"reference": correct, "alternative": correct, "mutations": mutations}
        passed = {"id": "check", "status": "ok", "assertion_status": "ok", "evidence": "detail",
                  "missing_labels": [], "fact": None}
        caught = [{**passed, "status": "caught", "assertion_status": "caught", "fact": mutant["fact"]}
                  for mutant in mutations]
        attempts = [[passed], [passed], [passed], [caught[0]], RuntimeError("Docker"),
                    [caught[0]], [caught[1]], [caught[1]], [passed], [passed]]
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(gate_replay.public_witness_bank, "validate_witness"),
              patch.object(gate_replay.gate_calibration, "calibration_cases", return_value={"check": case}),
              patch.object(gate_replay.public_witness, "evaluate", side_effect=attempts) as evaluate):
            output = Path(directory)
            context = {"official": True}
            with self.assertRaisesRegex(RuntimeError, "Docker"):
                gate_replay._screen_extra(output, witness, {"value"}, ["public"], context, correct)
            path = output / gate_replay.feedback_run.fingerprint(("mutation", "first"))
            first = gate_replay.diagnostic.read(path / "attempt-1.json")["payload"]
            self.assertFalse((path / "attempt-2.json").exists())
            screened = gate_replay._screen_extra(output, witness, {"value"}, ["public"], context, correct)
            self.assertEqual("accepted", screened["status"])
            self.assertEqual(first, screened["mutations"][0]["attempts"][0])
            self.assertEqual(["detected", "detected"], [m["status"] for m in screened["mutations"]])
            self.assertEqual(screened, gate_replay._screen_extra(
                output, witness, {"value"}, ["public"], context, correct))
            self.assertEqual(10, evaluate.call_count)
            self.assertEqual([correct, correct, correct, mutations[0]["files"], mutations[0]["files"],
                              mutations[0]["files"], mutations[1]["files"], mutations[1]["files"], correct, correct],
                             [call.args[0] for call in evaluate.call_args_list])
            self.assertEqual([{}] * 8 + [context, context], [call.args[1] for call in evaluate.call_args_list])

    def test_report_after_capture_does_not_run_stand(self):
        descriptor = {"id": "new", "kind": "new"}
        plan = replay_plan("test", descriptor)
        source = pair()
        grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                   "grade": dict(status="tested", passed=1, total=1)}]
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]), \
                patch.object(gate_replay.gate_inputs, "load_grades", return_value=grades), \
                patch.object(gate_replay, "capture_population", wraps=lambda output, pairs, suite, jobs:
                             self._fake_capture(output, pairs, suite, jobs)):
            output = Path(directory)
            result = gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=lambda *_: bank())
            self.assertEqual("complete", result["status"])
            self.assertEqual("test", result["report"]["run_id"])
            self.assertEqual({f"Q{i}" for i in range(1, 13)}, set(result["report"]["cards"]))
            self.assertEqual("not measured", result["report"]["cards"]["Q8"]["status"])
            self.assertEqual(3, result["report"]["cards"]["Q10"]["executions"])
            (output / "blind-packets.json").unlink()
            def unavailable(*_):
                raise AssertionError("Unexpected execution")
            self.assertEqual(result, gate_replay.run(plan, output, preflight=unavailable, screen_bank=unavailable))
            self.assertTrue((output / "blind-packets.json").exists())
            frozen = output / "observations.json"
            original = frozen.read_bytes()
            plan_path = output / "plan.json"
            plan_path.write_text(gate_replay.json.dumps(plan))
            with patch.object(gate_replay, "_preflight", side_effect=AssertionError), \
                    patch.object(gate_replay, "capture_population", side_effect=AssertionError), \
                    patch("builtins.print") as printed:
                self.assertEqual(gate_replay.main(["--plan", str(plan_path), "--output", str(output),
                                                  "--contributions"]), 0)
                summary = gate_replay.json.loads(printed.call_args.args[0])
                self.assertIn("public", summary["contributions"]["new"])
                self.assertEqual(original, frozen.read_bytes())
            receipt = gate_replay.diagnostic.read(frozen)
            receipt["payload"]["grades"] = []
            frozen.write_text(gate_replay.json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                gate_replay.run(plan, output, preflight=unavailable, screen_bank=unavailable)

    def test_capture_only_freezes_once_without_materializing_preliminary_report(self):
        plan = replay_plan("capture", {"id": "new", "kind": "new"})
        source = pair()
        grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                   "grade": dict(status="tested", passed=1, total=1)}]
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]) as pairs, \
                patch.object(gate_replay.gate_inputs, "load_grades", return_value=grades), \
                patch.object(gate_replay, "capture_population", wraps=lambda output, pairs, suite, jobs:
                             self._fake_capture(output, pairs, suite, jobs)) as capture:
            output = Path(directory)
            status = gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=lambda *_: bank(), capture_only=True)
            self.assertEqual("awaiting_assessment", status["status"])
            self.assertEqual(3, status["observations"])
            self.assertFalse((output / "reports").exists())
            frozen = (output / "observations.json").read_bytes()
            self.assertEqual(status, gate_replay.run(plan, output, capture_only=True))
            report = gate_replay.run(plan, output, verdicts={}, attribution=None)
            self.assertEqual("complete", report["status"])
            self.assertEqual(frozen, (output / "observations.json").read_bytes())
            pairs.assert_called_once()
            capture.assert_called_once()

    def test_historical_registration_marks_full_gate_as_development(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = dict(id="historical", kind="historical", source=str(root))
            path = root / "plan.json"
            args = ["--register-historical", directory, "--plan", str(path), "--r1", directory, "--r3", directory]
            with patch("gate_archive.descriptor", return_value=archive):
                self.assertEqual(gate_replay.main(args), 0)
            plan = gate_replay.diagnostic.read(path)
            descriptor, = plan["datasets"]
            self.assertEqual(descriptor["evaluation_role"], "development")
            self.assertEqual(plan["coverage_registration"], gate_replay.gate_portfolio.registration([descriptor]))
            self.assertEqual(plan["run_id"], gate_replay.feedback_run.fingerprint(descriptor))

    def test_seventh_round_waits_for_freeze_and_reports_unresolved_commands(self):
        datasets = [
            dict(id=name, kind="historical", evaluation_role="development",
                 calibration_jobs=1)
            for name in ("first", "second")
        ]
        plan = dict(run_id="seventh-resume", datasets=datasets,
                    coverage_registration=gate_replay.gate_portfolio.registration(datasets))
        first = dict(pair(), dataset="first")
        second = dict(pair(), dataset="second")
        suite = {"task": {"1": {
            "contract": gate_replay.gate_portfolio.contract("task", 1, ["public"]),
            "extras": {}, "seventh_commands": [
                dict(argv=["read"], origin="current", expect=None, status="unresolved"),
            ],
        }}}

        def grades(_descriptor, pairs):
            return [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                     "grade": dict(status="tested", passed=1, total=1)} for source in pairs]

        capture = gate_replay.capture_population
        executions = []

        def capture_row(identity, *_):
            executions.append(identity["dataset"])
            return fake_observation(identity)

        def capture_population(output, pairs, suite, jobs):
            return capture(output, pairs, suite, jobs=jobs, capture=capture_row)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_pairs",
                             side_effect=([first], FileNotFoundError(), [first], [second])) as load_pairs, \
                patch.object(gate_replay.gate_inputs, "load_grades", side_effect=grades), \
                patch.object(gate_replay, "capture_population", side_effect=capture_population):
            output = Path(directory)
            public_checks = dict(preflight=lambda: {}, screen_bank=lambda *_: suite)
            with self.assertRaisesRegex(ValueError, "requires frozen observations"):
                gate_replay.run(plan, output, verdicts={}, **public_checks)
            with self.assertRaisesRegex(ValueError, "requires frozen observations"):
                gate_replay.run(plan, output, attribution=[], **public_checks)
            load_pairs.assert_not_called()

            interrupted = gate_replay.run(plan, output, **public_checks)
            self.assertEqual("BLOCKED", interrupted["status"])
            self.assertEqual(1, interrupted["drafts"])
            plan_path = output / "plan.json"
            plan_path.write_text(gate_replay.json.dumps(plan))
            args = ["--plan", str(plan_path), "--output", str(output), "--contributions"]
            with patch.object(gate_replay, "run", return_value=interrupted), patch("builtins.print") as printed:
                self.assertEqual(gate_replay.main(args), 1)
                summary = gate_replay.json.loads(printed.call_args.args[0])
                self.assertEqual(summary["blocked"], interrupted["blocked"])
                self.assertNotIn("contributions", summary)
            partial, = (output / "partial").glob("*.json")
            self.assertEqual(1, len(gate_replay.diagnostic.read(partial)["grades"]))
            self.assertFalse((output / "reports").exists())
            self.assertFalse((output / "blind-packets.json").exists())
            frozen = output / "observations.json"
            self.assertFalse(frozen.exists())

            resumed = gate_replay.run(plan, output, capture_only=True, **public_checks)
            self.assertEqual("awaiting_assessment", resumed["status"])
            self.assertEqual(2, resumed["drafts"])
            receipt = frozen.read_bytes()
            self.assertTrue((output / "blind-packets.json").exists())
            self.assertEqual(4, load_pairs.call_count)
            assessed = gate_replay.run(plan, output, verdicts={}, attribution=[])
            self.assertEqual("BLOCKED", assessed["status"])
            with patch("builtins.print") as printed:
                self.assertEqual(gate_replay.main(args), 1)
                summary = gate_replay.json.loads(printed.call_args.args[0])
                self.assertEqual(set(summary["contributions"]), {"first", "second"})
            for name in ("first", "second"):
                self.assertIn("unresolved required commands (1)", assessed["blocked"][name + ".readiness"])
            self.assertEqual(receipt, frozen.read_bytes())
            self.assertEqual(4, load_pairs.call_count)
            self.assertEqual(["first", "second"], executions)

    def test_seventh_contrasts_require_sibling_on_both_valid_fixtures(self):
        fixture = {name: {"main.py": name} for name in
                   ("clean", "alternative", "mutation", "held-clean", "held-alternative", "held-mutation")}
        fact = {"phase": "semantic", "label": "count", "expected": 2, "observed": 1}
        clean = {"status": "ok", "attempts": [{"seconds": 0.1}], "stable": False, "fact": None}
        caught = {"status": "caught", "stable": True, "fact": fact,
                  "attempts": [{"verdict": {"fact": fact}}] * 2}
        current = {"check": "target", "status": "accepted", "witness": {"id": "target"},
                   "fingerprint": "target", "required_labels": ["count"], "control_checks": ["prior"],
                   "calibration": {"reference": fixture["clean"], "alternative": fixture["alternative"],
                                   "mutations": [{"id": "drop", "files": fixture["mutation"]}]},
                   "screening": {"mutations": [{"id": "drop", **caught, "status": "detected"}]}}
        sibling = {"check": "sibling", "status": "accepted", "witness": {"id": "sibling"},
                   "required_labels": ["count"], "fingerprint": "sibling",
                   "calibration": {"reference": fixture["clean"], "mutations": []},
                   "screening": {"mutations": []}}
        prior = {"check": "prior", "status": "accepted", "witness": {"id": "prior"},
                 "required_labels": ["count"]}
        stage = {"contract": {"task_id": "family", "checkpoint": 1}, "witnesses": [], "model_witnesses": [],
                 "method_witnesses": [], "extras": {"J2.state": [prior], "M4.transform": [current, sibling]}}
        holdout = {"id": "held", "component": "M4.transform", "explanation": "Drop a value.",
                   "clean": fixture["held-clean"], "alternative": fixture["held-alternative"],
                   "mutant": fixture["held-mutation"], "predictions": {"target": fact}}
        review = {"reviewer": "independent-reviewer", "own_mutation": "drop",
                  "own_mutant_sha256": gate_replay.feedback_run.fingerprint(fixture["mutation"]),
                  "own_mechanism": "truncate-input", "holdout_mechanism": "discard-output",
                  "reason": "The own defect omits an input and the held defect drops an already transformed output."}

        def compare(before, after, _context, witness, _labels):
            second_result = clean
            if witness["id"] == "sibling":
                if before == fixture.get(bad_variant):
                    return {"clean": {**clean, "status": "inconclusive"}, "mutation": None}
                if after == fixture.get(bad_variant):
                    second_result = {**clean, "status": "inconclusive"}
            if witness["id"] == "target" and after == fixture["held-mutation"]:
                second_result = caught
            return {"clean": clean, "mutation": second_result}

        reviews = (("clean", review, False, True), ("held-alternative", review, True, False),
                   ("none", review, True, True), ("none", None, True, False),
                   ("none", dict(review, holdout_mechanism="truncate-input"), True, False),
                   ("none", dict(review, own_mutant_sha256="changed"), True, False))
        for bad_variant, mechanism_review, own_ready, held_ready in reviews:
            with self.subTest(bad_variant=bad_variant), tempfile.TemporaryDirectory() as path, \
                    patch.object(gate_replay, "_ordinary_contrast", return_value={"clean": clean, "mutation": clean}), \
                    patch.object(gate_replay.gate_calibration, "compare_mutation", side_effect=compare):
                current.pop("independent_contrasts", None)
                holdout["mechanism_reviews"] = {"target": mechanism_review} if mechanism_review else {}
                gate_replay._portfolio_contrasts(Path(path), stage, {}, [], seventh=True)
                gate_replay._independent_contrasts(Path(path), stage, {}, [], [holdout], seventh=True)
                self.assertEqual(own_ready, bool(gate_m_portfolio._own_targets(current)))
                independent, = current["independent_contrasts"]
                self.assertEqual(held_ready, independent["complete_control_missed"])

    def test_coverage_waits_for_every_dataset_calibration_before_loading_drafts(self):
        descriptors = [{"id": name, "kind": "new", "evaluation_role": "development"}
                       for name in ("first", "second")]
        plan = {"run_id": "synthetic", "datasets": descriptors,
                "coverage_registration": gate_replay.gate_portfolio.registration(descriptors)}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[]) as load_pairs, \
                patch.object(gate_replay.gate_inputs, "load_grades", return_value=[]):
            output = Path(directory)
            def incomplete(descriptor, _):
                if descriptor["id"] == "first":
                    raise RuntimeError("reference unavailable")
                return bank()
            result = gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=incomplete)
            self.assertEqual("BLOCKED", result["status"])
            self.assertIn("portfolio", result["blocked"])
            load_pairs.assert_not_called()
            screened = []
            def resumed(descriptor, _):
                screened.append(descriptor["id"])
                return bank()
            gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=resumed)
            self.assertEqual(screened, ["first"])
            self.assertEqual(load_pairs.call_count, 2)

    def test_unbound_method_rejected_before_execution(self):
        source = pair()
        identity = gate_replay._row(source, "base", "M12", "M12")
        witness = {"id": "M12", "requirement": "public", "code": "check"}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.feedback_inputs, "draft_context", return_value={}), \
                patch.object(gate_replay.witness_methods_execution, "run_cell") as run:
            with self.assertRaisesRegex(ValueError, "registered contract"):
                gate_replay.capture_row(identity, source, "method", witness, Path(directory))
            run.assert_not_called()

    def test_bound_method_packet_keeps_public_fixture_script(self):
        source = pair()
        witness = {"id": "M12", "requirement": "public", "description": "Compare",
                   "code": 'Path("values.csv").write_text("1,2")\nrun_cli("read", "values.csv")'}
        identity = gate_replay.gate_portfolio.bind_row(gate_replay._row(source, "base", "M12", "M12"),
            gate_replay.gate_portfolio.contract("task", 1, ["public"]))
        signal = {"class": "semantic", "property": "count", "step": 1,
                  "input": {"argv": ["read", "values.csv"]}, "expected": 2, "observed": 1}
        cell = {"status": "semantic", "stable": True, "signals": [signal], "seconds": 1}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.feedback_inputs, "draft_context", return_value={}), \
                patch.object(gate_replay.witness_methods_execution, "run_cell", return_value=cell):
            result = gate_replay._capture_method(identity, source, witness, Path(directory))
        observation = gate_replay.gate_portfolio.bind_observation(identity, result)
        packet, = gate_replay._blind_packets([observation])
        self.assertIn('values.csv', packet["public"]["input"]["script"])
        self.assertEqual(signal["input"], packet["public"]["input"]["operation"])

    def test_compact_registered_method_input_fits_feedback_budget(self):
        source = pair()
        witness = {"id": "M12", "requirement": "public", "description": "Compare",
                   "code": 'Path("values.csv").write_text("1,2")\n' + '# ' + 'x' * 5000}
        identity = gate_replay.gate_portfolio.bind_row(gate_replay._row(source, "base", "M12", "M12"),
            gate_replay.gate_portfolio.contract("task", 1, ["public"]))
        signal = {"class": "semantic", "property": "count", "step": 1,
                  "input": {"argv": ["read", "values.csv"]}, "expected": 2, "observed": 1}
        cell = {"status": "semantic", "stable": True, "signals": [signal], "seconds": 1}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.feedback_inputs, "draft_context", return_value={}), \
                patch.object(gate_replay.witness_methods_execution, "run_cell", return_value=cell):
            for supplied in (None, {"values.csv": "1,2"}):
                row = {**identity, "public_input": supplied}
                result = gate_replay._capture_method(row, source, witness, Path(directory))
                observed = gate_replay.gate_portfolio.bind_observation(row, result)
                packet, = gate_replay._blind_packets([observed])
                delivery = gate_metrics._feedback([("M12", observed["signals"][0])])
                if supplied is None:
                    self.assertEqual(packet["evidence_form"], "unminimized_script")
                    self.assertEqual(delivery["omissions"][0]["reason"], "length_limit")
                else:
                    self.assertEqual(packet["public"]["input"]["data"], supplied)
                    self.assertEqual(packet["evidence_form"], "structured")
                    self.assertEqual(delivery["selected"], [packet["id"]])

    def test_coverage_registration_binds_task_documents(self):
        plan = {"datasets": [{"kind": "historical"}]}
        registered = gate_replay._registration(plan)
        self.assertEqual(set(registered["coverage_documents"]),
                         {"quality_gate_coverage_plan.md", "quality_gate_coverage_tasks.md",
                          "quality_gate_coverage_spec.md"})

    def test_base_command_stability_uses_structured_comparison(self):
        first = {"status": "caught", "argv": ["--check"], "expect": 0, "exit": 1,
                 "evidence": "first text"}
        unknown = {"status": "caught", "argv": ["--other"], "expect": None, "exit": 2}
        source = pair()
        identity, _, _ = next(gate_replay._work(source, bank()["task"]["1"]))
        for exit_code, stable in ((1, True), (2, False)):
            second = {**first, "exit": exit_code, "evidence": "different text"}
            with self.subTest(exit=exit_code), tempfile.TemporaryDirectory() as directory, \
                    patch.object(gate_replay.feedback_inputs, "public_feedback", side_effect=[
                        {"commands": [first, unknown]}, {"commands": [second, unknown]}]) as feedback:
                result = gate_replay._capture_base(identity, source, Path(directory))
                self.assertEqual(2, feedback.call_count)
                structured = [s for s in result["signals"] if s["public"]["property"] == "command exit"]
                self.assertEqual(1 if stable else 2, len(structured))
                self.assertTrue(all(s["stable"] == stable for s in structured))
                incomplete, = [s for s in result["signals"] if s["public"]["property"] == "commands"]
                self.assertFalse(incomplete["stable"])

    def test_screen_requires_coverage_and_active_public_digest(self):
        task = {"id": "task", "stages": 3}
        history = {"task": {"1": [], "2": [1], "3": [2]}}
        descriptor = {"id": "new", "kind": "new"}
        def requirements(numbers):
            return [f"requirement {n}" for n in numbers]
        inputs = {"task": {checkpoint: {"public_sha256": gate_replay.witness_methods_bank.digest(
            requirements(prior + [int(checkpoint)]))} for checkpoint, prior in history["task"].items()}}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.slop, "load_tasks", return_value=[task]), \
                patch.object(gate_replay.gate_inputs, "public_history", return_value=history), \
                patch.object(gate_replay.gate_inputs, "load_bank", return_value={"inputs": inputs}), \
                patch.object(gate_replay.slop, "stage", side_effect=lambda task, n: {"requirement": requirements([n])[0]}), \
                patch.object(gate_replay.public_witness_bank, "reference_context", return_value={}) as context, \
                patch.object(gate_replay.public_witness_bank, "reference_files", return_value={}):
            output = Path(directory)
            result = gate_replay._screen_bank(descriptor, output)
            self.assertEqual({"1", "2", "3"}, set(result["task"]))
            self.assertEqual(requirements([2, 3]), context.call_args.args[2])
            context.reset_mock()
            inputs["task"]["3"]["public_sha256"] = gate_replay.witness_methods_bank.digest(requirements([1, 2, 3]))
            with self.assertRaises(ValueError):
                gate_replay._screen_bank(descriptor, output)
            context.assert_not_called()
            del inputs["task"]["3"]
            with self.assertRaises(ValueError):
                gate_replay._screen_bank(descriptor, output)
            context.assert_not_called()

    def test_pins_translator_image_if_registered(self):
        datasets = [{"kind": "historical"}]
        self.assertEqual({"default", "dynamic_buffer"}, gate_replay._families({"datasets": datasets}))
        datasets.append({"kind": "new", "tasks": {"scb-test-translator": 3}})
        self.assertEqual({"default", "dynamic_buffer", "test_translator"},
                         gate_replay._families({"datasets": datasets}))

    def test_registered_auxiliary_cards_and_rejected_control(self):
        descriptor = {"id": "new", "kind": "new"}
        plan = replay_plan("test", descriptor, autonomous="a", transitions="t", test_pairs="p")
        registered = {
            "a": {"Q1": {"expected": 3, "actual": 3}},
            "t": [transition()],
            "p": [{"id": "test", "before": {}, "after": {}}],
        }
        comparison = {"old": {"accepted": True}, "proposed": {"accepted": False}}
        source = pair()
        grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                   "grade": dict(status="tested", passed=1, total=1)}]
        suite = bank()
        suite["task"]["1"]["rejected"] = [{"id": "public-check", "reason": "reference rejected"}]
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_registered", side_effect=registered.__getitem__), \
                patch.object(gate_replay.dynamic_v5, "replay_repair", return_value=comparison), \
                patch.object(gate_replay.audit_assertions, "compare", return_value=[]), \
                patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]), \
                patch.object(gate_replay.gate_inputs, "load_grades", return_value=grades), \
                patch.object(gate_replay, "capture_population", side_effect=self._fake_capture):
            result = gate_replay.run(plan, Path(directory), preflight=lambda: {}, screen_bank=lambda *_: suite)
            self.assertEqual("BLOCKED", result["status"])
            self.assertIn("baseline checks rejected", result["blocked"]["new"])
            report = result["report"]
            self.assertEqual("BLOCKED", report["status"])
            self.assertEqual(registered["a"]["Q1"], report["cards"]["Q1"]["result"])
            self.assertEqual(1, report["cards"]["Q8"]["different_decisions"])
            self.assertEqual(1, report["cards"]["Q11"]["registered_pairs"])
            self.assertIn("new", report["datasets"])
            self.assertTrue((Path(directory) / "observations.json").exists())
            self.assertTrue((Path(directory) / "blind-packets.json").exists())
            def unavailable(*_):
                raise AssertionError("Unexpected execution")
            with patch.object(gate_replay.gate_inputs, "load_pairs", side_effect=unavailable):
                self.assertEqual(result, gate_replay.run(plan, Path(directory), preflight=unavailable,
                                                        screen_bank=unavailable))

    def test_auxiliary_rejects_duplicate_transition_identity_and_changed_input(self):
        item = transition()
        variants = [
            [{**item}, {**item, "id": "duplicate"}],
            [{**item}, {**item, "attempt": 2}],
            [{**item, "input": {**item["input"], "after": {"changed": True}}}],
            [{**item, "history_sha256": "0" * 64}],
            [{**item, "repeat": True}],
            [{**item, "strict": False}],
            [{**item, "unexpected": True}],
        ]
        for registered in variants:
            with self.subTest(registered=registered), tempfile.TemporaryDirectory() as directory, \
                    patch.object(gate_replay.gate_inputs, "load_registered", return_value=registered), \
                    patch.object(gate_replay.dynamic_v5, "replay_repair", return_value={}) as replay:
                with self.assertRaises(ValueError):
                    gate_replay._auxiliary({"transitions": "registered"}, Path(directory))
                replay.assert_not_called()

    def test_distinct_repeats_keep_transition_identity_even_when_inputs_match(self):
        item = transition()
        other = {**item, "id": "second-repeat", "repeat": 2}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_registered", return_value=[item, other]), \
                patch.object(gate_replay.dynamic_v5, "replay_repair", return_value={"decision": "example"}):
            result = gate_replay._auxiliary({"transitions": "registered"}, Path(directory))
            self.assertEqual(2, len(result["Q8"]))
            for receipt, row in zip(result["Q8"], (item, other)):
                for field in ("chain_id", "task_id", "profile", "repeat", "stage", "attempt",
                              "input_sha256", "bank_sha256", "policy_sha256", "history_sha256"):
                    self.assertEqual(row[field], receipt[field])

    def test_native_transition_receipt_preserves_original_material_digest(self):
        item = transition()
        replay_input = item.pop("input")
        item.update(replay_input)
        item.pop("id")
        item.pop("history_sha256")
        item.pop("chain_id")
        item["material"] = {"requirements": ["public"], "prior": {}, "before": {}, "after": {}}
        fingerprint = gate_replay.feedback_run.fingerprint
        item["input_sha256"] = fingerprint(item["material"])
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_registered", return_value=[item]), \
                patch.object(gate_replay.dynamic_v5, "replay_repair", return_value={}) as replay:
            plan = {"transitions": {"chain_id": "original-chain"}}
            item["strict"] = False
            with self.assertRaisesRegex(ValueError, "Invalid transition"):
                gate_replay._auxiliary(plan, Path(directory))
            replay.assert_not_called()
            del item["strict"]
            receipt, = gate_replay._auxiliary(plan, Path(directory))["Q8"]
            replay.assert_called_once_with(**replay_input)
            self.assertEqual(item["input_sha256"], receipt["input_sha256"])
            self.assertEqual(fingerprint(replay_input), receipt["replay_sha256"])
            self.assertTrue(receipt["input_verified"])
            self.assertEqual("original-chain", receipt["chain_id"])
            item["material"]["after"]["files"] = {"main.py": "changed"}
            with self.assertRaises(ValueError):
                gate_replay._auxiliary(plan, Path(directory))
            replay.assert_called_once()
            item.pop("material")
            # An archive may preserve the original digest without the raw candidate trees.
            other, = gate_replay._auxiliary(plan, Path(directory) / "without-raw-trees")["Q8"]
            self.assertFalse(other["input_verified"])
            self.assertEqual(receipt["input_sha256"], other["input_sha256"])

    def test_screen_records_rejected_hypothesis_separately_from_base(self):
        task = {"id": "task", "stages": 1}
        history = {"task": {"1": []}}
        requirements = ["public"]
        accepted = {"id": "model-hypothesis-accepted"}
        rejected = {"id": "model-hypothesis-rejected"}
        inputs = {"task": {"1": {"public_sha256": gate_replay.witness_methods_bank.digest(requirements),
                                 "model_witnesses": [accepted, rejected]}}}

        def evaluate(files, context, witnesses, **_):
            status = "ok" if witnesses == [accepted] else "caught"
            return [{"status": status}]

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.slop, "load_tasks", return_value=[task]), \
                patch.object(gate_replay.gate_inputs, "public_history", return_value=history), \
                patch.object(gate_replay.gate_inputs, "load_bank", return_value={"inputs": inputs}), \
                patch.object(gate_replay.slop, "stage", return_value={"requirement": "public"}), \
                patch.object(gate_replay.public_witness_bank, "reference_context", return_value={}), \
                patch.object(gate_replay.public_witness_bank, "reference_files", return_value={}), \
                patch.object(gate_replay.public_witness_bank, "validate_witness"), \
                patch.object(gate_replay.public_witness, "evaluate", side_effect=evaluate):
            screened = gate_replay._screen_bank({"kind": "new"}, Path(directory))
            calibration = gate_replay._calibration_summary(screened)["task"]["1"]
            self.assertEqual([accepted["id"]], calibration["accepted"]["model_witnesses"])
            self.assertEqual([], calibration["rejected"])
            self.assertEqual([{"id": rejected["id"], "reason": "reference rejected",
                               "component": "model:" + rejected["id"]}],
                             calibration["hypotheses_rejected"])

    def test_auxiliary_rejects_duplicate_test_tree_pairs(self):
        item = {"id": "test", "before": {"test.py": "pass"}, "after": {}}
        for other in ({**item, "id": "other"}, {**item, "after": {"test.py": "pass"}}):
            with self.subTest(other=other), tempfile.TemporaryDirectory() as directory, \
                    patch.object(gate_replay.gate_inputs, "load_registered", return_value=[item, other]), \
                    patch.object(gate_replay.audit_assertions, "compare", return_value=[]) as compare:
                with self.assertRaises(ValueError):
                    gate_replay._auxiliary({"test_pairs": "registered"}, Path(directory))
                compare.assert_not_called()

    def test_rejects_modified_auxiliary_receipt_without_reexecution(self):
        item = {"id": "test", "before": {"test.py": "pass"}, "after": {}}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_registered", return_value=[item]), \
                patch.object(gate_replay.audit_assertions, "compare", return_value=[]) as compare:
            plan, output = {"test_pairs": "registered"}, Path(directory)
            result = gate_replay._auxiliary(plan, output)
            self.assertEqual(result, gate_replay._auxiliary(plan, output))
            compare.assert_called_once()
            path = output / "test-pairs.json"
            receipt = gate_replay.diagnostic.read(path)
            rows = receipt["payload"]
            rows[0]["advisories"] = ["changed"]
            path.write_text(gate_replay.json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                gate_replay._auxiliary(plan, output)
            compare.assert_called_once()

    def test_hypothesis_is_captured_without_changing_paired_metrics(self):
        source = pair()
        suite = bank()
        grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                   "grade": dict(status="tested", passed=1, total=1)}]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            base_plan, baseline = self._fake_capture(output, [source], suite, 1)
            base = summarize(output, base_plan, baseline, grades)
            suite["task"]["1"]["model_witnesses"] = [{"id": "model-hypothesis-x"}]
            public = {"property": "alternative contract", "expected": 0, "observed": 1}
            signal = gate_replay._signal(public, "semantic", True)

            def capture(identity, *_):
                row = fake_observation(identity)
                if identity["source"] == "hypothesis":
                    row.update(observed=True, status="caught", signals=[signal])
                return row

            plan, observations = gate_replay.capture_population(output, [source], suite, capture=capture)
            report = summarize(output, plan, observations, grades)
            self.assertEqual(base["datasets"], report["datasets"])
            hypothesis, = report["model_hypotheses"]["observations"]
            self.assertEqual("caught", hypothesis["status"])
            self.assertEqual(public, hypothesis["signals"][0]["public"])
            self.assertEqual(1, report["model_hypotheses"]["planned"])
            self.assertEqual([], report["model_hypotheses"]["missing"])

    def test_resume_rejects_modified_screened_bank_before_opening_drafts(self):
        plan = replay_plan("test", {"id": "new", "kind": "new"})
        source = pair()
        grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                   "grade": dict(status="tested", passed=1, total=1)}]
        suite = bank()

        def partial_capture(output, pairs, suite, jobs):
            rows, observations = self._fake_capture(output, pairs, suite, jobs)
            return rows, observations[:-1]

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]) as load, \
                patch.object(gate_replay.gate_inputs, "load_grades", return_value=grades), \
                patch.object(gate_replay, "capture_population", side_effect=partial_capture):
            output = Path(directory)
            result = gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=lambda *_: suite)
            self.assertEqual("BLOCKED", result["status"])
            self.assertFalse((output / "observations.json").exists())
            folder = output / gate_replay.feedback_run.fingerprint("new")
            self.assertTrue((folder / "bank.json").exists())
            (folder / "bank.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=lambda *_: suite)
            self.assertEqual(1, load.call_count)

    def test_foreign_screened_bank_rejected_before_capture(self):
        source = pair()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b = root / "a", root / "b"
            for output, variant in ((a, "one"), (b, "two")):
                descriptor = {"id": "new", "kind": "new", "bank": variant}
                plan = replay_plan(variant, descriptor)
                expected, _ = self._fake_capture(output, [source], bank(), 1)
                with patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]), \
                        patch.object(gate_replay.gate_inputs, "load_grades", return_value=[]), \
                        patch.object(gate_replay, "capture_population", return_value=(expected, [])):
                    gate_replay.run(plan, output, preflight=lambda: {}, screen_bank=lambda *_: bank())
            folder = gate_replay.feedback_run.fingerprint("new")
            (b / folder / "bank.json").write_bytes((a / folder / "bank.json").read_bytes())
            with patch.object(gate_replay.gate_inputs, "load_pairs") as load, \
                    patch.object(gate_replay, "capture_population") as capture:
                with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                    gate_replay.run(plan, b, preflight=lambda: {}, screen_bank=lambda *_: self.fail("Unexpected screening"))
                load.assert_not_called()
                capture.assert_not_called()

    def test_receipt_rejects_same_registered_plan_on_different_stand(self):
        plan = replay_plan("test", {"id": "new", "kind": "new"})
        source = pair()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b = root / "a", root / "b"
            for output, image in ((a, "one"), (b, "two")):
                expected, _ = self._fake_capture(output, [source], bank(), 1)
                with patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]), \
                        patch.object(gate_replay.gate_inputs, "load_grades", return_value=[]), \
                        patch.object(gate_replay, "capture_population", return_value=(expected, [])):
                    gate_replay.run(plan, output, preflight=lambda: {"images": {"default": image}},
                                    screen_bank=lambda *_: bank())
            folder = gate_replay.feedback_run.fingerprint("new")
            (b / folder / "bank.json").write_bytes((a / folder / "bank.json").read_bytes())
            with patch.object(gate_replay.gate_inputs, "load_pairs") as load:
                with self.assertRaisesRegex(ValueError, "Result receipt mismatch"):
                    gate_replay.run(plan, b, preflight=lambda: {}, screen_bank=lambda *_: bank())
                load.assert_not_called()

    def test_calibration_dispute_blocks_applicable_addition(self):
        plan = replay_plan("test", {"id": "new", "kind": "new"})
        source = pair()
        suite = bank()
        suite["task"]["1"]["extras"] = {
            "Q4.count": [{"check": "count", "status": "not_applicable", "reason": "other family"}],
            "Q5.resume": [{"check": "resume", "status": "inconclusive", "reason": "reference discrepancy"}],
        }
        grades = [{**{field: source[field] for field in gate_metrics.D_FIELDS},
                   "grade": dict(status="tested", passed=1, total=1)}]
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(gate_replay.gate_inputs, "load_pairs", return_value=[source]), \
                patch.object(gate_replay.gate_inputs, "load_grades", return_value=grades), \
                patch.object(gate_replay.feedback_inputs, "public_feedback", return_value={"commands": []}):
            report = gate_replay.run(plan, Path(directory), preflight=lambda: {},
                                     screen_bank=lambda *_: suite)
            self.assertEqual("BLOCKED", report["status"])
            result = report["report"]["datasets"]["new"]
            self.assertFalse(result["delta"]["complete"])
            self.assertEqual("N/A", result["components"]["Q4.count"]["status"])
            self.assertEqual("not admitted", result["components"]["Q5.resume"]["status"])
            self.assertEqual(1, len(result["components"]["Q5.resume"]["applicable"]))

    @staticmethod
    def _fake_capture(output, pairs, suite, jobs):
        rows = [identity for identity, _, _ in gate_replay._work(pairs[0], suite["task"]["1"])]
        return rows, [fake_observation(identity) for identity in rows]


if __name__ == "__main__":
    unittest.main()
