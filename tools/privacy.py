"""Inspect a public tree without printing paths, matched text or scanner logs."""

import argparse
import gzip
import hashlib
import ipaddress
import json
import os
import re
import stat
import string
import subprocess
import sys
import tempfile
import unicodedata
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE = 5 << 20
MAX_TOTAL = 96 << 20
SUFFIXES = set(
    ".md .py .go .java .rs .h .hpp .cc .cpp .txt .json .yaml .yml .toml .html .sh .css .js".split()
)
SPECIAL = {"Dockerfile", "Makefile", "LICENSE", ".gitignore", ".gitattributes", "go.mod", "go.sum"}
SIGNALS = {
    "local-path": r"(?i)(?:[/\\](?:users|home|private[/\\]tmp|volumes|tmp|root)[/\\]|\b[a-z]:[/\\]|~[/\\]|file[:]//)",
    "mail": r"[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+",
    "network": r"(?i)(?:\b\d{1,3}(?:\.\d{1,3}){3}\b|https?://[^/\s]+\.(?:internal|local|corp)\b)",
    "private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "credential": r"""(?i)(?:\b(?:password|passwd|secret|access_token|api[_-]?key|token)["']?\s*[:=]\s*["']?[\w+/=-]{8,}|\bbearer\s+[\w./+=-]{10,}|://[^/\s]+:[^/\s@]+@)""",
    "token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|AKIA[A-Z0-9]{16}|sk-[A-Za-z0-9_-]{30,})\b",
}
RULES = {label: re.compile(pattern) for label, pattern in SIGNALS.items()}


class Blocked(Exception):
    """Only raise with a safe label and numeric coordinates."""


def outside(root, path):
    if path.is_symlink() or not path.is_file() or path.resolve().is_relative_to(root):
        raise Blocked("external-input-required")
    return path.resolve(strict=True)


def read_lines(root, path):
    lines = outside(root, path).read_text(encoding="utf-8").splitlines()
    if not lines or any(not item.strip() for item in lines):
        raise Blocked("empty-list-or-item")
    return lines


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def compact(text):
    return re.sub(r"[\W_]+", "", text)


def reviewed_replay_hashes(root):
    """Only these exact, individually inspected JSON files contain known false positives."""
    path = root / "benchmark/diagnostic/public189/manifest.json"
    if not path.is_file():
        return set()
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != "b97ddc975cecd7c07529997bc783a29638a09093081665e80877ce577adb018f":
        return set()
    manifest = json.loads(data)
    return {manifest["bank_sha256"], *(row["sha256"] for row in manifest["drafts"])}


def replay_literal(reason, match):
    """Review only the matched token, leaving other matches and all deny terms active."""
    if reason == "network":
        return match[0] in (str(ipaddress.IPv4Address(0x7F000001)), str(ipaddress.IPv4Address(0)))
    if reason == "local-path":
        tail = match.string[match.end():]
        return tail.startswith(("n", "\\n")) or (Path(match[0]).parts == ("/", "tmp") and tail.startswith("*"))
    if reason == "credential":
        name, _, reference = match[0].partition("=")
        return (name.strip(), reference.strip()) in {("secret", "directory"), ("token", "value_key")}
    return reason == "mail" and match[0].split("@") == ["MODULE", "_worker.py"]


def inspect(text, deny, number, *, replay=False):
    for line, value in enumerate(text.split("\n"), 1):
        where = f"item={number} line={line}"
        if any(
            c not in "\t\r" and unicodedata.category(c).startswith("C") for c in value
        ):
            raise Blocked(f"control {where}")
        visible = unicodedata.normalize("NFKC", unquote(value))
        for reason, pattern in RULES.items():
            for match in pattern.finditer(visible):
                if not replay or not replay_literal(reason, match):
                    raise Blocked(f"{reason} {where}")
    if deny:
        plain = normalize(unquote(text))
        joined = compact(plain)
        for word, key in deny:
            start = plain.find(word)
            if start < 0:
                if len(key) < 5 or word.startswith("/") or key not in joined:
                    continue
                position = joined.index(key)
                for start, c in enumerate(plain):
                    if c != "_" and c.isalnum():
                        if not position:
                            break
                        position -= 1
            line = plain.count("\n", 0, start) + 1
            raise Blocked(f"private-term item={number} line={line}")


def check_name(name, directory=False):
    if name not in SPECIAL and name != ".github":
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", name) or ".." in name:
            raise Blocked("unexpected-name")
    if directory:
        if name in {"__pycache__", "node_modules", "venv"}:
            raise Blocked("local-directory")
    elif name not in SPECIAL and Path(name).suffix not in SUFFIXES:
        raise Blocked("file-type")


def working_files(root, deny=(), *, local_ide=False):
    def walk(directory):
        for path in sorted(directory.iterdir()):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise Blocked("symlink")
            if path.parent == root and path.name == ".git":
                continue
            if stat.S_ISDIR(info.st_mode):
                if local_ide and path.parent == root and path.name in (".idea", ".omc") and (root / ".git").exists():
                    # Never exempt a file already tracked or queued for a commit.
                    if git(
                        root,
                        "ls-files",
                        "-z",
                        "--cached",
                        "--others",
                        "--exclude-standard",
                        "--",
                        path.name,
                    ):
                        raise Blocked("publishable-ide-files")
                    if git(root, "check-ignore", "--", f"{path.name}/").strip() != f"{path.name}/".encode():
                        raise Blocked("ide-files-not-ignored")
                    print(f"Skipped local {path.name}/ ignored by Git.", file=sys.stderr)
                    continue
                check_name(path.name, directory=True)
                inspect(path.relative_to(root).as_posix(), deny, 0)
                yield from walk(path)
                continue
            check_name(path.name)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > MAX_FILE
            ):
                raise Blocked("special-or-large-file")
            yield path.relative_to(root).as_posix(), path.read_bytes()

    yield from walk(root)


def git(root, *args, data=None):
    command = ["git", "--no-replace-objects", "-C", str(root), *args]
    return subprocess.run(
        command,
        input=data or b"",
        check=True,
        capture_output=True,
        timeout=60,
        env={
            "PATH": os.environ["PATH"],
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
    ).stdout


def historical_files(root, deny):
    if (
        not (root / ".git").exists()
        or git(root, "rev-parse", "--is-shallow-repository").strip() != b"false"
    ):
        raise Blocked("full-git-history-required")
    inspect(git(root, "for-each-ref", "--format=%(refname)").decode(), deny, 0)
    objects = git(root, "rev-list", "--all", "--objects", "--no-object-names")
    if not objects:
        raise Blocked("empty-history")
    records = git(root, "cat-file", "--batch-check", data=objects).decode().splitlines()
    for record in records:
        oid, kind, size = record.split()
        if kind == "blob":
            if int(size) > MAX_FILE:
                raise Blocked("large-blob")
            yield f"git-{oid}.txt", git(root, "cat-file", "blob", oid)
        if kind == "tree":
            # Inspect every directory entry, even if a blob has several names.
            for entry in git(root, "ls-tree", "-z", oid).split(b"\0"):
                if not entry:
                    continue
                metadata, name = entry.decode().split("\t", 1)
                mode, item_type, _ = metadata.split()
                if mode not in {"100644", "100755", "040000"}:
                    raise Blocked("git-link-or-submodule")
                check_name(name, item_type == "tree")
                inspect(name, deny, 0)


def checked_dict(entries):
    mapping = dict(entries)
    if len(mapping) != len(entries):
        raise Blocked("duplicate-json-key")
    return mapping


def snapshot(root, deny, history, *, local_ide=False):
    files = {}
    reviewed = reviewed_replay_hashes(root)
    seen = set()
    total = 0
    feeds = [working_files(root, deny, local_ide=local_ide)]
    if history:
        feeds.append(historical_files(root, deny))
    for feed in feeds:
        for name, content in feed:
            total += len(content)
            if total > MAX_TOTAL or len(content) > MAX_FILE:
                raise Blocked("size")
            if name.casefold() in seen or content.startswith(
                (b"%PDF-", b"PK\x03\x04", b"\x7fELF")
            ):
                raise Blocked("collision-or-binary")
            number = len(files) + 1
            inspect(name, deny, number)
            text = content.decode("utf-8")
            replay = hashlib.sha256(content).hexdigest() in reviewed
            inspect(text, deny, number, replay=replay)
            if name.endswith(".json"):
                inspect(
                    json.dumps(
                        json.loads(text, object_pairs_hook=checked_dict),
                        ensure_ascii=False,
                    ),
                    deny,
                    number,
                    replay=replay,
                )
            seen.add(name.casefold())
            files[name] = content
    if not files:
        raise Blocked("empty-tree")
    return files


# Compare short windows with a separate local corpus, without logging its contents.
STRIP = (string.punctuation + string.whitespace).encode()
WINDOW = 64
STEP = 12


def windows(files):
    for number, content in enumerate(files.values(), 1):
        # Track the original line even after stripping ASCII punctuation.
        lines = [
            line.lower().translate(None, STRIP).decode()
            for line in content.split(b"\n")
        ]
        text = "".join(lines)
        if len(text) < WINDOW:
            continue
        ends = []
        total = 0
        for line in lines:
            total += len(line)
            ends.append(total)
        offsets = range(0, len(text) - WINDOW + 1, STEP)
        for start in [*offsets, len(text) - WINDOW]:
            yield (
                text[start : start + WINDOW].encode(),
                number,
                bisect_right(ends, start) + 1,
            )


def write_sources(sources, pipe):
    comparable = False
    for path in sources:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rb") as stream:
            tail = b""
            while chunk := stream.read(1 << 20):
                data = tail + chunk.lower().translate(None, STRIP)
                comparable |= len(data) >= WINDOW
                pipe.write(data + b"\n")
                # Four bytes suffice for a UTF-8 code point.
                tail = data[-4 * WINDOW :]
    pipe.close()
    if not comparable:
        raise Blocked("comparison-incomplete")


def compare(files, sources, work):
    needles = {window for window, _, _ in windows(files)}
    if not needles:
        raise Blocked("insufficient-sample")
    rules = work / "windows"
    rules.write_bytes(b"\n".join(sorted(needles)) + b"\n")
    command = [
        "rg",
        "--no-config",
        "--color=never",
        "--no-filename",
        "--no-line-number",
        "-F",
        "-a",
        "-o",
        "-f",
        str(rules),
        "-",
    ]
    # Drain stdout concurrently. Keep only the public windows that matched.
    with (
        subprocess.Popen(
            command,
            cwd=work,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as search,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        reader = pool.submit(lambda: {line.rstrip(b"\n") for line in search.stdout})
        try:
            write_sources(sources, search.stdin)
            status = search.wait(timeout=120)
            matched = reader.result()
        finally:
            if search.poll() is None:
                search.kill()
    if (
        status not in (0, 1)
        or bool(matched) != (status == 0)
        or not matched.issubset(needles)
    ):
        raise Blocked("comparison-incomplete")
    if matched:
        coordinates = {
            (number, line)
            for window, number, line in windows(files)
            if window in matched
        }
        for number, line in sorted(coordinates):
            print(f"source-overlap item={number} line={line}", file=sys.stderr)
        raise Blocked("source-overlap")


def scan(files, scanner, work):
    public = work / "snapshot"
    for name, data in files.items():
        path = public / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    run = subprocess.run(
        [
            str(scanner),
            "dir",
            "--redact=100",
            "--ignore-gitleaks-allow",
            "--no-banner",
            "--no-color",
            "--exit-code=19",
            str(public),
        ],
        cwd=work,
        env={"HOME": str(work)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=120,
    )
    if run.returncode:
        raise Blocked("gitleaks-match" if run.returncode == 19 else "scanner-failed")


def run(args):
    if args.root.is_symlink():
        raise Blocked("root-link")
    root = args.root.resolve(strict=True)
    words = read_lines(root, args.deny) if args.deny else []
    deny = [(word, compact(word)) for word in map(normalize, words)]
    files = snapshot(root, deny, args.history, local_ide=args.local_ide)
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        if work.resolve().is_relative_to(root):
            raise Blocked("private-workspace-required")
        if args.scanner:
            scan(files, outside(root, args.scanner), work)
        if args.sources:
            paths = [Path(row) for row in read_lines(root, args.sources)]
            if any(not p.is_absolute() for p in paths):
                raise Blocked("absolute-paths-required")
            compare(files, [outside(root, p) for p in paths], work)
    modes = ["tree"] + [
        option
        for option in ("deny", "scanner", "sources", "history")
        if getattr(args, option)
    ]
    print(
        f"Checked {len(files)} items ({', '.join(modes)}). Snapshot SHA-256 {digest.hexdigest()}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="directory to scan, defaults to this checkout",
    )
    parser.add_argument(
        "--local-ide",
        action="store_true",
        help="allow Git-ignored root .idea and .omc directories with no files to commit",
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="also inspect blobs reachable from local Git refs",
    )
    parser.add_argument(
        "--deny", type=Path, help="external UTF-8 file, one phrase per line"
    )
    parser.add_argument(
        "--sources",
        type=Path,
        help="external UTF-8 list of absolute paths to protected texts",
    )
    parser.add_argument(
        "--scanner",
        type=Path,
        help="trusted local Gitleaks executable outside the scanned tree",
    )
    try:
        run(parser.parse_args())
    except Blocked as error:
        sys.exit(f"Blocked: {error}")
    except (ValueError, OSError, EOFError, subprocess.SubprocessError, RecursionError):
        sys.exit("Blocked: incomplete scan")


if __name__ == "__main__":
    main()
