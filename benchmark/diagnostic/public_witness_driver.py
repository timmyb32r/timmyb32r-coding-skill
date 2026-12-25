"""Bounded witness subprocess. Runs only inside the disposable offline container."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

_WITNESS_SECONDS = 30
_EVIDENCE_CHARS = 1000
_STATUSES = ("ok", "caught", "inconclusive", "timeout")

# Executed in a dedicated subprocess, with stdout/stderr discarded. Only the
# small result file crosses the driver boundary; arbitrary program output
# cannot accidentally be parsed as a verdict.
_SCRIPT = r'''
import json
from pathlib import Path
import re
import subprocess
import sys


required_labels = json.loads(sys.argv[3])
_reached = set()
_invocations = 0


def json_value(value):
    """Keep JSON-native values and distinguish tuples from lists."""
    if value is None or type(value) in (str, int, float, bool):
        return value
    if type(value) is list:
        return [json_value(item) for item in value]
    if type(value) is tuple:
        return {"$python_tuple": [json_value(item) for item in value]}
    if type(value) is dict and all(type(key) is str for key in value):
        mapped = {key: json_value(item) for key, item in value.items()}
        if "$python_tuple" in mapped or "$python_dict" in mapped:
            return {"$python_dict": mapped}
        return mapped
    raise TypeError("Unsupported public check value")


def bounded_value(value):
    try:
        value = json_value(value)
        if len(json.dumps(value, allow_nan=False)) <= 2000:
            return value, True
    except (TypeError, ValueError, RecursionError):
        pass
    return None, False


def check_failure(message, phase, label, expected, observed):
    error = AssertionError(message)
    if required_labels is not None:
        expected, expected_complete = bounded_value(expected)
        observed, observed_complete = bounded_value(observed)
        label, label_complete = bounded_value(label)
        error.fact = {
            "phase": phase, "label": label, "expected": expected, "observed": observed,
            "complete": expected_complete and observed_complete and label_complete,
        }
    return error


def run_cli(*argv, input=None, timeout=10, expected_returncode=None, report_invocation=False,
            fixture_root=None):
    global _invocations
    if expected_returncode is not None and type(expected_returncode) is not int:
        raise ValueError("Expected returncode must be an integer")
    if fixture_root is not None:
        root = Path(fixture_root)
        if not report_invocation or not root.is_absolute() or root == root.parent:
            raise ValueError("Fixture root requires invocation reporting and an absolute directory path")
        # Replace this declared path only, retaining the relative suffix and other diagnostics.
        fixture_path = re.compile(r"(?<![\w./-])" + re.escape(str(root)) + r"(?![\w.-])")
    _invocations += 1
    result = subprocess.run([sys.executable, "-B", "main.py", *argv], input=input,
                            capture_output=True, text=True, timeout=timeout)
    if expected_returncode is not None and result.returncode != expected_returncode:
        expected = {"returncode": expected_returncode}
        observed = {"returncode": result.returncode, "stderr": result.stderr}
        if report_invocation:
            invocation = {"number": _invocations, "argv": list(argv), "input": input}
            if fixture_root is not None:
                invocation["argv"] = [fixture_path.sub("${workdir}", arg) for arg in argv]
                if input is not None:
                    invocation["input"] = fixture_path.sub("${workdir}", input)
                observed["stderr"] = fixture_path.sub("${workdir}", result.stderr)
            expected["invocation"] = invocation
            observed["invocation"] = invocation
        raise check_failure(
            f"Expected exit {expected_returncode}; observed {result.returncode}: "
            f"{result.stderr[-500:]}",
            "execution", None, expected, observed,
        )
    return result


_checks = 0


def check(condition, expected, observed, *, label=None, phase="semantic"):
    global _checks
    if label is not None:
        if not isinstance(label, str) or not label:
            raise ValueError("Check label must be a nonempty string")
        _reached.add(label)
    _checks += 1
    if not condition:
        if phase not in ("execution", "semantic"):
            phase = "unknown"
        raise check_failure(f"Expected: {expected!r}; observed: {observed!r}",
                            phase, label, expected, observed)


def execute(code):
    try:
        exec(compile(code, "<public-witness>", "exec"),
             {"__name__": "__main__", "run_cli": run_cli, "check": check})
    except AssertionError as error:
        verdict = {"status": "caught", "evidence": str(error) or "Public assertion failed"}
        if required_labels is not None:
            verdict["fact"] = getattr(error, "fact", {
                "phase": "unknown", "label": None, "expected": None,
                "observed": None, "complete": False,
            })
        return verdict
    except subprocess.TimeoutExpired as error:
        argv = error.cmd if isinstance(error.cmd, (list, tuple)) else []
        tool = Path(str(argv[0])).name if argv else "unknown"
        if tool in {"cc", "c++", "gcc", "g++", "clang", "clang++", "rustc", "cargo", "javac", "go", "tsc"}:
            phase = "build or compiler invocation"
        elif any(str(arg) == "main.py" for arg in argv[1:]):
            phase = "public entrypoint invocation"
        else:
            phase = "other public subprocess"
        return {"status": "timeout", "evidence": f"Public operation timed out during {phase}; subprocess budget {error.timeout}s"}
    except (Exception, SystemExit) as error:
        return {"status": "inconclusive", "evidence": f"{type(error).__name__}: {error}"}
    if not _checks:
        return {"status": "inconclusive", "evidence": "No public check was reached"}
    return {"status": "ok", "evidence": "Public assertions passed"}

result = execute(sys.argv[2])
if required_labels is not None:
    result["assertion_status"] = result["status"]
    result["missing_labels"] = sorted(set(required_labels) - _reached)
    result.setdefault("fact", None)
    if result["status"] == "ok" and result["missing_labels"]:
        result["status"] = "inconclusive"
        result["evidence"] = "Required public checks were not reached: " + repr(result["missing_labels"])
result["evidence"] = result["evidence"][:1000]
Path(sys.argv[1]).write_text(json.dumps(result), encoding="utf-8")
'''


def normalize_required_labels(required_labels):
    if required_labels is None:
        return None
    if isinstance(required_labels, str):
        raise ValueError("Required labels must be a set of nonempty strings")
    labels = set(required_labels)
    if any(not isinstance(label, str) or not label for label in labels):
        raise ValueError("Required labels must be a set of nonempty strings")
    return sorted(labels)


def unavailable_result(status, evidence, required_labels):
    result = {"status": status, "evidence": evidence[:_EVIDENCE_CHARS]}
    if required_labels is not None:
        result.update(assertion_status=status, missing_labels=required_labels, fact=None)
    return result


def validate_verdict(verdict, required_labels):
    if (not isinstance(verdict, dict) or verdict.get("status") not in _STATUSES
            or not isinstance(verdict.get("evidence"), str)):
        raise ValueError("Invalid public witness verdict")
    result = {"status": verdict["status"], "evidence": verdict["evidence"][:_EVIDENCE_CHARS]}
    if required_labels is None:
        return result
    assertion_status = verdict.get("assertion_status")
    missing = verdict.get("missing_labels")
    if (assertion_status not in _STATUSES or not isinstance(missing, list)
            or any(not isinstance(label, str) or label not in required_labels for label in missing)
            or missing != sorted(set(missing))
            or result["status"] != ("inconclusive" if assertion_status == "ok" and missing else assertion_status)
            or "fact" not in verdict):
        raise ValueError("Invalid detailed public witness verdict")
    fact = verdict["fact"]
    if assertion_status == "caught":
        if (not isinstance(fact, dict)
                or set(fact) != {"phase", "label", "expected", "observed", "complete"}
                or fact["phase"] not in ("execution", "semantic", "unknown")
                or (fact["label"] is not None and not isinstance(fact["label"], str))
                or type(fact["complete"]) is not bool):
            raise ValueError("Invalid public witness failure fact")
    elif fact is not None:
        raise ValueError("Unexpected public witness failure fact")
    return {**result, "assertion_status": assertion_status, "missing_labels": missing, "fact": fact}


def run_witness(workspace, code, timeout=_WITNESS_SECONDS, *, required_labels=None):
    """Run a witness, optionally requiring labels and returning its first failure fact."""
    required_labels = normalize_required_labels(required_labels)
    labels_json = json.dumps(required_labels)
    with tempfile.TemporaryDirectory(prefix="public-witness-result-") as temporary:
        result_path = Path(temporary) / "result.json"
        try:
            with subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", _SCRIPT, str(result_path), code, labels_json],
                cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            ) as process:
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    return unavailable_result("timeout", "Public witness exceeded its time budget", required_labels)
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if exit_code != 0:
                raise RuntimeError(f"Witness process exited with status {exit_code}")
            with result_path.open(encoding="utf-8") as stream:
                verdict = json.loads(stream.read(32768 + len(labels_json)))
            return validate_verdict(verdict, required_labels)
        except (OSError, ValueError) as error:
            raise RuntimeError("Witness process did not return a complete result") from error


if __name__ == "__main__":
    labels = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
    print(json.dumps(run_witness(sys.argv[1], sys.argv[2], required_labels=labels)))
