"""Offline regression tests. No network, external tools or model calls."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evaluate
import experiment
import isolation
import judging
import model
import report
import scoring


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.grades = {
            "compiled": True,
            "first": {"f": True},
            "retained": {"f": True},
            "new": {"g": True},
            "selftest": True,
        }
        self.review = {k: {"score": 4} for k in judging.AXES}

    def total(self):
        return scoring.score(self.grades, self.review)["total"]

    def test_followup_and_regressions_have_different_weights(self):
        self.assertEqual(self.total(), 100)
        self.grades["new"]["g"] = False
        self.assertAlmostEqual(self.total(), 75 + 25 / 3)
        self.grades["retained"]["f"] = False
        self.assertAlmostEqual(self.total(), 75)
        self.grades["retained"] = {}
        with self.assertRaises(ValueError):
            self.total()

    def test_failed_own_suite_and_build_are_distinct(self):
        self.grades["selftest"] = False
        self.assertEqual(self.total(), 90)
        self.grades["compiled"] = False
        self.assertEqual(self.total(), 0)

    def test_specialist_normalizes_missing_followup(self):
        self.grades.pop("retained")
        self.grades.pop("new")
        self.assertEqual(self.total(), 100)
        self.grades["first"] = {
            "startup": False,
            "lifecycle": False,
            "run": True,
            "stop": True,
        }
        self.assertEqual(self.total(), 49)
        self.grades["first"] = {"f": False, "g": False, "h": True}
        self.assertEqual(self.total(), 49)

    def test_invalid_scores_and_missing_checks_are_not_zeroes(self):
        with self.assertRaises(ValueError):
            scoring.percentage({})
        self.review["naming"]["score"] = 5
        with self.assertRaises(ValueError):
            self.total()

    def test_opposite_orders_must_agree(self):
        votes = [{"winner": "timmy"}, {"winner": "challenger"}]
        self.assertEqual(report.verdict(votes), "inconclusive")
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            evaluate.store(run / "order.json", {"anon": True})
            evaluate.store(run / "pairs/anon.json", {"answer": {"choice": "X"}})
            evaluate.store(run / "reverse/anon.json", {"answer": {"choice": "Y"}})
            for phase in ("pairs", "reverse"):
                self.assertEqual(evaluate.outcome(run, "anon", phase), "challenger")


class IsolationTests(unittest.TestCase):
    def test_linux_missing_sandbox_fails_closed(self):
        with patch("shutil.which", return_value=None), self.assertRaises(RuntimeError):
            isolation.linux_command([], cwd=Path.cwd())

    def test_linux_grading_binds_only_selected_inputs(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("shutil.which", return_value="bwrap"),
        ):
            root = Path(folder)
            source = root / "source"
            source.mkdir()
            cmd = isolation.linux_command([source], cwd=source)
            self.assertIn("--unshare-all", cmd)
            self.assertNotIn("--bind", cmd)
            self.assertIn(str(source), cmd)
            self.assertNotIn(str(root), cmd)

    def test_specialist_does_not_compete_outside_fx(self):
        for task in "AB":
            self.assertNotIn("fx", experiment.roster(task))
        self.assertIn("fx", experiment.roster("C"))

    def test_handoff_does_not_load_original_skill(self):
        with (
            patch.object(experiment, "requirement", return_value="task"),
            patch.object(experiment.sources, "bundle", side_effect=AssertionError),
        ):
            prompt = experiment.code_prompt(
                None,
                "A",
                "timmy",
                {"implementation": "existing_code", "tests": "tests"},
            )
        self.assertIn("existing_code", prompt)
        self.assertNotIn("timmy", prompt)

    def test_no_identity_enters_judge_payload(self):
        solution = {
            "implementation": "# timmy-code-style\ndef f(): pass",
            "tests": "pass",
        }
        with patch.object(model, "sample") as sample:
            judging.review(Path("name"), "task", solution)
            judging.compare(Path("comparison"), "task", solution, solution)
        for call in sample.call_args_list:
            self.assertNotIn("timmy", call.args[1])
            self.assertIn("def f(): pass", call.args[1])

    def test_first_submission_cannot_be_rerolled(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "receipt.json"
            record = {"prompt_sha256": model.digest("original")}
            path.write_text(json.dumps(record))
            with patch.object(model, "isolated_call", side_effect=AssertionError):
                self.assertEqual(model.sample(path, "original", {}), record)
                with self.assertRaises(ValueError):
                    model.sample(path, "changed", {})


if __name__ == "__main__":
    unittest.main()
