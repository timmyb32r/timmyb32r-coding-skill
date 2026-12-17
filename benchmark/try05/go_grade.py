"""Score Exercism's subtests separately from each answer's Go tests."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

import fx
import isolation


def grade(exercise: Path, answer: dict) -> dict:
    names = _official_names(exercise)
    implementation = answer.get("implementation", "")
    compiled, _, passed = _suite(exercise, implementation)
    _, selftest, _ = _suite(exercise, implementation, answer.get("tests") or "")
    return {
        "compiled": compiled,
        "first": {name: name in passed for name in names},
        "selftest": selftest,
    }


@cache
def _official_names(exercise: Path) -> tuple[str, ...]:
    reference = (exercise / ".meta/example.go").read_text()
    compiled, ok, passed = _suite(exercise, reference)
    names = tuple(name for name in passed if "/" in name)
    if not compiled or not ok or not names:
        raise RuntimeError(f"{exercise.name}: check Go 1.26 and the test sandbox")
    return names


def _suite(exercise: Path, implementation: str, tests: str | None = None):
    """With no tests argument use only the upstream suite, never candidate tests."""
    if not implementation or tests == "":
        return False, False, ()
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory).resolve()
        # The upstream go.mod requests 1.27. Grade all solutions on local Go 1.26.
        module = (exercise / "go.mod").read_text().replace("go 1.27", "go 1.26")
        (work / "go.mod").write_text(module)
        (work / "implementation.go").write_text(implementation)
        if tests is None:
            for source in exercise.glob("*_test.go"):
                shutil.copyfile(source, work / source.name)
        else:
            (work / "implementation_test.go").write_text(tests)

        binary = work / "suite"
        result = subprocess.run(
            ["go", "test", "-c", "-vet=off", "-mod=readonly", "-o", "suite", "."],
            cwd=work,
            env={
                **os.environ,
                "CGO_ENABLED": "0",
                "GOFLAGS": "",
                "GOPROXY": "off",
                "GOTOOLCHAIN": "local",
                "GOWORK": "off",
            },
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        if result.returncode or not binary.is_file():
            return False, False, ()
        ok, passed = _run(binary)
        return True, ok, passed


def _run(binary: Path) -> tuple[bool, tuple[str, ...]]:
    with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryFile() as output:
        work = str(Path(directory).resolve())
        if sys.platform == "darwin":
            launcher = [
                "/usr/bin/sandbox-exec",
                "-D",
                f"BIN={binary}",
                "-D",
                f"WORK={work}",
                "-p",
                fx._SANDBOX,
            ]
        elif sys.platform == "linux":
            launcher = isolation.linux_command([binary], cwd=work, scratch=work)
        else:
            raise RuntimeError("Grade in macOS or Linux with Bubblewrap")
        try:
            result = subprocess.run(
                [*launcher, str(binary), "-test.v=test2json", "-test.timeout=4s"],
                cwd=work,
                env={"HOME": work, "TMPDIR": work},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                timeout=6,
            )
        except subprocess.TimeoutExpired:
            return False, ()
        output.seek(0)
        log = output.read(1 << 20).decode(errors="replace")
        # In test2json mode Go prefixes test events with SYN (0x16).
        passed = tuple(re.findall(r"(?m)^\x16 *--- PASS: (Test\S+)", log))
        ok = result.returncode == 0 and any("/" not in name for name in passed)
        return ok, passed
