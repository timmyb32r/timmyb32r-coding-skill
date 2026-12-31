"""Bounded snapshots of one approved standalone Git project.

The caller approves the root and excludes secrets before capture. All worktree
entries, including ignored files, are inputs. Only the root .git is omitted.
"""

import hashlib
import os
import shutil
import stat
import subprocess
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from . import project
from .contracts import digest

_DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
_SECRETS = {".env", ".ssh", ".aws", ".netrc", ".git-credentials", "id_rsa", "id_ed25519"}


@dataclass(frozen=True)
class _Limits:
    files: int
    mib: int
    seconds: float

    @property
    def bytes(self):
        return self.mib * 1024 * 1024


_DEFAULT = _Limits(1000, 10, 1)
# Admission checks the live tree and both copies within a single six-second hook.
_PROJECT = _Limits(10000, 128, 1.5)
_read_limits = ContextVar("project_read_limits", default=_PROJECT)


@contextmanager
def verification_reads():
    """The MCP server can wait for disk I/O. Hook admission still has a six-second deadline."""
    guard = _read_limits.set(_Limits(_PROJECT.files, _PROJECT.mib, 5))
    try:
        yield
    finally:
        _read_limits.reset(guard)


def _limits(profile):
    return _read_limits.get() if project.enabled(profile) else _DEFAULT


def exceeds_default_size(files, size_bytes):
    return files > _DEFAULT.files or size_bytes > _DEFAULT.bytes


@dataclass(frozen=True)
class _File:
    sha256: str
    executable: bool
    content: bytes | None = field(compare=False)


def fingerprint(root: Path, *, profile=None) -> str:
    """Hash the worktree, HEAD and staged entries within the profile's budget."""
    return _read_project(root, _limits(profile))[0]


def project_file(root: Path, name: str, *, profile, baseline: str | None) -> bytes | None:
    """Return one file from the same bounded read that establishes its project fingerprint."""
    if baseline is None and not (root / name).exists():
        return None
    current, tree = _read_project(root, _limits(profile), keep_contents=True)
    if baseline is not None and current != baseline:
        raise ValueError("baseline changed before reading project file")
    if name not in tree:
        return None
    if tree[name] is None:
        raise ValueError("expected a regular project file")
    return tree[name].content


def file_versions(root: Path):
    """Compare content without treating a change of Git index as a fix."""
    _, _, tree = _project_state(root, _PROJECT, allow_worktree=True)
    entries = _entries(tree)
    return digest(entries), {entry[0]: entry[1:] for entry in entries}


def capture(root: Path, destination: Path, *, profile=None) -> str:
    """Create a private copy outside the project, or discard it on failure."""
    source = root.resolve(strict=True)
    target = destination.parent.resolve(strict=True) / destination.name
    if target.is_relative_to(source) or any(parent.samefile(source) for parent in target.parents):
        raise ValueError("snapshot destination inside project")

    limits = _limits(profile)
    expected, tree = _read_project(root, limits, keep_contents=True)
    target.mkdir(mode=0o700)
    try:
        _write_tree(target, tree)
        saved = _read_tree(target, time.monotonic() + limits.seconds, limits)
        if saved != tree or fingerprint(root, profile=profile) != expected:
            raise ValueError("snapshot changed during capture")
    except BaseException:
        shutil.rmtree(target)
        raise
    return expected


def copy_digest(path: Path) -> str:
    # Copies were already bounded on capture. A changed copy cannot match its stored digest.
    limits = _read_limits.get()
    return digest(_entries(_read_tree(path, time.monotonic() + limits.seconds, limits)))


def changed_paths(before: Path, after: Path) -> list[str]:
    """Compare two captured worktrees, including both names of a rename."""
    limits = _read_limits.get()
    baseline = _read_tree(before, time.monotonic() + limits.seconds, limits)
    candidate = _read_tree(after, time.monotonic() + limits.seconds, limits)
    paths = baseline.keys() | candidate.keys()
    return sorted(path for path in paths if path not in baseline or path not in candidate
                  or baseline[path] != candidate[path])


def replacement_fingerprint(root, name, content, *, profile, baseline):
    """Predict one root file replacement without losing the Git or worktree bindings."""
    if Path(name).name != name or name in (".git", ".."):
        raise ValueError("Expected a root file")
    _check_name(name)
    limits = _limits(profile)
    head, index, tree = _project_state(root, limits, keep_contents=True)
    if _project_digest(head, index, tree) != baseline:
        raise ValueError("Project changed before the replacement")
    if name in tree and tree[name] is None:
        raise ValueError("Expected a regular project file")
    tree[name] = _File(hashlib.sha256(content).hexdigest(), False, content)
    files = [file for file in tree.values() if file is not None]
    if len(tree) > 2 * limits.files or len(files) > limits.files or sum(len(file.content) for file in files) > limits.bytes:
        raise ValueError("Replacement would exceed the project snapshot limits")
    return _project_digest(head, index, tree)


def _project_digest(head, index, tree):
    return digest({"head": head, "index": index, "tree": _entries(tree)})


def _read_project(root: Path, limits, *, keep_contents=False):
    head, index, tree = _project_state(root, limits, keep_contents=keep_contents)
    return _project_digest(head, index, tree), tree


def _project_state(root: Path, limits, *, keep_contents=False, allow_worktree=False):
    deadline = time.monotonic() + limits.seconds
    mode = (root / ".git").lstat().st_mode
    if root.is_symlink() or not (stat.S_ISDIR(mode) or allow_worktree and stat.S_ISREG(mode)):
        raise ValueError("expected a standalone Git project")
    if (root / ".arc").exists() or root.resolve() == (Path.home() / "arcadia").resolve():
        raise ValueError("monorepo snapshots are unsupported")
    head, index = _git_state(root, deadline, limits)
    tree = _read_tree(root, deadline, limits, project=True, keep_contents=keep_contents)
    _remaining(deadline)
    return head, index, tree


def _entries(tree):
    entries = []
    for path in sorted(tree, key=str.encode):
        file = tree[path]
        if file is None:
            entries.append([path, "directory"])
        else:
            entries.append([path, "file", file.executable, file.sha256])
    return entries


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("snapshot time budget exceeded")
    return remaining


def _git_state(root, deadline, limits):
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}

    def git(*args, allow_missing=False):
        try:
            result = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, env=env,
                                    capture_output=True, timeout=_remaining(deadline))
        except subprocess.TimeoutExpired as cause:
            raise ValueError("snapshot time budget exceeded") from cause
        if result.returncode == 1 and allow_missing:
            return None
        if result.returncode:
            raise ValueError("cannot read Git state")
        return result.stdout

    if git("rev-parse", "--show-toplevel") != os.fsencode(root.resolve()) + b"\n":
        raise ValueError("expected Git worktree root")
    head = git("rev-parse", "--verify", "--quiet", "HEAD", allow_missing=True)
    if head is None:
        head = git("symbolic-ref", "HEAD")
    index_path = root / ".git" / "index"
    if (root / ".git").is_file():
        # A linked worktree has a private index, separate from the main checkout.
        git_dir = Path(os.fsdecode(git("rev-parse", "--absolute-git-dir").rstrip(b"\n")))
        link = git_dir / "gitdir"
        expected = os.fsencode(root / ".git") + b"\n"
        info = link.lstat()
        if (git_dir.parent.name != "worktrees" or not stat.S_ISREG(info.st_mode)
                or info.st_size != len(expected) or link.read_bytes() != expected):
            raise ValueError("expected a registered Git worktree")
        index_path = git_dir / "index"
    try:
        info = index_path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_size > limits.bytes:
            raise ValueError(f"unsupported Git index or index exceeds {limits.mib} MiB")
    index = git("ls-files", "--stage", "--sparse", "-z")
    if index.count(b"\0") > limits.files:
        raise ValueError(f"Git index exceeds {limits.files} files")
    for entry in index.split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        mode, _, stage = metadata.split()
        if mode not in (b"100644", b"100755") or stage != b"0":
            raise ValueError("unsupported Git entry or merge conflict")
        _check_name(path.decode())
    return head.decode(), hashlib.sha256(index).hexdigest()


def _check_name(path):
    for name in path.casefold().split("/"):
        if name in _SECRETS or name.endswith((".key", ".pem", ".p12")):
            raise ValueError("potential secret in project")


def _read_tree(root, deadline, limits, *, project=False, keep_contents=False):
    tree = {}
    files = 0
    size = 0

    def visit(directory, prefix):
        nonlocal files, size
        with os.scandir(directory) as entries:
            for entry in entries:
                _remaining(deadline)
                if entry.name.casefold() == ".git":
                    if project and not prefix and entry.name == ".git":
                        continue
                    raise ValueError("nested Git repository")
                path = prefix + entry.name
                _check_name(path)
                if len(tree) >= 2 * limits.files or prefix.count("/") >= 128:
                    raise ValueError("too many worktree entries")
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    tree[path] = None
                    child = os.open(entry.name, _DIRECTORY, dir_fd=directory)
                    try:
                        visit(child, path + "/")
                    finally:
                        os.close(child)
                    continue
                if not stat.S_ISREG(info.st_mode) or not info.st_mode & stat.S_IRUSR:
                    raise ValueError("unsupported or unreadable worktree entry")
                files += 1
                if files > limits.files:
                    raise ValueError(f"worktree exceeds {limits.files} files")
                if info.st_size > limits.bytes - size:
                    raise ValueError(f"worktree exceeds {limits.mib} MiB")
                content = _read_file(directory, entry.name, info)
                size += len(content)
                tree[path] = _File(hashlib.sha256(content).hexdigest(), bool(info.st_mode & stat.S_IXUSR),
                                   content if keep_contents else None)

    directory = os.open(root, _DIRECTORY)
    try:
        visit(directory, "")
    finally:
        os.close(directory)
    _remaining(deadline)
    return tree


def _read_file(directory, name, info):
    def unchanged():
        # A read may update atime on an otherwise unchanged file.
        current = os.fstat(descriptor)
        return (os.path.samestat(info, current) and info.st_mode == current.st_mode
                and info.st_size == current.st_size and info.st_mtime_ns == current.st_mtime_ns
                and info.st_ctime_ns == current.st_ctime_ns)

    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        if not unchanged():
            raise ValueError("file changed before reading")
        content = stream.read(info.st_size + 1)
        if len(content) != info.st_size or not unchanged():
            raise ValueError("file changed during reading")
    return content


def _write_tree(target, tree):
    for path, file in tree.items():
        destination = target / path
        if file is None:
            destination.mkdir(mode=0o700)
            continue
        mode = 0o700 if file.executable else 0o600
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(file.content)


def review_copies_match(state):
    result = state["result"]
    return (copy_digest(Path(state["base_path"])) == state["base_copy"]
            and copy_digest(Path(result["candidate_path"])) == result["candidate_copy"])


def is_test_path(path, pattern):
    """Match a project-relative test file or a fixture inside testdata."""
    return path.match(pattern) or "testdata" in path.parts[:-1]


def test_paths(tree, pattern):
    return [path for path in tree.rglob("*") if path.is_file()
            and is_test_path(path.relative_to(tree), pattern)]


def test_files(tree, pattern):
    return {path.relative_to(tree).as_posix(): _test_file_digest(path) for path in test_paths(tree, pattern)}


def _test_file_digest(path):
    executable = bool(path.stat().st_mode & stat.S_IXUSR)
    return digest([executable, hashlib.sha256(path.read_bytes()).hexdigest()])
