"""Private stdio MCP endpoint for the report pilot. No shell or caller-selected paths."""

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timmy_gate
from gate import cases, isolated_tester, snapshot
from gate.contracts import canonical, decode, digest, environment_hash
from gate.store import Conflict, Store
from review_hook import claim_mcp_call

TOOL = {
    "name": "gate",
    "description": "Verify this project. For begin send the exact user request and requirements in data. "
                   "Use the same run for freeze, check and status. Doctor takes no other arguments.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"enum": ["doctor", "begin", "freeze", "check", "status"]},
            "run": {"type": "string"},
            "data": {"type": "object"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}


def _begin(directory, root, profile, state, data):
    if data.keys() != {"request", "requirements"}:
        raise ValueError("Expected the original request and requirements")
    request = data["request"]
    if not isinstance(request, str) or not request.strip():
        raise ValueError("Empty request")
    run = state["run"]
    result = timmy_gate.execute(directory, root, "begin", run, {"requirements": data["requirements"]})
    store = Store(directory)
    state = store.read(run)
    if state.get("packet_hash"):
        return result
    inputs = {
        "assignment": state["ticket"],
        "prompt": request,
        "requirements": state["requirements"],
        "adapter": profile["adapter"],
        "fixture": profile["fixture"],
        "allowed_args": profile["allowed_args"],
        "public_interface": profile["public_interface"],
    }
    packet = isolated_tester.generate(inputs)
    cases.validate(packet, state["ticket"], state["requirements"], profile)
    if snapshot.fingerprint(root) != state["start_tree"]:
        raise Conflict("Project changed during independent testing")
    store.update(run, state["revision"], {"packet_hash": digest(packet), "tester_packet": packet})
    return result


def dispatch(directory, root, arguments):
    try:
        action = arguments["action"]
        profile = timmy_gate.profile_for(directory, root)
        if profile.get("transport") != "mcp":
            raise ValueError("MCP is not configured for this project")
        if action == "doctor" and arguments.keys() == {"action"}:
            return timmy_gate.execute(directory, root, action, None, {})
        run = arguments["run"]
        if action == "status" and arguments.keys() == {"action", "run"}:
            return timmy_gate.execute(directory, root, action, run, {})
        if action not in ("begin", "freeze", "check"):
            raise ValueError("Unknown gate action")
        state = Store(directory).read(run)
        if state["root"] != str(root) or state["environment"] != environment_hash(profile):
            raise Conflict("Wrong project or environment")
        claim_mcp_call(directory, state, arguments)
        if action == "begin" and arguments.keys() == {"action", "run", "data"}:
            return _begin(directory, root, profile, state, arguments["data"])
        if arguments.keys() != {"action", "run"} or action == "begin":
            raise ValueError("Unexpected arguments")
        if action == "check":
            return timmy_gate.execute(directory, root, action, run, {})
        packet = state.get("tester_packet")
        if not packet:
            raise ValueError("Run begin to obtain an independent packet before freeze")
        data = {"packet": packet, "requirements": state["requirements"]}
        result = timmy_gate.execute(directory, root, action, run, data)
        return {**result, "cases": packet["cases"]}
    except Conflict as error:
        return {"status": "STALE", "reason": str(error)[:240]}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, ImportError, sqlite3.Error, RecursionError) as error:
        return {"status": "BLOCKED", "reason": str(error)[:240]}


def reply(directory, root, message):
    method = message["method"]
    if method == "initialize":
        return {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}},
                "serverInfo": {"name": "timmy", "version": "1"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call" and message["params"]["name"] == TOOL["name"]:
        result = dispatch(directory, root, message["params"]["arguments"])
        return {"structuredContent": result, "content": [{"type": "text", "text": canonical(result).decode()}]}
    raise ValueError("Unsupported MCP request")


def main():
    os.umask(0o077)
    directory = Path.home() / ".cache/timmy-review"
    root = Path.cwd()
    for line in sys.stdin.buffer:
        envelope = {"jsonrpc": "2.0", "id": None}
        try:
            request = decode(line)
            if "id" not in request:
                continue
            envelope["id"] = request["id"]
            envelope["result"] = reply(directory, root, request)
        except (ValueError, TypeError, KeyError, RecursionError):
            envelope["error"] = {"code": -32602, "message": "Invalid request"}
        print(canonical(envelope).decode(), flush=True)


if __name__ == "__main__":
    main()
