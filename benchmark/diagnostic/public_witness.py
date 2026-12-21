"""Execute independent semantic witnesses in disposable offline grading containers."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import uuid

import gate
import slop

_DRIVER = Path(__file__).with_name("public_witness_driver.py")
_CONTAINER_SECONDS = 75
_EVIDENCE_CHARS = 1000

PROMPT_API = """Each witness is a Python script using only the public CLI/API and Python's
standard library. Run in a fresh writable candidate workspace with main.py and
public assets, offline (localhost is available). Create any tiny input fixtures
your scenario needs yourself. Do not use any existing test suite or solution
implementation details. Use pathlib, json, csv, subprocess, urllib.request,
etc. For CLI calls, run_cli(*argv, input=None, timeout=10) runs main.py and returns
a subprocess.CompletedProcess with text stdout, stderr, and returncode.
Pass expected_returncode=0 for documented success, or an explicitly specified
error code; mismatch reports the actual exit and stderr before parsing output.
Check observable expected results, not just exit status. Use
check(condition, expected, observed) at least once on every normal return.
An explicit failed assertion also reports a contract violation. Handle expected domain errors
explicitly. Unexpected script exceptions are inconclusive. Do not modify the
candidate implementation. For servers, launch main.py as a subprocess on a
local port, use bounded readiness polling and HTTP timeouts, then terminate it
in finally. Each witness gets 30 seconds; avoid sleeps and expensive fixtures.
A successful witness must end normally after actually checking its contract."""


def _status(status: str, evidence: str = "") -> dict:
    return {"status": status, "evidence": evidence[:_EVIDENCE_CHARS]}


def _execute(payload: Path, context: dict, code: str) -> dict:
    """The container boundary also isolates fixture mutations and background processes."""
    container = f"timmy-witness-{uuid.uuid4().hex}"
    try:
        command = [
            *slop.sandbox_flags(container, extra_env=sorted(context.get("env", {}).items())),
            context["image"], "sh", "-c", slop.container_prepare() + 'exec "$@"', "sh",
            slop.ENTRY_INTERPRETER, "-I", "-B", "-c", _DRIVER.read_text(encoding="utf-8"),
            str(slop.SCRATCH / slop.SUBMISSION_DIR), code,
        ]
        with payload.open("rb") as stream:
            result = subprocess.run(command, stdin=stream, capture_output=True,
                                    text=True, errors="replace", timeout=_CONTAINER_SECONDS)
        if result.returncode != 0:
            raise RuntimeError(f"Witness container exited with status {result.returncode}")
        verdict = json.loads(result.stdout)
        if (isinstance(verdict, dict)
                and verdict.get("status") in ("ok", "caught", "inconclusive", "timeout")
                and isinstance(verdict.get("evidence"), str)):
            return _status(verdict["status"], verdict["evidence"])
        raise RuntimeError("Witness container returned an invalid verdict")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise RuntimeError("Witness container did not return a complete result") from error
    finally:
        try:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


def evaluate(files: dict, context: dict, witnesses: list[dict]) -> list[dict]:
    """Evaluate each public witness against the same immutable starting workspace.

    Raise RuntimeError on infrastructure failures so incomplete results can be retried.
    """
    def result(witness, verdict):
        return {"id": witness["id"], "description": witness["description"], **verdict}

    if not witnesses:
        return []
    try:
        payload, directory = gate._prepare_payload(files, context.get("assets"), context.get("asset_roots"))
    except slop.InvalidSubmission:
        return [result(witness, _status("inconclusive", "Could not stage the public workspace"))
                for witness in witnesses]
    except OSError as error:
        raise RuntimeError("Could not stage the public witness workspace") from error
    with directory:
        return [result(witness, _execute(payload, context, witness["code"])) for witness in witnesses]
