"""Use the same native Codex client and workspace boundaries for every author."""

from contextlib import contextmanager
import time

from integrations.codex.gate import client
from review_hook import MissingPostToolUse

from . import evidence, public_tests, quota, runtime


class SharedFailure(RuntimeError):
    """A failure of the common environment, outside the participant's result."""


def _plain(connection, thread, prompt):
    """Wait for the author's final message and all launched work, including subagents."""
    request = {"threadId": thread, "input": [{"type": "text", "text": prompt}]}
    turn = connection.request("turn/start", request)["turn"]["id"]
    finished = None
    trace = connection.observe
    while finished is None or trace.running or connection.pending:
        message = connection.pending.popleft() if connection.pending else connection._read()
        if message.get("method") != "turn/completed":
            continue
        data = message["params"]
        if data["threadId"] == thread and data["turn"]["id"] == turn:
            finished = data["turn"]["status"]
    messages = [event["item"]["text"] for event in trace.events if event.get("thread") == thread
                and event.get("item", {}).get("type") == "agentMessage"]
    if finished != "completed" or not messages:
        return {"status": "BLOCKED", "reason": "Нет завершённой сдачи автора", "messages": messages}
    return {"status": "SUBMITTED", "messages": messages}


@contextmanager
def _plain_session(local, project, env, trace, profile):
    with runtime.server(local, project, env, observe=trace) as connection:
        tests = public_tests.ProjectTests(project, profile)
        thread, _ = connection.start(project, permissions=runtime.PERMISSIONS, tool=tests)
        listing = connection.request("hooks/list", {"threadId": thread})["data"]
        if len(listing) != 1 or listing[0]["hooks"] or listing[0]["errors"] or listing[0]["warnings"]:
            raise SharedFailure("В изолированной сессии подключены посторонние хуки")

        def submit(prompt, *, next_profile=None, before_send=None):
            if next_profile is not None:
                tests.profile = next_profile
            with client.turn_deadline(connection.process, runtime.RUN_SECONDS):
                if before_send is not None:
                    before_send()
                return _plain(connection, thread, prompt)

        yield submit


@contextmanager
def conversation(local, frozen, home, project, arm, participant, profile):
    """Keep the conversation only within this participant's chain."""
    env = runtime.provision(local, frozen, home, project, arm, participant, profile)
    trace = evidence.Trace()
    directory = home / ".cache/timmy-review"
    if arm == "timmy":
        session = client.checked_session(directory, project, local.binary, env=env,
                                         permissions=runtime.PERMISSIONS, observe=trace,
                                         timeout_seconds=runtime.RUN_SECONDS)
    else:
        session = _plain_session(local, project, env, trace, profile)
    with session as submit:
        yield Author(arm, directory, submit, trace)


class Author:
    def __init__(self, arm, directory, submit, trace):
        self.arm = arm
        self.directory = directory
        self.submit = submit
        self.trace = trace
        self.started = False

    def run(self, prompt, profile, *, before_send=None):
        """One public task, no hidden grade or feedback from another participant."""
        self.trace.reset()
        start = time.monotonic()
        options = {"next_profile": profile} if self.started else {}
        if before_send is not None:
            options["before_send"] = before_send
        try:
            result = self.submit(prompt, **options)
        except MissingPostToolUse as error:
            if self.arm != "timmy":
                raise
            # A confirmed Stop can identify the run even when begin has no item/completed.
            self.trace.runs.add(error.run)
            result = dict(status="BLOCKED", reason=str(error), run=error.run)
        except (client.TurnDeadlineExceeded, client.UnpairedHook) as error:
            if self.trace.parent not in self.trace.running:
                raise
            result = dict(status="BLOCKED", reason=str(error))
        self.started = True
        tester = self.trace.tester(self.directory) if self.arm == "timmy" else []
        requests = self.trace.requests(self.directory.parents[1])
        seconds = time.monotonic() - start
        receipt = {"result": result, "usage": self.trace.costs(seconds, tester, result.get("reviewers", ())),
                   "phases": self.trace.phases(), "tester": tester, "events": self.trace.events,
                   "requests": requests}
        if self.arm == "timmy":
            if result["status"] == "PASS":
                self._verify(result, tester)
            elif result["status"] not in {"PAUSED", "BLOCKED"}:
                result.update(status="BLOCKED", reason="Гейт не подтвердил готовность задачи")
        elif self.arm == "ecc" and result["status"] == "SUBMITTED" and "reviewer" not in receipt["usage"]:
            result.update(status="BLOCKED", reason="ECC не завершил собственное ревью")
        if any(record.get("quota_exhausted") for record in tester):
            receipt["quota"] = "interrupted"
        elif result["status"] != "PAUSED":
            if self.trace.interrupted:
                receipt["quota"] = "interrupted"
            elif quota.rate_limited(self.trace.errors):
                receipt["quota"] = "interrupted" if self.trace.running or self.trace.usage or self.trace.checks else "rejected"
        return receipt

    def _verify(self, result, tester):
        """A claim in chat cannot substitute for a receipt linked to four reviewers."""
        if (len(set(result.get("reviewers", ()))) != 4 or not result.get("candidate")
                or not result.get("stop") or not result.get("key")
                or not any(record["status"] == "PASS" for record in tester)):
            result.update(status="BLOCKED", reason="Нет полного доказательства строгого цикла")
