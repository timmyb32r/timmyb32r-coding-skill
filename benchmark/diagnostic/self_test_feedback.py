"""Run only explicitly submitted Python tests in the public offline sandbox."""

from pathlib import PurePosixPath

import public_witness


# This script is executed by the existing isolated witness driver. Its only
# inputs are the submitted test paths and the separately staged public workspace.
_SCRIPT = r'''
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

with tempfile.TemporaryDirectory(prefix="candidate-self-tests-") as directory:
    report = Path(directory) / "tests.xml"
    log = Path(directory) / "tests.log"
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="")
    command = [sys.executable, "-B", "-m", "pytest", "-q",
               "-p", "no:cacheprovider", "-c", "/dev/null", "--rootdir=.",
               "--confcutdir=.", "--junitxml", str(report), "--", *test_files]
    with log.open("wb") as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT,
                                env=env, timeout=22)
    if not report.is_file() or report.stat().st_size > 2_000_000:
        raise RuntimeError("Self-tests produced no bounded test report")
    root = ET.parse(report).getroot()
    cases = list(root.iter("testcase"))
    failures = [case for case in cases if case.find("failure") is not None]
    errors = [case for case in cases if case.find("error") is not None]
    ran = [case for case in cases if case.find("skipped") is None
           and case.find("error") is None]
    if result.returncode == 1 and failures:
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 750))
            excerpt = stream.read().decode("utf-8", errors="replace")
        check(False, "submitted tests pass", f"{len(failures)} failures: {excerpt}")
    if result.returncode != 0 or errors:
        raise RuntimeError(f"Self-test run inconclusive (exit {result.returncode}, "
                           f"{len(errors)} collection/setup errors)")
    if not ran:
        raise RuntimeError("No submitted tests executed successfully")
    check(True, "submitted tests pass", f"{len(ran)} tests passed")
'''


def submitted_tests(files):
    """Select test paths from the author receipt, never from mounted assets."""
    paths = []
    for name in sorted(files):
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or path.suffix != ".py":
            continue
        if path.name.startswith("test_") or path.name.endswith("_test.py"):
            paths.append(path.as_posix())
    return paths


def witness(test_files):
    return {
        "id": "candidate-self-tests",
        "description": "Run explicitly submitted Python self-tests",
        "code": f"test_files = {test_files!r}\n" + _SCRIPT,
    }


def evaluate(files, context):
    """Return actual self-test evidence; failures are not independent oracles."""
    test_files = submitted_tests(files)
    if not test_files:
        return {"status": "missing", "evidence": "No submitted Python self-tests",
                "test_files": []}
    result, = public_witness.evaluate(files, context, [witness(test_files)])
    return {**result, "test_files": test_files}
