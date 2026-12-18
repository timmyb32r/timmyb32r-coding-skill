"""Freeze all inputs controlling a holdout run and validate executed checks."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).parent / "try01"))
from benchmark_checkpoint import write_json_exclusive

AXES = ("correctness", "architecture", "readability", "tests")


def prepare_private_directories(repo, *paths):
    checkout = Path(repo).resolve()
    resolved = [Path(path).resolve() for path in paths]
    if any(path.is_relative_to(checkout) for path in resolved):
        raise ValueError("Keep model receipts and Docker fixtures outside the checkout")
    for path in resolved:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        metadata = path.stat()
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise ValueError("Keep model receipt and fixture directories private and owned (mode 0700)")


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def value_digest(value):
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def image_id(image):
    value = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
    ).strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise ValueError("Docker did not return one immutable local image ID")
    return value


def freeze(output, *, fixtures, runner, adapter, model, effort, profiles, image):
    output = Path(output)
    expected = {
        "format": 1,
        "fixtures_sha256": file_digest(fixtures),
        "runner_sha256": file_digest(runner),
        "integrity_sha256": file_digest(__file__),
        "model_adapter_sha256": file_digest(adapter),
        "model": model,
        "effort": effort,
        "profiles": profiles,
        "docker_image_id": image,
    }
    manifest_path = output / "manifest.json"
    if manifest_path.exists():
        if json.loads(manifest_path.read_text()) != expected:
            raise ValueError("Holdout manifest mismatch; choose a fresh run directory")
    else:
        for name in ("receipts", "preflights"):
            records = output / name
            if records.exists() and any(records.iterdir()):
                raise ValueError("Existing receipts lack a holdout manifest")
        write_json_exclusive(manifest_path, expected)
    return value_digest(expected)


def check_rows(rows, expected, *, allow_partial=False):
    if not isinstance(rows, list) or type(expected) is not int or expected < 1:
        raise ValueError("Malformed holdout check result")
    if len(rows) > expected or (not allow_partial and len(rows) != expected):
        raise ValueError("Wrong number of holdout check results")
    for row in rows:
        if not isinstance(row, dict) or type(row.get("pass")) is not bool:
            raise ValueError("Holdout check result must contain a boolean pass")
        fields = set(row)
        if (row["pass"] and "error" in row) or fields - {"pass", "error"} or (
            "error" in row and not isinstance(row["error"], str)
        ):
            raise ValueError("Malformed holdout check fields")
    return rows


def result_list(stdout, expected):
    lines = [line for line in stdout.splitlines() if line.startswith("RESULT=")]
    if len(lines) != 1:
        raise ValueError("Expected exactly one completed holdout result list")
    return check_rows(json.loads(lines[0][len("RESULT=") :]), expected)


def streamed_results(stdout, expected, *, allow_partial=False):
    rows = [
        json.loads(line[len("CHECK=") :])
        for line in stdout.splitlines()
        if line.startswith("CHECK=")
    ]
    return check_rows(rows, expected, allow_partial=allow_partial)


def grade_from_rows(rows, expected):
    check_rows(rows, expected)
    return {
        "checks": rows,
        "passed": sum(row["pass"] for row in rows),
        "total": expected,
    }


def validate_grade(grade, expected):
    if not isinstance(grade, dict) or set(grade) != {"checks", "passed", "total"}:
        raise ValueError("Malformed holdout grade receipt")
    if type(grade["passed"]) is not int or type(grade["total"]) is not int:
        raise ValueError("Holdout result counts must be integers")
    if grade_from_rows(grade["checks"], expected) != grade:
        raise ValueError("Holdout grade disagrees with executed checks")


def validate_judge(judge):
    if not isinstance(judge, dict) or set(judge) != {*AXES, "finding"}:
        raise ValueError("Malformed holdout judge receipt")
    if any(type(judge[axis]) is not int or not 0 <= judge[axis] <= 25 for axis in AXES):
        raise ValueError("Holdout judge score outside 0–25")
    if not isinstance(judge["finding"], str):
        raise ValueError("Malformed holdout judge finding")


def validate_result(record, *, identity, expected, manifest_digest):
    if not isinstance(record, dict) or record.get("manifest_sha256") != manifest_digest:
        raise ValueError("Holdout result does not belong to this manifest")
    if any(record.get(key) != value for key, value in identity.items()):
        raise ValueError("Holdout result identity mismatch")
    validate_grade(record.get("grade"), expected)
    validate_judge(record.get("judge"))
    return record


def candidate_digest(candidate):
    if not isinstance(candidate, dict) or set(candidate) != {
        "code",
        "self_tests",
        "requested_rules",
    }:
        raise ValueError("Malformed holdout candidate receipt")
    if not isinstance(candidate["code"], str) or not isinstance(
        candidate["self_tests"], str
    ):
        raise ValueError("Malformed holdout candidate source")
    if not isinstance(candidate["requested_rules"], list) or any(
        not isinstance(rule, str) for rule in candidate["requested_rules"]
    ):
        raise ValueError("Malformed holdout rule requests")
    return value_digest(candidate)
