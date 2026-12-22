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

# Executed in a dedicated subprocess, with stdout/stderr discarded. Only the
# small result file crosses the driver boundary; arbitrary program output
# cannot accidentally be parsed as a verdict.
_SCRIPT = r'''
import json
from pathlib import Path
import subprocess
import sys


def run_cli(*argv, input=None, timeout=10, expected_returncode=None):
    if expected_returncode is not None and type(expected_returncode) is not int:
        raise ValueError("Expected returncode must be an integer")
    result = subprocess.run([sys.executable, "-B", "main.py", *argv], input=input,
                            capture_output=True, text=True, timeout=timeout)
    if expected_returncode is not None and result.returncode != expected_returncode:
        raise AssertionError(
            f"Expected exit {expected_returncode}; observed {result.returncode}: "
            f"{result.stderr[-500:]}"
        )
    return result


_checks = 0


def check(condition, expected, observed):
    global _checks
    _checks += 1
    if not condition:
        raise AssertionError(f"Expected: {expected!r}; observed: {observed!r}")


def execute(code):
    try:
        exec(compile(code, "<public-witness>", "exec"),
             {"__name__": "__main__", "run_cli": run_cli, "check": check})
    except AssertionError as error:
        return {"status": "caught", "evidence": str(error) or "Public assertion failed"}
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
result["evidence"] = result["evidence"][:1000]
Path(sys.argv[1]).write_text(json.dumps(result), encoding="utf-8")
'''


def _result(status, evidence):
    return {"status": status, "evidence": evidence[:_EVIDENCE_CHARS]}


def run_witness(workspace, code, timeout=_WITNESS_SECONDS):
    with tempfile.TemporaryDirectory(prefix="public-witness-result-") as temporary:
        result_path = Path(temporary) / "result.json"
        try:
            with subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", _SCRIPT, str(result_path), code],
                cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            ) as process:
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    return _result("timeout", "Public witness exceeded its time budget")
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if exit_code != 0:
                raise RuntimeError(f"Witness process exited with status {exit_code}")
            with result_path.open(encoding="utf-8") as stream:
                verdict = json.loads(stream.read(8192))
            if (isinstance(verdict, dict)
                    and verdict.get("status") in ("ok", "caught", "inconclusive", "timeout")
                    and isinstance(verdict.get("evidence"), str)):
                return _result(verdict["status"], verdict["evidence"])
            raise RuntimeError("Witness process returned an invalid verdict")
        except (OSError, ValueError) as error:
            raise RuntimeError("Witness process did not return a complete result") from error


if __name__ == "__main__":
    print(json.dumps(run_witness(sys.argv[1], sys.argv[2])))
