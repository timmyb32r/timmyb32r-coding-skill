"""Offline checks for aggregate comparison and frozen-candidate replay."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dynamic_v5_report as report


PASSED = {"status": "tested", "passed": 2, "total": 2, "skipped": 0,
          "cases": {"a": "pass", "b": "pass"}}
FAILED = {"status": "tested", "passed": 1, "total": 2, "skipped": 0,
          "cases": {"a": "pass", "b": "fail"}}


class DynamicV5ReportTest(unittest.TestCase):
    def test_scoring_preserves_expected_denominator_and_skipped(self):
        grade = {"status": "tested", "passed": 1, "total": 1, "skipped": 1,
                 "cases": {"a": "pass", "b": "skipped"}}
        score = report.score(grade, {"a", "b"})
        self.assertEqual((score["passed"], score["total"], score["executed"]), (1, 2, 1))
        self.assertEqual(report.score({"status": "invalid_submission"}, {"a","b"})["passed"], 0)

    def test_same_total_different_cases_rejected(self):
        with self.assertRaisesRegex(ValueError, "identities changed"):
            report.score(PASSED, {"a", "c"})

    def test_grade_counts_must_match_case_outcomes(self):
        with self.assertRaisesRegex(ValueError, "disagree"):
            report.score({**FAILED, "passed": 2}, {"a", "b"})

    def test_macro_is_mean_of_stage_fractions(self):
        scores = {("current", 1, 1): report.score(PASSED, {"a", "b"}),
                  ("current", 1, 2): {"passed": 5, "total": 10, "executed": 10, "status": "tested"}}
        value = report.metrics(scores, report.expected_keys(("current",)))
        self.assertEqual(value["macro_percent"], 75)
        self.assertAlmostEqual(value["micro_percent"], 700/12)
        self.assertEqual(value["completed"], 2)

    def test_original_replay_passes_only_frozen_files_to_grader_and_caches(self):
        key = ("current", 1, 1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            candidate = {"files": {"main.py": "pass"}, "invalid": None}
            path = root/"runs"/report.location(key)/"final.json"
            report.d.record(path, candidate)
            task = {"id": report.TASK, "name": "dynamic_buffer"}
            with patch.object(report.slop, "grade", return_value={**PASSED, "log": "private"}) as grade:
                expected = {"a", "b"}
                wanted = report.digest(candidate)
                result = report.replay_one(root, key, task, expected, wanted)
                self.assertNotIn("log", result)
                self.assertEqual(report.replay_one(root, key, task, expected, wanted), result)
                grade.assert_called_once_with(task, 1, candidate["files"], include_cases=True)
            self.assertEqual(report.d.read(path), candidate)
            self.assertEqual(set(path.parent.iterdir()), {path})
            changed = {"files": {"main.py": "other"}, "invalid": None}
            path.write_text(__import__("json").dumps(changed))
            with self.assertRaisesRegex(ValueError, "candidate changed"):
                report.replay_one(root, key, task, expected, wanted)

    def test_require_complete_cohort_before_replay(self):
        with self.assertRaisesRegex(ValueError, "completed"):
            report.original_training(Path("/unused"), {}, {}, 1)


if __name__ == "__main__":
    unittest.main()
