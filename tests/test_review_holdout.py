"""Verify the contract of the external review scorer."""

import importlib.util
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


BENCH = pathlib.Path(__file__).resolve().parents[1] / "bench"
SPEC = importlib.util.spec_from_file_location("holdout", BENCH / "holdout.py")
holdout = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(holdout)
RUN_SPEC = importlib.util.spec_from_file_location("run_holdout", BENCH / "run_holdout.py")
run_holdout = importlib.util.module_from_spec(RUN_SPEC)
RUN_SPEC.loader.exec_module(run_holdout)



class ReviewHoldoutTest(unittest.TestCase):
    def setUp(self):
        self.cases = {
            "clean": {"defects": {}},
            "broken": {"defects": {"a": "real defect", "b": "other defect"}},
        }

    def test_denominators_separate_recall_duplicates_and_false_alarms(self):
        real = {"finding": "a", "defect": "a", "reason": "matched"}
        false = {"finding": "style preference", "defect": None, "reason": "no broken contract"}
        report = holdout.score(self.cases, {"clean": [false], "broken": [real, real]})
        self.assertEqual(report["false_discovery_rate"], 0.5)
        self.assertEqual(report["recall"], 0.5)
        self.assertEqual(report["clean_case_false_alarm_rate"], 1.0)
        self.assertEqual(report["duplicate_findings"], 1)
        self.assertEqual(report["cases"]["broken"]["missed"], ["b"])

    def test_repeated_false_claims_do_not_inflate_false_discovery_rate(self):
        real = {"finding": "a", "defect": "a", "reason": "matched"}
        false = {"finding": "style preference", "defect": None, "reason": "no broken contract"}
        repeated = {**false, "reason": "wrong for the same reason"}
        report = holdout.score(self.cases, {"clean": [], "broken": [real, false, repeated]})
        self.assertEqual(report["findings"], 3)
        self.assertEqual(report["false_positives"], 1)
        self.assertEqual(report["duplicate_findings"], 1)
        self.assertEqual(report["false_discovery_rate"], 0.5)

    def test_separate_cases_count_identical_false_claims_independently(self):
        false = {"finding": "style preference", "defect": None, "reason": "no broken contract"}
        report = holdout.score(self.cases, {"clean": [false], "broken": [false]})
        self.assertEqual(report["false_positives"], 2)
        self.assertEqual(report["duplicate_findings"], 0)

    def test_blind_runner_rejects_duplicate_judge_ids_before_saving_scores(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = pathlib.Path(temporary)
            manifest = directory / "cases.json"
            manifest.write_text(json.dumps(self.cases))
            (directory / "key.json").write_text(json.dumps({
                "review-01": {"variant": "with", "case": "clean"},
                "review-02": {"variant": "without", "case": "clean"},
            }))
            for review_id in ("review-01", "review-02"):
                (directory / f"{review_id}.answer.txt").write_text("[]")
            duplicate = '{"review-01":[],"review-02":[],"review-01":[]}'
            (directory / "judge.answer.txt").write_text("```json\n" + duplicate + "\n```")
            with patch.object(run_holdout, "run_review") as review_model:
                with self.assertRaisesRegex(ValueError, "duplicate field review-01"):
                    run_holdout.score_blind_reviews(directory, manifest, "unused-model")
            review_model.assert_called_once()
            self.assertFalse((directory / "with.json").exists())
            self.assertFalse((directory / "without.json").exists())

    def test_blind_runner_rejects_empty_reviews_before_calling_judge(self):
        for response in ("", " \n\t"):
            with self.subTest(response=response), tempfile.TemporaryDirectory() as temporary:
                directory = pathlib.Path(temporary)
                manifest = directory / "cases.json"
                manifest.write_text(json.dumps(self.cases))
                (directory / "key.json").write_text(json.dumps({
                    "review-01": {"variant": "with", "case": "clean"},
                }))
                (directory / "review-01.answer.txt").write_text(response)
                with patch.object(run_holdout, "run_review") as review_model:
                    with self.assertRaisesRegex(ValueError, "review-01: empty review answer"):
                        run_holdout.score_blind_reviews(directory, manifest, "unused-model")
                review_model.assert_not_called()
                self.assertFalse((directory / "with.json").exists())
                self.assertFalse((directory / "without.json").exists())

    def test_missing_assessment_is_not_an_empty_review(self):
        with self.assertRaisesRegex(ValueError, "exactly one"):
            holdout.score(self.cases, {"clean": []})
        report = holdout.score(self.cases, {"clean": [], "broken": []})
        self.assertIsNone(report["false_discovery_rate"])
        self.assertEqual(report["recall"], 0.0)

    def test_unknown_defect_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown defect"):
            holdout.score(self.cases, {
                "clean": [{"finding": "a", "defect": "a", "reason": "wrong case"}],
                "broken": [],
            })

    def test_recorded_comparisons_match_frozen_cases(self):
        for run, filename, defects, clean_cases, duplicates in (
            ("published", "holdout_cases.json", 7, 6, 0),
            ("current", "holdout_cases.json", 7, 6, 0),
            ("hard", "holdout_hard_cases.json", 5, 7, 3),
        ):
            with self.subTest(run=run):
                fixture_path = BENCH / filename
                cases = holdout.load_cases(fixture_path)
                record = holdout.load_object(BENCH / "holdout-results" / f"{run}.json")
                self.assertEqual(
                    record["metadata"]["cases_sha256"],
                    hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
                )
                for arm in ("with", "without"):
                    report = holdout.score(cases, record[arm])
                    self.assertEqual(report["true_positives"], defects)
                    self.assertEqual(report["clean_cases"], clean_cases)
                    self.assertEqual(report["duplicate_findings"], duplicates)
                    self.assertEqual(report["false_positives"], 0)
                    self.assertEqual(report["clean_cases_with_false_alarms"], 0)
                    self.assertEqual(report["missed_defects"], 0)

    def test_protocol_pairs_include_a_clean_control_for_each_contract(self):
        cases = holdout.load_cases(BENCH / "protocol_cases.json")
        by_contract = {}
        for case in cases.values():
            contract, code = case["task"].split("\n\n", 1)
            by_contract.setdefault(contract, []).append((code, case["defects"]))
        self.assertEqual(len(by_contract), 13)
        self.assertEqual(sum(len(case["defects"]) for case in cases.values()), 15)
        for contract, versions in by_contract.items():
            with self.subTest(contract=contract):
                self.assertEqual(len(versions), 2)
                self.assertNotEqual(versions[0][0], versions[1][0])
                self.assertEqual(sum(bool(defects) for _, defects in versions), 1)

    def test_quality_regressions_have_clean_controls_for_unchanged_contracts(self):
        manifest = BENCH / "quality_review_cases.json"
        cases = holdout.load_cases(manifest)
        contracts = {}
        for case in cases.values():
            contract, implementation = case["task"].split("\n\n", 1)
            contracts.setdefault(contract, []).append((implementation, case["defects"]))

        self.assertEqual(len(contracts), 8)
        for contract, versions in contracts.items():
            with self.subTest(contract=contract):
                self.assertEqual(len(versions), 2)
                self.assertNotEqual(versions[0][0], versions[1][0])
                self.assertEqual(sorted(len(defects) for _, defects in versions), [0, 1])

    def test_quality_prompt_exposes_contract_without_review_answer(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(BENCH / "holdout.py"),
             "--cases", str(BENCH / "quality_review_cases.json"), "prompt", "build-tests-a"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("Both Go files must compile", result.stdout)
        self.assertIn("func TestReceipt(t *testing.T)", result.stdout)
        self.assertNotIn("test-import", result.stdout)
        self.assertNotIn("they cannot run", result.stdout)

    def test_recorded_protocol_review(self):
        cases = holdout.load_cases(BENCH / "protocol_cases.json")
        findings = holdout.load_object(BENCH / "holdout-results/protocol.json")
        report = holdout.score(cases, findings)
        self.assertEqual(report["true_positives"], 15)
        self.assertEqual(report["duplicate_findings"], 1)
        self.assertEqual(report["missed_defects"], 0)
        self.assertEqual(report["false_positives"], 0)
        self.assertEqual(report["clean_cases_with_false_alarms"], 0)

    def test_prompt_hides_rubric(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(BENCH / "holdout.py"), "prompt", "studio"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("A lighting studio", result.stdout)
        self.assertNotIn("retry-finalization", result.stdout)
        self.assertNotIn("has no owner and leaks", result.stdout)


if __name__ == "__main__":
    unittest.main()
