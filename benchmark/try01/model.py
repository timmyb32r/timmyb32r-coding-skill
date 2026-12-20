"""One fresh, tool-free session per sample through Codex CLI or DeepSeek Harness."""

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
    "dsh": {"model": "deepseek-v4-pro", "cli": "dsh", "label": "DeepSeek Harness", "quota": False},
}
CLIENT = os.environ.get("TIMMY_CLIENT", "codex")
if CLIENT not in CLIENTS:
    raise ValueError(f"TIMMY_CLIENT must be one of {tuple(CLIENTS)}, got {CLIENT!r}")
MODEL = os.environ.get("TIMMY_MODEL") or CLIENTS[CLIENT]["model"]
EFFORT = "low"
DSH_ENDPOINT = "https://api.deepseek.com/anthropic"
DSH_VERSION = "0.3.0-rc.4"


def set_effort(level):
    """Record the effective provider effort for the active protocol."""
    global EFFORT
    EFFORT = "high" if CLIENT == "dsh" and level == "medium" else level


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


def dsh_endpoint():
    return os.environ.get("DEEPSEEK_BASE_URL") or DSH_ENDPOINT


def client_endpoint():
    if CLIENT == "codex":
        return None
    if CLIENT == "dsh":
        return dsh_endpoint()
    raise RuntimeError(f"unsupported client: {CLIENT}")


def client_identity():
    identity = {"client": CLIENT}
    endpoint = client_endpoint()
    if endpoint:
        identity["endpoint"] = endpoint
    return identity


def legacy_client(manifest):
    """Client of a manifest recorded before clients existed; that was Codex."""
    return manifest.get("client") or "codex"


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


# Headless is an agent profile by default. Remove its tool providers, local
# instruction discovery and the extra title-generation model call for evals.
DSH_DISABLED_PLUGINS = (
    "tool-bash", "tool-pwsh", "tool-jobs", "tool-fs", "tool-fs-search", "tool-skill",
    "tool-agent-team", "tool-subagent-control", "tool-subagent", "tool-subagent-fork",
    "tool-workflow", "tool-todo", "tool-goal", "tool-web", "mcp-resources", "plan-mode",
    "agent-instructions", "upstream-skills", "skill-filesystem", "session-title-llm",
)


def dsh_patch(model_name):
    if EFFORT not in ("low", "high", "max"):
        raise ValueError(f"Unsupported DSH reasoning effort: {EFFORT}")
    return [
        {"id": "agent-default-model", "config": {
            "provider": "deepseek-official", "model": model_name, "reasoningEffort": EFFORT}},
        {"id": "llm-deepseek", "config": {"baseURL": dsh_endpoint()}},
        *({"id": plugin, "disabled": True} for plugin in DSH_DISABLED_PLUGINS),
    ]


def dsh_usage(events):
    """DSH inputTokens excludes cache reads and writes; sum completed steps."""
    total = dict.fromkeys(("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens"), 0)
    steps = [event for event in events if event.get("type") == "status" and event.get("phase") == "step_end"]
    if not steps:
        raise RuntimeError("DSH returned no usable usage accounting")
    for step in steps:
        usage = step.get("usage")
        if not isinstance(usage, dict):
            raise RuntimeError("DSH returned no usable usage accounting")
        counts = (usage.get("inputTokens"), usage.get("outputTokens"),
                  usage.get("cacheReadTokens", 0), usage.get("cacheWriteTokens", 0))
        if any(type(value) is not int or value < 0 for value in counts):
            raise RuntimeError("DSH returned no usable usage accounting")
        incoming, outgoing, cached, written = counts
        total["input_tokens"] += incoming + cached + written
        total["output_tokens"] += outgoing
        total["cached_input_tokens"] += cached
        total["cache_write_input_tokens"] += written
    return total


class CompletedInvalidAnswer(RuntimeError):
    """The provider completed generation, but the submission cannot be decoded."""
    def __init__(self, reason, usage, seconds=None):
        super().__init__(reason)
        self.usage = usage
        self.seconds = seconds


def dsh_result(stdout, stderr, returncode):
    try:
        events = [json.loads(line) for line in stdout.split("\n") if line]
    except ValueError as error:
        raise RuntimeError(stderr.strip()[-200:] or "DSH returned invalid JSON events") from error
    if not events or any(not isinstance(event, dict) for event in events):
        raise RuntimeError(stderr.strip()[-200:] or "DSH returned invalid JSON events")
    final = events[-1]
    if returncode or final.get("type") != "final" or final.get("reason") != {"kind": "completed"}:
        raise RuntimeError(stderr.strip()[-200:] or "DSH did not complete the task")
    if any(event.get("type") in ("tool_call", "tool_result") for event in events):
        raise RuntimeError("Unexpected tool use, discard sample")
    if any(event.get("type") == "error" for event in events):
        raise RuntimeError("DSH emitted an error, discard sample")
    answer = final.get("text")
    if not isinstance(answer, str) or not answer.strip():
        raise CompletedInvalidAnswer("DSH returned an empty answer", dsh_usage(events))
    return answer, dsh_usage(events)


def dsh_session(prompt, model_name, timeout=180, sink=None):
    """Run the official headless CLI in a disposable profile and workspace."""
    cli = shutil.which("dsh")
    if not cli:
        raise RuntimeError("Install DeepSeek Harness CLI first")
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise RuntimeError("Set DEEPSEEK_API_KEY for DSH")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        workspace = root / "work"
        workspace.mkdir()
        patch = root / "profile.json"
        patch.write_text(json.dumps(dsh_patch(model_name)), encoding="utf-8")
        env = parent_env()
        # HOME locates the installed launcher; DSH_HOME isolates all harness state.
        env.update(HOME=str(Path.home()), DSH_HOME=str(root / "dsh"), TMPDIR=folder,
                   DEEPSEEK_API_KEY=key, DSH_TELEMETRY_MODE="DISABLED")
        version_env = {name: value for name, value in env.items() if name != "DEEPSEEK_API_KEY"}
        version = subprocess.check_output([cli, "--version"], env=version_env, cwd=workspace, text=True, timeout=15).strip()
        if version != DSH_VERSION:
            raise RuntimeError(f"Expected DSH {DSH_VERSION} for the pinned tool-free profile, got {version}")
        start = time.monotonic()
        try:
            result = subprocess.run(
                [cli, "--profile", "headless", "--patch", str(patch), "--json",
                 "--permission-mode", "read-only", "--approval-policy", "never", "-"],
                cwd=workspace, env=env, input=prompt, encoding="utf-8", capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            if sink:
                sink("", f"timeout after {timeout}s\n")
            raise
        stdout = result.stdout.replace(key, "[redacted]")
        stderr = result.stderr.replace(key, "[redacted]")
        if sink:
            sink(stdout, stderr)
        seconds = round(time.monotonic() - start, 1)
        try:
            answer, usage = dsh_result(stdout, stderr, result.returncode)
        except CompletedInvalidAnswer as error:
            error.seconds = seconds
            raise
        return answer, usage, seconds


def validate_answer(value, schema):
    """Validate the object/array/scalar/enum shapes used by our benchmark prompts."""
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    if schema.keys() - {"type", "properties", "required", "additionalProperties", "items", "enum"}:
        raise ValueError("Unsupported benchmark schema")
    if type(value) is not types.get(schema.get("type")) or ("enum" in schema and value not in schema["enum"]):
        raise RuntimeError("DSH answer does not match the benchmark schema")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if not set(schema.get("required", ())).issubset(value) or (
            schema.get("additionalProperties") is False and value.keys() - properties.keys()
        ):
            raise RuntimeError("DSH answer does not match the benchmark schema")
        for name in value.keys() & properties.keys():
            validate_answer(value[name], properties[name])
    if isinstance(value, list):
        for item in value:
            validate_answer(item, schema["items"])


def dsh_call(prompt, schema, timeout=180):
    instruction = prompt + "\nReturn only one JSON value matching this schema, without Markdown:\n" + json.dumps(schema)
    text, usage, seconds = dsh_session(instruction, MODEL, timeout=timeout)
    text = text.strip()
    if text.startswith("```json\n") and text.endswith("\n```"):
        text = text.removeprefix("```json\n").removesuffix("\n```")
    try:
        answer = json.loads(text)
    except ValueError as error:
        raise CompletedInvalidAnswer("DSH returned no structured JSON answer", usage, seconds) from error
    try:
        validate_answer(answer, schema)
    except RuntimeError as error:
        raise CompletedInvalidAnswer(str(error), usage, seconds) from error
    return {"prompt_sha256": digest(prompt), "usage": usage, "seconds": seconds, "answer": answer}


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
        try:
            answer = json.loads(
                [i["text"] for i in items if i["type"] == "agent_message"][-1]
            )
        except (ValueError, IndexError, TypeError) as error:
            raise CompletedInvalidAnswer("Codex returned no structured JSON answer",
                                         events[-1]["usage"], seconds) from error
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


def sample(path, prompt, schema, timeout=180, *, allow_invalid=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        record = json.loads(path.read_text(encoding="utf-8"))
        if digest(prompt) != record["prompt_sha256"]:
            raise ValueError(
                f"{path.name}: input changed, use a fresh output directory"
            )
        if record.get("invalid") and not allow_invalid:
            raise CompletedInvalidAnswer(record["invalid"], record["usage"], record["seconds"])
        return record
    try:
        record = isolated_call(prompt, schema, timeout)
    except CompletedInvalidAnswer as error:
        if not allow_invalid:
            raise
        record = {"prompt_sha256": digest(prompt), "usage": error.usage,
                  "seconds": error.seconds, "answer": None, "invalid": str(error)}
    try:
        # JSON permits escaped lone surrogates, but our UTF-8 receipts do not.
        json.dumps(record, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as error:
        if not allow_invalid:
            raise
        record = {"prompt_sha256": digest(prompt), "usage": record["usage"],
                  "seconds": record["seconds"], "answer": None,
                  "invalid": "Completed answer contains unencodable Unicode"}
    write_json_exclusive(path, record)
    return record


def isolated_call(prompt, schema, timeout=180):
    if CLIENT == "codex":
        return codex_call(prompt, schema, timeout)
    if CLIENT == "dsh":
        return dsh_call(prompt, schema, timeout)
    raise RuntimeError(f"unsupported client: {CLIENT}")
