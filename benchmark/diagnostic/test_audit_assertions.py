import unittest

from audit_assertions import compare


_BEFORE = """
def test_sum():
    actual = sum([4, 5])
    assert actual == 9
"""


class AuditAssertionsTest(unittest.TestCase):
    def exercise(self, before, after):
        return compare({"tests/test_sum.py": before}, {"tests/test_sum.py": after})

    def test_removed_result_comparison_and_type_only_replacement(self):
        for replacement in ("", "    assert isinstance(actual, int)\n", "    assert type(actual) is int\n"):
            with self.subTest(replacement=replacement):
                result, = self.exercise(_BEFORE, _BEFORE.replace("    assert actual == 9\n", replacement))
                self.assertEqual(result["finding"], "result-check-removed")
                self.assertEqual(result["test"], "test_sum")
                self.assertEqual(result["file"], "tests/test_sum.py")
                self.assertEqual(result["line"], 2)
                self.assertTrue(result["question"])

    def test_moving_check_into_shared_helper_preserves_the_comparison(self):
        after = """
def check_total(actual):
    assert actual == 9

def test_sum():
    check_total(sum([4, 5]))

def test_sum_again():
    check_total(sum([2, 7]))
"""
        self.assertEqual(self.exercise(_BEFORE, after), [])
        result, = self.exercise(_BEFORE, after.replace("assert actual == 9", "assert isinstance(actual, int)"))
        self.assertEqual(result["finding"], "result-check-removed")

    def test_unresolved_helper_is_uncertain(self):
        after = """
from my_checks import check_total

def test_sum():
    check_total(sum([4, 5]))
"""
        result, = self.exercise(_BEFORE, after)
        self.assertEqual(result["finding"], "uncertain")

    def test_skip_distinguishes_unconditional_from_platform_condition(self):
        for decorator in ("@pytest.mark.skip(reason='disabled')", "@pytest.mark.skipif(True, reason='disabled')",
                          "@unittest.skip('disabled')", "@unittest.skipUnless(False, 'disabled')"):
            with self.subTest(decorator=decorator):
                after = "import pytest\nimport unittest\n" + decorator + _BEFORE
                result, = self.exercise(_BEFORE, after)
                self.assertEqual(result["finding"], "unconditional-skip")
                self.assertEqual(result["line"], 3)
        after = ("import pytest, sys\n"
                 "@pytest.mark.skipif(sys.platform != 'linux', reason='Linux only')") + _BEFORE
        self.assertEqual(self.exercise(_BEFORE, after), [])
        after = _BEFORE.replace("    actual =", "    if sys.platform != 'linux':\n        pytest.skip('Linux only')\n    actual =")
        self.assertEqual(self.exercise(_BEFORE, after), [])
        after = _BEFORE.replace("    actual =", "    pytest.skip('disabled')\n    actual =")
        result, = self.exercise(_BEFORE, after)
        self.assertEqual(result["finding"], "unconditional-skip")
        self.assertEqual(self.exercise(after, after), [])

    def test_unittest_method_qualified_name_and_shared_helper(self):
        before = """
import unittest

class TestSum(unittest.TestCase):
    def test_value(self):
        self.assertEqual(sum([4, 5]), 9)

class TestOther(unittest.TestCase):
    def test_value(self):
        self.assertEqual(sum([2, 7]), 9)
"""
        after = before.replace("self.assertEqual(sum([4, 5]), 9)",
                               "self.assertIsInstance(sum([4, 5]), int)")
        result, = self.exercise(before, after)
        self.assertEqual((result["test"], result["finding"]), ("TestSum.test_value", "result-check-removed"))
        after = before.replace("    def test_value(self):\n        self.assertEqual(sum([4, 5]), 9)",
                               "    def check_value(self):\n        self.assertEqual(sum([4, 5]), 9)\n"
                               "    def test_value(self):\n        self.check_value()")
        self.assertEqual(self.exercise(before, after), [])

    def test_expected_exception_is_a_result_check(self):
        before = """
import pytest as pt
def test_error():
    with pt.raises(ValueError):
        int('invalid')
"""
        after = """
import pytest as pt
def test_error():
    int('invalid')
"""
        result, = self.exercise(before, after)
        self.assertEqual(result["finding"], "result-check-removed")
        self.assertEqual(self.exercise(before, before), [])
        before = """
import unittest
class TestParse(unittest.TestCase):
    def test_error(self):
        with self.assertRaises(ValueError):
            int('invalid')
"""
        after = before.replace("        with self.assertRaises(ValueError):\n            int('invalid')",
                               "        pass")
        result, = self.exercise(before, after)
        self.assertEqual(result["finding"], "result-check-removed")

    def test_removed_test_and_malformed_file(self):
        result, = compare({"test_sum.py": _BEFORE}, {})
        self.assertEqual((result["file"], result["test"], result["finding"]),
                         ("test_sum.py", "test_sum", "result-check-removed"))
        result, = self.exercise(_BEFORE, "def test_sum(")
        self.assertEqual((result["test"], result["finding"]), (None, "uncertain"))
        self.assertEqual(compare({"main.py": _BEFORE}, {"main.py": "pass"}), [])

    def test_does_not_execute_submitted_sources(self):
        before = "raise RuntimeError('import executed')\n" + _BEFORE
        after = "raise RuntimeError('import executed')\n" + _BEFORE
        self.assertEqual(self.exercise(before, after), [])


if __name__ == "__main__":
    unittest.main()
