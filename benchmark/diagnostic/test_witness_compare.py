import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
from threading import Event, Semaphore

import witness_compare


class WitnessCompareTest(unittest.TestCase):
    def test_report_distinguishes_noise_hints_and_missing_rechecks(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            witness_compare.record(root / "selection.json", {"task": {"methods": ["M09"]}})
            grades = []
            for repeat, feedback in enumerate((None, "first", "first\n\nsecond", None)):
                key = {"task_id": "task", "checkpoint": 1, "profile": "current", "repeat": repeat}
                folder = witness_compare.pair_directory(root, key)
                grades.append({**key, "A": None, "B": None})
                if repeat == 3:
                    continue
                witness_compare.record(folder / "feedback.json", feedback)
                witness_compare.record(folder / "methods/M09.json", {"status": "semantic"})
                for branch in ("A", "B"):
                    fingerprint = branch if feedback else "same"
                    for part in ("intent", "sample"):
                        witness_compare.record(folder / f"{branch}-{part}.json", {"prompt_sha256": fingerprint})
                    if branch == "B" and repeat == 2:
                        continue
                    status = "timeout" if branch == "B" and repeat == 1 else "passed"
                    witness_compare.record(folder / "rechecks" / branch / "M09.json", {"status": status})
            result = witness_compare.revision_evidence(root, grades)["current"]
            self.assertEqual(1, result["none"]["prompts"]["identical"])
            self.assertEqual(1, result["one"]["prompts"]["different"])
            self.assertEqual(1, result["one"]["rechecks"]["A"]["semantic -> passed"])
            self.assertEqual(1, result["one"]["rechecks"]["B"]["semantic -> timeout"])
            self.assertEqual(1, result["multiple"]["rechecks"]["B"]["semantic -> missing"])
            self.assertEqual(1, result["missing"]["prompts"]["missing"])

    def test_failed_worker_stops_full_bank_before_ordered_results_are_read(self):
        stage = ("task", 1, ["public"], [1], {}, {})
        failed = Event()
        started = []

        def sample(path, *args, **kwargs):
            started.append(path)
            if len(started) == 1:
                self.assertTrue(failed.wait(timeout=3))
                return {"answer": None}
            failed.set()
            raise RuntimeError("transport lost")

        with (TemporaryDirectory() as folder,
              patch.object(witness_compare.diagnostic, "weekly_usage", return_value=0),
              patch.object(witness_compare.diagnostic, "quota_state", return_value=False),
              patch.object(witness_compare.model, "sample", side_effect=sample)):
            plan = {"seed": 1, "jobs": 2}
            with self.assertRaisesRegex(RuntimeError, "transport lost"):
                witness_compare.build_bank(Path(folder), [stage], plan, Semaphore(1))
            self.assertEqual(2, len(started))
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                witness_compare.build_bank(Path(folder), [stage], plan, Semaphore(1))
            self.assertEqual(2, len(started))

    def test_run_stops_if_all_feedback_was_omitted(self):
        key = {"task_id": "sample", "checkpoint": 1, "profile": "current", "repeat": 1}
        plan = {"source": "archive", "pairs": [{"key": key}], "max_calls": 2, "max_bank_calls": 1,
                "jobs": 1, "container_jobs": 1}
        row = {**key, "method": "M08", "status": "semantic", "stable": True,
               "signals": [{"class": "semantic", "message": "x" * 4100}]}
        selection = {"sample": {"methods": ["M08"]}}
        with TemporaryDirectory() as directory:
            output = Path(directory)
            witness_compare.record(output / "plan.json", plan)
            with (patch.object(sys, "argv", ["compare", "run", "--output", str(output),
                                              "--max-bank-calls", "1", "--max-revisions", "2"]),
                  patch.object(witness_compare, "register", return_value=(plan, {}, [], {})),
                  patch.object(witness_compare, "make_stages", return_value=[]),
                  patch.object(witness_compare, "build_bank", return_value={}),
                  patch.object(witness_compare, "populate", return_value=([row], [])),
                  patch.object(witness_compare, "matrix_report",
                               return_value=({"selections": selection, "calibration_complete": True}, [row])),
                  patch.object(witness_compare, "report"),
                  patch.object(witness_compare, "revise") as revise):
                self.assertEqual(2, witness_compare.main())
                revise.assert_not_called()
            folder = witness_compare.pair_directory(output, key)
            self.assertIsNone(witness_compare.read(folder / "feedback.json"))
            self.assertEqual("length_limit", witness_compare.read(folder / "omissions.json")[0]["reason"])

    def test_unconfirmed_later_chain_prevents_any_further_payment(self):
        keys = [{"task_id": name, "checkpoint": 1, "profile": "current", "repeat": 1}
                for name in ("first", "second")]
        plan = {"pairs": [{"key": k, "order": ["A", "B"]} for k in keys], "max_calls": 4, "jobs": 1}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            witness_compare.record(witness_compare.pair_directory(root, keys[1]) / "A-intent.json", {})
            with (patch.object(witness_compare.model, "sample") as sample,
                  self.assertRaisesRegex(ValueError, "Unconfirmed")):
                witness_compare.revise(root, keys, plan, {}, {}, {}, [], None)
            sample.assert_not_called()

    def test_changed_grader_prevents_confirmation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            witness_compare.record(root / "plan.json", {"pilot": {"runner": {"grade_result.py": "old"}}})
            with (patch("pilot_manifest.verify", return_value=["runner differs"]),
                  patch.object(witness_compare.slop, "verify_source"),
                  patch.object(witness_compare.feedback_report, "evaluate") as evaluate,
                  self.assertRaisesRegex(ValueError, "runner differs")):
                witness_compare.confirm(root)
            evaluate.assert_not_called()

    def test_missing_alternative_blocks_post_hoc_set_cover(self):
        controls = list(witness_compare.calibration_keys())
        self.assertEqual(len(controls), 272)
        controls.remove(next(row for row in controls if row[1] == "alternative"))
        with self.assertRaisesRegex(ValueError, "calibration"):
            witness_compare.check_calibration(controls)

    def test_partial_blind_review_cannot_recommend_a_smaller_set(self):
        key = {"task_id": "sample", "checkpoint": 1, "profile": "current", "repeat": 1}
        row = {**key, "method": "M08", "status": "semantic", "stable": True,
               "signals": [{"class": "semantic", "message": "unexpected total"}]}
        metrics = {"semantic": {"count": 1}, "any": {"count": 1}, "mutants": [],
                   "false_positives": [], "missing": 0}
        matrix = {"methods": {"M08": metrics}, "calibration_complete": True, "selections": {}}
        with TemporaryDirectory() as directory:
            output = Path(directory)
            witness_compare.record(output / "plan.json", {"source": "archive"})
            witness_compare.record(output / "blind-verdicts.json", {})
            with (patch.object(witness_compare, "matrix_report", return_value=(matrix, [row])),
                  patch.object(witness_compare.feedback_run, "report", return_value={}),
                  patch.object(witness_compare.feedback_run, "read_rows",
                               return_value=[{**key, "D": None, "A": None, "B": None}]),
                  patch.object(witness_compare, "archived_signals", return_value=set())):
                report = witness_compare.report(output)
            self.assertFalse(report["reviewed"]["union"]["review_complete"])
            self.assertNotIn("post_hoc", report)

    def test_red_and_green_drafts_use_archived_grades_once(self):
        red = ("task", 1, "current", 1)
        green = ("task", 2, "current", 1)
        extra = ("task", 1, "baseline", 1)
        counts = witness_compare.coverage_by_profile(
            {red, green}, {red, extra}, {red: False, green: True, extra: False})
        self.assertEqual(counts["all"]["red"], {"before": 1, "after": 2, "total": 2})
        self.assertEqual(counts["current"]["green"], {"before": 1, "after": 1, "total": 1})
        self.assertEqual(counts["baseline"]["red"], {"before": 0, "after": 1, "total": 1})

    def test_semantic_feedback_retains_actual_input(self):
        result = {"status": "semantic", "observations": [
            {"kind": "operation", "step": 1, "input": {"argv": ["7"]}},
            {"kind": "comparison", "step": 1, "label": "sum", "expected": 7,
             "observed": 9, "matched": False},
        ]}
        witness = {"code": "observe(...)", "description": "sum", "requirement": "sum equals 7"}
        with patch.object(witness_compare.execution, "evaluate", return_value=result):
            row = witness_compare.run_cell({}, {}, {"status": "ready", "witness": witness})
        self.assertTrue(row["stable"])
        self.assertEqual(row["signals"][0]["input"], {"argv": ["7"]})
        self.assertEqual(row["signals"][0]["expected"], 7)
        self.assertEqual(row["signals"][0]["observed"], 9)

    def test_unexpected_tool_use_is_recorded_without_repaying(self):
        with TemporaryDirectory() as folder:
            with patch.object(witness_compare.model, "sample",
                              side_effect=RuntimeError("Unexpected tool use, discard sample")) as sample:
                result = witness_compare.bank.generate_stage(Path(folder), "C0", ["Public condition"])
                self.assertEqual(result["status"], "infrastructure_error")
                self.assertEqual(witness_compare.bank.generate_stage(Path(folder), "C0", ["Public condition"]),
                                 result)
                sample.assert_called_once()

    def test_confirmation_detects_same_score_different_cases(self):
        def receipt(cases):
            return {"grade": {"status": "tested", "passed": 1, "total": 2}, "cases": cases}

        identity = {"task_id": "test", "checkpoint": 1, "profile": "current", "repeat": 1}
        first = receipt({"a": "passed", "b": "failed"})
        second = receipt({"a": "failed", "b": "passed"})
        row = {**identity, "D": first, "A": first, "B": second}
        previous = {**row, "D": second}
        targets = witness_compare.confirmation_targets([row], [previous])
        self.assertEqual([branch for _, branch in targets], ["D", "A", "B"])

    def test_rejected_check_does_not_execute(self):
        with patch.object(witness_compare.execution, "evaluate") as execute:
            row = witness_compare.run_cell({}, {}, {"status": "rejected"})
        execute.assert_not_called()
        self.assertFalse(row["stable"])


if __name__ == "__main__":
    unittest.main()
