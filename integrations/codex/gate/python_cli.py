"""Python modules, script entry points and unittest discovery in the execution image."""
import ast
import re

from .contracts import decode, observation, test_outcome
from .project import python_module

TEST_FILES = "test*.py"
_FIXTURE_PREFIXES = ("setUpClass (", "tearDownClass (", "setUpModule (", "tearDownModule (")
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

_IMPORT_MODULE = """
import importlib
import sys
sys.path.insert(0, "/project")
module = importlib.import_module(sys.argv[1])
if module.__file__ != "/project/" + sys.argv[2]:
    raise ImportError("wrong module origin")
"""

CLIENT_COMMAND = ["python3", "-I", "-B", "-c", """
import runpy
import sys
sys.path.insert(0, "/project")
runpy.run_path("/client/main.py", run_name="__main__")
"""]

_TESTS = """
import contextlib
import json
import os
import sys
import types
import unittest

stream = sys.stdout
project = sys.argv[1:2] == ["--project"]
target = sys.argv[2:] if project else []
if project:
    del sys.argv[1:]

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

def missing_symbol(error):
    if not target:
        return None
    module, filename = target
    if isinstance(error, AttributeError) and isinstance(error.obj, types.ModuleType):
        if error.obj.__name__ == module and getattr(error.obj, "__file__", None) == filename:
            return error.name
    if isinstance(error, ImportError) and error.name == module and error.path == filename:
        prefix = "cannot import name '"
        if str(error).startswith(prefix):
            return str(error)[len(prefix):].partition("'")[0]
    return None

class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.passed = []
        self.started = []
        self.subtests = {}
        self.missing = []
        self.missing_declarations = {}
        self.other_errors = set()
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
        symbol = missing_symbol(err[1])
        if symbol and symbol.isidentifier():
            self.missing_declarations.setdefault(test.id(), set()).add(symbol)
        else:
            self.other_errors.add(test.id())
        emit("error", test)

    def subtest(self, test, outcome):
        self.subtests.setdefault(test.id(), []).append(outcome)
        emit("sub" + outcome, test)

    def addSkip(self, test, reason):
        if isinstance(test, unittest.case._SubTest):
            test = test.test_case
            self.subtest(test, "skip")
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, err):
        # unittest calls addSuccess on the parent only after all subtests finish.
        if err is None:
            self.subtest(test, "pass")
        elif issubclass(err[0], test.failureException):
            self.subtest(test, "fail")
            self.addFailure(test, err)
        else:
            self.subtest(test, "error")
            self.addError(test, err)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())

result = Result()
with contextlib.redirect_stdout(sys.stderr):
    suite = unittest.defaultTestLoader.discover(".")
    suite.run(result)
skipped = list(dict.fromkeys(test.id() for test, _ in result.skipped))
errored = [test.id() for test, _ in result.errors]
print(json.dumps({"passed": result.passed, "skips": len(skipped), "skipped": skipped,
                  "subtests": result.subtests or False,
                  "failed": [test.id() for test, _ in result.failures],
                  "errors": len(errored), "errored": errored,
                  "missing_dependencies": sorted(set(result.missing)),
                  "missing_declarations": {name: sorted(symbols) for name, symbols in result.missing_declarations.items()
                                           if name not in result.other_errors},
                  "started": result.started,
                  "files": result.files,
                  "expected_failures": [test.id() for test, _ in result.expectedFailures],
                  "unexpected_successes": [test.id() for test in result.unexpectedSuccesses],
                  "count": result.testsRun}))
sys.exit(int(not result.wasSuccessful()))
"""


def command(entry):
    return ["python3", "-B", entry]


def build_project(sandbox, entry):
    invocation = ["python3", "-I", "-B", "-c", _IMPORT_MODULE, python_module(entry), entry]
    return _build(sandbox, entry, invocation)


def build(sandbox, entry):
    return _build(sandbox, entry, ["python3", "-I", "-B", "-c", _IMPORT, entry])


def _build(sandbox, entry, import_command):
    checks = [
        ("syntax", ["python3", "-I", "-X", "pycache_prefix=/scratch/pycache",
                    "-m", "compileall", "-q", "-f", "."]),
        ("undefined names", ["python3", "-I", "-B", "-c", _CHECK_NAMES]),
        ("import", import_command),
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


def tests(sandbox, required, *, entry=None, replay=False):
    invocation = ["python3", "-I", "-B", "-c", _TESTS]
    if entry:
        invocation.append("--project")
    if entry and replay:
        invocation += [python_module(entry), "/project/" + entry]
    result = sandbox.execute(invocation)
    status, evidence = test_report(result.stdout, required, returncode=result.returncode, allow_subtests=bool(entry))
    if entry and replay and status == "FAIL":
        missing = evidence.get("missing_declarations", {})
        if missing and not evidence["skipped"] and set(missing) == set(evidence["errors"]):
            failures = set(evidence["failures"]) | set(missing)
            evidence.update(failed=sorted(failures.intersection(required)), failure_count=len(failures))
    if status == "BLOCKED" and result.returncode and not evidence.get("missing_dependencies"):
        evidence["exit"] = result.returncode
    return observation("tests", status, evidence)


def client_evidence(stderr, entry, source):
    """Distinguish a missing name or rejected call in the client from an exception in the project."""
    module = python_module(entry)
    pattern = re.escape(module)
    filename = re.escape("/project/" + entry)
    trace = stderr.decode("utf-8", "replace").rsplit("Traceback (most recent call last):", 1)[-1]
    lines = trace.splitlines()
    if not lines:
        return {}
    diagnostic = lines[-1].partition(". Did you mean")[0]
    frames = re.findall(r'(?m)^  File "([^"]+)", line (\d+)(?:, in |$)', trace)
    # A library may raise on either side of the call. Use the nearest client or project frame.
    caller = next((path for path, _ in reversed(frames)
                   if path == "/client/main.py" or path.startswith("/project/")), None)
    evidence = {"client_call_error": True} if caller == "/client/main.py" else {}
    match = re.fullmatch(
        rf"AttributeError: module '{pattern}' has no attribute '(\w+)'"
        rf"|ImportError: cannot import name '(\w+)' from '{pattern}' \({filename}\)", diagnostic)
    if not match:
        return evidence
    name = match[1] or match[2]
    evidence["missing_symbols"] = [name]
    if not frames or frames[-1][0] != "/client/main.py":
        return evidence
    line = frames[-1][1]
    tree = ast.parse(source)
    bindings = {alias.asname or module for node in tree.body if isinstance(node, ast.Import)
                for alias in node.names if alias.name == module}
    for node in ast.walk(tree):
        if str(getattr(node, "lineno", None)) != line:
            continue
        if (match[2] and isinstance(node, ast.ImportFrom) and not node.level and node.module == module
                and any(alias.name == name for alias in node.names)):
            evidence["absent_symbols"] = [name]
        if (match[1] and isinstance(node, ast.Attribute) and node.attr == name
                and isinstance(node.value, (ast.Name, ast.Attribute)) and ast.unparse(node.value) in bindings):
            evidence["absent_symbols"] = [name]
    return evidence


def _real_tests(names):
    return sorted(name for name in names if not name.startswith("unittest.loader._FailedTest.") and " (" not in name)


def _complete_subtests(report, subtests):
    if not subtests:
        return report.get("subtests", False) is False
    skipped = set(report.get("skipped", []))
    return report.get("subtests") == subtests and all(name in skipped for name, events in subtests.items()
                                                     if "skip" in events)


def test_report(raw, required, *, returncode=None, allow_subtests=True):
    observed = set()
    starts = []
    subtests = {}
    failures = []
    errors_seen = []
    report = None
    invalid = False
    next_subtest_outcome = None
    for line in raw.splitlines():
        try:
            event = decode(line)
            if not isinstance(event, dict):
                raise ValueError("unexpected test event")
            invalid |= report is not None
            if next_subtest_outcome is not None:
                invalid |= event != next_subtest_outcome
                next_subtest_outcome = None
            if "passed" in event:
                if report is None:
                    report = event
                continue
            (action, name), = event.items()
            if not isinstance(name, str) or not name:
                raise ValueError("invalid test event")
            observed.add(name)
            if action == "start":
                starts.append(name)
            elif action in ("fail", "error"):
                (failures if action == "fail" else errors_seen).append(name)
                if not (action == "error" and name.startswith(_FIXTURE_PREFIXES)):
                    invalid |= not starts or name != starts[-1]
            elif action in ("subpass", "subfail", "suberror", "subskip"):
                outcome = action.removeprefix("sub")
                subtests.setdefault(name, []).append(outcome)
                invalid |= not starts or name != starts[-1]
                if outcome in ("fail", "error"):
                    next_subtest_outcome = {outcome: name}
            else:
                raise ValueError("invalid test event")
        except (ValueError, KeyError, TypeError, RecursionError):
            invalid = True
    failure_names = {name for name, outcomes in subtests.items() if "fail" in outcomes}
    error_names = {name for name, outcomes in subtests.items() if "error" in outcomes}
    skipped_names = {name for name, outcomes in subtests.items() if "skip" in outcomes}
    partial = {"observed_tests": _real_tests(observed), "failures": sorted(failure_names.union(failures)),
               "errors": sorted(error_names.union(errors_seen)), "skipped": sorted(skipped_names)}
    if report is None:
        return "BLOCKED", {**partial, "reason": "invalid or interrupted unittest report", "incomplete_test_run": True}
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
        started = report.get("started")
        groups = (passed, failed, skipped, errored, expected, unexpected, missing)
        if not all(isinstance(group, list) and all(isinstance(name, str) and name for name in group)
                   for group in groups):
            raise ValueError("invalid test groups")
        for group in (*groups, started):
            if isinstance(group, list):
                observed.update(name for name in group if isinstance(name, str) and name)
        real = _real_tests(observed)
        partial.update(observed_tests=real, failures=sorted(failure_names.union(failures, failed)),
                       errors=sorted(error_names.union(errors_seen, errored)),
                       skipped=sorted(skipped_names.union(skipped)), expected_failures=sorted(expected),
                       unexpected_successes=sorted(unexpected))
        if len(real) != len(observed):
            partial["discovery_errors"] = sorted(observed.difference(real))
            files = report.get("files", {})
            if all(name in files and isinstance(files[name], str) for name in real):
                partial["observed_files"] = sorted({files[name] for name in real})
        if missing:
            partial["missing_dependencies"] = sorted(missing)
        completed = passed + expected + unexpected
        other_tests = set(failed) | set(errored) | set(skipped)
        fixture_outcomes = {name for name in skipped + errored if name.startswith(_FIXTURE_PREFIXES)}
        test_names = set(completed) | (other_tests - fixture_outcomes)
        if (invalid or started != starts or set(starts) != test_names
                or len(starts) != len(test_names) or len(skipped) != len(set(skipped))
                or len(completed) != len(set(completed)) or other_tests.intersection(completed)
                or failures != failed or errors_seen != errored
                or not _complete_subtests(report, subtests)
                or type(errors) is not int or errors != len(errored)
                or type(skips) is not int or skips != len(skipped)
                or type(report.get("count")) is not int or report["count"] != len(starts)):
            return "BLOCKED", {**partial, "reason": "skipped, repeated or incomplete tests",
                               "incomplete_test_run": True}
        unsuccessful = bool(failed or errored or unexpected)
        if returncode is not None and returncode != int(unsuccessful):
            return "BLOCKED", {**partial, "reason": "inconsistent unittest exit", "incomplete_test_run": True}
        if missing:
            return "BLOCKED", {**partial, "reason": "Python dependency unavailable"}
        if expected or unexpected or fixture_outcomes or (subtests and not allow_subtests):
            if unsuccessful:
                return "FAIL", {**partial, "reason": "unittest discovery or execution failed"}
            return "BLOCKED", {**partial, "reason": "skipped, repeated or incomplete tests",
                               "incomplete_test_run": True}
    except (ValueError, KeyError, TypeError, RecursionError):
        return "BLOCKED", {**partial, "reason": "invalid unittest report", "incomplete_test_run": True}
    status, evidence = test_outcome(passed, set(failed), skipped, set(errored), required)
    if subtests:
        evidence["subtests"] = subtests
    declared = report.get("missing_declarations")
    if declared:
        if (not isinstance(declared, dict) or not declared.keys() <= set(errored)
                or not all(isinstance(value, list) and value
                           and all(isinstance(symbol, str) and symbol.isidentifier() for symbol in value)
                           for value in declared.values())):
            return "BLOCKED", {**partial, "reason": "invalid missing declaration report", "incomplete_test_run": True}
        evidence["missing_declarations"] = declared
    return status, evidence
