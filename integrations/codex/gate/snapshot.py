"""Bounded snapshots of one approved, small Git project.

The caller approves the root and excludes secrets before capture. All worktree
entries, including ignored files, are inputs. Only the root .git is omitted.
"""

import hashlib
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .contracts import digest

_MAX_FILES = 1000
_MAX_BYTES = 10 * 1024 * 1024
_DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
_SECRETS = {".env", ".ssh", ".aws", ".netrc", ".git-credentials", "id_rsa", "id_ed25519"}


@dataclass(frozen=True)
class _File:
    content: bytes
    executable: bool


def fingerprint(root: Path) -> str:
    """Hash the worktree, HEAD and staged entries within a one-second budget."""
    return _read_project(root)[0]


def file_versions(root: Path):
    """Compare content without treating a change of Git index as a fix."""
    _, tree = _read_project(root)
    entries = _entries(tree)
    return digest(entries), {entry[0]: entry[1:] for entry in entries}


def capture(root: Path, destination: Path) -> str:
    """Create a private copy outside the project, or discard it on failure."""
    source = root.resolve(strict=True)
    target = destination.parent.resolve(strict=True) / destination.name
    if target.is_relative_to(source) or any(parent.samefile(source) for parent in target.parents):
        raise ValueError("snapshot destination inside project")

    expected, tree = _read_project(root)
    target.mkdir(mode=0o700)
    try:
        _write_tree(target, tree)
        if _read_tree(target, time.monotonic() + 1) != tree or fingerprint(root) != expected:
            raise ValueError("snapshot changed during capture")
    except BaseException:
        shutil.rmtree(target)
        raise
    return expected


def copy_digest(path: Path) -> str:
    return digest(_entries(_read_tree(path, time.monotonic() + 1)))


def changed_paths(before: Path, after: Path) -> list[str]:
    """Compare two captured worktrees, including both names of a rename."""
    baseline = _read_tree(before, time.monotonic() + 1)
    candidate = _read_tree(after, time.monotonic() + 1)
    paths = baseline.keys() | candidate.keys()
    return sorted(path for path in paths if path not in baseline or path not in candidate
                  or baseline[path] != candidate[path])


def _read_project(root: Path):
    deadline = time.monotonic() + 1
    if root.is_symlink() or not stat.S_ISDIR((root / ".git").lstat().st_mode):
        raise ValueError("expected a standalone Git project")
    if (root / ".arc").exists() or root.resolve() == (Path.home() / "arcadia").resolve():
        raise ValueError("monorepo snapshots are unsupported")
    head, index = _git_state(root, deadline)
    tree = _read_tree(root, deadline, project=True)
    result = digest({"head": head, "index": index, "tree": _entries(tree)})
    _remaining(deadline)
    return result, tree


def _entries(tree):
    entries = []
    for path in sorted(tree, key=str.encode):
        file = tree[path]
        if file is None:
            entries.append([path, "directory"])
        else:
            entries.append([path, "file", file.executable, hashlib.sha256(file.content).hexdigest()])
    return entries


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ValueError("snapshot exceeded one second")
    return remaining


def _git_state(root, deadline):
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}

    def git(*args, allow_missing=False):
        try:
            result = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, env=env,
                                    capture_output=True, timeout=_remaining(deadline))
        except subprocess.TimeoutExpired as cause:
            raise ValueError("snapshot exceeded one second") from cause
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
    try:
        info = index_path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise ValueError("unsupported Git index or index exceeds 10 MiB")
    index = git("ls-files", "--stage", "--sparse", "-z")
    if index.count(b"\0") > _MAX_FILES:
        raise ValueError("Git index exceeds 1000 files")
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


def _read_tree(root, deadline, *, project=False):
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
                if len(tree) >= 2 * _MAX_FILES or prefix.count("/") >= 128:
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
                if files > _MAX_FILES:
                    raise ValueError("worktree exceeds 1000 files")
                if info.st_size > _MAX_BYTES - size:
                    raise ValueError("worktree exceeds 10 MiB")
                content = _read_file(directory, entry.name, info)
                size += len(content)
                tree[path] = _File(content, bool(info.st_mode & stat.S_IXUSR))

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


def test_paths(tree, pattern):
    """The pilot reserves testdata for fixtures and uses it on both sides of a replay."""
    return [path for path in tree.rglob("*") if path.is_file()
            and (path.match(pattern) or "testdata" in path.relative_to(tree).parts[:-1])]


def test_files(tree, pattern):
    return {path.relative_to(tree).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in test_paths(tree, pattern)}
