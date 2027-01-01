"""Observed inputs, tool calls and costs for the private report."""

import json
from pathlib import Path
import re
import time

from integrations.codex.gate.session import digest as agent_id

from . import artifacts


_ROLES = {"timmy_reviewer": "reviewer", "timmy_architect": "architect", "reviewer": "reviewer"}
_ITEMS = {"agentMessage", "commandExecution", "fileChange", "mcpToolCall", "dynamicToolCall",
          "subAgentActivity", "collabAgentToolCall", "userMessage"}
_RUN = re.compile(r"[a-zA-Z0-9_-]{1,96}")


def usage(calls, tokens, seconds):
    return {"calls": calls, "input_tokens": tokens.get("inputTokens", tokens.get("input_tokens")),
            "output_tokens": tokens.get("outputTokens", tokens.get("output_tokens")), "seconds": seconds}


def combine(records):
    """Keep unknown counts distinct from observed zeroes."""
    return {key: sum(row[key] for row in records) if all(row.get(key) is not None for row in records) else None
            for key in ("calls", "input_tokens", "output_tokens", "seconds")}


class Trace:
    """One observer per conversation. Counter baselines survive a stage change."""

    def __init__(self):
        self.parent = None
        self.roles = {}
        self.totals = {}
        self.input_offsets = {}
        self.tester_offsets = {}
        self.reset()

    def reset(self):
        self.events = []
        self.times = {}
        self.usage = {}
        self.calls = {}
        self.running = set()
        self.checks = []
        self.runs = set()
        self.errors = []
        self.interrupted = False

    def __call__(self, message):
        method = message.get("method")
        data = message.get("params", {})
        reply = message.get("result") or {}
        if isinstance(reply, dict) and "activePermissionProfile" in reply:
            self.parent = reply["thread"]["id"]
        if method == "thread/started":
            thread = data["thread"]
            if thread.get("agentRole"):
                role = thread.get("agentRole")
                self.roles[thread["id"]] = _ROLES.get(role, "other")
        if method == "error" or "error" in message:
            self.errors.append((data.get("error") or message.get("error") or {}).get("message", ""))
        if method in ("hook/started", "hook/completed"):
            run = data["run"]
            # Keep correlation keys, never hook commands, output, or Stop markers.
            self.events.append(dict(method=method, thread=data["threadId"], turn=data["turnId"],
                                    name=run["eventName"], status=run["status"], id=agent_id(run["id"]),
                                    startedAt=run["startedAt"], scope=run["scope"], displayOrder=run["displayOrder"],
                                    handlerType=run["handlerType"], executionMode=run["executionMode"],
                                    source=run["source"], sourcePath=agent_id(run["sourcePath"])))
        if method == "thread/tokenUsage/updated":
            self._tokens(data["threadId"], data["tokenUsage"])
        if method in ("turn/started", "turn/completed"):
            self._turn(method, data)
        if method in ("item/started", "item/completed") and data["item"]["type"] in _ITEMS:
            self._item(data, completed=method == "item/completed")

    def _tokens(self, thread, tokens):
        total = tokens["total"]
        previous = self.totals.get(thread, {})
        self.totals[thread] = total
        delta = self.usage.setdefault(thread, {})
        for name in ("inputTokens", "outputTokens"):
            value = total[name] - previous.get(name, 0)
            delta[name] = delta.get(name, 0) + value if value >= 0 and delta.get(name, 0) is not None else None
        self.calls[thread] = self.calls.get(thread, 0) + 1

    def _turn(self, method, data):
        thread = data["threadId"]
        now = time.monotonic()
        if method == "turn/started":
            self.running.add(thread)
            self.times.setdefault(thread, [now, None])
        else:
            self.running.discard(thread)
            self.times.setdefault(thread, [None, None])[1] = now
            turn = data["turn"]
            error = turn.get("error") or {}
            self.errors.extend((error.get("message", ""), str(error.get("codexErrorInfo", ""))))
            self.interrupted |= turn.get("status") == "interrupted" or bool(error)
        self.events.append(dict(method=method, thread=thread, turn=data["turn"]["id"],
                                status=data["turn"].get("status")))

    def _item(self, data, *, completed):
        item = data["item"]
        if completed:
            self.events.append(dict(thread=data["threadId"], turn=data["turnId"], item=item))
            if item["type"] == "subAgentActivity" and item["kind"] == "started":
                self.roles.setdefault(item["agentThreadId"], "other")
        if item["type"] != "mcpToolCall" or item.get("server") != "timmy" or item.get("tool") != "gate":
            return
        arguments = item.get("arguments") or {}
        run = arguments.get("run")
        if not isinstance(run, str) or not _RUN.fullmatch(run):
            return
        # A paid begin may already have a tester record before its completion arrives.
        self.runs.add(run)
        if not completed or arguments.get("action") != "check":
            return
        result = item.get("result") or {}
        check = result.get("structuredContent")
        if check is None and result.get("content"):
            try:
                check = json.loads(result["content"][0]["text"])
            except (TypeError, KeyError, ValueError):
                return
        if isinstance(check, dict) and check.get("run") == run and check.get("results"):
            self.checks.append(check)

    def costs(self, seconds, tester=(), reviewers=()):
        # A Codex launch may omit agentRole. The accepted receipt orders its pairs by role.
        if len(reviewers) == 4:
            roles = dict(zip(reviewers, ("reviewer", "architect") * 2))
            for thread in self.roles:
                if agent_id(thread) in roles:
                    self.roles[thread] = roles[agent_id(thread)]
        by_role = {}
        for thread in self.times.keys() | self.usage.keys() | {self.parent}:
            role = "author" if thread == self.parent else self.roles.get(thread, "other")
            start, end = self.times.get(thread, (None, None))
            elapsed = seconds if role == "author" else end - start if start and end else None
            row = usage(self.calls.get(thread), self.usage.get(thread, {}), elapsed)
            by_role.setdefault(role, []).append(row)
        for attempt in tester:
            row = usage(1, attempt["usage"] or {}, attempt["elapsed_seconds"])
            by_role.setdefault("tester", []).append(row)
        return {key: combine(rows) for key, rows in by_role.items()}

    def tester(self, directory: Path):
        """Charge only new attempts when a later stage reads an earlier run."""
        records = []
        for run in sorted(self.runs):
            path = directory / "tester" / f"{run}.json"
            if path.is_file():
                history = artifacts.read_json(path)
                if history["run"] != run:
                    raise ValueError("Чужая запись тестировщика")
                attempts = history["attempts"]
                records.extend(attempts[self.tester_offsets.get(run, 0):])
                self.tester_offsets[run] = len(attempts)
        return records

    def requests(self, home):
        """Codex stores the actual child prompts, including reviewer requests, in its private rollout."""
        inputs = {}
        for path in (home / ".codex/sessions").rglob("*.jsonl"):
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as stream:
                first = json.loads(stream.readline())
                if first.get("type") != "session_meta":
                    continue
                metadata = first["payload"]
                thread = metadata["id"]
                if thread != self.parent and thread not in self.times and thread not in self.usage:
                    continue
                if thread != self.parent:
                    self.roles[thread] = _ROLES.get(metadata.get("agent_role"), "other")
                stream.seek(self.input_offsets.get(thread, stream.tell()))
                messages = []
                for line in stream:
                    entry = json.loads(line)
                    item = entry.get("payload", {})
                    if (entry["type"] == "response_item" and item.get("type") == "message"
                            and item.get("role") == "user"):
                        messages.append(item["content"])
                self.input_offsets[thread] = stream.tell()
                inputs[thread] = dict(role=self.roles.get(thread, "author"), messages=messages)
        return inputs

    def phases(self):
        """A phase records a check on a frozen tree, without causal attribution."""
        phases = []
        seen = set()
        for check in self.checks:
            version = check["inputs"]["candidate"]
            if version in seen:
                continue
            seen.add(version)
            if not phases and check.get("baseline_results"):
                phases.append(_observation("Исходный проект", "Независимый тестировщик",
                                           check["baseline_key"], check["baseline_results"]))
            results = check["results"]
            phases.append(_observation(f"Quality Gate · {check['attempt']}", "Quality Gate", version, results))
        return phases

    def gate(self, receipt):
        """Only the last complete check of this run can substantiate its receipt."""
        for check in reversed(self.checks):
            if not receipt.get("run") or check.get("run") != receipt["run"]:
                continue
            required = check.get("required")
            results = check["results"]
            if not required or sorted(required) != sorted(row["id"] for row in results):
                continue
            if any(not row.get("evidence") for row in results):
                continue
            if (not check.get("key") or not check.get("attempt") or not receipt.get("candidate")
                    or check["key"] != receipt.get("key") or check["attempt"] != receipt.get("attempt")
                    or check["inputs"]["candidate"] != receipt["candidate"]
                    or artifacts.digest(check) != receipt.get("checks")):
                return {}
            observed = dict(check=check["status"], run=check["run"], attempt=check["attempt"],
                            key=check["key"], candidate=receipt["candidate"])
            reviewers = receipt.get("reviewers", ())
            if (receipt.get("status") == check["status"] == "PASS" and receipt.get("stop")
                    and len(reviewers) == len(set(reviewers)) == 4):
                observed.update(review="PASS", final="PASS", stop="PASS")
            return observed
        return {}


def _observation(name, source, version, results):
    outcomes = {row["id"]: row["status"] == "PASS" for row in results}
    signals = [row["id"] for row in results if row["status"] == "FAIL"]
    return dict(name=name, snapshot=version, cases=outcomes, source=source, signals=signals)
