"""Regression tests for isolated, bounded author self-test observations."""

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import public_witness_driver
import self_test_feedback


class SelfTestFeedbackTest(unittest.TestCase):
    def test_selects_only_submitted_python_test_paths(self):
        files = {"main.py": "", "test_one.py": "", "tests/two_test.py": "",
                 "tests/readme.md": "", "../test_escape.py": "", "/test_absolute.py": ""}
        self.assertEqual(self_test_feedback.submitted_tests(files),
                         ["test_one.py", "tests/two_test.py"])

    def test_missing_does_not_run_sandbox(self):
        with patch("public_witness.evaluate") as execute:
            self.assertEqual(self_test_feedback.evaluate({"main.py": ""}, {})["status"], "missing")
        execute.assert_not_called()

    def test_only_submitted_test_paths_enter_witness(self):
        files = {"test_one.py": "pass"}
        context = {"assets": {"test_unrelated.py": "assert False"}}
        with patch("public_witness.evaluate", return_value=[
            {"id": "candidate-self-tests", "status": "ok", "evidence": "pass"}
        ]) as execute:
            result = self_test_feedback.evaluate(files, context)
        self.assertEqual(result["test_files"], ["test_one.py"])
        actual_files, actual_context, witnesses = execute.call_args.args
        self.assertEqual(actual_files, files)
        self.assertEqual(actual_context, context)
        self.assertIn("test_files = ['test_one.py']", witnesses[0]["code"])
        self.assertNotIn("test_unrelated.py", witnesses[0]["code"])

    def exercise(self, source, expected):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "test_submitted.py").write_text(source)
            (workspace / "test_unsubmitted.py").write_text("def test_other(): assert False\n")
            code = self_test_feedback.witness(["test_submitted.py"])["code"]
            result = public_witness_driver.run_witness(workspace, code)
        self.assertEqual(result["status"], expected, result)
        return result

    @unittest.skipUnless(importlib.util.find_spec("pytest"), "local pytest unavailable")
    def test_actual_pass_and_failure(self):
        self.exercise("def test_pass(): assert 2 + 3 == 5\n", "ok")
        failure = self.exercise("def test_fail(): assert 2 + 3 == 6\n", "caught")
        self.assertIn("1 failures", failure["evidence"])

    @unittest.skipUnless(importlib.util.find_spec("pytest"), "local pytest unavailable")
    def test_no_tests_skips_and_collection_error_are_inconclusive(self):
        self.exercise("value = 1\n", "inconclusive")
        self.exercise("""import pytest
@pytest.mark.skip
def test_skip(): pass
""", "inconclusive")
        self.exercise("import module_that_does_not_exist\ndef test_error(): pass\n", "inconclusive")


if __name__ == "__main__":
    unittest.main()
