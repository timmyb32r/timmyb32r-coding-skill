"""Install a fresh Codex profile and the local command without replacing settings."""

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent


def install(profile: Path | None):
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME", home / ".codex"))
    local = home / ".local"
    scripts = local / "share" / "timmy-review"
    state = home / ".cache" / "timmy-review"
    command = local / "bin" / "timmy-gate"
    if not codex.is_absolute():
        raise ValueError("CODEX_HOME must be absolute")

    files = {
        scripts / "review_hook.py": SOURCE / "review_hook.py",
        scripts / "timmy_gate.py": SOURCE / "timmy_gate.py",
        scripts / "gate_mcp.py": SOURCE / "gate_mcp.py",
        scripts / "timmy_tester.toml": SOURCE / "timmy_tester.toml",
        codex / "hooks.json": SOURCE / "hooks.json",
    }
    for role in ("timmy_reviewer", "timmy_architect", "timmy_tester"):
        name = role + ".toml"
        files[codex / "agents" / name] = SOURCE / name
    for module in (SOURCE / "gate").glob("*.py"):
        files[scripts / "gate" / module.name] = module
    if profile:
        files[state / "profile.json"] = profile

    # Python's isolated mode excludes the script directory as well as the project.
    bootstrap = ("import runpy,sys;sys.path.insert(0,sys.argv.pop(1));"
                 "runpy.run_module('timmy_gate',run_name='__main__')")
    launcher = shlex.join([sys.executable, "-I", "-B", "-c", bootstrap, str(scripts)])
    contents = {path: source.read_bytes() for path, source in files.items()}
    contents[command] = f'#!/bin/sh\nexec {launcher} "$@"\n'.encode()
    # The client's PATH may resolve python3 to a different interpreter.
    hooks = json.loads(contents[codex / "hooks.json"])
    for entries in hooks["hooks"].values():
        for entry in entries:
            for handler in entry["hooks"]:
                handler["command"] = handler["command"].replace("python3 ", shlex.quote(sys.executable) + " ", 1)
    contents[codex / "hooks.json"] = json.dumps(hooks, indent=2).encode()
    for path in contents:
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Existing installation file: {path}")
        for parent in path.parents:
            if parent.is_symlink():
                raise ValueError(f"Unexpected link: {parent}")

    created = []
    try:
        for path, data in contents.items():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as stream:
                created.append(path)
                stream.write(data)
            if path == command:
                path.chmod(0o700)
    except OSError:
        for path in created:
            path.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, help="copy an approved project profile to private storage")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        install(args.profile)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
