"""Execute and reproduce method-specific checks in the existing offline sandbox."""

from collections import Counter
import json
from pathlib import Path
import subprocess
import time
import uuid

from diagnostic import read, record
import gate
import slop
import witness_methods_bank as bank

_DRIVER = Path(__file__).with_name("witness_methods_driver.py")
SCENARIO = Path(__file__).with_name("witness_methods_scenario.py")
_STATUSES = {"passed", "semantic", "execution", "inconclusive", "timeout"}


def _execute(payload, context, code):
    container = f"timmy-method-{uuid.uuid4().hex}"
    command = [
        *slop.sandbox_flags(container, extra_env=sorted(context.get("env", {}).items())),
        context["image"], "sh", "-c", slop.container_prepare() + 'exec "$@"', "sh",
        slop.ENTRY_INTERPRETER, "-I", "-B", "-c", _DRIVER.read_text(encoding="utf-8"),
        str(slop.SCRATCH / slop.SUBMISSION_DIR), code, SCENARIO.read_text(encoding="utf-8"),
    ]
    try:
        with payload.open("rb") as stream:
            result = subprocess.run(command, stdin=stream, capture_output=True,
                                    text=True, errors="replace", timeout=75)
        if result.returncode:
            raise RuntimeError(f"Scenario container exited with {result.returncode}")
        verdict = json.loads(result.stdout)
        if (not isinstance(verdict, dict) or verdict.get("status") not in _STATUSES
                or not isinstance(verdict.get("observations"), list)
                or not isinstance(verdict.get("evidence"), str)):
            raise RuntimeError("Invalid scenario container verdict")
        return verdict
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise RuntimeError("Scenario container failed") from error
    finally:
        try:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


def execute_once(files, context, witness):
    started = time.monotonic()
    code = witness["code"]
    if not isinstance(code, str) or not code.strip() or len(code) > 8000:
        raise ValueError("Scenario must be a nonempty Python script within its size budget")
    try:
        payload, directory = gate._prepare_payload(files, context.get("assets"),
                                                  context.get("asset_roots"))
    except slop.InvalidSubmission:
        verdict = {"status": "inconclusive", "observations": [],
                   "evidence": "Could not stage public workspace"}
    except OSError as error:
        raise RuntimeError("Could not stage scenario workspace") from error
    else:
        with directory:
            verdict = _execute(payload, context, code)
    return {**verdict, "seconds": time.monotonic() - started}


def comparison_steps(result):
    return [[item["step"], item["label"]] for item in result["observations"] if item["kind"] == "comparison"]


def screen_reference(folder, result, files, context):
    """Admit only repeatable checks that exercise the claimed comparison."""
    entry = _reference_receipt(folder, result, files, context)
    if entry["status"] != "ready":
        return entry
    # Keep only step IDs and labels with the executable witness. Reference
    # values and implementation details must stay out of public feedback.
    checks = comparison_steps(entry["references"][0])
    return {**entry, "witness": {**entry["witness"], "reference_checks": checks}}


def _reference_receipt(folder, result, files, context):
    path = folder / "reference.json"
    if path.exists():
        cached = read(path)
        if (cached["prompt_sha256"] != result["prompt_sha256"]
                or cached.get("witness") != result.get("witness")):
            raise ValueError("Reference check differs from saved generation")
        return cached
    if result["status"] != "ready":
        return record(path, result)
    witness = result["witness"]
    attempts = [execute_once(files, context, witness) for _ in range(2)]
    try:
        for attempt in attempts:
            bank.validate_trace(result["method"], witness, attempt)
        if not bank.same_json_value(attempts[0]["observations"], attempts[1]["observations"]):
            raise ValueError("Reference observations differed")
    except ValueError as error:
        result = {**result, "status": "rejected", "reason": str(error)}
    return record(path, {**result, "references": attempts})


def _failure_signature(result):
    failures = [entry for entry in result["observations"] if entry.get("matched") is False]
    operations = [entry for entry in result["observations"] if entry["kind"] == "operation"]
    return [result["status"], operations, failures]


def evaluate(files, context, witness):
    """Repeat failures in clean containers; never treat unstable evidence as feedback."""
    first = execute_once(files, context, witness)
    attempts = [first]
    verdict = first
    if first["status"] in {"semantic", "execution"}:
        second = execute_once(files, context, witness)
        attempts.append(second)
        if not bank.same_json_value(_failure_signature(first), _failure_signature(second)):
            verdict = {**first, "status": "unstable", "evidence": "Failure did not reproduce"}
    return {**verdict, "seconds": sum(attempt["seconds"] for attempt in attempts),
            "attempts": attempts}


def run_cell(files, context, entry):
    """Keep the full trace private. Only reproduced failures can reach the author."""
    if entry["status"] != "ready":
        return {"status": entry["status"], "signals": [], "stable": False, "seconds": 0}
    witness = entry["witness"]
    result = evaluate(files, context, witness)
    if result["status"] == "passed":
        try:
            bank.validate_trace(witness["id"], witness, result)
            required = Counter(map(tuple, witness.get("reference_checks", ())))
            reached = Counter(map(tuple, comparison_steps(result)))
            if required - reached:
                raise ValueError("A comparison reached on the reference was skipped")
        except ValueError as error:
            result = {**result, "status": "inconclusive", "evidence": str(error)}
    signals = []
    if result["status"] in ("semantic", "execution"):
        observations = result["observations"]
        inputs = {item["step"]: item["input"] for item in observations if item["kind"] == "operation"}
        for observed in observations:
            if observed.get("matched") is False:
                step = observed["step"]
                signals.append({"class": "execution" if observed["kind"] == "execution" else "semantic",
                                "phase": observed["kind"], "step": step, "property": observed["label"],
                                "input": inputs[step], "expected": observed["expected"],
                                "observed": observed["observed"],
                                "message": witness["code"], "requirement": witness["requirement"]})
        if not signals:
            raise ValueError("Failure without a concrete observation")
    return {**result, "signals": signals, "stable": bool(signals)}
