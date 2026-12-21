"""Process runner for ordinary generated code inside the offline grading container."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time

# Leave time for container setup, JSON serialization and teardown on the host.
_SEQUENCE_SECONDS = 90
_COMMAND_SECONDS = 20


def run_command(argv, timeout):
    with tempfile.TemporaryFile() as output:
        try:
            with subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                start_new_session=True,
            ) as process:
                try:
                    code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    return {"status": "timeout", "evidence": "Public command timed out"}
                finally:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        except OSError:
            return {"status": "inconclusive", "evidence": "Could not start public command"}
        output.seek(0)
        first = output.read(2048).decode("utf-8", "replace")
        output.seek(0)
        traceback = any(b"Traceback (most recent call last)" in line for line in output)
        output.seek(0, os.SEEK_END)
        output.seek(max(0, output.tell() - 2000))
        evidence = output.read().decode("utf-8", "replace")
    return {"status": "ok", "exit": code, "evidence": evidence,
            "traceback": traceback, "usage": first.lstrip().lower().startswith("usage:")}


def run_commands(commands, *, independent=False):
    deadline = time.monotonic() + _SEQUENCE_SECONDS
    results = []
    interrupted = False
    for argv in commands:
        remaining = deadline - time.monotonic()
        if interrupted or remaining <= 0:
            results.append({"status": "inconclusive", "evidence": "Sequence did not finish"})
            continue
        result = run_command(argv, min(remaining, _COMMAND_SECONDS))
        if result["status"] == "timeout" and remaining < _COMMAND_SECONDS:
            result = {"status": "inconclusive", "evidence": "Sequence time budget exhausted"}
        results.append(result)
        interrupted = not independent and result["status"] != "ok"
    return results


if __name__ == "__main__":
    os.chdir(sys.argv[2])
    independent = len(sys.argv) > 3 and sys.argv[3] == "independent"
    print(json.dumps(run_commands(json.loads(sys.argv[1]), independent=independent)))
