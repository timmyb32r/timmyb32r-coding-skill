"""Private stdio MCP endpoint for approved projects."""

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timmy_gate
from gate import cases, isolated_tester, project, snapshot
from gate.contracts import canonical, decode, digest, environment_hash
from gate.store import Conflict, Store
from gate.persistence import claim_mcp_call

TOOL = {
    "name": "gate",
    "description": "Start with status for the assigned run and its contract. For begin send data.requirements. "
                   "In a managed session omit data.request. Otherwise send the exact user request in data.request. "
                   "For a project, add data.interface with the public call signatures. If the tester asks for "
                   "details, repeat begin with the same request and requirements and clarify only interface. "
                   "When a request changes a prior case, use its key from status.contract.previous_cases in "
                   "replaces and cite the change in basis. Preserve all unaffected cases. "
                   "For a project bug, set bugfix=true on the affected requirement. Omit failure unless you have an exact case and "
                   "observed result. The gate requires a failing independent observation on the original. "
                   "For a project, use freeze with data.save_cases=true to save the approved bank before editing. "
                   "After freeze, preview without data runs draft package tests. For Go it also works after "
                   "check. Run it before checking a new test package to identify skips and compare the baseline. "
                   "It replays the required regressions against the original and checks missing declarations. "
                   "For up to 16 Go tests in one entry or changed package, use preview with "
                   "data.go_test=relative/package:TestName,TestOther after freeze, including after check. "
                   "The response scope is packages for the full test set or selected for named tests. "
                   "Preview never authorizes review. Use the same run for freeze, preview, check and status. "
                   "Doctor takes no other arguments.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"enum": ["doctor", "begin", "freeze", "preview", "check", "status", "pause"]},
            "run": {"type": "string"},
            "data": {"type": "object"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}


def _process_requirements(requirements):
    """The tester owns the public observations. The gate retains test names and inspections."""
    public = ("source", "kind", "when", "expect", "bugfix", "failure")
    return [{name: item[name] for name in public if name in item}
            for item in requirements if item.get("proof") == "process" and item["stage"] == "now"]


def _begin(directory, root, profile, state, data):
    allowed = {"request", "requirements", "continue_from", "interface"}
    if "requirements" not in data:
        raise ValueError("Expected requirements")
    if "bugfix" in data:
        raise ValueError("Put bugfix on the affected requirement in data.requirements, not on data")
    if data.keys() - allowed:
        raise ValueError("Only request, requirements, continue_from and interface are allowed in data")
    request = state["original_request"] if profile.get("managed") else data["request"]
    if not isinstance(request, str) or not request.strip():
        raise ValueError("Empty request")
    interface = data.get("interface", state.get("tester_interface"))
    if "interface" in data:
        if not project.enabled(profile) or not isinstance(interface, str) or not interface.strip():
            raise ValueError("Expected a non-empty project interface")
        if len(interface.encode()) > project.MAX_CLIENT_BYTES:
            raise ValueError("Project interface is too large")
    run = state["run"]
    registration = {k: v for k, v in data.items() if k != "request"}
    result = timmy_gate.execute(directory, root, "begin", run, registration)
    store = Store(directory, create=False)
    state = store.read(run)
    if state.get("packet_hash"):
        return result
    if state.get("tester_quota_exhausted"):
        raise ValueError("Tester quota exhausted for this run")
    inputs = {
        "assignment": state["ticket"],
        "prompt": request,
        "requirements": state["requirements"],
        "adapter": profile["adapter"],
        "fixture": profile["fixture"],
        "allowed_args": profile["allowed_args"],
        "public_interface": profile["public_interface"],
    }
    record = None
    if state.get("packet_limit"):
        return state["packet_limit"]
    retained = []
    if project.enabled(profile):
        inputs.update(language=profile["language"], entry=profile["entry"], max_client_bytes=project.MAX_CLIENT_BYTES,
                      requirements=_process_requirements(state["requirements"]))
        if profile.get("client_entries"):
            inputs["client_entries"] = profile["client_entries"]
        if interface:
            inputs["public_interface"] += "\nAuthor's proposed calls:\n" + interface
        clarification = dict(state.get("clarification") or {})
        if state.get("replaced"):
            rejected = state["replaced"][-1]
            clarification.update(rejected_case_reason=rejected["reason"], rejected_cases=rejected["rejected_cases"])
        retained = state.get("retained_cases", [])
        if retained:
            clarification["retained_cases"] = retained
        if clarification:
            inputs["clarification"] = clarification
        record = {"status": "BLOCKED", "packet_hash": None}
    try:
        packet = isolated_tester.generate(inputs, record=record) if record is not None else isolated_tester.generate(inputs)
        packet_hash = digest(packet)
        if record is not None:
            record["packet_hash"] = packet_hash
        if packet["assignment"] != state["ticket"]:
            raise ValueError("wrong assignment or oversized packet")
        size = len(canonical(packet))
        if record is not None:
            record["packet_bytes"] = size
            record["case_bytes"] = [len(canonical(case)) for case in packet.get("cases", [])]
        if size > cases.MAX_PACKET_BYTES and record is None:
            raise ValueError("wrong assignment or oversized packet")
        if size > cases.MAX_PACKET_BYTES:
            clarification = {"packet_bytes": size, "max_packet_bytes": cases.MAX_PACKET_BYTES}
            if state.get("oversized_once"):
                blocked = dict(status="BLOCKED", reason="Повторное превышение размера пакета.", **clarification)
                store.update(run, state["revision"], {"packet_limit": blocked, "clarification": clarification})
                return blocked
            reason = "Пакет слишком велик. Повтори begin с теми же данными."
        elif packet.get("questions") or packet.get("gaps"):
            clarification = {"questions": packet.get("questions", []), "gaps": packet.get("gaps", [])}
            reason = "Тестировщик запросил уточнение"
        else:
            clarification = None
        if clarification:
            if record is not None:
                fields = {"clarification": clarification, "tester_interface": interface}
                if "packet_bytes" in clarification:
                    fields["oversized_once"] = True
                store.update(run, state["revision"], fields)
            return {"status": "BLOCKED", "reason": reason, **clarification}
        checks = cases.validate(packet, state["ticket"], state["requirements"], profile)
        if retained:
            current = {canonical(case) for case in checks}
            if any(canonical(case) not in current for case in retained):
                raise ValueError("Keep the previously verified clients from clarification.retained_cases unchanged")
        if snapshot.fingerprint(root, profile=profile) != state["start_tree"]:
            raise Conflict("Project changed during independent testing")
        from gate.client import require_client
        require_client(directory, state["session"], root, required=profile.get("managed", False))
        if record is not None:
            record["status"] = "PASS"
    except Conflict:
        if record is not None:
            record["status"] = "STALE"
        raise
    finally:
        if record is not None:
            store.record_tester(run, record)
            if record.get("quota_exhausted"):
                store.update(run, state["revision"], {"tester_quota_exhausted": True})
    store.update(run, state["revision"], {"packet_hash": packet_hash, "tester_packet": packet,
                                          "tester_interface": interface, "clarification": None})
    return result


def dispatch(directory, root, arguments):
    try:
        action = arguments["action"]
        if action != "doctor":
            state = Store(directory, create=False).read(arguments["run"])
            root = Path(state["root"])
        profile = timmy_gate.profile_for(directory, root)
        if profile.get("transport") != "mcp":
            raise ValueError("MCP is not configured for this project")
        if action == "doctor" and arguments.keys() == {"action"}:
            return timmy_gate.execute(directory, root, action, None, {})
        run = arguments["run"]
        if action == "status" and arguments.keys() == {"action", "run"}:
            with snapshot.verification_reads():
                return timmy_gate.run_status(directory, root, run)
        if action not in ("begin", "freeze", "preview", "check", "pause"):
            raise ValueError("Unknown gate action")
        if state["environment"] != environment_hash(profile):
            raise Conflict("Wrong project or environment")
        claim_mcp_call(directory, state, arguments)
        if action == "preview":
            if arguments.keys() - {"action", "run", "data"}:
                raise ValueError("Unexpected arguments")
            go_test = None
            if "data" in arguments:
                data = arguments["data"]
                if not isinstance(data, dict) or data.keys() != {"go_test"} or not isinstance(data["go_test"], str):
                    raise ValueError("Expected only data.go_test for named Go tests")
                go_test = data["go_test"]
            with snapshot.verification_reads():
                return timmy_gate.preview(directory, state, root, profile, go_test=go_test)
        if action == "begin" and arguments.keys() == {"action", "run", "data"}:
            return _begin(directory, root, profile, state, arguments["data"])
        if action == "pause" and arguments.keys() == {"action", "run", "data"}:
            data = arguments["data"]
            if data.keys() != {"requirement", "question"}:
                raise ValueError("Expected a requirement and question")
            return timmy_gate.execute(directory, root, action, run, data)
        save_cases = (action == "freeze" and project.enabled(profile)
                      and arguments.keys() == {"action", "run", "data"}
                      and isinstance(arguments["data"], dict) and arguments["data"].keys() == {"save_cases"}
                      and arguments["data"]["save_cases"] is True)
        if not save_cases and (arguments.keys() != {"action", "run"} or action == "begin"):
            raise ValueError("Unexpected arguments")
        if action == "check":
            with snapshot.verification_reads():
                return timmy_gate.execute(directory, root, action, run, {})
        packet = state.get("tester_packet")
        if not packet:
            raise ValueError("Run begin to obtain an independent packet before freeze")
        data = {"packet": packet, "requirements": state["requirements"]}
        result = timmy_gate.execute(directory, root, action, run, data, save_cases=save_cases)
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
