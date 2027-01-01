"""Validate the configuration actually selected by a Codex thread."""
import copy
import hashlib
import json
import re
import subprocess
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch

from gate.client import Client, UnpairedHook, binding, check_hooks, checked_session, require_client, run_session
from gate.contracts import canonical, decode, digest
from review_hook import digest as session_key, handle_event, record_client_event, review_status


def launch(agent="child", owner="parent", turn="turn"):
    item = dict(type="subAgentActivity", kind="started", id="call-" + agent, agentThreadId=agent)
    return dict(method="item/completed", params=dict(threadId=owner, turnId=turn, item=item))


def finish(thread="parent", turn="turn", status="completed"):
    return dict(method="turn/completed", params=dict(threadId=thread, turn=dict(id=turn, status=status)))


def thread_status(owner, status):
    return dict(method="thread/status/changed", params=dict(threadId=owner, status=dict(type=status)))


class AppServer:
    """Keep the original order when notifications race RPC responses."""

    def __init__(self, listing, events=(), *, stream=()):
        self.listing = listing
        self.events = events
        self.stream = iter(stream)
        self.pending = deque()
        self.queries = []
        self.turns = iter(("turn", "next"))
        self.stdin = Mock(write=self.respond)
        self.stdout = Mock(readline=self.read)

    def read(self):
        message = self.pending.popleft() if self.pending else next(self.stream, None)
        return canonical(message) + b"\n" if message else b""

    def respond(self, raw):
        request = decode(raw)
        if request["method"] == "initialize":
            result = {}
        elif request["method"] == "initialized":
            return
        elif request["method"] == "thread/start":
            result = dict(cwd=request["params"]["cwd"], sandbox=dict(type="workspaceWrite"),
                          thread=dict(id="parent", sessionId="session"))
        elif request["method"] == "turn/start":
            result = dict(turn=dict(id=next(self.turns)))
            self.pending.extend(self.events)
        elif request["method"] == "hooks/list":
            params = request["params"]
            self.queries.append(params)
            result = self.listing(params)
        else:
            raise AssertionError(request["method"])
        self.pending.append(dict(id=request["id"], result=result))


class ClientTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name).resolve()
        self.root = self.directory / "project"
        self.source = self.directory / "hooks.json"
        self.source.write_bytes(Path(__file__).with_name("hooks.json").read_bytes())
        spec = json.loads(self.source.read_text())["hooks"]
        self.expected = {}
        hooks = []
        for name, groups in spec.items():
            group = groups[0]
            key = name[0].lower() + name[1:]
            handler = group["hooks"][0]
            self.expected[key] = dict(command=handler["command"], matcher=group.get("matcher"),
                                      timeoutSec=handler["timeout"])
            hooks.append(dict(eventName=key, handlerType="command", enabled=True, trustStatus="trusted",
                              source="user", sourcePath=str(self.source), displayOrder=len(hooks),
                              currentHash="sha256:" + digest(key), async_=False, **self.expected[key]))
            hooks[-1]["async"] = hooks[-1].pop("async_")
        self.response = {"data": [dict(cwd=str(self.root), hooks=hooks, errors=[], warnings=[])]}
        self.config = {"files": {str(self.source): hashlib.sha256(self.source.read_bytes()).hexdigest()},
                       "hooks": self.expected}
        (self.directory / "installation.json").write_bytes(canonical(self.config))
        self.session = session_key("session")
        self.parent_turn = "turn"
        self.events = []
        self.stamp = 0

    def check(self, response):
        return check_hooks(response, self.root, self.expected, self.source)

    def hook(self, name="stop", thread="parent", turn="turn", marker="1" * 32, status="completed", *, run_id=None):
        handler = next(h for h in self.response["data"][0]["hooks"] if h["eventName"] == name)
        self.stamp += 1
        scope = "thread" if name == "subagentStart" else "turn"
        run = dict(id=run_id or name, eventName=name, handlerType="command", executionMode="sync", scope=scope,
                   startedAt=self.stamp, source="user", sourcePath=str(self.source),
                   displayOrder=handler["displayOrder"], entries=[], status="running")
        entries = []
        if name in ("stop", "subagentStop") and marker:
            entries.append(dict(kind="warning", text="timmy-stop/1 " + marker))
        params = dict(threadId=thread, turnId=turn, run=run)
        done = dict(params, run=dict(run, status=status, entries=entries))
        return [dict(method="hook/started", params=params), dict(method="hook/completed", params=done)]

    def child(self, agent="child", turn="child-turn", marker="a" * 32):
        return [*self.hook("subagentStart", agent, turn), *self.child_stop(agent, turn, marker)]

    def child_stop(self, agent, turn, marker):
        return [*self.hook("subagentStop", agent, turn, marker), finish(agent, turn)]

    def run_events(self, *notifications, listing=None, observe=None):
        self.events.clear()
        server = AppServer(listing or (lambda params: self.response), notifications)
        self.queries = server.queries
        self.notifications = server.pending
        self.sent = Mock(side_effect=server.stdin.write)
        server.stdin.write = self.sent
        client = Client(server, observe=observe)
        key = client.bind(self.directory, self.session, "parent", self.root, self.config)
        path = binding(self.directory, self.session)
        data = canonical(dict(root=str(self.root), hooks=key, installation=digest(self.config),
                              expires_monotonic=time.monotonic() + 30))
        path.write_bytes(data)

        def record(directory, session, hooks, event):
            self.assertEqual((directory, session, hooks), (self.directory, self.session, key))
            self.assertEqual(path.read_bytes(), data)
            if event.get("unstarted"):
                record_client_event(directory, session, hooks, event)
            self.events.append(event)

        with patch("review_hook.record_client_event", side_effect=record):
            return client.run("parent", "test")

    def test_e01_limits_the_contract_to_observable_outputs(self):
        from e01 import prompt
        request = prompt()
        self.assertIn("Only the six approved invocations", request)
        self.assertIn("Stderr is unconstrained", request)
        self.assertIn("default JSON for id 9", request)
        self.assertIn("one file at a time with cat and a literal absolute path", request)

    def test_reconnecting_stream_waits_for_the_original_turn_and_stop(self):
        notice = dict(method="error", params=dict(
            threadId="parent", turnId="turn", willRetry=True,
            error=dict(message="Reconnecting... 2/5", codexErrorInfo={"responseStreamDisconnected": {
                "httpStatusCode": None}})))
        start, stop = self.hook()
        observed = []
        self.assertEqual(self.run_events(start, notice, stop, finish(), observe=observed.append), [])
        self.assertEqual(observed.count(notice), 1)
        methods = [decode(call.args[0])["method"] for call in self.sent.call_args_list]
        self.assertEqual(methods.count("turn/start"), 1)
        self.assertEqual([event["kind"] for event in self.events], ["stop"])
        for error in (dict(notice, id=1), dict(notice, params=dict(notice["params"], willRetry=False)),
                      dict(notice, params=dict(notice["params"], willRetry=1)),
                      dict(notice, params=dict(notice["params"], error={"message": "failed"}))):
            with self.subTest(error=error):
                with self.assertRaises(ValueError):
                    self.run_events(start, error, stop, finish())
                self.assertEqual(self.events, [])
        for info in ({"responseStreamDisconnected": {}, "rateLimitExceeded": {}},
                     {"responseStreamDisconnected": None}):
            with self.subTest(info=info):
                error = dict(notice, params=dict(notice["params"], error={"codexErrorInfo": info}))
                with self.assertRaises(ValueError):
                    self.run_events(start, error, stop, finish())
                self.assertEqual(self.events, [])
        with self.assertRaises(ValueError):
            self.run_events(notice, finish())
        self.assertEqual(self.events, [])

    def test_stop_requires_a_unique_pair_on_the_current_thread_and_turn(self):
        start, stop = self.hook()
        for events in ([stop], [start, stop, stop], [start, self.hook(thread="other")[1]],
                       [start, self.hook(turn="old")[1]], self.hook(thread="other"), self.hook(turn="old"),
                       self.hook(marker=None), [start, start, stop], [start, stop, start]):
            with self.subTest(events=events):
                with self.assertRaises(ValueError):
                    self.run_events(*events, finish())
                self.assertEqual(self.events, [])

        child_events = []
        expected = []
        for index, owner in enumerate(("one", "two", "three", "four")):
            marker = "abcd"[index] * 32
            child_events.extend([launch(owner), *self.child(owner, "child", marker)])
            expected.extend([dict(kind="launch", call="call-" + owner, agent=owner, parent_turn="turn"),
                             dict(kind="stop", agent=owner, turn="child", parent=False, marker=marker)])
        self.assertEqual(self.run_events(*child_events, start, stop, finish()), [])
        self.assertEqual(self.events, [*expected, dict(kind="stop", request=1, agent="parent", turn="turn",
                                                     parent=True, marker="1" * 32)])

    def test_delayed_tool_hook_starts_match_across_interleaved_threads(self):
        pre, pre_done = self.hook("preToolUse")
        post, post_done = self.hook("postToolUse")
        self.run_events(pre_done, launch(), post_done, *self.child(), pre, post, *self.hook(), finish())
        self.assertEqual([event["kind"] for event in self.events], ["launch", "stop", "stop"])

    def test_tool_hook_crossing_a_second_keeps_its_unique_run_identity(self):
        for delayed in (False, True):
            with self.subTest(delayed=delayed):
                start, done = self.hook("postToolUse")
                done["params"]["run"]["startedAt"] += 1
                pair = (done, start) if delayed else (start, done)
                self.run_events(*pair, *self.hook(), finish())
                self.assertEqual([event["kind"] for event in self.events], ["stop"])

    def test_duplicate_tool_hook_id_with_changed_timestamp_cannot_confirm_a_turn(self):
        start, done = self.hook("postToolUse")
        repeated = copy.deepcopy(start)
        repeated["params"]["run"]["startedAt"] += 1
        with self.assertRaises(ValueError):
            self.run_events(start, repeated, done, *self.hook(), finish())
        self.assertEqual(self.events, [])

    def test_unmatched_tool_hook_cannot_cross_a_stop_or_turn_boundary(self):
        start, done = self.hook("preToolUse")
        for change in (dict(id="other"), dict(startedAt=100), dict(startedAt=done["params"]["run"]["startedAt"] + 1),
                       dict(scope="thread")):
            with self.subTest(change=change):
                other = copy.deepcopy(start)
                other["params"]["run"].update(change)
                with self.assertRaises(UnpairedHook):
                    self.run_events(done, other, *self.hook(), finish())
                self.assertEqual(self.events, [])
        for boundary in (self.hook()[0], finish(), dict(method="turn/started", params=finish()["params"])):
            with self.subTest(boundary=boundary):
                with self.assertRaises(UnpairedHook):
                    self.run_events(done, boundary, start, *self.hook(), finish())
                self.assertEqual(self.events, [])
        child_start, child_done = self.hook("postToolUse", "child", "child-turn")
        with self.assertRaises(UnpairedHook):
            self.run_events(launch(), child_done, *self.hook(), finish(), child_start)
        self.assertEqual([event["kind"] for event in self.events], ["launch"])

    def test_duplicate_or_late_tool_hook_cannot_confirm_a_turn(self):
        start, done = self.hook("preToolUse")
        for events in ([start, done, start, done], [done, done, start], [done, start, start, done],
                       [done, start, done]):
            with self.subTest(events=events):
                with self.assertRaises(ValueError):
                    self.run_events(*events, *self.hook(), finish())
                self.assertEqual(self.events, [])
        with self.assertRaises(ValueError):
            self.run_events(*self.hook(), finish(), done, start)
        self.assertEqual(self.events, [])
        with self.assertRaises(ValueError):
            self.run_events(*self.hook(), finish(), start, done)
        self.assertEqual(self.events, [])

    def test_foreign_stop_cannot_complete_a_verified_thread(self):
        for index in (0, 1):
            for change in (dict(sourcePath="/other.json"), dict(source="project"), dict(displayOrder=99),
                           dict(handlerType="agent"), dict(executionMode="async"), dict(scope="thread")):
                with self.subTest(change=change, index=index):
                    pair = self.hook()
                    pair[index]["params"]["run"].update(change)
                    with self.assertRaises(ValueError):
                        self.run_events(*pair, finish())
                    self.assertEqual(self.events, [])

    def test_only_the_last_warning_from_a_completed_stop_proves_the_turn(self):
        success = self.hook()
        blocked = self.hook(marker="2" * 32, status="blocked")
        for events in ([*blocked], [*success, *blocked], [*blocked, *success[:1]],
                       [*success, *self.hook(marker=None)], [*blocked, *self.hook(marker="2" * 32)],
                       [*success, *self.hook("preToolUse")], [*success, *self.hook(status="failed")]):
            with self.subTest(events=events):
                with self.assertRaises(ValueError):
                    self.run_events(*events, finish())
                self.assertEqual(self.events, [])
        self.run_events(*blocked, *success, finish())
        self.assertEqual(self.events, [dict(kind="stop", request=1, agent="parent", parent=True, turn="turn",
                                           marker="1" * 32)])

    def test_stop_reports_all_unfinished_hooks_only_on_its_own_thread(self):
        pre, pre_done = self.hook("preToolUse")
        post, post_done = self.hook("postToolUse")
        child_start, child_done = self.hook("postToolUse", "child", "child-turn")
        with self.assertRaisesRegex(UnpairedHook, r"stop.*preToolUse.*postToolUse") as conflict:
            self.run_events(child_start, pre, post, *self.hook(), finish())
        self.assertEqual(str(conflict.exception).count("postToolUse"), 1)
        self.assertEqual(self.events, [])
        self.run_events(child_start, pre, post, pre_done, post_done, *self.hook(), finish(),
                        child_done, launch(), *self.child())
        self.assertEqual([event["kind"] for event in self.events], ["launch", "stop", "stop"])

    def test_overlapping_stops_cannot_be_ordered_by_their_completion(self):
        first = self.hook()
        second = self.hook(marker="2" * 32, status="blocked")
        for endings in ((first[1], second[1]), (second[1], first[1])):
            with self.assertRaises(ValueError):
                self.run_events(first[0], second[0], *endings, finish())
            self.assertEqual(self.events, [])
        work = dict(method="item/started", params=dict(threadId="parent", turnId="turn",
                    item=dict(type="commandExecution", id="task")))
        with self.assertRaises(ValueError):
            self.run_events(first[0], work, first[1], finish())
        self.assertEqual(self.events, [])

    def test_repeated_launch_does_not_reconfirm_a_finished_child(self):
        self.run_events(launch(), *self.child(), launch(), *self.hook(), finish())
        self.assertEqual([e["kind"] for e in self.events], ["launch", "stop", "stop"])

    def test_repeated_launch_cannot_change_its_parent_turn(self):
        resumed = dict(method="turn/started", params=dict(threadId="parent", turn=dict(id="next")))
        blocked = self.hook(marker="2" * 32, status="blocked")
        with self.assertRaises(ValueError):
            self.run_events(launch(), *self.child(), *blocked, resumed, launch(turn="next"),
                            *self.hook(turn="next"), finish(turn="next"))
        self.assertEqual([e["kind"] for e in self.events], ["launch", "stop"])

    def test_incomplete_launch_item_invalidates_a_successful_stop(self):
        started = dict(launch(), method="item/started")
        with self.assertRaisesRegex(ValueError, "последнюю остановку"):
            self.run_events(*self.hook(), started, finish())
        self.assertEqual(self.events, [])

    def test_parent_resumption_before_the_last_rpc_rejects_the_previous_turn(self):
        resumed = dict(method="turn/started", params=dict(threadId="parent", turn=dict(id="new")))
        with self.assertRaises(ValueError):
            self.run_events(*self.hook(), finish(), resumed,
                            *self.hook(turn="new", marker="2" * 32), finish(turn="new"))
        self.assertEqual(self.events, [dict(kind="resume", agent="parent", parent=True, turn="new")])

    def test_binding_and_manifest_are_still_checked_at_parent_confirmation(self):
        for target in ("binding", "manifest", "source"):
            with self.subTest(target=target):
                def listing(params):
                    if params == dict(threadId="parent") and self.queries.count(params) == 2:
                        if target == "binding":
                            binding(self.directory, self.session).unlink()
                        elif target == "manifest":
                            (self.directory / "installation.json").write_bytes(canonical(dict(self.config, version=2)))
                        else:
                            self.source.write_bytes(b"{}")
                    return self.response

                (self.directory / "installation.json").write_bytes(canonical(self.config))
                with self.assertRaises(ValueError):
                    self.run_events(*self.hook(), finish(), listing=listing)
                self.assertEqual(self.events, [])

    def test_marker_in_feedback_or_extra_marker_cannot_identify_a_stop(self):
        warning = dict(kind="warning", text="timmy-stop/1 " + "1" * 32)
        for entries in ([dict(warning, kind="feedback")], [warning, warning],
                        [warning, dict(warning, text="timmy-stop/1 " + "2" * 32)],
                        [dict(warning, text="timmy-stop/1 " + "a" * 31)],
                        [dict(warning, text="text " + warning["text"])],
                        [dict(warning, text=warning["text"] + "\n")]):
            with self.subTest(entries=entries):
                start, stop = self.hook()
                stop["params"]["run"]["entries"] = entries
                with self.assertRaises(ValueError):
                    self.run_events(start, stop, finish())
                self.assertEqual(self.events, [])

    def test_subagent_start_is_thread_scoped_but_identifies_the_child_turn(self):
        started = dict(method="turn/started", params=dict(threadId="child", turn=dict(id="child-turn")))
        trace = self.child()
        self.assertEqual([event["params"]["run"]["scope"] for event in trace[:-1]],
                         ["thread", "thread", "turn", "turn"])
        self.run_events(launch(), started, *trace, *self.hook(), finish())
        self.assertEqual(self.events[1], dict(kind="stop", agent="child", turn="child-turn",
                                              parent=False, marker="a" * 32))
        for index, wrong_scope in enumerate(("turn", "turn", "thread", "thread")):
            with self.subTest(index=index):
                invalid = self.child()
                invalid[index]["params"]["run"]["scope"] = wrong_scope
                with self.assertRaisesRegex(ValueError, "subagent"):
                    self.run_events(launch(), started, *invalid, *self.hook(), finish())
                self.assertEqual([event["kind"] for event in self.events], ["launch"])

    def test_thread_scope_does_not_authorize_another_owner_or_turn(self):
        for owner, turn, reason in (("parent", "turn", "поток обработчика"), ("child", None, "идентификатора"),
                                    ("child", "", "идентификатора"), ("child", "old", "другого хода")):
            with self.subTest(owner=owner, turn=turn):
                start = self.hook("subagentStart", owner, turn)
                stop = self.hook("subagentStop", "child", "child-turn")
                with self.assertRaisesRegex(ValueError, reason):
                    self.run_events(launch(), *start, *stop, finish("child", "child-turn"), *self.hook(), finish())
                self.assertEqual([event["kind"] for event in self.events], ["launch"])

    def test_bad_start_cannot_be_completed_by_a_good_stop(self):
        for status in ("blocked", "failed"):
            with self.subTest(status=status):
                start = self.hook("subagentStart", "child", "child-turn", status=status)
                with self.assertRaises(ValueError):
                    self.run_events(launch(), *start, *self.hook("subagentStop", "child", "child-turn"),
                                    finish("child", "child-turn"), *self.hook(), finish())
                self.assertEqual([event["kind"] for event in self.events], ["launch"])

    def test_child_completion_needs_a_launch_start_stop_and_matching_turn(self):
        for role in ("worker", "explorer", "default", "timmy_tester", "timmy_architect", "timmy_reviewer"):
            start = self.hook("subagentStart", role, "child-turn")
            blocked = self.hook("subagentStop", role, "child-turn", "b" * 32, "blocked")
            stop = self.hook("subagentStop", role, "child-turn", "a" * 32)
            end = finish(role, "child-turn")
            for trace in ([launch(role), *start, *blocked, end], [launch(role), *start, *stop],
                          [launch(role), *stop, end], [launch(role), *start, *stop, finish(role, "old")],
                          [launch(role), *start, *stop, finish(role, "child-turn", "failed")],
                          [launch(role, owner="other"), *start, *stop, end]):
                with self.subTest(role=role, trace=trace):
                    with self.assertRaises(ValueError):
                        self.run_events(*trace, *self.hook(), finish())
                    self.assertFalse([e for e in self.events if e["kind"] == "stop"])
            self.run_events(launch(role), *start, *blocked, *stop, end, *self.hook(), finish())
            self.assertEqual([e["marker"] for e in self.events if e["kind"] == "stop"], ["a" * 32, "1" * 32])

    def test_early_child_stop_can_precede_post_tool_use_and_launch_reply(self):
        for trace in ([launch(), *self.child()], [*self.child(), launch()]):
            self.run_events(launch(owner="unrelated"), *trace, *self.hook("postToolUse"), *self.hook(), finish())
            self.assertEqual(self.events[:2], [
                dict(kind="launch", call="call-child", agent="child", parent_turn="turn"),
                dict(kind="stop", agent="child", parent=False, turn="child-turn", marker="a" * 32),
            ])
            self.assertEqual(len(self.events), 3)

    def test_delayed_launch_preserves_stop_and_resume_order(self):
        for turn in ("child-turn", "new-turn"):
            resumed = dict(method="turn/started", params=dict(threadId="child", turn=dict(id=turn)))
            first = self.child()
            second = self.child_stop("child", turn, "b" * 32)
            for after_stop in (False, True):
                with self.subTest(turn=turn, launch_after_stop=after_stop):
                    trace = [*second, launch()] if after_stop else [launch(), *second]
                    self.run_events(*first, resumed, *trace, launch(), *self.hook(), finish())
                    self.assertEqual(self.events, [
                        dict(kind="launch", call="call-child", agent="child", parent_turn="turn"),
                        dict(kind="stop", agent="child", turn="child-turn", parent=False, marker="a" * 32),
                        dict(kind="resume", agent="child", turn=turn, parent=False),
                        dict(kind="stop", agent="child", turn=turn, parent=False, marker="b" * 32),
                        dict(kind="stop", request=1, agent="parent", turn="turn", parent=True, marker="1" * 32),
                    ])

    def test_child_resumed_on_the_same_or_next_turn_requires_another_stop(self):
        for turn in ("child-turn", "new-turn"):
            resumed = dict(method="turn/started", params=dict(threadId="child", turn=dict(id=turn)))
            trace = [launch(), *self.child(), resumed]
            with self.assertRaises(ValueError):
                self.run_events(*trace, *self.hook(), finish())
            self.assertEqual(self.events[-1], dict(kind="resume", agent="child", turn=turn, parent=False))
            self.run_events(*trace, *self.child_stop("child", turn, "b" * 32), *self.hook(), finish())
            self.assertEqual([e["kind"] for e in self.events], ["launch", "stop", "resume", "stop", "stop"])
            self.assertEqual(self.events[-2]["marker"], "b" * 32)
            with self.assertRaisesRegex(ValueError, "subagentStart"):
                self.run_events(*trace, *self.child(turn=turn, marker="b" * 32), *self.hook(), finish())
            self.assertFalse(any(event.get("parent") for event in self.events))

    def test_resuming_a_reviewer_starts_a_turn_but_not_a_new_thread(self):
        self.assert_resumed_review("again")

    def test_confirmed_resume_can_reuse_a_turn_id_with_a_new_verdict(self):
        self.assert_resumed_review("first")

    def assert_resumed_review(self, resumed):
        def trace():
            role = "timmy_reviewer"
            agent, call = self.review_call("[review]", role)
            yield launch(agent)
            yield from self.review_turn(agent, role, "first", "Unclear", call=call)
            yield from self.review_turn(agent, role, resumed, "PASS", delivery="new-stop")
            self.assertEqual(self.status()["initial"], 1)
            yield from self.review("[review]", "timmy_architect", "PASS")
            yield from self.pair("[final-review]")
            yield from self.stop()
            yield finish()

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_confirmed_resume_with_same_id_cannot_erase_an_objection(self):
        def trace():
            role = "timmy_reviewer"
            agent, call = self.review_call("[review]", role)
            yield launch(agent)
            yield from self.review_turn(agent, role, "first", "CHANGES\nMissing test", call=call)
            yield from self.review_turn(agent, role, "first", "PASS", delivery="new-stop")
            yield from self.review("[review]", "timmy_architect", "PASS")

        self.assert_rejection(trace(), "замечаниями")
        self.assertEqual(self.status()["initial"], 0)

    def test_child_stop_alone_cannot_resume_a_completed_thread(self):
        for turn in ("child-turn", "new-turn"):
            with self.subTest(turn=turn):
                stop = self.hook("subagentStop", "child", turn, "b" * 32)
                with self.assertRaisesRegex(ValueError, "turn/started"):
                    self.run_events(launch(), *self.child(), *stop, finish("child", turn), *self.hook(), finish())
                self.assertEqual([e["kind"] for e in self.events], ["launch", "stop", "resume"])

    def test_check_directory_parent_and_every_loaded_child_until_publication(self):
        names = [dict(cwds=[str(self.root)]), dict(threadId="parent"), dict(threadId="child")]
        for target in names:
            for occurrence in (1, 2):
                with self.subTest(target=target, occurrence=occurrence):
                    def listing(params):
                        if params == target and self.queries.count(target) == occurrence:
                            result = copy.deepcopy(self.response)
                            result["data"][0]["hooks"][0]["currentHash"] = "sha256:" + digest("changed")
                            return result
                        return self.response

                    with self.assertRaisesRegex(ValueError, "hooks/list"):
                        self.run_events(launch(), *self.child(), *self.hook(), finish(), listing=listing)
                    self.assertFalse([e for e in self.events if e["kind"] == "stop"])
        self.run_events(launch(), *self.child(), *self.hook(), finish())
        for target in names:
            self.assertGreaterEqual(self.queries.count(target), 2)

    def test_unload_queued_during_final_listing_skips_only_that_child(self):
        def listing(params):
            if params == dict(threadId="parent") and self.queries.count(params) == 3:
                self.notifications.append(thread_status("child", "notLoaded"))
            if params == dict(threadId="child") and self.queries.count(params) == 3:
                raise ValueError("thread not found")
            return self.response

        self.run_events(launch(), *self.child(), *self.hook(), finish(), listing=listing)
        self.assertTrue(self.events[-1]["parent"])
        self.assertEqual(self.queries.count(dict(threadId="child")), 2)

    def test_handler_change_after_child_approval_prevents_parent_confirmation(self):
        for owner in ("child", "parent", None):
            with self.subTest(owner=owner):
                def listing(params):
                    approved = any(event["kind"] == "stop" for event in self.events)
                    if approved and params.get("threadId") == owner:
                        result = copy.deepcopy(self.response)
                        result["data"][0]["hooks"][0]["trustStatus"] = "modified"
                        return result
                    return self.response

                with self.assertRaisesRegex(ValueError, "hooks/list"):
                    self.run_events(launch(), *self.child(), *self.hook(), finish(), listing=listing)
                self.assertEqual([e["agent"] for e in self.events if e["kind"] == "stop"], ["child"])

    def test_closed_thread_needs_continuous_observation_until_its_own_stop(self):
        closed = dict(method="thread/closed", params=dict(threadId="child"))
        for trace in ([launch(), closed], [launch(), *self.child(), closed, launch()]):
            with self.assertRaises(ValueError):
                self.run_events(*trace, *self.hook(), finish())
            self.assertFalse([e for e in self.events if e.get("parent")])
        self.run_events(launch(), *self.child(), closed, *self.hook(), finish())
        self.assertTrue(self.events[-1]["parent"])

    def test_fourth_launch_can_evict_the_first_reviewer_without_thread_closed(self):
        evicted = "review_timmy_reviewer"
        unloaded = False

        def listing(params):
            if unloaded and params.get("threadId") == evicted:
                raise ValueError("thread not found")
            return self.response

        def trace():
            nonlocal unloaded
            yield from self.pair("[review]")
            yield from self.review("[final-review]", "timmy_reviewer", "PASS")
            unloaded = True
            yield thread_status(evicted, "notLoaded")
            yield from self.review("[final-review]", "timmy_architect", "PASS")
            yield from self.stop()
            yield finish()

        self.assertEqual(self.run_review(trace(), listing=listing)["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])
        self.assertEqual((self.status()["initial"], self.status()["final"]), (2, 2))

    def test_not_loaded_neither_proves_a_stop_nor_permits_a_reload(self):
        unloaded = thread_status("child", "notLoaded")
        closed = dict(method="thread/closed", params=dict(threadId="child"))
        for trace in ([thread_status("parent", "notLoaded")], [unloaded],
                      [launch(), *self.child()[:-1], unloaded, finish("child", "child-turn")],
                      [launch(), *self.child(), unloaded, thread_status("child", "active")]):
            with self.subTest(trace=trace):
                with self.assertRaises(ValueError):
                    self.run_events(*trace, *self.hook(), finish())
                self.assertFalse(any(e.get("parent") for e in self.events))
        self.run_events(launch(), *self.child(), unloaded, closed, *self.hook(), finish())
        self.assertTrue(self.events[-1]["parent"])

    def test_loaded_threads_must_belong_to_this_session_and_load_only_once(self):
        def loaded(agent, parent, session="session"):
            thread = dict(id=agent, parentThreadId=parent, sessionId=session)
            return dict(method="thread/started", params=dict(thread=thread))

        parent = loaded("parent", None)
        child = loaded("child", "parent")
        for extra in (parent, child, loaded("other", "parent")):
            with self.assertRaises(ValueError):
                self.run_events(parent, child, launch(), *self.child(), extra, *self.hook(), finish())
            self.assertFalse([e for e in self.events if e.get("parent")])
        for foreign in (loaded("child", "other"), loaded("child", "parent", "another-session")):
            with self.assertRaises(ValueError):
                self.run_events(parent, foreign, launch(), *self.child(), *self.hook(), finish())
            self.assertEqual(self.events, [])
        self.run_events(parent, child, launch(), *self.child(), *self.hook(), finish())
        self.assertEqual([e["kind"] for e in self.events], ["launch", "stop", "stop"])

    def test_thread_and_session_are_distinct(self):
        client = Client(Mock())
        client.request = Mock(side_effect=[{}, dict(cwd=str(self.root), sandbox={"type": "workspaceWrite"},
                                                    thread={"id": "thread", "sessionId": "session"})])
        self.assertEqual(client.start(self.root), ("thread", "session"))

    def send(self, name, **fields):
        event = dict(session_id="session", turn_id=self.parent_turn, cwd=str(self.root), hook_event_name=name)
        return handle_event({**event, **fields}, self.directory)

    def status(self):
        return review_status(self.directory, self.session)

    def run_review(self, events, *, answer=None, listing=None, profile=None, observe=None):
        self.root.mkdir()
        registry = self.directory / "profile.json"
        registry.write_bytes(canonical([dict(root=str(self.root), required_tests=["trial"], managed=True,
                                             **(profile or {}))]))
        registry.chmod(0o600)

        def trace():
            self.send("UserPromptSubmit", prompt="Review")
            yield from self.hook("userPromptSubmit")
            yield from events

        server = AppServer(listing or (lambda params: self.response), stream=trace())
        with patch("gate.client.subprocess") as process:
            process.Popen.return_value.stdin = server.stdin
            process.Popen.return_value.stdout = server.stdout
            with checked_session(self.directory, self.root, "/codex", observe=observe) as submit:
                return submit("Review", answer=answer)

    def run_with_missing_mcp_post(self, missing, observe):
        from gate.contracts import observation
        from gate_mcp import dispatch

        profile = dict(transport="mcp", adapter="project", fixture="project", allowed_args=[], language="python",
                       public_interface="price.total(amount: int) -> int", entry="price.py", image="sha256:" + "a" * 64)
        requirement = dict(id="C1", source="request#1", kind="add", when="amount is 7", expect="9",
                           proof="process", stage="now", regression="trial")
        case = dict(case="price", source="request#1", adapter="project", fixture="project",
                    args=["import price\nprint(price.total(7))"], reason="total",
                    expect={"exit": 0, "stdout": {"op": "json", "value": 9}})

        def events():
            subprocess.run(["git", "init", "-q", self.root], check=True)
            run = self.status()["run"]
            actions = [dict(action="begin", run=run, data=dict(request="Review", requirements=[requirement])),
                       dict(action="freeze", run=run, data={"save_cases": True}), dict(action="check", run=run)]
            for args in actions:
                action = args["action"]
                call = dict(tool_name="mcp__timmy__gate", tool_use_id=action, tool_input=args)
                self.assertEqual(self.send("PreToolUse", **call), {})
                yield from self.hook("preToolUse", run_id="pre-" + action)
                result = dispatch(self.directory, self.root, args)
                item = dict(type="mcpToolCall", server="timmy", tool="gate", id=action, arguments=args)
                if action == missing == "begin":
                    item["status"] = "inProgress"
                    yield dict(method="item/started", params=dict(threadId="parent", turnId="turn", item=item))
                    break
                item.update(status="completed", result={"structuredContent": result})
                yield dict(method="item/completed", params=dict(threadId="parent", turnId="turn", item=item))
                if action == missing:
                    self.assertEqual(result["status"], "FAIL", result)
                    break
                self.assertEqual(result["status"], "PASS", result)
                self.send("PostToolUse", **call, tool_response={"structuredContent": result})
                yield from self.hook("postToolUse", run_id="post-" + action)
            for turn in ("next", "last"):
                reminder = yield from self.stop()
                self.assertEqual(reminder["decision"], "block")
                yield from self.submit_reminder(reminder["reason"], turn=turn)
            yield from self.stop()
            yield finish(turn=self.parent_turn)

        def generate(inputs, *, record):
            record.update(usage={"input_tokens": 40, "output_tokens": 8}, elapsed_seconds=1)
            return dict(assignment=inputs["assignment"], cases=[case], questions=[], gaps=[])

        def checks(*args, **kwargs):
            return [observation("build", "PASS", "built"), observation("tests", "PASS", {"discovered": ["trial"]}),
                    observation("price", "FAIL", {"observed": {"exit": 0}})]

        with patch("gate.isolated_tester.generate", generate), patch("gate.runner.run", checks):
            return self.run_review(events(), profile=profile, observe=observe)

    def review_call(self, phase, role):
        agent = phase.strip("[]").replace("-", "_") + "_" + role
        task = dict(agent_type=role, task_name=agent, message=phase, fork_turns="none")
        call = dict(tool_name="spawn_agent", tool_use_id="call-" + agent, tool_input=task)
        self.assertEqual(self.send("PreToolUse", **call), {})
        return agent, call

    def review(self, phase, role, *deliveries):
        agent, call = self.review_call(phase, role)
        yield launch(agent, turn=self.parent_turn)
        yield from self.review_turn(agent, role, "child-turn", *deliveries, call=call)

    def review_turn(self, agent, role, turn, *deliveries, call=None, delivery="stop"):
        child = dict(agent_id=agent, agent_type=role, turn_id=turn)
        if call:
            self.send("SubagentStart", **child)
            yield from self.hook("subagentStart", agent, turn)
            self.send("PostToolUse", **call, tool_response={"task_name": "/team/" + agent})
        else:
            yield dict(method="turn/started", params=dict(threadId=agent, turn=dict(id=turn)))
        for message in deliveries:
            stop = self.send("SubagentStop", **child, last_assistant_message=message, hook_run_id=delivery)
            marker = stop.get("systemMessage", "").removeprefix("timmy-stop/1 ")
            yield from self.hook("subagentStop", agent, turn, marker)
        yield finish(agent, turn)

    def pair(self, phase):
        for role in ("timmy_reviewer", "timmy_architect"):
            yield from self.review(phase, role, "PASS")

    def stop(self, **fields):
        stop = self.send("Stop", **fields)
        self.assertFalse(self.status()["parent_confirmed"])
        marker = stop.get("systemMessage", "").removeprefix("timmy-stop/1 ")
        status = "blocked" if stop.get("decision") == "block" else "completed"
        yield from self.hook(turn=self.parent_turn, marker=marker, status=status)
        return stop

    def test_strict_read_only_review_through_client_hook_and_storage(self):
        def trace():
            yield from self.pair("[review]")
            yield from self.pair("[final-review]")
            yield from self.stop()
            yield finish()

        self.assertEqual(self.run_review(trace()), dict(status="REVIEWED", messages=[]))
        status = self.status()
        self.assertTrue(status["parent_confirmed"])
        self.assertEqual((status["initial"], status["final"]), (2, 2))
        self.assertFalse(binding(self.directory, self.session).exists())

    def stop_without_marker(self, warning):
        start, done = self.hook(marker=None)
        done["params"]["run"]["entries"] = [dict(kind="warning", text=warning)]
        yield start
        yield done
        yield finish()

    def test_incomplete_bash_response_reports_the_gate_refusal_without_a_stop_marker(self):
        def trace():
            subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
            call = dict(tool_name="Bash", tool_use_id="write", tool_input={"command": "echo 1 > result"})
            self.assertEqual(self.send("PreToolUse", **call), {})
            yield from self.hook("preToolUse")
            self.send("PostToolUse", **call, tool_response={"stdout": "partial output"})
            yield from self.hook("postToolUse")
            stop = self.send("Stop")
            self.assertNotIn("timmy-stop/1", stop["systemMessage"])
            yield from self.stop_without_marker(stop["systemMessage"])

        result = self.run_review(trace())
        info = self.status()
        self.assertIn("код завершения Bash в PostToolUse", info["reason"])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["run"], info["run"])
        self.assertEqual(result["reason"], info["reason"])
        self.assertFalse(info["parent_confirmed"])
        self.assertFalse(binding(self.directory, self.session).exists())

    def test_lost_stop_marker_does_not_report_an_unverified_warning(self):
        def trace():
            stop = self.send("Stop")
            self.assertIn("timmy-stop/1", stop["systemMessage"])
            yield from self.stop_without_marker("Other failure, run=other")

        with self.assertRaisesRegex(ValueError, "^Нет однозначной новой метки stop$"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])
        self.assertFalse(binding(self.directory, self.session).exists())

    def replacement(self, phase):
        prefix = phase.strip("[]").replace("-", "_") + "_"
        role = "timmy_reviewer"
        task = dict(agent_type=role, task_name=prefix + "next", message=phase, fork_turns="none")
        call = dict(tool_name="spawn_agent", tool_use_id="call-" + task["task_name"], tool_input=task)
        refused = self.send("PreToolUse", **call)["hookSpecificOutput"]
        self.assertEqual(refused["permissionDecision"], "deny")
        reason = refused["permissionDecisionReason"]
        marker = re.search(r"review-id: ([0-9a-f]{16})", reason)
        self.assertIsNotNone(marker, reason)
        agent = prefix + "retry_" + marker[1]
        retry = dict(call, tool_use_id="call-" + agent,
                     tool_input=dict(task, task_name=agent, message=phase + "\n" + marker[0]))
        self.assertEqual(self.send("PreToolUse", **retry), {})
        yield launch(agent)
        yield from self.review_turn(agent, role, "new", "PASS\n" + marker[0], call=retry)

    def cancelled_review(self, *events):
        yield from self.review("[review]", "timmy_architect", "PASS")
        agent, call = self.review_call("[review]", "timmy_reviewer")
        thread = dict(id=agent, parentThreadId="parent", sessionId="session")
        yield dict(method="thread/started", params=dict(thread=thread))
        for event in events:
            if event == "launch":
                yield launch(agent)
            elif event == "unload":
                yield dict(method="thread/closed", params=dict(threadId=agent))
            elif event == "cancel":
                self.send("PostToolUse", tool_name="close_agent", tool_input={"id": agent},
                          tool_response={"status": "closed"})
                yield from self.hook("postToolUse")
            elif event == "lost start":
                self.send("SubagentStart", agent_type="timmy_reviewer", agent_id=agent, turn_id="lost")
            elif event == "lost stop":
                self.send("SubagentStop", agent_type="timmy_reviewer", agent_id=agent,
                          turn_id="lost", last_assistant_message="PASS")
            else:
                self.fail(event)
        self.send("PostToolUse", **call, tool_response={"agent_id": agent})
        self.assertEqual(self.status()["initial"], 1)
        yield from self.replacement("[review]")
        yield from self.replacement("[final-review]")
        yield from self.review("[final-review]", "timmy_architect", "PASS")
        self.assertEqual(self.status()["completion"], "READY")
        yield from self.stop()
        yield finish()

    def test_confirmed_cancellation_before_start_allows_unload(self):
        trace = self.cancelled_review("launch", "cancel", "unload")
        self.assertEqual(self.run_review(trace)["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_unload_before_cancellation_waits_for_matching_evidence(self):
        trace = self.cancelled_review("launch", "unload", "cancel")
        self.assertEqual(self.run_review(trace)["status"], "REVIEWED")

    def test_cancel_before_launch_confirmation_needs_no_unload(self):
        trace = self.cancelled_review("cancel", "launch")
        self.assertEqual(self.run_review(trace)["status"], "REVIEWED")

    def test_cancellation_cannot_hide_a_lost_start_notification(self):
        trace = self.cancelled_review("launch", "lost start", "cancel")
        with self.assertRaisesRegex(ValueError, "подтверждения отмены"):
            self.run_review(trace)
        self.assertFalse(self.status()["parent_confirmed"])

    def test_cancellation_cannot_hide_a_lost_stop_notification(self):
        trace = self.cancelled_review("launch", "lost stop", "cancel", "unload")
        with self.assertRaisesRegex(ValueError, "подтверждения отмены"):
            self.run_review(trace)
        self.assertFalse(self.status()["parent_confirmed"])

    def unconfirmed_review(self, unload):
        agent, call = self.review_call("[review]", "timmy_reviewer")
        yield launch(agent)
        self.send("PostToolUse", **call, tool_response={"agent_id": agent})
        if unload:
            yield dict(method="thread/closed", params=dict(threadId=agent))
        refused = self.send("PreToolUse", **dict(call, tool_use_id="another"))["hookSpecificOutput"]
        self.assertNotIn("review-id:", refused["permissionDecisionReason"])
        for _ in range(2):
            decision = yield from self.stop()
            self.assertEqual(decision["decision"], "block")
        yield from self.stop()
        yield finish()

    def test_unload_without_confirmed_cancellation_cannot_confirm_parent(self):
        with self.assertRaisesRegex(ValueError, "нет SubagentStart"):
            self.run_review(self.unconfirmed_review(unload=True))
        self.assertFalse(self.status()["parent_confirmed"])

    def test_missing_turn_without_confirmed_cancellation_cannot_confirm_parent(self):
        with self.assertRaisesRegex(ValueError, "нет SubagentStart"):
            self.run_review(self.unconfirmed_review(unload=False))
        self.assertFalse(self.status()["parent_confirmed"])

    def test_client_does_not_require_cancelled_launches_again_after_pause(self):
        from gate.store import Store

        question = "Which format?"

        def trace():
            subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
            store = Store(self.directory)
            reviewer, review = self.review_call("[review]", "timmy_reviewer")
            yield launch(reviewer)
            self.send("PostToolUse", **review, tool_response={"agent_id": reviewer})
            self.send("PostToolUse", tool_name="close_agent", tool_input={"id": reviewer},
                      tool_response={"status": "closed"})
            call = dict(tool_name="spawn_agent", tool_use_id="call-worker", tool_input={"agent_type": "worker"})
            self.assertEqual(self.send("PreToolUse", **call), {})
            yield launch("worker")
            self.send("PostToolUse", **call, tool_response={"agent_id": "worker"})
            self.send("PostToolUse", tool_name="close_agent", tool_input={"id": "worker"},
                      tool_response={"status": "closed"})
            run = self.status()["run"]
            state = store.read(run)
            tree = state["baseline"]
            store.pause(run, state["revision"], "C1", question, tree)
            yield from self.stop(last_assistant_message=question)
            yield finish()

            self.assertTrue(store.read(run)["pause_confirmed"])
            self.send("UserPromptSubmit", prompt="JSON", turn_id="next")
            yield from self.hook("userPromptSubmit", turn="next")
            resumed = self.status()["run"]
            store.bind_baseline(resumed, store.read(resumed)["revision"], tree)
            store.continue_from(run, self.session, self.root, tree, run=resumed)
            stop = self.send("Stop", turn_id="next")
            yield from self.hook(turn="next", marker=stop["systemMessage"].split()[1])
            yield finish(turn="next")

        self.assertEqual(self.run_review(trace(), answer=lambda _: "JSON")["status"], "ANSWER")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_interactive_answer_cannot_skip_the_confirmed_pause(self):
        from gate.store import Store

        def trace():
            subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
            call = dict(tool_name="Bash", tool_use_id="begin", tool_input={"command": "timmy-gate begin"})
            self.assertEqual(self.send("PreToolUse", **call), {})
            self.send("PostToolUse", **call, tool_response={"exit_code": 0})
            store = Store(self.directory)
            run = self.status()["run"]
            state = store.read(run)
            store.pause(run, state["revision"], "C1", "Which format?", state["baseline"])
            yield from self.stop(last_assistant_message="Which format?")
            yield finish()

            self.assertTrue(store.read(run)["pause_confirmed"])
            self.send("UserPromptSubmit", prompt="JSON", turn_id="next")
            yield from self.hook("userPromptSubmit", turn="next")
            stop = self.send("Stop", turn_id="next")
            yield from self.hook(turn="next", marker=stop["systemMessage"].split()[1])
            yield finish(turn="next")

        with self.assertRaisesRegex(ValueError, "продолжение"):
            self.run_review(trace(), answer=lambda _: "JSON")
        self.assertTrue(self.status()["closed"])
        self.assertFalse(self.status()["parent_confirmed"])

    def test_delayed_answer_stop_cannot_confirm_a_later_read_only_review(self):
        def trace():
            answer = yield from self.stop(hook_run_id="answer")
            yield from self.pair("[review]")
            yield from self.pair("[final-review]")
            stale = yield from self.stop(hook_run_id="answer")
            self.assertEqual(stale["decision"], "block")
            self.assertNotEqual(stale["systemMessage"], answer["systemMessage"])
            self.assertEqual(self.status()["completion"], "READY")
            yield from self.stop(hook_run_id="fresh")
            yield finish()

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")

    def submit_reminder(self, prompt, turn="next"):
        self.parent_turn = turn
        yield dict(method="turn/started", params=dict(threadId="parent", turn=dict(id=turn)))
        start, done = self.hook("userPromptSubmit", turn=turn)
        yield start
        self.send("UserPromptSubmit", prompt=prompt)
        yield done

    def test_blocked_parent_finishes_the_same_review_on_the_reminder_turn(self):
        def trace():
            run = self.status()["run"]
            yield from self.pair("[review]")
            reminder = yield from self.stop()
            self.assertEqual(reminder["decision"], "block")
            yield from self.submit_reminder(reminder["reason"])
            self.assertEqual(self.status()["run"], run)
            self.assertEqual(self.status()["initial"], 2)
            yield from self.pair("[final-review]")
            yield from self.stop()
            yield finish(turn="next")

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_unrelated_prompt_cannot_replace_the_blocked_parent_turn(self):
        self.assert_unrelated_prompt_is_blocked("next")

    def test_same_turn_id_does_not_authorize_another_request(self):
        self.assert_unrelated_prompt_is_blocked("turn")

    def test_repeating_the_request_on_the_same_turn_does_not_replace_a_blocked_review(self):
        self.assert_unrelated_prompt_is_blocked("turn", "Review")

    def test_missing_submit_notification_cannot_transfer_the_request_to_a_new_run(self):
        def trace():
            run = self.status()["run"]
            yield from self.pair("[review]")
            yield from self.stop()
            # This notification is missing from the app-server stream.
            self.send("UserPromptSubmit", prompt="Review")
            self.assertNotEqual(self.status()["run"], run)
            yield from self.stop()
            yield finish()

        with self.assertRaisesRegex(ValueError, "продолжение"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])

    def assert_unrelated_prompt_is_blocked(self, turn, prompt=None):
        def trace():
            run = self.status()["run"]
            yield from self.pair("[review]")
            reminder = yield from self.stop()
            yield from self.submit_reminder(prompt or reminder["reason"] + " unrelated", turn=turn)
            self.assertNotEqual(self.status()["run"], run)
            yield from self.stop()
            yield finish(turn=turn)

        with self.assertRaisesRegex(ValueError, "продолжение"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])

    def test_blocked_parent_marker_must_match_the_consumed_reminder(self):
        self.assert_earlier_reminder_cannot_resume("next")

    def test_same_parent_turn_checks_the_consumed_reminder(self):
        self.assert_earlier_reminder_cannot_resume("turn")

    def assert_earlier_reminder_cannot_resume(self, turn):
        def trace():
            yield from self.pair("[review]")
            earlier = yield from self.stop()
            latest = yield from self.stop()
            self.assertNotEqual(earlier["reason"], latest["reason"])
            yield from self.submit_reminder(earlier["reason"], turn=turn)
            self.assertTrue(self.status()["closed"])
            yield from self.stop()
            yield finish(turn=turn)

        with self.assertRaisesRegex(ValueError, "последнее напоминание"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])

    def test_blocked_parent_requires_the_latest_marker_even_for_the_same_reminder(self):
        self.assert_earlier_marker_cannot_resume("next")

    def test_same_parent_turn_checks_the_marker_for_a_repeated_reminder(self):
        self.assert_earlier_marker_cannot_resume("turn")

    def assert_earlier_marker_cannot_resume(self, turn):
        def trace():
            yield from self.pair("[review]")
            first = yield from self.stop(hook_run_id="blocked")
            latest = self.send("Stop", hook_run_id="blocked")
            self.assertEqual(first["reason"], latest["reason"])
            self.assertNotEqual(first["systemMessage"], latest["systemMessage"])
            yield from self.submit_reminder(first["reason"], turn=turn)
            yield from self.pair("[final-review]")
            yield from self.stop()
            yield finish(turn=turn)

        with self.assertRaisesRegex(ValueError, "продолжение"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])

    def test_same_parent_turn_can_consume_a_reminder_before_the_next_turn(self):
        def trace():
            yield from self.pair("[review]")
            first = yield from self.stop()
            yield from self.submit_reminder(first["reason"], turn="turn")
            second = yield from self.stop()
            yield from self.submit_reminder(second["reason"])
            yield from self.pair("[final-review]")
            yield from self.stop()
            yield finish(turn="next")

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")

    def test_repeated_stops_refresh_only_the_delivery_marker(self):
        def trace():
            yield from self.review("[review]", "timmy_reviewer", "PASS", "PASS")
            self.assertEqual(self.status()["initial"], 1)
            yield from self.review("[review]", "timmy_architect", "PASS")
            first = yield from self.stop(hook_run_id="reminder")
            again = yield from self.stop(hook_run_id="reminder")
            self.assertEqual(first["reason"], again["reason"])
            self.assertEqual(self.status()["reminders"], 1)
            yield from self.pair("[final-review]")
            late = yield from self.stop(hook_run_id="reminder")
            self.assertEqual(late["reason"], first["reason"])
            self.assertEqual(self.status()["reminders"], 0)
            yield from self.stop(hook_run_id="accepted")
            yield from self.stop(hook_run_id="accepted")
            yield finish()

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_changed_verdict_under_the_same_delivery_id_closes_review(self):
        trace = self.review("[review]", "timmy_reviewer", "PASS", "CHANGES\nMissing test")
        with self.assertRaises(ValueError):
            self.run_review(trace)
        self.assertTrue(self.status()["closed"])
        self.assertIn("другими данными", self.status()["reason"])

    def test_lost_last_delivery_cannot_confirm_the_previous_marker(self):
        def trace():
            yield from self.pair("[review]")
            yield from self.pair("[final-review]")
            yield from self.stop(hook_run_id="accepted")
            self.send("Stop", hook_run_id="accepted")
            yield finish()

        with self.assertRaisesRegex(ValueError, "последней остановки"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])

    def assert_rejection(self, events, reason):
        def trace():
            yield from events
            yield from self.stop()
            yield finish()

        result = self.run_review(trace())
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn(reason, result["reason"])
        self.assertTrue(self.status()["parent_confirmed"])

    def test_client_confirms_disputed_review(self):
        trace = self.review("[review]", "timmy_reviewer", "DISPUTED\nCannot inspect")
        self.assert_rejection(trace, "предмет спора")

    def test_disputed_parent_can_wait_for_the_other_reviewer_without_approving(self):
        def trace():
            peer, call = self.review_call("[review]", "timmy_architect")
            yield launch(peer, turn=self.parent_turn)
            self.send("SubagentStart", agent_id=peer, agent_type="timmy_architect", turn_id="peer-turn")
            yield from self.hook("subagentStart", peer, "peer-turn")
            self.send("PostToolUse", **call, tool_response={"agent_id": peer})
            yield from self.review("[review]", "timmy_reviewer", "DISPUTED\nCannot inspect")
            wait = dict(tool_name="collaborationwait_agent", tool_input={"timeout_ms": 30000})
            self.assertEqual(self.send("PreToolUse", **wait), {})
            self.assertEqual(self.send("PreToolUse", tool_name="apply_patch")
                             ["hookSpecificOutput"]["permissionDecision"], "deny")
            self.send("PostToolUse", **wait, tool_response={"timed_out": False})
            stop = self.send("SubagentStop", agent_id=peer, agent_type="timmy_architect",
                             turn_id="peer-turn", last_assistant_message="PASS", hook_run_id="peer-stop")
            marker = stop["systemMessage"].removeprefix("timmy-stop/1 ")
            yield from self.hook("subagentStop", peer, "peer-turn", marker)
            yield finish(peer, "peer-turn")

        self.assert_rejection(trace(), "предмет спора")
        self.assertEqual(self.status()["completion"], "DISPUTED")

    def test_client_confirms_read_only_objections(self):
        def trace():
            yield from self.review("[review]", "timmy_reviewer", "CHANGES\nMissing test")
            yield from self.review("[review]", "timmy_architect", "PASS")

        self.assert_rejection(trace(), "замечаниями")

    def pending_correction(self, phase, first, resumed_turn="resumed"):
        if phase == "[final-review]":
            yield from self.pair("[review]")
        yield from self.review(phase, "timmy_architect", "PASS")
        role = "timmy_reviewer"
        agent, call = self.review_call(phase, role)
        yield from self.review_turn(agent, role, "first", first, call=call)
        yield from self.review_turn(agent, role, resumed_turn, "PASS", delivery="second-stop")
        return launch(agent, turn=self.parent_turn)

    def delayed_review(self, phase, first, resumed_turn="resumed"):
        confirmation = yield from self.pending_correction(phase, first, resumed_turn)
        yield confirmation

    def corrected_review_across_reminder(self, *, after_reminder=True, turn="turn", call=None):
        run = self.status()["run"]
        confirmation = yield from self.pending_correction("[final-review]", "Unclear")
        self.assertEqual(self.status()["final"], 1)
        reminder = yield from self.stop()
        self.assertEqual(reminder["decision"], "block")
        confirmation["params"]["turnId"] = turn
        if call:
            confirmation["params"]["item"]["id"] = call
        if not after_reminder:
            yield confirmation
        yield from self.submit_reminder(reminder["reason"])
        if after_reminder:
            yield confirmation
        self.assertEqual(self.status()["run"], run)
        self.assertEqual(self.status()["final"], 2)
        yield from self.stop()
        yield finish(turn="next")

    def test_launch_before_the_reminder_turn_preserves_the_blocked_stop(self):
        events = self.corrected_review_across_reminder(after_reminder=False)
        self.assertEqual(self.run_review(events)["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_launch_after_the_reminder_turn_confirms_the_original_call(self):
        events = self.corrected_review_across_reminder()
        self.assertEqual(self.run_review(events)["status"], "REVIEWED")
        self.assertTrue(self.status()["parent_confirmed"])

    def test_reminder_turn_cannot_claim_an_earlier_launch(self):
        with self.assertRaisesRegex(ValueError, "Неизвестный вызов запуска"):
            self.run_review(self.corrected_review_across_reminder(turn="next"))
        self.assertFalse(self.status()["parent_confirmed"])

    def test_delayed_launch_requires_the_original_call(self):
        with self.assertRaisesRegex(ValueError, "Неизвестный вызов запуска"):
            self.run_review(self.corrected_review_across_reminder(call="other"))
        self.assertFalse(self.status()["parent_confirmed"])

    def test_delayed_launch_preserves_initial_objection(self):
        self.assert_rejection(self.delayed_review("[review]", "CHANGES\nMissing test"), "замечаниями")
        self.assertEqual(self.status()["initial"], 0)

    def test_delayed_launch_preserves_final_objection(self):
        self.assert_rejection(self.delayed_review("[final-review]", "CHANGES\nMissing test"), "замечаниями")
        self.assertEqual(self.status()["final"], 0)

    def test_delayed_launch_rejects_replaced_marker_on_same_turn(self):
        events = self.delayed_review("[final-review]", "CHANGES\nMissing test", resumed_turn="first")
        with self.assertRaisesRegex(ValueError, "последней остановки"):
            self.run_review(events)
        self.assertFalse(self.status()["parent_confirmed"])

    def test_delayed_launch_can_confirm_a_valid_correction(self):
        def trace():
            yield from self.delayed_review("[final-review]", "Unclear")
            yield from self.stop()
            yield finish()

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")

    def test_repeated_subagent_start_cannot_replace_the_start_of_a_resumed_turn(self):
        def trace():
            for event in self.delayed_review("[final-review]", "Unclear"):
                if event["method"] == "turn/started":
                    agent = event["params"]["threadId"]
                    self.send("SubagentStart", agent_id=agent, agent_type="timmy_reviewer", turn_id="resumed")
                    yield from self.hook("subagentStart", agent, "resumed")
                else:
                    yield event
            yield from self.stop()
            yield finish()

        with self.assertRaisesRegex(ValueError, "turn/started"):
            self.run_review(trace())
        self.assertFalse(self.status()["parent_confirmed"])

    def test_client_confirms_reminder_limit(self):
        def trace():
            yield from self.pair("[review]")
            for _ in range(2):
                reminder = yield from self.stop()
                self.assertEqual(reminder["decision"], "block")

        self.assert_rejection(trace(), "Автоповторы остановлены")

    def test_old_reminder_after_success_starts_a_request_without_votes(self):
        def trace():
            yield from self.pair("[review]")
            reminder = yield from self.stop()
            self.reminder = reminder["reason"]
            yield from self.pair("[final-review]")
            yield from self.stop()
            yield finish()

        self.assertEqual(self.run_review(trace())["status"], "REVIEWED")
        previous = self.status()["run"]
        self.send("UserPromptSubmit", turn_id="another", prompt=self.reminder)
        status = self.status()
        self.assertNotEqual(status["run"], previous)
        self.assertEqual((status["initial"], status["final"]), (0, 0))
        self.assertFalse(status["parent_confirmed"])

    def test_long_turn_uses_the_same_duration_for_client_trust_and_timer(self):
        self.root.mkdir()
        profile = self.directory / "profile.json"
        profile.write_bytes(canonical([dict(root=str(self.root), required_tests=["trial"], managed=True)]))
        profile.chmod(0o600)
        server = AppServer(lambda params: self.response)
        with patch("gate.client.subprocess") as process, patch("gate.client.turn_deadline") as timer, \
                patch("gate.client._submit") as submit:
            process.Popen.return_value.stdin = server.stdin
            process.Popen.return_value.stdout = server.stdout

            def verify(*args):
                with patch("time.monotonic", return_value=time.monotonic() + 5399):
                    self.assertEqual(require_client(self.directory, self.session, self.root), self.check(self.response))
                with patch("time.monotonic", return_value=time.monotonic() + 5401):
                    with self.assertRaisesRegex(ValueError, "срок сессии"):
                        require_client(self.directory, self.session, self.root)

            submit.side_effect = verify
            with checked_session(self.directory, self.root, "/codex", timeout_seconds=5400) as run:
                run("Review")
            timer.assert_called_once_with(process.Popen.return_value, 5400)
            self.assertFalse(binding(self.directory, self.session).exists())

    def test_same_session_from_registration_to_hook(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work).resolve()
            root = directory / "report"
            root.mkdir()
            config = {"files": {}, "hooks": self.expected}
            (directory / "installation.json").write_bytes(canonical(config))
            profile = directory / "profile.json"
            profile.write_bytes(canonical([{"root": str(root), "required_tests": ["trial"]}]))
            profile.chmod(0o600)
            event = dict(session_id="session", turn_id="turn", cwd=str(root))
            handle_event(dict(event, hook_event_name="UserPromptSubmit", prompt="test"), directory)
            key = session_key(event["session_id"])
            self.assertEqual(review_status(directory, key)["stage"], "question")
            with self.assertRaises(ValueError):
                require_client(directory, key, root)
            path = binding(directory, key)
            path.write_bytes(canonical(dict(root=str(root), installation=digest(config),
                                            expires_monotonic=time.monotonic() + 30, hooks=self.check(self.response))))
            # A sleeping Mac advances wall time while the running turn's timer is paused.
            with patch("time.time", return_value=time.time() + 7200):
                self.assertEqual(require_client(directory, key, root), self.check(self.response))
            with patch("time.monotonic", return_value=time.monotonic() + 31):
                with self.assertRaisesRegex(ValueError, "срок сессии"):
                    require_client(directory, key, root)
            with self.assertRaises(ValueError):
                require_client(directory, session_key("another"), root)
            (directory / "installation.json").write_bytes(canonical(dict(config, version=2)))
            with self.assertRaises(ValueError):
                require_client(directory, key, root)

    def test_disjoint_projects_and_nested_roots(self):
        from gate.hook import select_project
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            first, second = ({"root": str(root / name)} for name in ("one", "two"))
            self.assertEqual(select_project([first, second], root / "two" / "src"), second)
            self.assertIsNone(select_project([first, second], root))
            (root / "one").mkdir()
            alias = root / "ONE"
            if alias.exists() and alias.samefile(root / "one"):
                self.assertEqual(select_project([first], alias / "new"), first)
                with self.assertRaises(ValueError):
                    select_project([first, {"root": str(alias / "new")}], root)
            else:
                self.assertIsNone(select_project([first], alias / "new"))
            for other in (first, {"root": str(root / "one" / "src")}):
                with self.assertRaises(ValueError):
                    select_project([first, other], root)

    def test_patch_scope_includes_moves_and_all_files(self):
        from review_hook import patch_in_project
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            (root / "link").symlink_to(root.parent)
            prefix = "*** Begin Patch\n*** Update File: app.py\n@@\n-old\n+new\n"
            self.assertTrue(patch_in_project(prefix + "*** End Patch", root, root))
            for line in ("*** Move to: ../outside", "*** Add File: /other/file",
                         "*** Delete File: link/other", "*** Update File: .git/config"):
                self.assertFalse(patch_in_project(prefix + line + "\n*** End Patch", root, root))

    def test_exact_configuration_and_order(self):
        key = self.check(self.response)
        self.response["data"][0]["hooks"].reverse()
        self.assertEqual(self.check(self.response), key)
        self.response["data"][0]["hooks"][0]["currentHash"] = "sha256:" + digest("changed")
        self.assertNotEqual(self.check(self.response), key)

    def test_every_role_and_parent_require_exclusive_stop(self):
        for role in ("worker", "explorer", "default", "timmy_tester", "timmy_architect", "timmy_reviewer", None):
            with self.subTest(role=role):
                response = copy.deepcopy(self.response)
                hooks = response["data"][0]["hooks"]
                event = "subagentStop" if role else "stop"
                other = next(h for h in hooks if h["eventName"] == event)
                hooks.append(dict(other, matcher=role))
                with self.assertRaises(ValueError):
                    self.check(response)

    def test_untrusted_registration_stops_before_turn_and_explains_how_to_enable_it(self):
        self.response["data"][0]["hooks"][0]["trustStatus"] = "untrusted"
        with self.assertRaisesRegex(ValueError, "/hooks"):
            self.run_events(*self.hook(), finish())
        self.assertEqual(self.queries, [dict(cwds=[str(self.root)])])
        self.assertFalse(binding(self.directory, self.session).exists())
        self.assertEqual(self.events, [])

    def test_missing_modified_or_untrusted_handler(self):
        for change in ({"enabled": False}, {"trustStatus": "modified"}, {"async": True},
                       {"matcher": "wrong"}, {"command": "other"}, {"currentHash": ""},
                       {"source": "project"}, {"sourcePath": "/other/hooks.json"}):
            with self.subTest(change=change):
                response = copy.deepcopy(self.response)
                response["data"][0]["hooks"][0].update(change)
                with self.assertRaises(ValueError):
                    self.check(response)
        self.response["data"][0]["hooks"].pop()
        with self.assertRaises(ValueError):
            self.check(self.response)
