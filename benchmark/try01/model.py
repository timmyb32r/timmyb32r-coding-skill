"""One fresh, tool-free session per sample. Codex CLI or deepclaude (Claude Code on DeepSeek).

The deepclaude client mirrors the deepclaude wrapper's default DeepSeek backend:
Claude Code pointed at ``https://api.deepseek.com/anthropic`` with a DeepSeek key.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from benchmark_checkpoint import write_json_exclusive

CLIENTS = {
    "codex": {"model": "gpt-6.2-sol", "cli": "codex", "label": "Codex CLI", "quota": True},
    "deepclaude": {"model": "deepseek-v4-pro", "cli": "claude",
                   "label": "deepclaude (Claude Code on DeepSeek)", "quota": False},
}
CLIENT = os.environ.get("TIMMY_CLIENT", "codex")
if CLIENT not in CLIENTS:
    raise ValueError(f"TIMMY_CLIENT must be one of {tuple(CLIENTS)}, got {CLIENT!r}")
MODEL = os.environ.get("TIMMY_MODEL") or CLIENTS[CLIENT]["model"]
EFFORT = "low"

DEEPCLAUDE_URL = "https://api.deepseek.com/anthropic"
DEEPCLAUDE_SUBAGENT = "deepseek-v4-flash"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def client_settings():
    try:
        return CLIENTS[CLIENT]
    except KeyError:
        raise RuntimeError(f"unsupported client: {CLIENT}") from None


def quota_managed():
    return client_settings()["quota"]


def client_label():
    return client_settings()["label"]


def deepclaude_endpoint():
    return os.environ.get("ANTHROPIC_BASE_URL") or DEEPCLAUDE_URL


def client_endpoint():
    """Resolved provider endpoint for the current client; None for Codex."""
    if CLIENT == "codex":
        return None
    if CLIENT == "deepclaude":
        return deepclaude_endpoint()
    raise RuntimeError(f"unsupported client: {CLIENT}")


def client_identity():
    """Client and endpoint of the current series; endpoint only for deepclaude."""
    identity = {"client": CLIENT}
    endpoint = client_endpoint()
    if endpoint:
        identity["endpoint"] = endpoint
    return identity


def legacy_client(manifest):
    """Client of a manifest recorded before clients existed; that was Codex."""
    return manifest.get("client") or "codex"


def deepclaude_token():
    token = os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("DEEPSEEK_API_KEY")
    if not token:
        raise RuntimeError(
            "Set ANTHROPIC_AUTH_TOKEN or DEEPSEEK_API_KEY for the deepclaude client"
        )
    return token


def parent_env():
    """Host variables a sandboxed session may inherit; secrets never pass through."""
    return {
        k: os.environ[k]
        for k in (
            "PATH",
            "LANG",
            "LC_ALL",
            "SSL_CERT_FILE",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
        )
        if k in os.environ
    }


def isolated_home(folder):
    """Fresh HOME for one session, with an empty Claude config directory."""
    home = Path(folder) / "home"
    (home / ".claude").mkdir(parents=True)
    return home


def deepclaude_env(home, tmpdir, model_name):
    """One isolated, tool-free Claude Code session, configured like the deepclaude wrapper."""
    env = parent_env()
    env.update(
        HOME=str(home),
        CLAUDE_CONFIG_DIR=str(home / ".claude"),
        TMPDIR=str(tmpdir),
        ANTHROPIC_BASE_URL=deepclaude_endpoint(),
        ANTHROPIC_AUTH_TOKEN=deepclaude_token(),
        ANTHROPIC_DEFAULT_OPUS_MODEL=model_name,
        ANTHROPIC_DEFAULT_SONNET_MODEL=model_name,
        ANTHROPIC_DEFAULT_HAIKU_MODEL=DEEPCLAUDE_SUBAGENT,
        CLAUDE_CODE_SUBAGENT_MODEL=DEEPCLAUDE_SUBAGENT,
    )
    return env


def deepclaude_args(model_name, schema=None):
    if not shutil.which("claude"):
        raise RuntimeError("Install Claude Code CLI first (the deepclaude client runs on it)")
    args = [
        "claude",
        "-p",
        "--output-format", "json",
    ]
    if schema is not None:
        args.extend(["--json-schema", json.dumps(schema)])
    args.extend([
        "--model", model_name,
        "--effort", EFFORT,
        "--no-session-persistence",
        "--permission-prompts", "none",
        "--tools", "",
    ])
    return args


def deepclaude_payload(stdout, stderr="", returncode=0):
    """Decode the CLI result once, preserving provider errors on failure."""
    try:
        payload = json.loads(stdout)
    except ValueError:
        payload = None
    if returncode or isinstance(payload, dict) and payload.get("is_error"):
        detail = failed_detail(payload) if isinstance(payload, dict) else ""
        subtype = payload.get("subtype") if isinstance(payload, dict) else None
        raise RuntimeError(detail or stderr.strip()[-200:] or subtype or "deepclaude failed")
    if not isinstance(payload, dict):
        raise RuntimeError("deepclaude returned an unreadable answer")
    return payload


def failed_detail(payload):
    """Provider-side failure text; empty when the CLI hid it in stderr instead."""
    for field in ("error", "result"):
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            return value[:200]
    errors = payload.get("errors")
    if isinstance(errors, list):
        for entry in errors:
            if isinstance(entry, dict) and isinstance(entry.get("message"), str) and entry["message"].strip():
                return entry["message"][:200]
            if isinstance(entry, str) and entry.strip():
                return entry[:200]
    if isinstance(errors, dict) and isinstance(errors.get("message"), str) and errors["message"].strip():
        return errors["message"][:200]
    return ""


def deepclaude_answer(payload, schema):
    """The schema-bound CLI must return structured output before a receipt is saved."""
    answer = payload.get("structured_output")
    if not isinstance(answer, dict):
        raise RuntimeError("deepclaude returned no structured object")
    if not set(schema.get("required", ())).issubset(answer):
        raise RuntimeError("deepclaude answer is missing required fields")
    if schema.get("additionalProperties") is False and answer.keys() - schema.get("properties", {}).keys():
        raise RuntimeError("deepclaude answer has unexpected fields")
    return answer


def deepclaude_text(payload):
    """Plain-text answer for runners that request no schema."""
    answer = payload.get("result")
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("deepclaude returned an empty or failed answer")
    return answer


def deepclaude_session(prompt, model_name, schema=None, timeout=180, sink=None):
    """One isolated, tool-free deepclaude run; returns (payload, seconds).

    ``sink(stdout, stderr)`` receives the raw process output before any
    failure is raised, so callers can keep their logs.
    """
    with tempfile.TemporaryDirectory() as folder:
        home = isolated_home(folder)
        workspace = Path(folder) / "work"
        workspace.mkdir()
        start = time.monotonic()
        try:
            result = subprocess.run(
                deepclaude_args(model_name, schema=schema),
                cwd=workspace,
                env=deepclaude_env(home, folder, model_name),
                input=prompt,
                encoding="utf-8",
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            if sink:
                sink("", f"timeout after {timeout}s\n")
            raise
        seconds = round(time.monotonic() - start, 1)
        if sink:
            sink(result.stdout, result.stderr)
        return deepclaude_payload(result.stdout, result.stderr, result.returncode), seconds


def deepclaude_usage(payload):
    """Normalize Anthropic usage to total input and separate cache counts."""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise RuntimeError("deepclaude returned no usable usage accounting")
    input_tokens = usage.get("input_tokens")
    output_tokens = usage.get("output_tokens")
    cached = usage.get("cache_read_input_tokens", 0)
    cache_write = usage.get("cache_creation_input_tokens", 0)
    if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens, cached, cache_write)):
        raise RuntimeError("deepclaude returned no usable usage accounting")
    return {"input_tokens": input_tokens + cached + cache_write, "output_tokens": output_tokens,
            "cached_input_tokens": cached, "cache_write_input_tokens": cache_write}


def deepclaude_call(prompt, schema, timeout=180):
    payload, seconds = deepclaude_session(prompt, MODEL, schema=schema, timeout=timeout)
    record = {
        "prompt_sha256": digest(prompt),
        "usage": deepclaude_usage(payload),
        "seconds": seconds,
        "answer": deepclaude_answer(payload, schema),
    }
    if payload.get("total_cost_usd") is not None:
        record["total_cost_usd"] = payload["total_cost_usd"]
    return record


def version_command():
    return [client_settings()["cli"], "--version"]


def codex_only_error(action):
    """Frozen runners accept only the Codex client; None means the client fits."""
    if CLIENT != "codex":
        return f"{action} is frozen to the Codex client; unset TIMMY_CLIENT to run it"
    return None


def codex_call(prompt, schema, timeout=180):
    cli = shutil.which("codex")
    if not cli:
        raise RuntimeError("Install Codex CLI first")
    original = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    login = (original / "auth.json").absolute()
    if not login.is_file():
        raise RuntimeError("Sign in to Codex with file-backed credentials first")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        home = root / "home"
        workspace = root / "work"
        home.mkdir()
        workspace.mkdir()
        codex_home = home / ".codex"
        codex_home.mkdir()
        (codex_home / "auth.json").symlink_to(login)
        schema_path = root / "shape.json"
        schema_path.write_text(json.dumps(schema), encoding="utf-8")
        args = [
            cli,
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--json",
            "-s",
            "read-only",
            "-m",
            MODEL,
            "-c",
            f'model_reasoning_effort="{EFFORT}"',
            "-c",
            "project_doc_max_bytes=0",
            "-c",
            'web_search="disabled"',
            "--output-schema",
            str(schema_path),
        ]
        for feature in ["shell_tool", "unified_exec", "hooks", "multi_agent"]:
            args.extend(["--disable", feature])
        env = parent_env()
        env.update(HOME=str(home), CODEX_HOME=str(codex_home), TMPDIR=folder)
        start = time.monotonic()
        result = subprocess.run(
            [*args, "-"],
            cwd=workspace,
            env=env,
            input=prompt,
            encoding="utf-8",
            capture_output=True,
            timeout=timeout,
        )
        seconds = round(time.monotonic() - start, 1)
        # Codex frames JSON events with LF. Unicode separators can occur inside JSON strings.
        events = [json.loads(line) for line in result.stdout.split("\n") if line]
        if result.returncode or not events or events[-1]["type"] != "turn.completed":
            failures = [e.get("message", "") for e in events if e["type"] == "error"]
            raise RuntimeError(str(failures[-1:])[:200] or "Codex failed")
        items = [e["item"] for e in events if e["type"] == "item.completed"]
        if any(i["type"] not in {"agent_message", "reasoning"} for i in items):
            raise RuntimeError("Unexpected tool use, discard sample")
        answer = json.loads(
            [i["text"] for i in items if i["type"] == "agent_message"][-1]
        )
        return {
            "prompt_sha256": digest(prompt),
            "usage": events[-1]["usage"],
            "seconds": seconds,
            "answer": answer,
        }


def shape(**fields):
    return {
        "type": "object",
        "properties": {
            k: ({"type": v} if isinstance(v, str) else v) for k, v in fields.items()
        },
        "required": list(fields),
        "additionalProperties": False,
    }


def sample(path, prompt, schema, timeout=180):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        record = json.loads(path.read_text(encoding="utf-8"))
        if digest(prompt) != record["prompt_sha256"]:
            raise ValueError(
                f"{path.name}: input changed, use a fresh output directory"
            )
        return record
    record = isolated_call(prompt, schema, timeout)
    write_json_exclusive(path, record)
    return record


def isolated_call(prompt, schema, timeout=180):
    if CLIENT == "codex":
        return codex_call(prompt, schema, timeout)
    if CLIENT == "deepclaude":
        return deepclaude_call(prompt, schema, timeout)
    raise RuntimeError(f"unsupported client: {CLIENT}")
