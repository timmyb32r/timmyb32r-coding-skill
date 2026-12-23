"""Execute and reproduce method-specific checks in the existing offline sandbox."""

from collections import Counter
from datetime import datetime
import ast
import json
import math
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
COMPARISON_VERSION = "contract-observations-v1"


class ObservationMismatch(ValueError):
    """A registered property was violated."""


def policy_for(witness, requirements, *, policy=None):
    """Validate an explicit, externally registered policy against its public scope.

    The registry pins the witness script and the entire requirement history.
    No registration means the existing strict comparison remains authoritative.
    """
    if policy is None:
        return None
    fields = {"version", "method", "code_sha256", "public_sha256", "requirement_stage",
              "requirement", "trace", "timestamps", "strictly_before"}
    if not isinstance(policy, dict) or set(policy) != fields:
        raise ValueError("Invalid comparison policy fields")
    stage = policy["requirement_stage"]
    quote = policy["requirement"]
    if (policy["version"] != COMPARISON_VERSION or policy["method"] != witness["id"]
            or policy["code_sha256"] != bank.digest(witness["code"])
            or policy["public_sha256"] != bank.digest(requirements)
            or type(stage) is not int or not 1 <= stage <= len(requirements)
            or not isinstance(quote, str) or not quote.strip() or quote not in requirements[stage - 1]):
        raise ValueError("Comparison policy does not match public scope")
    _validate_policy(policy)
    return policy


def _validate_policy(policy):
    """Require a complete, finite trace schema before it can interpret receipts."""
    if not isinstance(policy, dict) or policy.get("version") != COMPARISON_VERSION:
        raise ValueError("Unknown comparison policy version")
    trace = policy.get("trace")
    timestamps = policy.get("timestamps")
    if (not isinstance(trace, list) or not 1 <= len(trace) <= 32
            or not isinstance(timestamps, dict) or not isinstance(policy.get("strictly_before"), list)):
        raise ValueError("Invalid trace schema")
    for role, definition in timestamps.items():
        if (not isinstance(role, str) or not role or not isinstance(definition, dict)
                or set(definition) not in ({"type"}, {"type", "existing"})
                or definition["type"] not in ("iso8601", "integer", "number")):
            raise ValueError("Invalid timestamp role")
        if "existing" in definition:
            _timestamp(definition["existing"], definition["type"])
    for pair in policy["strictly_before"]:
        if (not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]
                or any(not isinstance(role, str) or role not in timestamps for role in pair)
                or timestamps[pair[0]]["type"] != timestamps[pair[1]]["type"]):
            raise ValueError("Invalid timestamp ordering")
    roles = set()

    def schema(value):
        if isinstance(value, dict):
            if set(value) == {"$literal"}:
                if not isinstance(value["$literal"], list):
                    raise ValueError("Invalid literal observation schema")
                schema(value["$literal"])
            elif set(value) == {"$history"}:
                history = value["$history"]
                if not isinstance(history, list) or not history:
                    raise ValueError("Empty history schema")
                for item in history:
                    if (not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str)
                            or item[0] not in timestamps):
                        raise ValueError("Invalid history schema")
                    roles.add(item[0])
                    schema(item[1])
            else:
                for item in value.values():
                    schema(item)
        elif isinstance(value, list):
            for item in value:
                schema(item)
        elif isinstance(value, str) and value.startswith("$time:"):
            role = value.removeprefix("$time:")
            if role not in timestamps:
                raise ValueError("Unknown timestamp role")
            roles.add(role)

    operations = set()
    comparisons = set()
    for entry in trace:
        if not isinstance(entry, dict):
            raise ValueError("Invalid trace entry schema")
        kind, step, label = entry.get("kind"), entry.get("step"), entry.get("label")
        if (type(step) is not int or not 1 <= step <= 8 or not isinstance(label, str)
                or not label.strip() or label == "*" or label.startswith("$time:")):
            raise ValueError("Invalid operation or comparison ID")
        if kind == "operation" and set(entry) == {"kind", "step", "label", "input"}:
            if step != len(operations) + 1:
                raise ValueError("Invalid operation order")
            operations.add(step)
            schema(entry["input"])
        elif kind == "comparison" and set(entry) == {"kind", "step", "label", "expected", "observed", "matched"}:
            if step not in operations or entry["matched"] != "*":
                raise ValueError("Invalid comparison schema")
            comparisons.add(step)
            schema(entry["expected"])
            schema(entry["observed"])
        else:
            raise ValueError("Unknown trace entry schema")
    if not operations or operations != comparisons or roles != set(timestamps):
        raise ValueError("Unregistered comparison or timestamp role")


def _timestamp(value, kind):
    if kind == "iso8601" and isinstance(value, str) and "T" in value:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    elif kind == "integer" and type(value) is int:
        return value
    elif kind == "number" and (type(value) is int or (type(value) is float and math.isfinite(value))):
        return value
    raise ObservationMismatch("Invalid timestamp type or format")


def _project_receipt(receipt, policy):
    """Verify every declared observation before replacing newly generated times.

    A schema lists entries in actual execution order, with step and label.
    '*' binds an exact scalar; literals constrain invariant values; lists and
    objects enumerate their complete shapes. '$time:role' records an explicit
    timestamp, and {"$history": [[role, value_schema], ...]} describes ordered
    timestamp-keyed records. Existing times are anchored in the declaration;
    repeated roles must have exactly the same timestamp within each receipt.
    """
    recorded = {}

    def timestamp(value, role):
        definition = policy["timestamps"][role]
        _timestamp(value, definition["type"])
        previous = recorded.setdefault(role, value)
        if not bank.same_json_value(previous, value):
            raise ObservationMismatch("Related timestamps disagree")
        if "existing" in definition and not bank.same_json_value(definition["existing"], value):
            raise ObservationMismatch("Existing timestamp changed")
        return value if "existing" in definition else "$time:" + role

    def project(value, schema, *, failed=False, terminal=False):
        if isinstance(schema, dict) and set(schema) == {"$literal"}:
            if not isinstance(value, str) or len(value) >= 1000:
                raise ObservationMismatch("Incomplete literal observation")
            try:
                decoded = ast.literal_eval(value)
            except (ValueError, SyntaxError, RecursionError) as error:
                raise ObservationMismatch("Invalid literal observation") from error
            return project(decoded, schema["$literal"], failed=failed)
        if isinstance(schema, dict) and set(schema) == {"$history"}:
            if not isinstance(value, dict):
                raise ObservationMismatch("History is not an object")
            history = schema["$history"]
            if len(value) != len(history):
                if failed:
                    return value
                raise ObservationMismatch("History entry count changed")
            kinds = {policy["timestamps"][role]["type"] for role, _ in history}
            if kinds != {"iso8601"}:
                raise ValueError("History key interpretation is unspecified")
            try:
                keys = sorted(value, key=lambda key: _timestamp(key, "iso8601"))
                times = [_timestamp(key, "iso8601") for key in keys]
                if any(a >= b for a, b in zip(times, times[1:])):
                    raise ObservationMismatch("History timestamps are not strictly increasing")
            except TypeError as error:
                raise ValueError("History timestamps cannot be ordered") from error
            return [[timestamp(key, role), project(value[key], shape, failed=failed)]
                    for key, (role, shape) in zip(keys, history, strict=True)]
        if isinstance(schema, dict):
            if not isinstance(value, dict):
                raise ObservationMismatch("Observed value is not an object")
            if value.keys() - schema.keys():
                raise ValueError("Unregistered observation field")
            if schema.keys() - value.keys() and not failed:
                raise ObservationMismatch("Required observation field is missing")
            return {key: project(value[key], shape, failed=failed or (terminal and key == "observed"))
                    for key, shape in schema.items() if key in value}
        if isinstance(schema, list):
            if not isinstance(value, list):
                raise ObservationMismatch("Observed sequence shape changed")
            if len(value) != len(schema) and not failed:
                raise ObservationMismatch("Observed sequence shape changed")
            # A terminal failing comparison can itself demonstrate a lost or
            # extra record. Preserve its concrete difference while normalizing
            # only roles declared in the existing prefix.
            return ([project(item, shape, failed=failed) for item, shape in zip(value, schema)]
                    + value[len(schema):])
        if schema == "*":
            if isinstance(value, (dict, list)):
                raise ValueError("Unregistered structured observation")
            return value
        if isinstance(schema, str) and schema.startswith("$time:"):
            return timestamp(value, schema.removeprefix("$time:"))
        if failed and isinstance(value, (dict, list)):
            raise ValueError("Unregistered structured failure observation")
        if not failed and not bank.same_json_value(value, schema):
            raise ObservationMismatch("Registered literal differs")
        return value

    status = receipt["status"]
    actual = receipt["observations"]
    trace = policy["trace"]
    if status not in {"passed", "semantic", "execution"}:
        raise ValueError("No registered complete observation for execution status")
    execution_failure = None
    if status == "execution":
        if not actual or actual[-1].get("kind") != "execution":
            raise ObservationMismatch("Execution failure is missing")
        execution_failure = actual[-1]
        actual = actual[:-1]
    if len(actual) > len(trace):
        raise ValueError("Unregistered observation")
    if status == "passed" and len(actual) != len(trace):
        raise ObservationMismatch("A required comparison or operation was skipped")
    projected = []
    for index, (entry, schema) in enumerate(zip(actual, trace)):
        if any(entry.get(key) != schema[key] for key in ("kind", "step", "label")):
            raise ObservationMismatch("Observation order or identity changed")
        # A failed comparison may report an incorrect literal. Preserve that
        # concrete observed value so a repeat proves the same failure.
        projected.append(project(entry, schema, terminal=status == "semantic" and index == len(actual) - 1))
    comparisons = [entry for entry in actual if entry["kind"] == "comparison"]
    if (any(type(entry["matched"]) is not bool for entry in comparisons)
            or (status != "execution" and not comparisons)
            or (status == "passed" and not all(entry["matched"] for entry in comparisons))
            or (status == "semantic" and (actual[-1]["kind"] != "comparison"
                or comparisons[-1]["matched"] or not all(entry["matched"] for entry in comparisons[:-1])))
            or (status == "execution" and not all(entry["matched"] for entry in comparisons))):
        raise ObservationMismatch("Comparison outcomes differ from receipt status")
    if execution_failure is not None:
        # The driver records a documented exit mismatch separately from semantic
        # comparisons. Preserve the complete concrete failure, including stderr.
        if (not actual or actual[-1]["kind"] != "operation"
                or execution_failure.get("step") != actual[-1]["step"]):
            raise ObservationMismatch("Execution failure operation changed")
        projected.append(project(execution_failure, {
            "kind": "execution", "step": actual[-1]["step"], "label": "CLI exit",
            "expected": "*", "observed": {"returncode": "*", "error": "*"}, "matched": False}))
    for before, after in policy["strictly_before"]:
        if before in recorded and after in recorded:
            kind = policy["timestamps"][before]["type"]
            try:
                if not _timestamp(recorded[before], kind) < _timestamp(recorded[after], kind):
                    raise ObservationMismatch("Timestamp order changed")
            except TypeError as error:
                raise ValueError("History timestamps cannot be ordered") from error
    return projected


def compare_receipts(first, second, *, policy=None):
    """Compare the same two raw receipts under the control and registered policy."""
    if first["status"] == second["status"] == "passed":
        strict_left, strict_right = first["observations"], second["observations"]
    else:
        strict_left, strict_right = _failure_signature(first), _failure_signature(second)
    strict = "equal" if bank.same_json_value(strict_left, strict_right) else "different"
    if policy is None:
        return {"strict": strict, "contract": strict, "reason": "", "version": "strict"}
    try:
        _validate_policy(policy)
        left = _project_receipt(first, policy)
        right = _project_receipt(second, policy)
    except ObservationMismatch as error:
        contract, reason = "different", str(error)
    except ValueError as error:
        contract, reason = "indeterminate", str(error)
    else:
        equal = first["status"] == second["status"] and bank.same_json_value(left, right)
        contract, reason = ("equal", "") if equal else ("different", "Contract observations differed")
    return {"strict": strict, "contract": contract, "reason": reason, "version": COMPARISON_VERSION}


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


def screen_reference(folder, result, files, context, *, run_attempt=None, comparison_policy=None):
    """Admit only repeatable checks that exercise the claimed comparison."""
    entry = _reference_receipt(folder, result, files, context, run_attempt=run_attempt,
                               comparison_policy=comparison_policy)
    if entry["status"] != "ready":
        return entry
    # Keep only step IDs and labels with the executable witness. Reference
    # values and implementation details must stay out of public feedback.
    checks = comparison_steps(entry["references"][0])
    return {**entry, "witness": {**entry["witness"], "reference_checks": checks}}


def _reference_receipt(folder, result, files, context, *, run_attempt=None, comparison_policy=None):
    path = folder / "reference.json"
    if run_attempt is None and path.exists():
        cached = read(path)
        if (cached["prompt_sha256"] != result["prompt_sha256"]
                or cached.get("witness") != result.get("witness")
                or cached.get("comparison_policy") != comparison_policy):
            raise ValueError("Reference check differs from saved generation")
        return cached
    input_path = folder / "reference-input.json"
    if run_attempt is None and (input_path.exists() or result["status"] == "ready"):
        material = {"prompt_sha256": result["prompt_sha256"], "witness": result.get("witness"),
                    "status": result["status"], "method": result.get("method")}
        if comparison_policy is not None:
            material["comparison_policy"] = comparison_policy
        record(input_path, material)
    if result["status"] != "ready":
        if comparison_policy is not None:
            result = {**result, "comparison_policy": comparison_policy}
        return record(path, result) if run_attempt is None else result
    witness = result["witness"]
    attempts = []
    for number in (1, 2):
        if run_attempt is not None:
            attempt = run_attempt(number)
        else:
            attempt_path = folder / f"reference-attempt-{number}.json"
            attempt = read(attempt_path) if attempt_path.exists() else record(
                attempt_path, execute_once(files, context, witness))
        attempts.append(attempt)
    comparison = compare_receipts(*attempts, policy=comparison_policy)
    try:
        for attempt in attempts:
            bank.validate_trace(result["method"], witness, attempt)
        if comparison["contract"] != "equal":
            raise ValueError(comparison["reason"] or "Reference observations differed")
    except ValueError as error:
        result = {**result, "status": "rejected", "reason": str(error)}
    result = {**result, "references": attempts}
    if comparison_policy is not None:
        result.update(comparison_policy=comparison_policy, comparison=comparison)
    return record(path, result) if run_attempt is None else result


def _failure_signature(result):
    failures = [entry for entry in result["observations"] if entry.get("matched") is False]
    operations = [entry for entry in result["observations"] if entry["kind"] == "operation"]
    return [result["status"], operations, failures]


def evaluate(files, context, witness, *, run_attempt=None, comparison_policy=None):
    """Repeat failures in clean containers; never treat unstable evidence as feedback.

    run_attempt(number) may recover an existing execution receipt or execute a missing one.
    """
    if run_attempt is None:
        run_attempt = lambda _: execute_once(files, context, witness)
    first = run_attempt(1)
    attempts = [first]
    verdict = first
    comparison = None
    policy_validation = None
    if first["status"] in {"semantic", "execution"}:
        second = run_attempt(2)
        attempts.append(second)
        comparison = compare_receipts(first, second, policy=comparison_policy)
        if comparison["contract"] != "equal":
            status = "inconclusive" if comparison["contract"] == "indeterminate" else "unstable"
            evidence = comparison["reason"] or "Failure did not reproduce"
            verdict = {**first, "status": status, "evidence": evidence}
    elif first["status"] == "passed" and comparison_policy is not None:
        try:
            _validate_policy(comparison_policy)
            _project_receipt(first, comparison_policy)
            policy_validation = {"status": "complete", "reason": ""}
        except ValueError as error:
            policy_validation = {"status": "inconclusive", "reason": str(error)}
            verdict = {**first, "status": "inconclusive", "evidence": str(error)}
    result = {**verdict, "seconds": sum(attempt["seconds"] for attempt in attempts),
              "attempts": attempts}
    if comparison_policy is not None:
        result.update(comparison=comparison, policy_validation=policy_validation)
    return result


def run_cell(files, context, entry, *, run_attempt=None, comparison_policy=None):
    """Keep the full trace private. Only reproduced failures can reach the author."""
    if entry["status"] != "ready":
        return {"status": entry["status"], "signals": [], "stable": False, "seconds": 0}
    witness = entry["witness"]
    result = evaluate(files, context, witness, run_attempt=run_attempt, comparison_policy=comparison_policy)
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
