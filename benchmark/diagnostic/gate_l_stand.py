"""Verify the actual static checker before opening a replay population."""

import hashlib
from pathlib import Path
import shutil
import subprocess

import gate


def static_tool_receipt():
    executable = shutil.which("ruff")
    if executable is None:
        raise RuntimeError("Ruff is unavailable on the replay PATH")
    executable = Path(executable).resolve(strict=True)
    version = subprocess.run([str(executable), "--version"], capture_output=True,
                             text=True, timeout=5, check=True).stdout.strip()
    if not version.startswith("ruff ") or len(version.split()) < 2:
        raise RuntimeError("Ruff did not report its version")
    checks = gate.static_checks({"clean.py": "value = 1\nprint(value)\n",
                                 "broken.py": "print(unbound_fixture_name)\n"})
    statuses = {row["file"]: row["status"] for row in checks}
    if statuses != {"clean.py": "ok", "broken.py": "caught"}:
        raise RuntimeError("Ruff preflight failed to distinguish the synthetic defect")
    return {"path": str(executable), "version": version,
            "sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
            "checks": statuses}
