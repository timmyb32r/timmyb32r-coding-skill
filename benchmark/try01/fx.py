"""Go/Fx benchmark. Uses sandbox-exec on macOS and Bubblewrap on Linux."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import isolation

FIXTURE = Path(__file__).resolve().with_name("fx")
GROUPS = (
    "lifecycle",
    "startup",
    "execution",
    "capacity",
    "cancellation",
    "shutdown",
    "isolation",
)


def prompt() -> str:
    contract = (FIXTURE / "contract.go").read_text(encoding="utf-8")
    return f"""Implement a Go 1.22 job service in package jobs (module example.org/jobs).
Use only the standard library and go.uber.org/fx v1.23.0. The project already
contains this contract.go. Do not repeat its declarations.

{contract}
Add func Module() fx.Option in implementation.go. Clients use it like this:

var service jobs.Service
app := fx.New(fx.Supply(jobs.Config{{Limit: 2}}, jobs.Open(openBackend)),
    jobs.Module(), fx.Populate(&service))

Each app runs once and is independent. The supplied Open is non-nil.
- A nonpositive Limit must fail construction or startup without opening.
  Otherwise open exactly once during Start with the startup context. Open
  returns a usable thread-safe backend or nil and an error. On error fail
  Start and leave the service stopped. If another hook fails later during
  startup, release this app's backend on Fx rollback.
- Run is synchronous and safe for concurrent callers. Before opening
  succeeds and from shutdown onward return ErrStopped. While running,
  reject an already canceled context with ctx.Err(). Allow up to Limit
  simultaneous calls. Reject excess work immediately with ErrBusy.
  Rejected jobs never reach the backend.
- For each admitted call, run the exact job string once. Preserve caller
  context values, deadline and cancellation. Return the backend result
  and free capacity even on failure. The startup context may expire as
  soon as Start returns and must not cancel jobs.
- On Stop reject new work, cancel all active jobs, wait for their backend
  calls to finish, then close once and report any close error. Assume
  backends honor cancellation and the stop budget suffices.
- Errors must remain identifiable with errors.Is.

Include runnable Go tests in implementation_test.go, also in package jobs."""


def prepare(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["go", "mod", "download"],
        cwd=FIXTURE,
        env={**os.environ, "GOMODCACHE": str(cache.resolve()), "GOWORK": "off"},
        check=True,
        timeout=120,
    )


def _compile(work: Path, *sources: Path) -> bool:
    for name in ("go.mod", "go.sum", "contract.go"):
        shutil.copyfile(FIXTURE / name, work / name)
    for source in sources:
        if source.is_symlink() or not source.is_file():
            return False
        shutil.copyfile(source, work / source.name)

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
    return result.returncode == 0 and (work / "suite").is_file()


_SANDBOX = """
(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-exec (literal (param "BIN")))
(allow file-read* file-map-executable (literal (param "BIN"))
       (subpath "/usr/lib") (subpath "/System/Library"))
(allow file-read* file-write* (subpath (param "WORK")))
(allow sysctl-read)
"""


def _run(binary: Path, pattern: str) -> bool:
    with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryFile() as output:
        work = str(Path(directory).resolve())
        command = [str(binary), "-test.v", "-test.timeout=4s", "-test.run", pattern]
        if sys.platform == "darwin":
            command = [
                "/usr/bin/sandbox-exec",
                "-D",
                f"BIN={binary}",
                "-D",
                f"WORK={work}",
                "-p",
                _SANDBOX,
                *command,
            ]
        elif sys.platform == "linux":
            command = [
                *isolation.linux_command([binary], cwd=work, scratch=work),
                *command,
            ]
        else:
            raise RuntimeError("Grade in macOS or Linux with Bubblewrap")
        try:
            result = subprocess.run(
                command,
                cwd=work,
                env={"HOME": work, "TMPDIR": work},
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                timeout=6,
            )
        except subprocess.TimeoutExpired:
            return False
        output.seek(0)
        log = output.read(1 << 20)
        return (
            result.returncode == 0
            and re.search(rb"(?m)^--- PASS: Test", log) is not None
        )


def _preflight() -> None:
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory).resolve()
        if not _compile(work, FIXTURE / "environment_test.go"):
            raise RuntimeError(
                "Check Go >=1.22 and point GOMODCACHE at the prepared cache"
            )
        if not _run(work / "suite", "^TestEnvironment$"):
            raise RuntimeError("Cannot run Fx in the test sandbox")


def grade(solution: Path) -> dict[str, bool]:
    """Compile and run hidden tests separately from the participant's own suite."""
    _preflight()
    implementation = solution / "implementation.go"
    results = dict.fromkeys(("compiled", *GROUPS, "selftest"), False)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory).resolve()
        if _compile(work, implementation, FIXTURE / "behavior_test.go"):
            results["compiled"] = True
            for group in GROUPS:
                results[group] = _run(work / "suite", f"^Test{group.capitalize()}$")
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory).resolve()
        if _compile(work, implementation, solution / "implementation_test.go"):
            results["selftest"] = _run(work / "suite", "^Test")
    return results
