"""Python script entry points and unittest discovery in the execution image."""
from .contracts import decode, observation, test_outcome

TEST_FILES = "test*.py"
_CHECK_NAMES = """
import os
import shutil
import sys
if shutil.which("ruff"):
    os.execvp("ruff", ["ruff", "check", "--isolated", "--select", "F821,F822,F823", "."])
if shutil.which("pyflakes"):
    os.execvp("pyflakes", ["pyflakes", "."])
sys.exit(3)
"""

_IMPORT = """
import runpy
import sys
sys.path.insert(0, "/project")
runpy.run_path(sys.argv[1], run_name="gate_import")
"""

_TESTS = """
import contextlib
import json
import os
import sys
import unittest

stream = sys.stdout

def emit(event, test):
    print(json.dumps({event: test.id()}), file=stream, flush=True)

def missing_dependency(error):
    pending = [error]
    seen = set()
    while pending:
        cause = pending.pop()
        if cause is None or id(cause) in seen:
            continue
        seen.add(id(cause))
        if isinstance(cause, ModuleNotFoundError):
            return True
        # unittest wraps discovery errors in ImportError with the original traceback as text.
        if isinstance(cause, ImportError) and "\\nModuleNotFoundError:" in str(cause):
            return True
        pending.extend((cause.__cause__, cause.__context__))
    return False

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = []
        self.started = []
        self.subtests = False
        self.missing = []
        self.files = {}

    def startTest(self, test):
        super().startTest(test)
        self.started.append(test.id())
        module = sys.modules.get(type(test).__module__)
        filename = getattr(module, "__file__", None)
        if filename:
            self.files[test.id()] = os.path.relpath(filename)
        emit("start", test)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        emit("fail", test)

    def addError(self, test, err):
        super().addError(test, err)
        if missing_dependency(err[1]):
            self.missing.append(test.id())
        emit("error", test)

    def addSubTest(self, test, subtest, err):
        self.subtests = True
        super().addSubTest(test, subtest, err)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())

result = Result()
with contextlib.redirect_stdout(sys.stderr):
    suite = unittest.defaultTestLoader.discover(".")
    suite.run(result)
print(json.dumps({"passed": result.passed, "skips": len(result.skipped),
                  "skipped": [test.id() for test, _ in result.skipped],
                  "subtests": result.subtests,
                  "failed": [test.id() for test, _ in result.failures],
                  "errors": len(result.errors),
                  "errored": [test.id() for test, _ in result.errors],
                  "missing_dependencies": result.missing,
                  "started": result.started,
                  "files": result.files,
                  "expected_failures": [test.id() for test, _ in result.expectedFailures],
                  "unexpected_successes": [test.id() for test in result.unexpectedSuccesses],
                  "count": result.testsRun}))
sys.exit(int(not result.wasSuccessful()))
"""


def command(entry):
    return ["python3", "-B", entry]


def build(sandbox, entry):
    checks = [
        ("syntax", ["python3", "-I", "-X", "pycache_prefix=/scratch/pycache",
                    "-m", "compileall", "-q", "-f", "."]),
        ("undefined names", ["python3", "-I", "-B", "-c", _CHECK_NAMES]),
        ("import", ["python3", "-I", "-B", "-c", _IMPORT, entry]),
    ]
    completed = {}
    for step, invocation in checks:
        result = sandbox.execute(invocation)
        if step == "undefined names" and result.returncode == 3:
            completed[step] = "no static checker installed"
            continue
        if result.returncode:
            status = "BLOCKED" if b"ModuleNotFoundError:" in result.stderr else "FAIL"
            return observation("build", status, {
                "reason": f"Python {step} failed", "entry": entry, "exit": result.returncode,
            })
        completed[step] = "passed"
    return observation("build", "PASS", {"entry": entry, "checks": completed})


def tests(sandbox, required):
    result = sandbox.execute(["python3", "-I", "-B", "-c", _TESTS])
    status, evidence = test_report(result.stdout, required)
    if status == "BLOCKED" and evidence.get("missing_dependencies"):
        return observation("tests", status, evidence)
    if result.returncode and status != "FAIL":
        return observation("tests", "FAIL", {
            **evidence, "reason": "unittest discovery or execution failed", "exit": result.returncode,
        })
    if status == "FAIL" and result.returncode != 1:
        return observation("tests", "BLOCKED", {**evidence, "reason": "inconsistent unittest exit"})
    return observation("tests", status, evidence)


def _real_tests(names):
    return sorted(name for name in names if not name.startswith("unittest.loader._FailedTest.") and " (" not in name)


def test_report(raw, required):
    observed = set()
    failures = set()
    errors_seen = set()
    report = None
    invalid = False
    for line in raw.splitlines():
        try:
            event = decode(line)
            if report is not None or not isinstance(event, dict):
                raise ValueError("unexpected test event")
            if "passed" in event:
                report = event
                continue
            (action, name), = event.items()
            if action not in ("start", "fail", "error") or not isinstance(name, str) or not name:
                raise ValueError("invalid test event")
            observed.add(name)
            if action == "fail":
                failures.add(name)
            if action == "error":
                errors_seen.add(name)
        except (ValueError, KeyError, TypeError, RecursionError):
            invalid = True
    if invalid or report is None:
        return "BLOCKED", {"reason": "invalid or interrupted unittest report", "incomplete_test_run": True,
                           "observed_tests": sorted(observed), "failures": sorted(failures), "errors": sorted(errors_seen)}
    try:
        passed = report["passed"]
        failed = report["failed"]
        errors = report["errors"]
        skips = report["skips"]
        skipped = report.get("skipped", [])
        errored = report.get("errored", [])
        missing = report.get("missing_dependencies", [])
        expected = report.get("expected_failures", [])
        unexpected = report.get("unexpected_successes", [])
        names = passed + failed + skipped + errored
        started = report.get("started", names)
        groups = (passed, failed, skipped, errored, started, expected, unexpected, missing)
        if not all(isinstance(group, list) for group in groups):
            raise ValueError("invalid test groups")
        observed.update(name for group in groups for name in group
                        if isinstance(name, str) and name and " (" not in name)
        real = _real_tests(observed)
        partial = {"observed_tests": real, "failures": sorted(failed), "errors": sorted(errored),
                   "skipped": sorted(skipped), "expected_failures": sorted(expected),
                   "unexpected_successes": sorted(unexpected)}
        if len(real) != len(observed):
            partial["discovery_errors"] = sorted(observed.difference(real))
            files = report.get("files", {})
            if all(name in files and isinstance(files[name], str) for name in real):
                partial["observed_files"] = sorted({files[name] for name in real})
        if missing:
            return "BLOCKED", {**partial, "reason": "Python dependency unavailable",
                               "missing_dependencies": sorted(missing)}
        if (expected or unexpected or len(observed) != len(names)
                or not failures.issubset(failed) or not errors_seen.issubset(errored)
                or not all(isinstance(name, str) and name in observed for name in started + names)
                or sorted(started) != sorted(names)
                or report.get("subtests", False) is not False
                or type(errors) is not int or errors != len(errored)
                or type(skips) is not int or skips != len(skipped)
                or type(report.get("count")) is not int or report["count"] != len(names)):
            return "BLOCKED", {**partial, "reason": "skipped, repeated or incomplete tests",
                               "incomplete_test_run": True}
    except (ValueError, KeyError, TypeError, RecursionError):
        return "BLOCKED", {"reason": "invalid unittest report", "incomplete_test_run": True,
                           "observed_tests": sorted(observed), "failures": sorted(failures), "errors": sorted(errors_seen)}
    return test_outcome(passed, failed, skipped, errored, required)
