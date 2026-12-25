"""One disposable, filesystem-confined Codex tester for the local report pilot."""
import ipaddress
import os
import re
import socket
import subprocess
import tempfile
import tomllib
from pathlib import Path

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
(allow network-outbound (remote ip (param "server")))
"""


def _run(home, binary, url, port, prompt):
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
    env = {"HOME": str(home), "CODEX_HOME": str(codex), "TMPDIR": str(home), "PATH": "/usr/bin:/bin"}
    args = [
        "/usr/bin/sandbox-exec", "-D", f"binary={binary}", "-D", f"home={home}",
        "-D", f"server=localhost:{port}", "-p", PROFILE, str(binary), "exec",
        "--json", "--ephemeral", "--skip-git-repo-check", "--no-subagents", "--web-search", "disabled", "-",
    ]
    try:
        result = subprocess.run(args, cwd=home, env=env, input=prompt, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("isolated tester unavailable") from error
    if result.returncode:
        raise ValueError("isolated tester failed")
    return result.stdout


def _packet(output):
    events = [decode(line) for line in output.splitlines()]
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


def generate(request: dict) -> dict:
    """Start a fresh local-only session with the public request as its sole input."""
    binary = Path(os.environ.get("TIMMY_TESTER_CODEX", ""))
    url = os.environ.get("TIMMY_TESTER_BASE_URL", "")
    match = re.fullmatch(r"http://localhost:([1-9][0-9]{0,4})/v1", url)
    if not binary.is_absolute() or not match or int(match[1]) > 65535:
        raise ValueError("invalid isolated tester configuration")
    binary = binary.resolve(strict=True)
    # Resolve before entering the sandbox, which cannot use the DNS resolver.
    host = ipaddress.IPv4Address(socket.gethostbyname("localhost"))
    if not host.is_loopback:
        raise ValueError("isolated tester needs a loopback address")
    url = f"http://{host}:{match[1]}/v1"
    prompt = _instructions().encode() + b"\n" + canonical(request)
    # Resolve the macOS temporary directory symlink before passing the sandbox path.
    with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as directory:
        return _packet(_run(Path(directory), binary, url, match[1], prompt))
