"""One fresh, tool-free Codex session per sample. Only final text and usage persist."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from benchmark_checkpoint import write_json_exclusive

MODEL = "gpt-6.2-sol"
EFFORT = "low"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def isolated_call(prompt, schema, timeout=180):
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
        env = {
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
