"""Expose only the fixture, interpreter, system libraries and optional scratch."""

import shutil
from pathlib import Path


def linux_command(inputs, *, cwd, scratch=None):
    launcher = shutil.which("bwrap")
    if launcher is None:
        raise RuntimeError("Linux grading requires Bubblewrap with user namespaces")
    args = [
        launcher,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
    ]
    for path in [Path("/usr"), Path("/lib"), Path("/lib64"), Path("/bin"), *inputs]:
        if path.exists():
            args.extend(["--ro-bind", str(path), str(path)])
    if scratch is not None:
        args.extend(["--bind", str(scratch), str(scratch)])
    return [*args, "--chdir", str(cwd), "--"]
