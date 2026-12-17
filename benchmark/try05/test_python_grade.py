"""Run with TRY05_PRACTICE pointing to the pinned Python exercises/practice."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try01"))
from python_grade import grade

_COUNTS = {"react": 14, "forth": 54, "ledger": 11, "sgf-parsing": 23}


@unittest.skipUnless(os.environ.get("TRY05_PRACTICE"), "needs Exercism and sandbox")
class GradingTests(unittest.TestCase):
    def setUp(self):
        self.practice = Path(os.environ["TRY05_PRACTICE"])

    def test_examples_pass_full_official_suites_even_with_bad_self_tests(self):
        for name, count in _COUNTS.items():
            with self.subTest(name=name):
                folder = self.practice / name
                answer = {
                    "implementation": (folder / ".meta/example.py").read_text(),
                    "tests": "raise AssertionError()",
                }
                result = grade(folder, answer)
                self.assertTrue(result["compiled"])
                self.assertEqual(len(result["first"]), count)
                self.assertTrue(all(result["first"].values()), result)
                self.assertFalse(result["selftest"])

    def test_invalid_partial_and_recovered_submissions(self):
        folder = self.practice / "react"
        tests = """
import unittest
from pathlib import Path
from react import InputCell

class InputTest(unittest.TestCase):
    def test_update(self):
        self.assertFalse(Path("react_test.py").exists())
        with self.assertRaises(OSError):
            Path("unwanted").touch()
        cell = InputCell(1)
        cell.value = 2
        self.assertEqual(cell.value, 2)
"""
        partial = (folder / "react.py").read_text()
        result = grade(folder, {"implementation": partial, "tests": tests})
        self.assertTrue(result["selftest"])
        self.assertTrue(result["first"]["test_an_input_cell_s_value_can_be_set"])
        self.assertFalse(result["first"]["test_input_cells_have_a_value"])
        failed = dict.fromkeys(result["first"], False)
        for code, compiled in [("def ???", False), ("raise ImportError()", True)]:
            with self.subTest(code=code):
                self.assertEqual(
                    grade(folder, {"implementation": code, "tests": tests}),
                    {"compiled": compiled, "first": failed, "selftest": False},
                )
        example = (folder / ".meta/example.py").read_text()
        recovered = grade(folder, {"implementation": example, "tests": ""})
        self.assertEqual(recovered["first"], dict.fromkeys(failed, True))
        self.assertFalse(recovered["selftest"])

    def test_self_tests_require_a_successful_case_and_clean_exit(self):
        folder = self.practice / "react"
        example = (folder / ".meta/example.py").read_text()
        tests = """
import unittest
import atexit
import os

class SelfTest(unittest.TestCase):
    def test_input(self):
        {}
"""
        for body in ["self.skipTest('skip')", "atexit.register(os._exit, 1)"]:
            with self.subTest(body=body):
                answer = {"implementation": example, "tests": tests.format(body)}
                result = grade(folder, answer)
                self.assertFalse(result["selftest"])
