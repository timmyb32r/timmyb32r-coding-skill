import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gate_k_portfolio
import gate_l_portfolio
import gate_l_power
import gate_l_stand
import gate_metrics
import gate_portfolio
import gate_replay
from test_gate_metrics import draft, rows, signal
from test_gate_portfolio import proposal


class SixthPortfolioTest(unittest.TestCase):
    def test_sixth_comparison_keeps_all_prior_compositions(self):
        hits = {"B": {"D1"}, "J": {"D2"}, "K": {"D3"}, "L1": {"D4"},
                "L4": {"D5", "D6"}, "L5": {"D6"}}
        names = [f"D{i}" for i in range(1, 7)]
        plans, observations = zip(*[
            rows(name, component, *([signal(name)] if name in found else []))
            for component, found in hits.items() for name in names])
        grades = [dict(draft(name), grade={"status": "tested", "passed": 0, "total": 1})
                  for name in names]
        result = gate_metrics.summarize(plans, observations, grades, {}, additions=("J",),
                                        fifth_additions=("K",), sixth_additions=("L4", "L5"),
                                        sixth_preparation=("L1",))["datasets"]["pilot"]
        self.assertEqual(1, result["next_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(1, result["fifth_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])
        sixth = result["sixth_comparison"]
        self.assertEqual(3, sixth["preceding"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(4, sixth["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(2, sixth["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(1, sixth["components"]["L4"]["marginal"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(0, sixth["components"]["L5"]["marginal"]["groups"]["red"]["observed"]["delta"])

    def test_readiness_retains_old_unadmitted_obligations(self):
        bank = {"pilot": {"family": {"1": {
            "rejected": [{"id": "old", "reason": "old contract"}],
            "extras": {"J1.stage": [{"check": "missing", "status": "inconclusive", "reason": "no client"}],
                       "L4.schedule": [{"check": "new", "status": "accepted"}]}}}}}
        readiness = gate_l_portfolio.bank_readiness(bank)
        self.assertFalse(readiness["admissions_ready"])
        self.assertEqual(2, len(readiness["datasets"]["pilot"]["admission_gaps"]))
        self.assertFalse(readiness["comparative_ready"]["L4.schedule"])
        bank["pilot"]["family"]["1"]["extras"]["K7.carry"] = [
            {"check": "replacement", "status": "accepted",
             "supersedes": ["extra", "J1.stage", "missing"]}]
        self.assertFalse(gate_l_portfolio.bank_readiness(bank)["admissions_ready"])

    def test_registration_requires_consistent_rounds(self):
        with self.assertRaises(ValueError):
            gate_portfolio.registration([{"id": "a", "kind": "historical", "coverage_sixth": True}])
        descriptor = {"id": "a", "kind": "historical", **dict.fromkeys(
            ("coverage_next", "coverage_third", "coverage_fourth", "coverage_fifth", "coverage_sixth"), True)}
        self.assertEqual(list(gate_l_portfolio.COMPONENTS),
                         gate_portfolio.registration([descriptor])["sixth_comparison"]["additions"])

    def test_preparation_does_not_open_drafts_and_records_unready_bank(self):
        descriptor = {"id": "pilot", "kind": "new", "tasks": {"family": 1},
                      "evaluation_role": "development", "coverage_version": gate_portfolio.VERSION,
                      **dict.fromkeys(("coverage_next", "coverage_third", "coverage_fourth",
                                      "coverage_fifth", "coverage_sixth"), True)}
        plan = {"run_id": "test", "datasets": [descriptor],
                "coverage_registration": gate_portfolio.registration([descriptor]),
                "transitions": {"path": "must-not-open"}}
        bank = {"family": {"1": {"extras": {"L4.schedule": [
            {"check": "missing", "status": "inconclusive", "reason": "reference rejected"}]}}}}
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay.gate_inputs, "load_pairs") as pairs, \
                patch.object(gate_replay.gate_inputs, "load_grades") as grades, \
                patch.object(gate_replay, "_auxiliary") as auxiliary:
            result = gate_replay.run(plan, Path(path), preflight=lambda: {},
                                     screen_bank=lambda *_: bank, prepare_only=True)
            self.assertEqual("BLOCKED", result["status"])
            self.assertTrue((Path(path) / "readiness.json").is_file())
            self.assertFalse((Path(path) / "observations.json").exists())
            pairs.assert_not_called()
            grades.assert_not_called()
            auxiliary.assert_not_called()

    def test_numeric_power_alone_does_not_establish_readiness(self):
        counts = {"red": 4, "green": 1, "gained": 1, "lost": 0, "false_blocking": 0,
                  "complete": False, "green_by_component": dict.fromkeys(gate_l_portfolio.COMPONENTS, 1)}
        limits = {"minimum_red_families": 2, "minimum_red_drafts": 8, "minimum_green_drafts": 2,
                  "minimum_green_per_component": 1}
        result = gate_l_power.estimate([counts], 2, limits, gate_l_portfolio.COMPONENTS, draws=20)
        self.assertEqual(1, result["numeric_probability"])
        self.assertEqual(0, result["joint_probability"])
        counts["complete"] = True
        self.assertEqual(1, gate_l_power.estimate([counts], 2, limits, gate_l_portfolio.COMPONENTS,
                                                  draws=20)["joint_probability"])

    def test_partial_grades_can_be_reported(self):
        import json

        row = {**draft("family"), "component": "L4.schedule", "check": "new", "applicable": True,
               "status": "ok", "executions": 1, "seconds": .1, "properties": {"count": "compared"}}
        comparison = {"baseline": {"groups": {"red": {"attributed": {"drafts": [], "total": 0}}}},
                      "delta": {"groups": {"red": {"attributed": {"lost_count": 0}}}}}
        result = gate_l_portfolio.describe([row], [row], {}, [], comparison, {"independent_families": None})
        self.assertEqual({"unknown": 1, "green": 0},
                         result["components"]["L4.schedule"]["compared_drafts"])
        json.dumps(result, sort_keys=True)

    def test_missing_power_registration_cannot_accept(self):
        result = gate_l_portfolio.acceptance({}, [{"id": "pilot", "kind": "new",
                                                   "power_registration": None}], complete=True)
        self.assertEqual("not met", result["status"])
        self.assertFalse(result["green_control_ready"])

    def test_sixth_contrast_includes_fifth_round_control(self):
        witness = proposal("old")["witness"]
        old = {"check": "old", "status": "accepted", "witness": witness, "required_labels": ["count"]}
        added = {"check": "new", "status": "accepted", "witness": witness, "fingerprint": "new",
                 "calibration": {"reference": {"main.py": "pass"},
                     "mutations": [{"id": "m", "files": {"main.py": "print(1)"}}]},
                 "screening": {"mutations": [{"id": "m", "status": "detected"}]}}
        stage = {"contract": {"task_id": "family", "checkpoint": 1},
                 "extras": {"K4a.boundaries": [old], "L4.schedule": [added]},
                 "witnesses": [], "model_witnesses": [], "method_witnesses": []}
        clean = {"status": "ok", "attempts": [{"seconds": .1}], "stable": False, "fact": None}
        compared = {"clean": clean, "mutation": clean}
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay, "_ordinary_contrast", return_value=compared), \
                patch.object(gate_replay.gate_calibration, "compare_mutation", return_value=compared):
            gate_replay._portfolio_contrasts(Path(path), stage, {}, [], sixth=True)
        self.assertEqual({"public", "K4a.boundaries"}, {row["control"]["component"]
                                                        for row in added["contrasts"]})
        self.assertTrue(gate_k_portfolio.contrast_readiness(added["contrasts"])["ready"])

    def test_static_tool_missing_or_inconclusive_blocks_preflight(self):
        with patch.object(gate_l_stand.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "PATH"):
                gate_l_stand.static_tool_receipt()
        with tempfile.TemporaryDirectory() as path:
            tool = Path(path) / "ruff"
            tool.write_text("test")
            with patch.object(gate_l_stand.shutil, "which", return_value=str(tool)), \
                    patch.object(gate_l_stand.subprocess, "run") as invoke, \
                    patch.object(gate_l_stand.gate, "static_checks", return_value=[]):
                invoke.return_value.stdout = "ruff 1.0"
                with self.assertRaisesRegex(RuntimeError, "distinguish"):
                    gate_l_stand.static_tool_receipt()

    def test_independent_prediction_with_compatible_old_control(self):
        witness = proposal("new")["witness"]
        old = proposal("old")["witness"]
        fact = {"phase": "semantic", "label": "count", "complete": True,
                "expected": 2, "observed": 1}
        added = {"check": "new", "status": "accepted", "witness": witness, "required_labels": ["count"],
                 "calibration": {"reference": {"main.py": "pass"},
                                 "mutations": [{"files": {"main.py": "print(2)"}}]}}
        stage = {"extras": {"L4.schedule": [added], "K4a.boundaries": [
            {"check": "old", "status": "accepted", "witness": old, "required_labels": ["count"]}]},
                 "witnesses": [], "model_witnesses": [], "method_witnesses": []}
        case = {"component": "L4.schedule", "id": "independent", "explanation": "lost count",
                "clean": {"main.py": "print(3)"}, "mutant": {"main.py": "print(4)"},
                "predictions": {witness["id"]: fact}}
        clean = {"status": "ok", "stable": False, "fact": None}
        broken = {"status": "caught", "stable": True, "fact": fact}
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay, "_ordinary_contrast", return_value={"clean": clean, "mutation": clean}), \
                patch.object(gate_replay.gate_calibration, "compare_mutation",
                             side_effect=[{"clean": clean, "mutation": broken}, {"clean": clean, "mutation": clean}]):
            gate_replay._independent_contrasts(Path(path), stage, {}, [], [case])
        receipt, = added["independent_contrasts"]
        self.assertTrue(receipt["independently_predicted"])
        self.assertTrue(receipt["complete_control_missed"])
        self.assertEqual("old", receipt["controls"][0]["control"]["check"])

    def test_sixth_proposal_without_calibration_cannot_be_admitted(self):
        entry = {"check": "new", "status": "proposed", "witness": proposal("new")["witness"],
                 "required_labels": ["count"]}
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay, "_screen_extra") as screen:
            result = gate_replay._screen_portfolio({"L4.schedule": [entry]}, Path(path), [], {}, {}, [])
        self.assertEqual("inconclusive", result["L4.schedule"][0]["status"])
        screen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
