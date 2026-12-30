"""Conservative evidence for resetting an ordinary review's retry budget."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import contracts, snapshot
from .tools import literal_shell_command, patch_paths, shell_command

_TEST = re.compile(r"(?:python3 (?:-B )?-m (?:unittest|pytest)|pytest|go test|cargo test|make test)(?: [-\w./]+)*")
CHECK_PREFIX = "review-check: "
_NAMED_CASE = re.compile(r"python3 -B -m unittest ((?:[a-zA-Z_]\w*\.)*test_\w+)\.\w+\.test_\w+", re.ASCII)
_UNMARKED = "named-regression"


def _sources(root, tree, names):
    """Keep only the file contents and identity. A chmod cannot prove a fix."""
    if not names or any(name not in tree or tree[name][0] != "file" for name in names):
        return {}
    return {contracts.digest([str(root), name]): tree[name][-1] for name in names}


def _review_scope(cwd, files, finding):
    """Use a single Git root. An external relative path needs an exact link in the objection."""
    paths = [Path(name.strip()) for name in files.split(",")]
    if any(".." in path.parts or ".git" in path.parts for path in paths):
        raise ValueError("Invalid reviewed path")
    absolute = all(path.is_absolute() for path in paths)
    declared = set(paths) if absolute else set()
    if absolute:
        root = next(parent for parent in paths[0].parents if (parent / ".git").exists())
        if any(path.resolve() != path for path in paths):
            raise ValueError("Unresolved reviewed path")
        paths = [path.relative_to(root) for path in paths]
    else:
        if any(path.is_absolute() for path in paths):
            raise ValueError("Mixed path formats")
        root = Path(cwd).resolve()
    targets = re.findall(r"\]\((</[^<>\n]+>|/[^()<>\n]+)\)", finding)
    links = (Path(re.sub(r":[0-9]+$", "", target.strip("<>"))) for target in targets)
    # An exact link already names the file, even when another source shares its suffix.
    candidates = {link.parents[len(path.parts) - 1] for link in links if link not in declared for path in paths
                  if path.parts and link.parts[-len(path.parts):] == path.parts}
    if candidates:
        if len(candidates) != 1 or (absolute and root not in candidates):
            raise ValueError("Ambiguous reviewed project")
        root, = candidates
    if root.resolve() != root:
        raise ValueError("Unresolved reviewed project")
    return root, {str(path) for path in paths}


def review_checks(cwd, findings):
    """Bind each reviewer's check to the preceding objection and reviewed files."""
    if not Path(cwd).is_absolute():
        return {}
    requested = {}
    lines = list(findings.values())
    ids = list(findings)
    for i, line in enumerate(lines):
        if not i or not line.startswith(CHECK_PREFIX) or lines[i - 1].startswith(CHECK_PREFIX):
            continue
        files, _, command = line.removeprefix(CHECK_PREFIX).partition(" | ")
        if command == "make check" or _TEST.fullmatch(command):
            requested[ids[i - 1]] = (command, files, lines[i - 1])
    checks = {}
    trees = {}
    for finding, (command, files, message) in requested.items():
        try:
            root, names = _review_scope(cwd, files, message)
            if root not in trees:
                trees[root] = snapshot.file_versions(root)[1]
            if sources := _sources(root, trees[root], names):
                checks[finding] = [contracts.digest(["Bash", command, str(root)]), sources]
        except (ValueError, OSError, StopIteration):
            continue
    return checks


@dataclass
class FixEvidence:
    """Track one failed test, its source edit and the same test passing."""

    checks: dict = field(default_factory=dict)
    credited: list[str] = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    failed: str = ""
    before: str = ""
    after: str = ""
    finding: str = ""
    project: str = ""

    def __post_init__(self):
        # A partial observation without a directory cannot prove a fix. The operation
        # itself still owns its reply and must be allowed to finish.
        self.pending = {call: entry for call, entry in self.pending.items()
                        if isinstance(entry, dict) and "cwd" in entry and "root" in entry}

    def record(self, checks):
        if checks and self.project and not self.checks:
            self.failed = self.after = self.project = ""
        # A resumed reviewer may repeat an already credited finding.
        for finding, check in checks.items():
            if finding not in self.credited:
                self.checks.setdefault(finding, check)

    def observe(self, event, tool, call):
        if not call or tool not in ("Bash", "apply_patch"):
            return ""
        if not self.checks and not self.project and (self.credited or tool != "Bash"):
            return ""
        args = event.get("tool_input")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return ""
        command = literal_shell_command(shell_command(args)) if tool == "Bash" else args.get("command", args.get("patch"))
        if not isinstance(command, str) or (tool == "apply_patch" and args.get("patch", command) != command):
            return ""
        first = event["hook_event_name"] == "PreToolUse"
        cwd = event["cwd"]
        earlier = None if first else self.pending.pop(call, None)
        if not first and (not earlier or earlier["cwd"] != contracts.digest(cwd)):
            return ""
        workdir = args.get("workdir", cwd)
        if not isinstance(workdir, str):
            return ""
        if not first and not args and tool == "Bash":
            workdir = earlier["root"]
        if workdir == ".":
            workdir = cwd
        if tool == "apply_patch" and self.project and workdir == cwd:
            workdir = self.project
        root = Path(workdir)
        if not root.is_absolute() or not (root / ".git").exists():
            return ""
        root = root.resolve()
        if tool == "apply_patch" and self.project and root != Path(self.project):
            return ""
        check = contracts.digest([tool, command, str(root)])
        if not first:
            if tool == "Bash" and not args:
                # Desktop can omit the command in the matching reply.
                check = earlier["check"]
            if earlier["check"] != check or earlier["root"] != str(root):
                return ""
        case = ""
        if tool == "Bash" and not self.checks:
            if first:
                match = _NAMED_CASE.fullmatch(command)
                if not match:
                    return ""
                case = match[1].replace(".", "/") + ".py"
            else:
                case = earlier["case"]
                if not case:
                    return ""
        elif tool == "Bash" and not any(test == check for test, _ in self.checks.values()):
            return ""
        try:
            version, tree = snapshot.file_versions(root)
            sources, rest = {}, ""
            if case and not _sources(root, tree, {case}):
                return ""
            if tool == "apply_patch":
                patch_dir = args.get("workdir", cwd)
                paths = {str(p.relative_to(root)) for p in patch_paths(command, patch_dir if patch_dir != "." else cwd)}
                if self.project and not self.checks:
                    if len(paths) != 1:
                        return ""
                    name = Path(next(iter(paths))).name
                    if not name.endswith(".py") or name.startswith("test_") or name.endswith("_test.py"):
                        return ""
                sources = _sources(root, tree, paths)
                rest = contracts.digest({name: entry for name, entry in tree.items() if name not in paths})
        except (ValueError, OSError):
            return ""
        if first:
            self.pending[call] = dict(check=check, version=version, sources=sources,
                                      rest=rest, root=str(root), cwd=contracts.digest(cwd), case=case)
            return ""
        result = event.get("tool_response")
        if (not isinstance(result, dict) or result.get("session_id") or result.get("error")
                or result.get("success") is False):
            return ""
        code = result.get("exit_code", result.get("exitCode"))
        if result.get("status", "completed") != "completed":
            make_check = contracts.digest(["Bash", "make check", str(root)])
            failed = code == 1 or (check == make_check and code == 2)
            if not (tool == "Bash" and result["status"] == "failed" and type(code) is int and failed):
                return ""
        before = earlier["version"]
        if tool == "apply_patch":
            completed = type(code) is int and code == 0 or code is None and result.get("status") == "completed"
            if completed and before == self.before and rest == earlier["rest"]:
                self._match_edit(earlier["sources"], sources, version)
        elif type(code) is int and version == before:
            if code:
                if case and code != 1:
                    return ""
                self.project = str(root)
                self.failed, self.before, self.after = check, version, ""
            elif (check == self.failed and version == self.after and version != self.before
                  and (not self.checks or self.finding in self.checks)):
                self.checks.pop(self.finding, None)
                self.project = ""
                self.credited.append(self.finding)
                self.failed = ""
                return version
        return ""

    def _match_edit(self, original, sources, version):
        if not original or original.keys() != sources.keys() or any(sources[name] == value for name, value in original.items()):
            return
        if self.project and not self.checks:
            self.finding, self.after = _UNMARKED, version
            return
        for finding, (test, expected) in self.checks.items():
            if self.failed == test and original == expected:
                self.finding, self.after = finding, version
                return
