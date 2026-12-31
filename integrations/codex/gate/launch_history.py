"""Match local Codex execution evidence to outstanding calls."""

import hashlib
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from .contracts import decode, digest as fingerprint
from .session import digest
from .tools import literal_shell_command, patch_paths


_ROOT_AGENT = "/root"
_ROLLOUT_LIMIT = 1024 * 1024


def _codex_home():
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if not home.is_absolute():
        raise ValueError("CODEX_HOME must be absolute")
    return home


def _rollout(event):
    path = Path(event["transcript_path"])
    thread = event["session_id"]
    home = _codex_home()
    relative = path.relative_to(home / "sessions")
    if (path.resolve() != home.resolve() / "sessions" / relative or not re.fullmatch(
            rf"\d{{4}}/\d{{2}}/\d{{2}}/rollout-\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}}-{re.escape(thread)}\.jsonl",
            str(relative))):
        raise ValueError("Untrusted rollout path")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Untrusted rollout")
    return path


def _patch_item(raw, kind):
    row = decode(raw)
    item = row["payload"]
    call = item["call_id"]
    if (row["type"] != "response_item" or item["type"] != kind
            or not isinstance(call, str) or not call.strip()
            or row["metadata"]["client_authored"] is not False
            or type(row["ordinal"]) is not int or type(row["metadata"]["history_sequence"]) is not int):
        raise ValueError("Unexpected rollout entry")
    return (row["ordinal"], row["metadata"]["history_sequence"],
            item["internal_chat_message_metadata_passthrough"]["turn_id"], call, item)


def _patch_command(item):
    if item["name"] == "apply_patch":
        return item["input"]
    if item["name"] == "exec":
        script = item["input"].strip().removesuffix(";").strip()
        printed = re.fullmatch(r"text\((.*)\)", script, re.DOTALL)
        if printed:
            script = printed[1].strip()
        wrapper = re.fullmatch(r"await\s+tools\.apply_patch\((.*)\)", script, re.DOTALL)
        if wrapper:
            literal = wrapper[1].strip()
            if literal.startswith('"') and literal.endswith('"'):
                return decode(literal)
            template = re.fullmatch(r"`((?:[^`\\]|\\[\\`])*)`", literal)
            if template and "${" not in template[1]:
                return re.sub(r"\\([\\`])", r"\1", template[1])
    raise ValueError("Ambiguous patch request")


def patch_request(event):
    """Anchor a pending write to the exact request already appended before PreToolUse."""
    if not event.get("transcript_path") or not event.get("tool_use_id"):
        return []
    try:
        path = _rollout(event)
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            header = decode(stream.readline(_ROLLOUT_LIMIT))
            meta = header["payload"]
            if (header["type"] != "session_meta" or meta["id"] != event["session_id"]
                    or meta["session_id"] != event["session_id"] or meta["cwd"] != event["cwd"]):
                return []
            stream.seek(max(0, info.st_size - _ROLLOUT_LIMIT))
            tail = stream.read(_ROLLOUT_LIMIT)
            if not tail.endswith(b"\n") or b"\n" not in tail[:-1]:
                return []
            previous, last = tail[:-1].rsplit(b"\n", 1)
            raw = last + b"\n"
            end = info.st_size
            if decode(raw)["type"] == "token_usage_record":
                end -= len(raw)
                raw = previous.rsplit(b"\n", 1)[1] + b"\n"
            _, _, turn, call, item = _patch_item(raw, "custom_tool_call")
            inner = event["tool_use_id"]
            wrapped = item["name"] == "exec"
            if (turn != event["turn_id"] or _patch_command(item) != event["tool_input"]["command"]
                    or (wrapped and (not inner.startswith("exec-") or inner == call))
                    or (not wrapped and call != inner)):
                return []
            return [fingerprint([str(path), info.st_dev, info.st_ino]), end - len(raw),
                    hashlib.sha256(raw).hexdigest(), digest(inner)]
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return []


def _patch_error(output, wrapped):
    if not wrapped:
        return output
    header, error = output
    if (header["type"] != "input_text" or error["type"] != "input_text"
            or not re.fullmatch(r"Script failed\nWall time \d+(?:\.\d+)? seconds\nOutput:\n", header["text"])
            or not error["text"].startswith("Script error:\n")):
        raise ValueError("Unexpected exec output")
    return error["text"].removeprefix("Script error:\n")


def patch_refused(event, call_id, proof):
    """Only Codex's adjacent verification error establishes refusal before any write."""
    try:
        identity, offset, expected, inner = proof
        if inner != call_id:
            return False
        path = _rollout(event)
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if fingerprint([str(path), info.st_dev, info.st_ino]) != identity:
                return False
            stream.seek(offset)
            raw = stream.readline(_ROLLOUT_LIMIT)
            reply = stream.readline(_ROLLOUT_LIMIT)
            if hashlib.sha256(raw).hexdigest() != expected or not reply.endswith(b"\n"):
                return False
            ordinal, sequence, turn, call, item = _patch_item(raw, "custom_tool_call")
            wrapped = item["name"] == "exec"
            row = decode(reply)
            if wrapped and row["type"] == "token_usage_record":
                usage = row["payload"]
                if (type(row["ordinal"]) is not int or row["ordinal"] != ordinal + 1
                        or usage["thread_id"] != event["session_id"]
                        or usage["session_id"] != event["session_id"] or usage["turn_id"] != turn
                        or usage["root_turn_id"] != turn):
                    return False
                ordinal += 1
                reply = stream.readline(_ROLLOUT_LIMIT)
                if not reply.endswith(b"\n"):
                    return False
        index, history, owner, key, output = _patch_item(reply, "custom_tool_call_output")
        if (index, history, owner, key) != (ordinal + 1, sequence + 1, turn, call):
            return False
        message = _patch_error(output["output"], wrapped)
        if not isinstance(message, str):
            return False
        prefix = "apply_patch verification failed: invalid patch: multiple operations target "
        if message.startswith(prefix):
            target = Path(message[len(prefix):])
            return patch_paths(_patch_command(item), event["cwd"]).count(target) > 1
        prefix = "apply_patch verification failed: Failed to find expected lines in "
        if not message.startswith(prefix):
            return False
        target, separator, lines = message[len(prefix):].partition(":\n")
        return bool(separator and lines and Path(target) in patch_paths(_patch_command(item), event["cwd"]))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def _database(name):
    path = _codex_home() / name
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("Untrusted Codex database")
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1))


def fix_result(event, tool, pending):
    """Desktop may return only text. Match the exact operation, never its stdout or diff."""
    kind = "commandExecution" if tool == "Bash" else "fileChange"
    try:
        with _database("thread_history_1.sqlite") as db:
            rows = db.execute(
                "SELECT json_extract(item_json, '$.command'), json_extract(item_json, '$.cwd'), "
                "json_extract(item_json, '$.status'), json_extract(item_json, '$.exitCode'), "
                "json_extract(item_json, '$.source'), json_array_length(item_json, '$.changes'), "
                "json_extract(item_json, '$.changes[0].path'), json_extract(item_json, '$.changes[0].kind.type'), "
                "json_extract(item_json, '$.changes[0].kind.move_path') "
                "FROM thread_items WHERE thread_id=? AND turn_id=? AND item_id=? "
                "AND item_type=? AND json_extract(item_json, '$.type')=item_type "
                "AND json_extract(item_json, '$.id')=item_id LIMIT 2",
                (event["session_id"], event["turn_id"], event["tool_use_id"], kind)).fetchall()
        if len(rows) != 1:
            return {}
        command, cwd, status, code, source, count, path, change, move = rows[0]
        args = event.get("tool_input") or {}
        if tool == "Bash":
            command = literal_shell_command(command)
            failed = 2 if command == "make check" else 1
            if (source == "unifiedExecStartup" and cwd == pending["root"]
                    and fingerprint([tool, command, cwd]) == pending["check"]
                    and type(code) is int and (status, code) in (("completed", 0), ("failed", failed))):
                return {"exit_code": code}
        elif (status, count, change, move) == ("completed", 1, "update", None):
            patch = args.get("command", args.get("patch", ""))
            if [str(p) for p in patch_paths(patch, event["cwd"])] == [path]:
                return {"status": "completed"}
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass
    return {}


def completed_workers(thread, pending):
    """Match Desktop's parent notification and the child's own terminal turn."""
    try:
        with _database("thread_history_1.sqlite") as db:
            # Narrow by indexed IDs before fetching payloads in long conversations.
            turns = {turn for _, turn in pending}
            db.create_function("awaited", 1, lambda key: digest(key.removeprefix("subagent-completed-")) in turns)
            rows = db.execute(
                "SELECT turn_id, item_id, item_json FROM thread_items WHERE item_type='subAgentActivity' AND rowid IN "
                "(SELECT rowid FROM thread_items WHERE thread_id=? AND item_id GLOB 'subagent-completed-?*' "
                "AND awaited(item_id))", (thread,))
            completed = []
            for parent, key, raw in rows:
                turn = key.removeprefix("subagent-completed-")
                item = decode(raw)
                agent = item.get("agentThreadId")
                if (item.get("type") != "subAgentActivity" or item.get("id") != key
                        or item.get("kind") != "completed" or agent == thread
                        or not isinstance(agent, str) or not agent.strip()
                        or (digest(agent), digest(turn)) not in pending):
                    continue
                evidence = db.execute(
                    "SELECT status, completed_at FROM thread_turns "
                    "WHERE thread_id=? AND turn_id=? AND root_turn_id=? AND NOT EXISTS ("
                    "SELECT 1 FROM thread_turns WHERE thread_id=? AND (typeof(completed_at)!='integer' "
                    "OR status IS NULL OR status NOT IN ('completed','interrupted','failed'))) LIMIT 2",
                    (agent, turn, parent, agent)).fetchall()
                if len(evidence) == 1 and evidence[0][0] == "completed" and type(evidence[0][1]) is int:
                    completed.append((agent, turn))
            return completed
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, RecursionError):
        return []


def indexed_resumes(finished):
    """Only activity by an already identified worker can reopen its review."""
    try:
        with _database("thread_history_1.sqlite") as db:
            rows = db.execute("SELECT thread_id, turn_id FROM thread_turns WHERE status='inProgress'")
            return [(digest(agent), digest(turn)) for agent, turn in rows
                    if isinstance(agent, str) and digest(agent) in finished and isinstance(turn, str) and turn]
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def interrupted_reviews(thread, pending):
    """Only a terminal interruption in a finished parent request can free an old role."""
    try:
        with _database("thread_history_1.sqlite") as db:
            rows = db.execute(
                "SELECT p.turn_id, c.thread_id, c.turn_id FROM thread_turns p "
                "JOIN thread_turns c ON c.root_turn_id=p.turn_id "
                "WHERE p.thread_id=? AND p.status IN ('completed','interrupted') "
                "AND typeof(p.completed_at)='integer' AND c.thread_id!=p.thread_id "
                "AND c.status='interrupted' AND typeof(c.completed_at)='integer' "
                "AND NOT EXISTS (SELECT 1 FROM thread_turns other WHERE other.thread_id=c.thread_id "
                "AND other.turn_id!=c.turn_id)", (thread,))
            return pending.keys() & {(digest(parent), digest(agent), digest(turn)) for parent, agent, turn in rows}
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return set()


def completed_parent_turns(thread):
    try:
        with _database("thread_history_1.sqlite") as db:
            return [turn for turn, in db.execute(
                "SELECT turn_id FROM thread_turns WHERE thread_id=? AND status='completed' "
                "AND typeof(completed_at)='integer'", (thread,)) if isinstance(turn, str) and turn]
    except (OSError, sqlite3.Error, ValueError):
        return []


def command_exits(agent, turn, pending):
    """A command's exit is evidence of completion only, never a successful check."""
    try:
        with _database("thread_history_1.sqlite") as db:
            db.create_function("awaited", 1, lambda call: digest(call) in pending)
            rows = db.execute(
                "SELECT item_id, item_type, item_json FROM thread_items "
                "WHERE thread_id=? AND turn_id=? AND awaited(item_id)", (agent, turn))
            seen, exits = set(), set()
            for call, kind, raw in rows:
                key = digest(call)
                if key in seen:
                    exits.discard(key)
                    continue
                seen.add(key)
                if kind != "commandExecution":
                    continue
                item = decode(raw)
                code = item.get("exitCode")
                if (item.get("type") == kind and item.get("id") == call
                        and item.get("source") == "unifiedExecStartup" and type(code) is int
                        and item.get("status") == ("completed" if code == 0 else "failed")):
                    exits.add(key)
            return exits
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, RecursionError):
        return set()


def task_name_used(thread, name):
    """Refuse a known root path before reserving a role. History never authorizes a launch."""
    if not isinstance(name, str) or not name:
        return False
    try:
        with _database("thread_history_1.sqlite") as db:
            return db.execute(
                "SELECT 1 FROM thread_items WHERE thread_id=? AND item_type='subAgentActivity' "
                "AND json_extract(item_json, '$.type')=item_type AND json_extract(item_json, '$.id')=item_id "
                "AND json_extract(item_json, '$.kind')='started' AND json_extract(item_json, '$.agentPath')=? "
                "LIMIT 1", (thread, f"{_ROOT_AGENT}/{name}")).fetchone() is not None
    except (OSError, sqlite3.Error, ValueError):
        return False


def started_agents(thread, pending):
    """Fetch payloads only for the exact parent turns and calls still awaiting an ID."""
    try:
        with _database("thread_history_1.sqlite") as db:
            db.create_function("awaited", 2, lambda turn, call: (digest(turn), digest(call)) in pending)
            rows = db.execute(
                "SELECT turn_id, item_id, item_json FROM thread_items "
                "WHERE thread_id=? AND item_type='subAgentActivity' AND awaited(turn_id, item_id)", (thread,))
            agents = {}
            for turn, call, raw in rows:
                item = decode(raw)
                if item.get("kind") != "started":
                    continue
                key = digest(turn), digest(call)
                agent = item.get("agentThreadId")
                if (item.get("type") != "subAgentActivity" or item.get("id") != call or agent == thread
                        or not isinstance(agent, str) or not agent.strip() or key in agents):
                    return {}
                agents[key] = digest(agent)
            return agents
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, RecursionError):
        # A missing, locked or incompatible projection supplies no confirmation.
        return {}


def spawn_refused(message):
    """Recognize refusals before creation. Timeouts and unknown dispatch errors are inconclusive."""
    return isinstance(message, str) and (
        message == "collab spawn failed: agent thread limit reached"
        or re.fullmatch(rf"agent path `{_ROOT_AGENT}/[\w-]+` already exists", message) is not None
    )


# Desktop may omit PostToolUse when dispatch itself rejects the call.
_DISPATCH = re.compile(
    r' tool_name=collaborationspawn_agent thread\.id=(?P<thread>[\w-]+)'
    r' conversation\.id=(?P=thread) turn\.id=(?P<turn>[\w-]+) turn_id=(?P=turn)'
    r' tool_source="direct" call_id="(?P<call>[\w-]+)" codex\.tool\.phase="dispatch" aborted=false\Z'
)


def rejected_spawns(thread, pending):
    """Only a positive refusal for the original parent turn and call can release a reservation."""
    try:
        with _database("logs_2.sqlite") as db:
            rows = db.execute(
                "SELECT feedback_log_body FROM logs WHERE thread_id=? AND level='ERROR' "
                "AND target='codex_core::tools::router' AND feedback_log_body LIKE '%tool_name=collaborationspawn_agent %'",
                (thread,))
            rejected = set()
            for body, in rows:
                dispatch, _, message = body.partition("}:dispatch_tool_call_with_state: error=")
                match = _DISPATCH.search(dispatch)
                if match and match["thread"] == thread and spawn_refused(message):
                    rejected.add((digest(match["turn"]), digest(match["call"])))
            return rejected.intersection(pending)
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError):
        return set()
