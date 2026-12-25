"""G01, G03, G05 and G06 on a Python CLI with unittest discovery."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gate import python_cli, runner

IMAGE = os.environ.get("TIMMY_GATE_PYTHON_IMAGE")
PROFILE = {
    "language": "python",
    "entry": "report.py",
    "image": IMAGE,
    "required_tests": ["test_report.Export.test_default"],
}
CASE = {
    "case": "rare",
    "args": ["rare"],
    "expect": {"exit": 0, "stdout": {"op": "exact", "value": "7\n"}},
}


class ReportTests(unittest.TestCase):
    def test_missing_dependency_is_blocked_with_named_failures_preserved(self):
        import subprocess
        import sys
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as directory:
            def invoke(command):
                return subprocess.run([sys.executable, *command[1:]], cwd=directory, capture_output=True, timeout=5)

            sandbox = SimpleNamespace(execute=invoke)
            path = Path(directory) / "test_extra.py"
            for source in (
                    "import unavailable_dependency",
                    "import unittest\nclass Test(unittest.TestCase):\n"
                    "    def test_missing(self): import unavailable_dependency",
                    "import unittest\nclass Test(unittest.TestCase):\n"
                    "    def test_missing(self):\n"
                    "        try: import unavailable_dependency\n"
                    "        except ImportError: raise RuntimeError from None\n"
                    "    def test_bad(self): self.fail()"):
                with self.subTest(source=source):
                    path.write_text(source)
                    result = python_cli.tests(sandbox, [])
                    self.assertEqual(result["status"], "BLOCKED")
                    proof = result["evidence"]
                    self.assertEqual(proof["reason"], "Python dependency unavailable")
                    self.assertEqual(len(proof["missing_dependencies"]), 1)
                    self.assertEqual(proof["failures"], ["test_extra.Test.test_bad"] if "test_bad" in source else [])

    def test_passed_includes_all_modules(self):
        raw = b'{"passed":["test_report.Export.test_default","test_other.Export.test_default"],' \
              b'"count":2,"errors":0,"failed":[],"skips":0}'
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "PASS")
        self.assertEqual(evidence["passed"], ["test_other.Export.test_default", "test_report.Export.test_default"])
        self.assertEqual(evidence["discovered"], evidence["passed"])

    def test_skip_preserves_successes_only_for_complete_report(self):
        raw = (b'{"passed":["test_report.Export.test_default"],'
               b'"failed":[],"count":2,"errors":0,"skips":1,"skipped":["test_report.Export.test_yaml"]}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(evidence["passed"], PROFILE["required_tests"])
        self.assertEqual(evidence["discovered"], ["test_report.Export.test_default", "test_report.Export.test_yaml"])
        status, evidence = python_cli.test_report(raw.replace(b'"count":2', b'"count":3'), PROFILE["required_tests"])
        self.assertEqual(status, "BLOCKED")
        self.assertNotIn("passed", evidence)
        self.assertNotIn("discovered", evidence)

    def test_failed_report_keeps_passing_tests(self):
        raw = (b'{"passed":["test_report.Export.test_default"],'
               b'"failed":["test_report.Export.test_yaml"],"count":2,"errors":0,"skips":0}')
        status, evidence = python_cli.test_report(raw, ["test_report.Export.test_yaml"])
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["failed"], ["test_report.Export.test_yaml"])
        self.assertEqual(evidence["passed"], ["test_report.Export.test_default"])
        self.assertEqual(evidence["discovered"], ["test_report.Export.test_default", "test_report.Export.test_yaml"])

    def test_incomplete_report_is_blocked(self):
        for raw in (b"", b"PASS", b"Ran 1 test\nOK", b"{}", b'{"passed":[],"skips":0}'):
            with self.subTest(raw=raw):
                self.assertEqual(python_cli.test_report(raw, [])[0], "BLOCKED")

    def test_execution_error_keeps_successes_but_is_not_an_assertion_failure(self):
        raw = (b'{"passed":["test_report.Export.test_default"],'
               b'"failed":[],"count":2,"errors":1,"errored":["test_extra.Example.test_error"],"skips":0}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["passed"], PROFILE["required_tests"])
        self.assertNotIn("failed", evidence)
        self.assertEqual(evidence["errors"], ["test_extra.Example.test_error"])
        self.assertEqual(evidence["discovered"], ["test_extra.Example.test_error", *PROFILE["required_tests"]])
        self.assertEqual(python_cli.test_report(raw.replace(b'"errors":1', b'"errors":2'), [])[0], "BLOCKED")

    def test_subtest_report_is_incomplete(self):
        raw = (b'{"passed":["test_report.Export.test_default"],'
               b'"failed":[],"count":1,"errors":0,"skips":0,"subtests":true}')
        status, evidence = python_cli.test_report(raw, PROFILE["required_tests"])
        self.assertEqual(status, "BLOCKED")
        self.assertNotIn("discovered", evidence)


@unittest.skipUnless(IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
class PythonIntegrationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.tree = Path(workspace.name) / "project"
        self.tree.mkdir()
        self.source = self.tree / "report.py"
        self.test = self.tree / "test_report.py"
        self.test.write_text("""
import unittest
import report
class Export(unittest.TestCase):
    def test_default(self):
        self.assertEqual(report.export("default"), 7)
""")

    def check(self, *statuses):
        results = runner.run(self.tree, PROFILE, [CASE])
        self.assertEqual([r["id"] for r in results], ["build", "tests", "rare"])
        self.assertEqual([r["status"] for r in results], list(statuses), results)
        return {r["id"]: r["evidence"] for r in results}

    def test_expected_exit_two_accepts_diagnostics_that_look_like_errors(self):
        case = dict(CASE, expect={"exit": 2, "stdout": {"op": "empty"}})
        for label in ("NameError", "ModuleNotFoundError"):
            with self.subTest(label=label):
                self.source.write_text(
                    "import sys\nif __name__ == '__main__':\n"
                    f"    print('{label}: unsupported format', file=sys.stderr)\n"
                    "    raise SystemExit(2)\n")
                result = runner.run(self.tree, PROFILE, [case])[-1]
                self.assertEqual(result["status"], "PASS", result)

    def test_exit_one_is_only_accepted_without_an_exception(self):
        case = dict(CASE, expect={"exit": 1, "stdout": {"op": "empty"}})
        for statement, expected in (("raise SystemExit(1)", "PASS"), ("missing_name()", "FAIL")):
            with self.subTest(statement=statement):
                self.source.write_text(f"if __name__ == '__main__':\n    {statement}\n")
                result = runner.run(self.tree, PROFILE, [case])[-1]
                self.assertEqual(result["status"], expected, result)
                if expected == "FAIL":
                    self.assertEqual(result["evidence"]["observed"]["error"], "NameError")

    def test_expected_failure_and_unexpected_success_are_observed(self):
        self.source.write_text("def export(mode): return 7\nprint(7)\n")
        for statement, status in (("self.fail()", "BLOCKED"), ("pass", "FAIL")):
            with self.subTest(statement=statement):
                (self.tree / "test_extra.py").write_text(f"""
import unittest
class Example(unittest.TestCase):
    @unittest.expectedFailure
    def test_extra(self):
        {statement}
""")
                evidence = self.check("PASS", status, "PASS")["tests"]
                self.assertIn("test_extra.Example.test_extra", evidence["observed_tests"])

    def test_missing_import_then_dynamic_call(self):
        code = """
import sys
def export(mode):
    if mode == "rare":
        return getattr(math, "floor")(7.1)
    return 7
if __name__ == "__main__":
    print(export(sys.argv[1]))
"""
        self.source.write_text(code)
        evidence = self.check("PASS", "PASS", "FAIL")
        self.assertEqual(evidence["rare"]["observed"]["error"], "NameError")
        self.source.write_text("import math\n" + code)
        self.check("PASS", "PASS", "PASS")

    def test_regression_must_fail_on_baseline(self):
        baseline = self.tree.parent / "baseline"
        baseline.mkdir()
        (baseline / "report.py").write_text("def export(mode): return 9\n")
        self.source.write_text("def export(mode): return 7\n")
        name = PROFILE["required_tests"][0]
        for body, expected in (
            ("self.assertEqual(report.export('default'), 7)", "PASS"),
            ("pass", "BLOCKED"),
            ("report.new_api()", "BLOCKED"),
        ):
            with self.subTest(body=body):
                self.test.write_text("import unittest, report\nclass Export(unittest.TestCase):\n"
                                     f"    def test_default(self): {body}\n")
                if "new_api" in body:
                    self.source.write_text("def new_api(): pass\n")
                result = runner.run(self.tree, PROFILE, [], baseline=baseline, regressions=[name])
                self.assertEqual(result[1]["status"], expected, result)

    def test_syntax_import_and_entry_failure(self):
        for source in ("def broken(:", "raise RuntimeError('private')"):
            with self.subTest(source=source):
                self.source.write_text(source)
                evidence = self.check("FAIL", "FAIL", "BLOCKED")
                self.assertEqual(evidence["rare"]["blocked_by"], "build")
                self.assertNotIn("private", str(evidence))

    def test_no_tests_skip_and_early_exit(self):
        self.source.write_text("print(7)\n")
        for source in (
            'print("PASS")',
            'import os\nos._exit(0)',
            'import unittest\nclass Export(unittest.TestCase):\n'
            '    def test_default(self): self.skipTest("disabled")',
            'import unittest\nclass Export(unittest.TestCase):\n'
            '    def test_default(self):\n        with self.subTest(value=1): pass',
        ):
            with self.subTest(source=source):
                self.test.write_text(source)
                evidence = self.check("PASS", "BLOCKED", "PASS")["tests"]
                if "skipTest" in source:
                    self.assertEqual(evidence["discovered"], PROFILE["required_tests"])
                else:
                    self.assertNotIn("discovered", evidence)

    def test_exception_and_skip_preserve_all_names(self):
        self.source.write_text("def export(mode): return 7\nprint(7)\n")
        (self.tree / "test_extra.py").write_text("""
import unittest
class Example(unittest.TestCase):
    def test_error(self):
        raise RuntimeError
    def test_skip(self):
        self.skipTest("disabled")
    def test_failure(self):
        self.fail()
""")
        evidence = self.check("PASS", "FAIL", "PASS")["tests"]
        self.assertEqual(evidence["errors"], ["test_extra.Example.test_error"])
        self.assertEqual(evidence["skipped"], ["test_extra.Example.test_skip"])
        self.assertEqual(evidence["failures"], ["test_extra.Example.test_failure"])
        self.assertEqual(evidence["discovered"], [
            "test_extra.Example.test_error", "test_extra.Example.test_failure",
            "test_extra.Example.test_skip", *PROFILE["required_tests"],
        ])

    def test_timeout_and_recovery(self):
        self.source.write_text("""
import time
def export(mode):
    return 7
if __name__ == "__main__":
    time.sleep(10)
""")
        with patch.object(runner, "_TIMEOUT_SECONDS", 2):
            evidence = self.check("PASS", "PASS", "BLOCKED")
        self.assertIn("timeout", evidence["rare"]["reason"])
        self.source.write_text("def export(mode): return 7\nprint(7)\n")
        self.check("PASS", "PASS", "PASS")

    def test_unavailable_image(self):
        results = runner.run(self.tree, {**PROFILE, "image": "sha256:" + "0" * 64}, [CASE])
        self.assertEqual([item["status"] for item in results], ["BLOCKED"] * 3)


if __name__ == "__main__":
    unittest.main()
