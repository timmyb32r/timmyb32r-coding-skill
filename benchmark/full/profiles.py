"""Freeze the six benchmark profiles once, then install from the private snapshot."""

from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import stat
import tempfile
import tomllib

import yaml

from . import profiles_github
from .artifacts import digest, read_json, write_json, write_text


ROOT = Path(__file__).resolve().parents[2]
_NAMES = {
    "timmy": "Timmy", "vanilla": "Codex без профиля", "ousterhout": "Остерхаут (CS 190)",
    "api": "97 API Design", "matt": "Matt Pocock · Codebase Design", "ecc": "ECC Architect",
}
_REMOTE = {
    "api": ("oribarilan/97", ("skills/api-design/SKILL.md", "skills/api-design/principles.md")),
    "matt": ("mattpocock/skills", (
        "skills/engineering/codebase-design/SKILL.md",
        "skills/engineering/codebase-design/DEEPENING.md",
        "skills/engineering/codebase-design/DESIGN-IT-TWICE.md",
    )),
    "ecc": ("affaan-m/ECC", (
        "agents/architect.md", "skills/tdd-workflow/SKILL.md", "skills/verification-loop/SKILL.md",
        ".codex/agents/reviewer.toml", "hooks/codex-hooks.json", ".mcp.json",
    )),
}
_TIMMY_SKILLS = ("timmy-code-style", "timmy-posd", "timmy-ui")
_TIMMY_FILES = ("install.sh", *(
    f"integrations/codex/{name}" for name in (
        "install_gate.py", "review_hook.py", "timmy_gate.py", "gate_mcp.py", "hooks.json",
        "timmy_tester.toml", "timmy_reviewer.toml", "timmy_architect.toml",
    )
))
_OUSTERHOUT = "8bd61cb771ac74f19a2ea3af0d91e8d6f073647cdbbbf625783e84407c91f2b9"
_REVIEWER = ".codex/agents/reviewer.toml"
_ECC_CONFIG = """[agents.reviewer]
description = "Review correctness, security, behavioral regressions and missing tests."
config_file = "agents/reviewer.toml"
"""


def freeze(root: Path) -> dict:
    """Publish a complete snapshot at a new path. A retry verifies it offline.

    The caller owns the private directory and compares the returned manifest with
    the run plan on resume. A missing source or invalid profile publishes nothing.
    """
    if root.is_symlink() or root.exists():
        manifest = _manifest(root)
        for arm, profile in manifest.items():
            _verify(root / arm, arm, profile)
        return manifest

    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as directory:
        stage = Path(directory) / "profiles"
        manifest = {}
        for arm in _NAMES:
            files, revision = _load(arm, Path(directory))
            manifest[arm] = _profile(arm, files, revision)
            (stage / arm).mkdir(mode=0o700, parents=True)
            for path, content in files.items():
                write_text(stage / arm / path, content)
        write_json(stage / "manifest.json", manifest)
        stage.rename(root)
    return manifest


def _load(arm, directory):
    if arm in _REMOTE:
        repo, paths = _REMOTE[arm]
        revision, files = profiles_github.fetch(repo, paths, directory)
        return files, revision
    if arm == "vanilla":
        return {}, "default"
    if arm == "ousterhout":
        text = read_json(ROOT / "benchmark/try08/scores.json")["ousterhout"]
        return {"ousterhout.md": text}, _OUSTERHOUT

    files = {path: _read(ROOT / path) for path in _TIMMY_FILES}
    for name in _TIMMY_SKILLS:
        path = f"skills/{name}"
        skill = _tree(ROOT / path)
        if not skill.get("SKILL.md") or not skill.get("agents/openai.yaml"):
            raise ValueError(f"Incomplete Timmy skill: {name}")
        files.update({f"{path}/{file}": text for file, text in skill.items()})
    gate = ROOT / "integrations/codex/gate"
    if gate.is_symlink() or not (gate / "__init__.py").is_file():
        raise ValueError("Missing Timmy gate package")
    for module in gate.glob("*.py"):
        files[module.relative_to(ROOT).as_posix()] = _read(module)
    return files, None


def _profile(arm, files, revision, *, instructions=""):
    hashes = {path: sha256(content.encode()).hexdigest() for path, content in files.items()}
    profile = dict(name=_NAMES[arm], revision=revision, developer_instructions="", config="")
    if arm in _REMOTE:
        repo, paths = _REMOTE[arm]
        if files.keys() != set(paths) or not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError(f"Invalid source or revision for {arm}")
        profile["source"] = f"https://github.com/{repo}/blob/{revision}/{paths[0]}"
        if arm == "ecc":
            _configure_ecc(profile, files)
        else:
            name = Path(paths[0]).parent.name
            _body(files[paths[0]], name)
            profile["developer_instructions"] = f"Use the ${name} skill and follow its instructions and references."
    elif arm == "timmy":
        profile["source"] = "skills/, integrations/codex/, install.sh"
        profile["revision"] = digest(hashes)
        if instructions:
            profile.update(developer_instructions=instructions, files=hashes)
    elif arm == "ousterhout":
        if hashes != {"ousterhout.md": _OUSTERHOUT} or revision != _OUSTERHOUT:
            raise ValueError("Changed CS 190 profile from try08")
        profile["source"] = "https://web.stanford.edu/~ouster/cgi-bin/cs190-winter18/lectures.php"
        profile["developer_instructions"] = files["ousterhout.md"]
    else:
        if files or revision != "default":
            raise ValueError("Unexpected Vanilla profile")
        profile["source"] = "Codex"
    profile["sha256"] = digest(dict(arm=arm, profile=profile, files=hashes))
    return profile


def verify_timmy_installation(frozen, home, python):
    """Compare the live installation to the frozen edition, including the rewritten hooks."""
    source = frozen / "integrations/codex"
    codex = home / ".codex"
    scripts = home / ".local/share/timmy-review/live"
    roles = {path.name: _read(path) for path in source.glob("timmy_*.toml")}
    installed = _tree(scripts)
    expected = {name: _read(source / name) for name in ("gate_mcp.py", "review_hook.py", "timmy_gate.py",
                                                        "timmy_tester.toml")}
    expected.update({f"gate/{name}": text for name, text in _tree(source / "gate").items()})
    if (installed != expected or _tree(codex / "agents") != roles
            or _tree(home / ".agents/skills") != _tree(frozen / "skills")):
        raise ValueError("Installed Timmy files differ from the frozen edition")
    hooks = read_json(source / "hooks.json")
    for entries in hooks["hooks"].values():
        for entry in entries:
            for handler in entry["hooks"]:
                command = handler["command"].replace("python3 ", shlex.quote(str(python)) + " ", 1)
                handler["command"] = command.replace("/timmy-review/review_hook.py",
                                                     "/timmy-review/live/review_hook.py")
    if read_json(codex / "hooks.json") != hooks:
        raise ValueError("Installed hooks differ from the frozen edition")


def _body(text, name):
    header, separator, body = text.replace("\r\n", "\n").partition("\n---\n")
    if not header.startswith("---\n") or not separator or not body.strip():
        raise ValueError(f"Missing front matter or body: {name}")
    try:
        fields = yaml.safe_load(header)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid front matter: {name}") from error
    if not isinstance(fields, dict) or fields.get("name") != name:
        raise ValueError(f"Unexpected profile name: {name}")
    return body


def _configure_ecc(profile, files):
    role = _body(files["agents/architect.md"], "architect")
    for skill in ("tdd-workflow", "verification-loop"):
        _body(files[f"skills/{skill}/SKILL.md"], skill)
    _reviewer(files[_REVIEWER])
    profile["developer_instructions"] = role + """
Apply $tdd-workflow before editing. Use the project's Go or Python test runner and
record the failing and passing tests. Run $verification-loop with the local project
tools, report the evidence and any blocked checks, and ask the read-only reviewer
agent to review the changes. Address its findings before submitting.
"""
    profile["config"] = _ECC_CONFIG
    # The native plugin's startup and browser integrations are outside this role.
    hooks = json.loads(files["hooks/codex-hooks.json"])
    servers = json.loads(files[".mcp.json"])
    if (not isinstance(hooks, dict) or not isinstance(hooks.get("hooks"), dict)
            or hooks["hooks"].keys() != {"SessionStart"}
            or not isinstance(servers, dict) or not isinstance(servers.get("mcpServers"), dict)
            or servers["mcpServers"].keys() != {"chrome-devtools"}):
        raise ValueError("Unexpected ECC integrations")
    profile["integrations"] = {"SessionStart": False, "chrome-devtools": False}


def _reviewer(text):
    settings = tomllib.loads(text)
    if (settings.keys() != {"model", "model_reasoning_effort", "sandbox_mode", "developer_instructions"}
            or settings["sandbox_mode"] != "read-only"
            or not isinstance(settings["developer_instructions"], str)
            or not settings["developer_instructions"].strip()):
        raise ValueError("Unexpected ECC reviewer configuration")
    settings.update(model="gpt-6.2-sol", model_reasoning_effort="medium")
    return "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in settings.items())


def install(arm: str, frozen: Path, home: Path) -> str:
    """Verify root/arm, install only its text skills and role in a fresh private home.

    Return the developer instructions for the caller's private Codex config.
    Timmy uses its own installer from the snapshot. Vanilla has no additions.
    """
    if arm not in _NAMES or frozen.name != arm:
        raise ValueError("Unexpected profile directory")
    profile = _manifest(frozen.parent)[arm]
    files = _verify(frozen, arm, profile)
    if arm in _REMOTE:
        _install(home, files)
    return profile["developer_instructions"]


def _install(home, files):
    if home.is_symlink() or not home.is_dir():
        raise ValueError("Expected a private home directory")
    targets = [home / ".agents/skills", home / ".codex/agents"]
    for target in targets:
        if target.parent.is_symlink() or target.is_symlink() or target.exists():
            raise ValueError(f"Existing profile or link in {target.relative_to(home)}")
    with tempfile.TemporaryDirectory(dir=home) as directory, ExitStack() as rollback:
        stage = Path(directory)
        for path, content in files.items():
            if path.startswith("skills/"):
                write_text(stage / ".agents" / path, content)
        if _REVIEWER in files:
            write_text(stage / _REVIEWER, _reviewer(files[_REVIEWER]))
        for target in targets:
            source = stage / target.relative_to(home)
            if source.is_dir():
                if not target.parent.exists():
                    target.parent.mkdir(mode=0o700)
                    rollback.callback(target.parent.rmdir)
                source.rename(target)
                rollback.callback(target.rename, source)
        rollback.pop_all()


def _manifest(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid frozen profile directory")
    path = root / "manifest.json"
    _check_file(path)
    manifest = read_json(path)
    if not isinstance(manifest, dict) or manifest.keys() != _NAMES.keys():
        raise ValueError("Incomplete profile manifest")
    return manifest


def _verify(root, arm, saved):
    files = _tree(root)
    if (not isinstance(saved, dict) or not isinstance(saved.get("revision"), str)
            or not isinstance(saved.get("developer_instructions"), str)
            or saved != _profile(arm, files, saved["revision"], instructions=saved["developer_instructions"])):
        raise ValueError(f"Changed profile: {arm}")
    return files


def _tree(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Missing profile directory: {root.name}")
    files = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unexpected link in profile: {path.name}")
        if not path.is_dir():
            files[path.relative_to(root).as_posix()] = _read(path)
    return files


def _check_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"Expected a regular profile file: {path.name}")


def _read(path):
    _check_file(path)
    return path.read_bytes().decode("utf-8")
