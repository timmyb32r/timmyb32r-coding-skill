"""Public observation API passed as source to the isolated Python process."""

import json
from pathlib import Path
import subprocess
import sys

trace = []
operations = []


class ExecutionFailure(Exception):
    pass


class SemanticFailure(Exception):
    pass


def publish(status, evidence):
    detail = evidence[:1000].encode("utf-8", "backslashreplace").decode("utf-8")
    payload = {"status": status, "observations": trace, "evidence": detail}
    temporary = result_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    temporary.replace(result_path)


def append(entry):
    if len(trace) >= 32:
        raise ValueError("Too many trace entries")
    if not isinstance(entry["label"], str) or not entry["label"].strip():
        raise ValueError("Observation label must be a nonempty string")
    encoded = json.dumps(entry, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) > 4096:
        raise ValueError("Trace entry exceeds observation budget")
    trace.append(json.loads(encoded))
    publish("inconclusive", "Scenario still running")


def operation(label, actual_input):
    step = len(operations) + 1
    if step > 8:
        raise ValueError("Too many public operations")
    append({"kind": "operation", "step": step, "label": label, "input": actual_input})
    operations.append(step)
    return step


def run_cli(*argv, input=None, timeout=10, expected_returncode=0):
    # Accept both the arguments-only API and an explicit invocation of this
    # same entry point. Never translate stdin into arguments or alter values.
    if (len(argv) >= 2 and Path(argv[0]).name in ("python", "python3", Path(sys.executable).name)
            and Path(argv[1]).resolve() == Path("main.py").resolve()):
        argv = argv[2:]
    step = operation("CLI", {"argv": list(argv), "stdin": input,
                             "expected_returncode": expected_returncode})
    result = subprocess.run([sys.executable, "-B", "main.py", *argv],
                            input=input, capture_output=True, text=True,
                            timeout=min(timeout, 30))
    if result.returncode == 0 and expected_returncode != 0:
        observe("CLI exit", expected_returncode, result.returncode, operation=step)
    if result.returncode != expected_returncode:
        last_line = (result.stderr.strip().splitlines() or [""])[-1][-1000:]
        append({"kind": "execution", "step": step, "label": "CLI exit",
                "expected": expected_returncode,
                "observed": {"returncode": result.returncode, "error": last_line},
                "matched": False})
        raise ExecutionFailure(last_line or f"Exit {result.returncode}")
    return result


def compare(label, condition, expected, observed, operation=None):
    if not operations:
        raise ValueError("Comparison without public operation")
    step = operations[-1] if operation is None else operation
    if type(step) is not int or step not in operations:
        raise ValueError("Unknown public operation")
    if not isinstance(condition, bool):
        raise ValueError("Comparison condition must be a bool")
    append({"kind": "comparison", "step": step, "label": label,
            "expected": expected, "observed": observed, "matched": condition})
    if not condition:
        raise SemanticFailure(f"{label}: expected {expected!r}; observed {observed!r}")


def _value_key(value):
    # A JSON number may have different spellings. Only Python booleans need
    # a distinct tag because True == 1 and False == 0, even in nested values.
    if isinstance(value, bool):
        return (bool, value)
    if isinstance(value, (list, tuple)):
        return [_value_key(item) for item in value]
    if isinstance(value, dict):
        return {key: _value_key(item) for key, item in value.items()}
    return value


def same_json_value(left, right):
    return _value_key(left) == _value_key(right)


def observe(label, expected, observed, operation=None):
    compare(label, same_json_value(expected, observed), expected, observed, operation)


def check(condition, expected, observed, operation=None):
    compare("property", condition, expected, observed, operation)


def execute(code):
    try:
        exec(compile(code, "<public-witness>", "exec"),
             {"__name__": "__main__", "operation": operation, "run_cli": run_cli,
              "observe": observe, "check": check})
    except SemanticFailure as error:
        return "semantic", str(error)
    except ExecutionFailure as error:
        return "execution", str(error)
    except subprocess.TimeoutExpired:
        return "timeout", "Public operation timed out"
    except (Exception, SystemExit) as error:
        return "inconclusive", f"{type(error).__name__}: {error}"
    if not any(item["kind"] == "comparison" for item in trace):
        return "inconclusive", "No public comparison reached"
    if any(item.get("matched") is False for item in trace):
        return "inconclusive", "Scenario suppressed a failed comparison"
    return "passed", "Public comparisons passed"


if __name__ == "__main__":
    result_path = Path(sys.argv[1])
    status, evidence = execute(sys.argv[2])
    publish(status, evidence)
