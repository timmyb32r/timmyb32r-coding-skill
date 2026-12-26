"""Conservative evidence for resetting an ordinary review's retry budget."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import contracts, snapshot
from .tools import patch_paths, shell_command

_TEST = re.compile(r"(?:python3 (?:-B )?-m (?:unittest|pytest)|pytest|go test|cargo test|make test)(?: [-\w./]+)*")
CHECK_PREFIX = "review-check: "


def _sources(root, tree, names):
    """Keep only the file contents and identity. A chmod cannot prove a fix."""
    if not names or any(name not in tree or tree[name][0] != "file" for name in names):
        return {}
    return {contracts.digest([str(root), name]): tree[name][-1] for name in names}


def review_checks(cwd, lines, findings):
    """Bind each reviewer's check to the preceding objection and reviewed files."""
    requested = {}
    for i, line in enumerate(lines):
        if not i or not line.startswith(CHECK_PREFIX) or lines[i - 1].startswith(CHECK_PREFIX):
            continue
        files, _, command = line.removeprefix(CHECK_PREFIX).partition(" | ")
        if _TEST.fullmatch(command):
            requested[findings[i - 1]] = (command, {name.strip() for name in files.split(",")})
    if not requested or not Path(cwd).is_absolute():
        return {}
    try:
        root = Path(cwd).resolve()
        _, tree = snapshot.file_versions(root)
    except (ValueError, OSError):
        return {}
    return {finding: [contracts.digest(["Bash", command, str(root)]), sources]
            for finding, (command, names) in requested.items()
            if (sources := _sources(root, tree, names))}


@dataclass
class FixEvidence:
    """A rejected pair names the checks that can establish progress."""

    checks: dict = field(default_factory=dict)
    credited: list[str] = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    failed: str = ""
    before: str = ""
    after: str = ""
    finding: str = ""

    def record(self, checks):
        # A resumed reviewer may repeat an already credited finding.
        for finding, check in checks.items():
            if finding not in self.credited:
                self.checks.setdefault(finding, check)

    def observe(self, event, tool, call):
        if not self.checks or not call or tool not in ("Bash", "apply_patch"):
            return ""
        args = event.get("tool_input") or {}
        command = shell_command(args) if tool == "Bash" else args.get("command")
        if not isinstance(command, str) or args.get("workdir", event["cwd"]) != event["cwd"]:
            return ""
        root = Path(event["cwd"])
        if not root.is_absolute() or not (root / ".git").is_dir():
            return ""
        root = root.resolve()
        check = contracts.digest([tool, command, str(root)])
        if tool == "Bash" and not any(test == check for test, _ in self.checks.values()):
            return ""
        first = event["hook_event_name"] == "PreToolUse"
        if not first:
            earlier = self.pending.pop(call, None)
            if not earlier or earlier[0] != check:
                return ""
        try:
            version, tree = snapshot.file_versions(root)
            sources, rest = {}, ""
            if tool == "apply_patch":
                paths = {str(p.relative_to(root)) for p in patch_paths(command, str(root))}
                sources = _sources(root, tree, paths)
                rest = contracts.digest({name: entry for name, entry in tree.items() if name not in paths})
        except (ValueError, OSError):
            return ""
        if first:
            self.pending[call] = [check, version, sources, rest]
            return ""
        result = event.get("tool_response")
        if (not isinstance(result, dict) or result.get("session_id") or result.get("error")
                or result.get("success") is False or result.get("status", "completed") != "completed"):
            return ""
        code = result.get("exit_code", result.get("exitCode"))
        _, before, original, untouched = earlier
        if tool == "apply_patch":
            completed = type(code) is int and code == 0 or code is None and result.get("status") == "completed"
            if completed and before == self.before and rest == untouched:
                self._match_edit(original, sources, version)
        elif type(code) is int and version == before:
            if code:
                self.failed, self.before, self.after = check, version, ""
            elif check == self.failed and version == self.after and version != self.before:
                del self.checks[self.finding]
                self.credited.append(self.finding)
                self.failed = ""
                return version
        return ""

    def _match_edit(self, original, sources, version):
        if original.keys() != sources.keys() or any(sources[name] == value for name, value in original.items()):
            return
        for finding, (test, expected) in self.checks.items():
            if self.failed == test and original == expected:
                self.finding, self.after = finding, version
                return
