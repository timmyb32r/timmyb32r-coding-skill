"""Install the Codex skills, review hooks, roles and command without replacing settings."""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parents[1]
SKILL_PROTOCOL = (
    "timmy-code-style/SKILL.md",
    "timmy-posd/SKILL.md",
    "timmy-ui/SKILL.md",
    "timmy-code-style/references/gate.md",
    "timmy-code-style/references/review.md",
    "timmy-code-style/references/architecture-review.md",
)


def install(profiles: list[Path] | None):
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME", home / ".codex"))
    skills = home / ".agents" / "skills"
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
    protocol = {skills / name: (ROOT / "skills" / name).read_bytes() for name in SKILL_PROTOCOL}
    if profiles:
        sys.path.insert(0, str(SOURCE))
        from gate.client import expected_hooks
        from gate.contracts import canonical, decode
        from gate.hook import select_project
        registry = [dict(decode(path.read_bytes()), managed=True) for path in profiles]
        select_project(registry, home)
        contents[state / "profile.json"] = canonical(registry)
        manifest = {"hooks": expected_hooks(hooks), "files": {
            str(path): hashlib.sha256(data).hexdigest() for path, data in (contents | protocol).items()
        }}
        contents[state / "installation.json"] = canonical(manifest)
    for path in (*contents, *protocol):
        if path in contents and path.exists():
            raise FileExistsError(f"Existing installation file: {path}")
        for parent in (path, *path.parents):
            if parent.is_symlink():
                raise ValueError(f"Unexpected link: {parent}")

    with ExitStack() as rollback:
        directories = {parent for path in contents for parent in path.parents}
        directories.update((skills, *skills.parents))
        for directory in sorted(directories):
            if not directory.is_dir():
                directory.mkdir(mode=0o700)
                rollback.callback(directory.rmdir)
        for path, data in contents.items():
            with path.open("xb") as stream:
                rollback.callback(path.unlink)
                stream.write(data)
            path.chmod(0o700 if path == command else 0o600)

        # The shell installer owns skill checks and rollback. Keep it last and
        # pass no prefix so it also rejects duplicates under CODEX_HOME.
        result = subprocess.run(["sh", ROOT / "install.sh"], stdout=subprocess.DEVNULL,
                                env={**os.environ, "SKILL_MODEL": "codex"})
        if result.returncode:
            raise ValueError("Codex skill installation failed")
        rollback.pop_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, action="append", help="add one approved project profile")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        install(args.profile)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
