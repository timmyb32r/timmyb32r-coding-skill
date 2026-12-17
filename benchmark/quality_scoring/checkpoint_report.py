"""Read a combined pytest JUnit report using frozen checkpoint and case IDs."""

import xml.etree.ElementTree as ET
from pathlib import PureWindowsPath


def _path(file):
    return file.replace("\\", "/").removeprefix("./")


def _checkpoint(file, checkpoints):
    normalized = _path(file)
    if normalized in checkpoints:
        return normalized
    # Older pytest reports can include an absolute checkout prefix.
    if not (normalized.startswith("/") or PureWindowsPath(normalized).is_absolute()):
        raise ValueError(f"Unknown checkpoint file: {file}")
    matches = [
        candidate
        for candidate in checkpoints
        if normalized.endswith("/" + candidate)
    ]
    if not matches:
        raise ValueError(f"Unknown checkpoint file: {file}")
    if len(matches) != 1:
        raise ValueError(f"Ambiguous checkpoint file: {file}")
    return matches[0]


def outcomes(report_path, checkpoints):
    """Match the JUnit file and name to each expected case exactly once.

    Pytest must export file attributes with `-o junit_family=xunit1`.
    The manifest maps each test file to its exact, nonempty set of case names.
    """
    if not checkpoints or any(not cases for cases in checkpoints.values()):
        raise ValueError("Missing checkpoint cases")
    normalized = {_path(file): file for file in checkpoints}
    if "" in normalized or len(normalized) != len(checkpoints):
        raise ValueError("Missing or repeated checkpoint path")
    expected = {(file, case) for file, cases in checkpoints.items() for case in cases}
    results = {}
    for case in ET.parse(report_path).getroot().iter("testcase"):
        file = _checkpoint(case.get("file", ""), normalized)
        key = (normalized[file], case.get("name"))
        if key not in expected or key in results:
            raise ValueError(f"Unexpected or duplicate checkpoint case: {key}")
        if case.find("error") is not None or case.find("skipped") is not None:
            raise ValueError(f"Checkpoint case did not run: {key}")
        results[key] = case.find("failure") is None
    if results.keys() != expected:
        raise ValueError(f"Missing checkpoint cases: {sorted(expected - results.keys())}")
    return results
