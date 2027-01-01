"""Shared wire format for the local gate."""
import hashlib
import json


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def decode(raw):
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate key")
        return result

    value = json.loads(raw, object_pairs_hook=unique)
    canonical(value)
    return value


def observation(check, status, evidence):
    return {"id": check, "status": status, "evidence": evidence}


def test_outcome(passed, failures, skipped, errors, required):
    """Keep every named outcome, even when execution produced several kinds of failures."""
    discovered = set(passed) | set(failures) | set(skipped) | set(errors)
    if not discovered:
        return "BLOCKED", {"reason": "no tests discovered"}
    evidence = {"passed": sorted(passed), "discovered": sorted(discovered),
                "failures": sorted(failures), "skipped": sorted(skipped), "errors": sorted(errors)}
    if errors:
        return "FAIL", {**evidence, "reason": "unittest execution failed"}
    if skipped:
        return "FAIL" if failures else "BLOCKED", {**evidence, "reason": "test skipped"}
    if failures:
        return "FAIL", {**evidence, "reason": "tests failed",
                        "failed": sorted(set(failures).intersection(required)), "failure_count": len(failures)}
    missing = [name for name in required if name not in passed]
    if missing:
        return "BLOCKED", {**evidence, "reason": "missing required tests", "missing": missing}
    return "PASS", {**evidence, "reason": "tests passed", "count": len(passed), "required": required}


def check_key(state, candidate, environment):
    frozen = state["frozen"]
    plan = {key: value for key, value in frozen.items() if key != "baseline_results"}
    return digest([state["baseline"], plan, candidate, environment, "now"])


def accepted(state, candidate, environment):
    result = state.get("result")
    if not result or state.get("pause") or state.get("environment") != environment:
        return False
    if (result["status"] != "PASS" or result["key"] != state["key"]
            or result["attempt"] != state["attempt"]
            or result["inputs"]["candidate"] != candidate
            or result["inputs"]["environment"] != environment
            or state["key"] != check_key(state, candidate, environment)):
        return False
    required = ["build", "tests"] + [c["case"] for c in state["frozen"]["packet"]["cases"]]
    required.extend(result.get("historical", []))
    results = result["results"]
    return (result["required"] == required and sorted(r["id"] for r in results) == sorted(required)
            and all(r["status"] == "PASS" and r["evidence"] for r in results))


def environment_hash(profile):
    from pathlib import Path
    from importlib.metadata import PackageNotFoundError, version
    import sys

    try:
        yaml_version = version("PyYAML")
    except PackageNotFoundError:
        yaml_version = None
    package = Path(__file__).resolve().parent
    modules = [*package.glob("*.py"), package.parent / "timmy_gate.py", package.parent / "review_hook.py"]
    if profile.get("transport") == "mcp":
        modules.extend([package.parent / "gate_mcp.py", package.parent / "timmy_tester.toml"])
    versions = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in modules}
    return digest([profile, versions, sys.version, yaml_version])


def baseline_observation(row):
    """Keep the original outcome separate from cleanup and free diagnostics."""
    if row.get("cleanup_error") and row.get("candidate_status") in ("FAIL", "PASS"):
        row = dict(row, status=row["candidate_status"])
        row.pop("cleanup_error")
        row.pop("candidate_status")
    return row


def incomplete_test_run(row):
    """Distinguish a measured but incomplete run from a failure to start."""
    proof = row.get("evidence")
    if row.get("id") != "tests" or row["status"] != "BLOCKED" or not isinstance(proof, dict):
        return False
    errors = set(proof.get("errors", ())) - set(proof.get("missing_dependencies", ()))
    return bool(proof.get("incomplete_test_run") or proof.get("failures") or errors
                or proof.get("skipped") or proof.get("expected_failures") or proof.get("unexpected_successes")
                or proof.get("reason") in ("test skipped", "missing required tests"))


def measured(row):
    """Only infrastructure failures without an observation can be retried freely."""
    proof = row.get("evidence")
    return (row["status"] in ("PASS", "FAIL") or incomplete_test_run(row)
            or isinstance(proof, dict) and proof.get("output_limit_exceeded") is True)


def remember_baseline(history, rows):
    """Use one policy for freeze, ordinary baseline checks and regression replays."""
    for row in rows:
        row = baseline_observation(row)
        name = row["id"]
        if "first_observation" in row:
            history[name] = row
        elif measured(row):
            history.setdefault(name, row)


def baseline_identity(row):
    row = baseline_observation(row)
    evidence = row["evidence"]
    status = row["status"]
    if not isinstance(evidence, dict):
        return status
    if row["id"] == "tests":
        return status, tuple(evidence.get(key) for key in ("discovered", "passed", "failures", "skipped", "errors",
                                                             "missing_declarations", "declaration_keys", "diagnostics"))
    if row["id"] == "build" or status == "PASS":
        return status
    observed = evidence.get("observed", {})
    return (status, observed.get("exit"), observed.get("stdout_sha256"),
            evidence.get("missing_symbols"), evidence.get("declaration_keys"), evidence.get("absent_symbols"),
            evidence.get("client_call_error"))
