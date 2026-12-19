from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import repair_self_tests as repair
import run


def grade(*passes):
    return run.integrity.grade_from_rows([{"pass": value} for value in passes], len(passes))


class FrozenClientTest(unittest.TestCase):
    def test_repair_self_tests_rejects_deepclaude_client(self):
        with patch.object(run.model, "CLIENT", "deepclaude"),                 patch("sys.argv", ["repair_self_tests.py", "--source", "s", "--tasks", "t",
                                  "--profiles", "p", "--output", "o", "--docker-dir", "d"]),                 self.assertRaises(SystemExit) as caught:
            repair.main()
        self.assertEqual(caught.exception.code, 2)


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.candidate = {"code": "x = 1", "self_tests": "assert x == 2", "requested_rules": []}
        self.profile = {"guidance": "guidance", "rules": {}}

    def test_public_failure_captures_unittest_diagnostic_and_isolates_globals(self):
        solution = types.ModuleType("solution")
        solution.x = 1
        source = """
import unittest
result = x
class Test(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(result, 2)
unittest.main()
"""
        namespace = {"result": []}
        with patch.dict(sys.modules, {"solution": solution}), patch.object(sys, "argv", ["self_tests.py"]):
            with self.assertRaisesRegex(AssertionError, "1 != 2"):
                exec(repair.public_test_script(source), namespace)
        self.assertEqual(namespace["result"], [])

    def test_passed_self_tests_skip_model_despite_hidden_failure(self):
        with tempfile.TemporaryDirectory() as output:
            with patch.object(repair, "public_grade", return_value=grade(True)), \
                 patch.object(repair, "repair_candidate") as author:
                outcome = repair.repair_snapshot(
                    Path(output), ["public"], ["hidden"], self.profile, self.candidate, grade(False), "image",
                )
        self.assertEqual(outcome, {"status": "already_green"})
        author.assert_not_called()

    def test_only_public_diagnostic_reaches_model_and_official_changes_recorded(self):
        repaired = {**self.candidate, "self_tests": "assert x == 1"}
        failed = run.integrity.grade_from_rows(
            [{"pass": False, "error": "public AssertionError"}], 1,
        )
        with tempfile.TemporaryDirectory() as output:
            with patch.object(repair, "public_grade", side_effect=[failed, grade(True)]), \
                 patch.object(run.holdout, "sample", return_value=repaired) as sample, \
                 patch.object(run, "grade", return_value=grade(True, False, True)) as grader:
                outcome = repair.repair_snapshot(
                    Path(output), ["cumulative requirement"], ["hidden-one", "hidden-two", "hidden-three"],
                    self.profile, self.candidate, grade(True, True, False), "image",
                )
        prompt = sample.call_args.args[1]
        self.assertIn("public AssertionError", prompt)
        self.assertIn("cumulative requirement", prompt)
        self.assertIn("assert x == 2", prompt)
        self.assertNotIn("hidden-one", prompt)
        self.assertNotIn("hidden-two", prompt)
        self.assertNotIn("hidden-three", prompt)
        self.assertNotIn("passed", prompt)
        self.assertEqual(sample.call_count, 1)
        self.assertEqual(grader.call_count, 1)
        self.assertEqual(outcome["status"], "repaired_public_green")
        self.assertEqual(outcome["check_changes"], {
            "previously_passing": [1, 2], "preserved": [1], "regressions": [2], "new_passes": [3],
        })


if __name__ == "__main__":
    unittest.main()
