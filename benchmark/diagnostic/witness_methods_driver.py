"""Execute one generated scenario with a bounded trace of public operations."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

_MAX_RESULT_BYTES = 160_000
_STATUSES = {"passed", "semantic", "execution", "inconclusive", "timeout"}


def _read_result(path):
    if not path.exists():
        return {"status": "inconclusive", "observations": [], "evidence": "No trace recorded"}
    with path.open("rb") as stream:
        raw = stream.read(_MAX_RESULT_BYTES + 1)
    if len(raw) > _MAX_RESULT_BYTES:
        raise RuntimeError("Scenario returned an oversized trace")
    result = json.loads(raw)
    if (not isinstance(result, dict) or result.get("status") not in _STATUSES
            or not isinstance(result.get("observations"), list)
            or not isinstance(result.get("evidence"), str)):
        raise RuntimeError("Invalid scenario trace")
    return result


def run_witness(workspace, code, scenario, timeout=30):
    with tempfile.TemporaryDirectory(prefix="witness-method-result-") as directory:
        path = Path(directory) / "trace.json"
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", scenario, str(path), code],
            cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        ) as process:
            timed_out = False
            try:
                returncode = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        result = _read_result(path)
        if timed_out:
            result.update(status="timeout", evidence="Scenario exceeded time budget")
        elif returncode:
            result.update(status="inconclusive", evidence=f"Scenario exited with {returncode}")
        return result


if __name__ == "__main__":
    print(json.dumps(run_witness(sys.argv[1], sys.argv[2], sys.argv[3])))
