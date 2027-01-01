"""One disposable, filesystem-confined Codex tester for a public request."""
import ipaddress
import os
import re
import socket
import stat
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path

from . import cases
from .contracts import canonical, decode


def _instructions():
    source = Path(__file__).resolve().parents[1] / "timmy_tester.toml"
    return tomllib.loads(source.read_text())["developer_instructions"]


# system.sb supplies runtime libraries. Exclude the data volume behind /System
# and grant access to exactly one executable and the disposable workspace.
PROFILE = """(version 1)
(deny default)
(import "system.sb")
(deny file-read* file-write* (subpath "/System/Volumes"))
(allow file-read-metadata (literal "/private") (literal "/private/tmp"))
(allow process-exec file-read* file-map-executable (literal (param "binary")))
(allow file-read* file-write* (subpath (param "home")))
"""
NATIVE_PROFILE = """
(system-network)
(allow mach-lookup (global-name "com.apple.mDNSResponder"))
(allow network-outbound (remote tcp "*:443") (remote unix-socket (path-literal "/private/var/run/mDNSResponder")))
(allow file-read* (literal "/private/etc/hosts") (literal "/private/etc/resolv.conf"))
(allow file-read* (subpath "/private/var/run/resolv.conf"))
(allow file-read* (literal (param "ca")))
(allow file-read* file-write* (subpath (param "account")))
"""


def _contains(directory, path):
    return directory.samefile(path) or any(directory.samefile(parent) for parent in path.parents)


def _native(env, account):
    if not account.is_absolute() or account.is_symlink() or not account.is_dir():
        raise ValueError("expected a dedicated Codex login directory")
    account = account.resolve(strict=True)
    info = account.stat()
    author = Path(os.environ.get("CODEX_HOME", ""))
    if not author.is_absolute() or not author.is_dir():
        raise ValueError("expected an absolute CODEX_HOME for the author")
    author = author.resolve(strict=True)
    project = Path.cwd().resolve(strict=True)
    # Compare directory identities on case-insensitive volumes. The tester
    # normally lives under HOME, but it must never contain HOME itself.
    if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
            or _contains(account, Path.home().resolve())
            or any(_contains(account, path) or _contains(path, account) for path in (author, project))):
        raise ValueError("expected a private tester profile separate from the author and project")
    ca = Path(os.environ["CODEX_CA_CERTIFICATE"])
    if not ca.is_absolute() or not ca.is_file():
        raise ValueError("expected the public CA certificate")
    ca = ca.resolve(strict=True)
    env.update(CODEX_HOME=str(account), CODEX_CA_CERTIFICATE=str(ca))
    params = ["-D", f"account={account}", "-D", f"ca={ca}"]
    # Codex resolves the login path before opening it. Grant metadata only on
    # the exact ancestors, without allowing directory listings or file reads.
    parents = set(account.parents) | set(ca.parents)
    profile = NATIVE_PROFILE
    for index, parent in enumerate(sorted(parents)):
        name = f"ancestor{index}"
        params.extend(["-D", f"{name}={parent}"])
        profile += f'(allow file-read-metadata (literal (param "{name}")))\n'
    flags = [
        "--ignore-user-config", "--no-read-memories", "--sandbox", "read-only", "--disable", "code_mode_host",
        "-c", 'approval_policy="never"', "-c", "features.shell_tool=false", "-c", "features.apps=false",
        "-c", "features.plugins=false", "-c", "features.memories=false", "-c", "features.multi_agent_v2=false",
        "-c", "features.request_permissions_tool=false", "--model", "gpt-6.2-sol", "--effort", "medium",
    ]
    return profile, params, flags


def _local(home, env, url):
    match = re.fullmatch(r"http://localhost:([1-9][0-9]{0,4})/v1", url)
    if not match or int(match[1]) > 65535:
        raise ValueError("invalid isolated tester configuration")
    host = ipaddress.IPv4Address(socket.gethostbyname("localhost"))
    if not host.is_loopback:
        raise ValueError("isolated tester needs a loopback address")
    url = f"http://{host}:{match[1]}/v1"
    codex = home / ".codex"
    codex.mkdir()
    (codex / "config.toml").write_text(f"""model = "gpt-5.5"
model_provider = "local"
approval_policy = "never"
sandbox_mode = "read-only"
[features]
shell_tool = false
apps = false
plugins = false
memories = false
request_permissions_tool = false
multi_agent_v2 = false
[model_providers.local]
name = "local"
base_url = "{url}"
wire_api = "responses"
""")
    env["CODEX_HOME"] = str(codex)
    return '(allow network-outbound (remote ip (param "server")))', ["-D", f"server=localhost:{match[1]}"], []


def _usage(output):
    """Keep usage even if the completed turn is later rejected for using a tool."""
    for line in reversed(output.splitlines()):
        try:
            event = decode(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed":
            usage = event.get("usage")
            if isinstance(usage, dict):
                return {name: value for name, value in usage.items()
                        if name.endswith("_tokens") and type(value) is int and value >= 0}
            break
    return None


def _record_failure(record, stdout, stderr):
    if record is None:
        return
    record["usage"] = _usage(stdout or b"")
    error = ((stdout or b"") + (stderr or b"")).lower()
    if any(marker in error for marker in (b"usage limit", b"usage_limit", b"rate limit", b"rate_limit",
                                           b"ratelimitexceeded", b"quota exceeded")):
        record["quota_exhausted"] = True


def _run(home, binary, prompt, *, timeout, record=None):
    env = {"HOME": str(home), "TMPDIR": str(home), "PATH": "/usr/bin:/bin"}
    account = os.environ.get("TIMMY_TESTER_CODEX_HOME")
    url = os.environ.get("TIMMY_TESTER_BASE_URL")
    if bool(account) == bool(url):
        raise ValueError("select exactly one isolated tester provider")
    profile, params, flags = _native(env, Path(account)) if account else _local(home, env, url)
    args = [
        "/usr/bin/sandbox-exec", "-D", f"binary={binary}", "-D", f"home={home}", *params,
        "-p", PROFILE + profile, str(binary), "exec", "--json", "--ephemeral", "--skip-git-repo-check",
        "--no-subagents", "--web-search", "disabled", *flags, "-",
    ]
    try:
        result = subprocess.run(args, cwd=home, env=env, input=prompt, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _record_failure(record, error.output, error.stderr)
        raise ValueError(f"isolated tester timed out after {timeout} seconds") from error
    except OSError as error:
        raise ValueError("isolated tester unavailable") from error
    if result.returncode:
        _record_failure(record, result.stdout, result.stderr)
        raise ValueError("isolated tester failed")
    return result.stdout


def _packet(output):
    events = [decode(line) for line in output.splitlines()]
    # The native CLI reports the deliberately disabled code host before turn.started.
    if len(events) >= 3 and events[1].get("type") == "item.completed":
        item = events[1]["item"]
        if item.get("type") == "error" and item.get("message") == (
            "Code Mode is unavailable because code-mode host is disabled. Code mode will fail closed; "
            "enable `features.code_mode_host` and install `codex-code-mode-host`."
        ):
            del events[1]
    names = [event["type"] for event in events]
    if names[:2] != ["thread.started", "turn.started"] or names[-1] != "turn.completed":
        raise ValueError("incomplete isolated tester response")
    messages = []
    for event in events[2:-1]:
        if event["type"] != "item.completed":
            raise ValueError("unexpected isolated tester event")
        item = event["item"]
        if item["type"] == "agent_message":
            messages.append(item["text"])
        elif item["type"] != "reasoning":
            raise ValueError("isolated tester used a tool")
    if len(messages) != 1:
        raise ValueError("expected one isolated tester message")
    packet = decode(messages[0])
    if not isinstance(packet, dict):
        raise ValueError("expected an isolated tester packet")
    return packet


def generate(request: dict, *, record=None) -> dict:
    """Start a fresh session with the public request as its sole input."""
    start = time.monotonic()
    if record is not None:
        record.update(inputs=request, prompt=None, usage=None, packet=None)
    try:
        binary = Path(os.environ.get("TIMMY_TESTER_CODEX", ""))
        if not binary.is_absolute():
            raise ValueError("invalid isolated tester configuration")
        binary = binary.resolve(strict=True)
        instructions = _instructions()
        if request["adapter"] == "project":
            count = len(request["requirements"])
            if count > 1:
                share = cases.MAX_PACKET_BYTES // count
                envelope = dict(assignment=request["assignment"], cases=[], gaps=[], questions=[])
                sources = sum(len(canonical(item["source"])) for item in request["requirements"])
                available = cases.MAX_PACKET_BYTES - len(canonical(envelope)) - sources
                instructions += (
                    f"\nКоличество обязательств: {count}. Средний бюджет на обязательство — {share} байт, "
                    "включая source, код с экранированием, ожидания и пояснения. Оставь место для полей пакета. "
                    f"После оболочки и цитат остаётся {available} байт на все случаи. "
                    "Считай UTF-8 после экранирования JSON. Объедини вызовы одного обязательства "
                    "в одном клиенте с общей подготовкой, сохрани все проверки."
                )
            # Keep the ticket adjacent to the answer format even after a large clarification.
            ticket = canonical(request["assignment"]).decode()
            instructions += f'\nСкопируй в ответ точно "assignment": {ticket}. Проверь все символы.'
        prompt = instructions.encode() + b"\n" + canonical(request)
        if record is not None:
            record["prompt"] = prompt.decode()
        # Resolve the macOS temporary directory symlink before passing the sandbox path.
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as directory:
            # A project packet can include several complete, independent client programs.
            timeout = 180 if request["adapter"] == "project" else 60
            output = _run(Path(directory), binary, prompt, timeout=timeout, record=record)
        if record is not None:
            record["usage"] = _usage(output)
        packet = _packet(output)
        if record is not None:
            record["packet"] = packet
        return packet
    finally:
        if record is not None:
            record["elapsed_seconds"] = time.monotonic() - start
