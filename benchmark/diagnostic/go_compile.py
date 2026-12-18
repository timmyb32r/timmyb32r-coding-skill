"""Compile an isolated Go exercise on macOS."""
import os
import sys
import subprocess
from functools import cache
from pathlib import Path

HERE = Path(os.environ.get("TIMMY_DIAGNOSTIC_SOURCES", Path.home() / ".cache/timmy-diagnostic"))

# Give the compiler its own writable cache. Candidate binaries never see it.
_BUILD_PROFILE = """
(version 1)
(deny default)
(import "dyld-support.sb")
(allow sysctl-read file-read-metadata process-fork)
(allow process-exec (subpath (param "GO")))
(allow file-read* file-map-executable (subpath (param "GO"))
    (subpath "/usr/lib") (subpath "/System") (literal "/dev/urandom"))
(allow file-read* file-write* (subpath (param "WORK"))
    (subpath (param "CACHE")) (literal "/dev/null"))
"""


@cache
def _goroot():
    root = subprocess.check_output(["go", "env", "GOROOT"], text=True).strip()
    return Path(root).resolve()


def _compile(work, diagnostics):
    if sys.platform != "darwin":
        raise RuntimeError("The isolated Go compiler requires macOS sandbox-exec")
    goroot = _goroot()
    cache_dir = HERE / ".gocache"
    cache_dir.mkdir(exist_ok=True, mode=0o700)
    (work / "tmp").mkdir()
    command = [
        "/usr/bin/sandbox-exec",
        "-D",
        f"GO={goroot}",
        "-D",
        f"CACHE={cache_dir}",
        "-D",
        f"WORK={work}",
        "-p",
        _BUILD_PROFILE,
        str(goroot / "bin/go"),
        "test",
        "-c",
        "-vet=off",
        "-mod=readonly",
        "-o",
        "suite",
        ".",
    ]
    try:
        result = subprocess.run(
            command,
            cwd=work,
            timeout=90,
            env={
                "CGO_ENABLED": "0",
                "GOTOOLCHAIN": "local",
                "GOPROXY": "off",
                "GOWORK": "off",
                "GOCACHE": str(cache_dir),
                "HOME": str(work),
                "TMPDIR": str(work / "tmp"),
                "PATH": str(goroot / "bin"),
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except subprocess.TimeoutExpired:
        if diagnostics is not None:
            diagnostics.append("Go compilation timed out")
        return False
    if diagnostics is not None and result.returncode:
        diagnostics.append(result.stderr[-2400:].decode(errors="replace"))
    if b"sandbox-exec:" in result.stderr or b"operation not permitted" in result.stderr:
        raise RuntimeError(result.stderr[:1024].decode(errors="replace"))
    return result.returncode == 0 and (work / "suite").is_file()
