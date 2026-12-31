"""Replay reorderings at the same boundary used by the installed hook."""

import json
import sqlite3
from itertools import permutations, product
import unittest
from unittest.mock import patch

import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER, ARCHITECT = test_hooks.ROLES


class SessionTests(unittest.TestCase):
    def begin(self, phase):
        trace = test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        if phase == FINAL:
            trace.complete_pair(INITIAL)
        return trace

    def snapshot(self, trace):
        return review_status(trace.directory, digest(trace.root["session_id"]))

    def peer(self, trace, phase):
        peer = trace.new_agent(ARCHITECT)
        trace.launch(peer, phase)
        trace.finish(**peer)

    def test_delayed_first_start_cannot_approve_a_different_turn(self):
        for phase in INITIAL, FINAL:
            with self.subTest(phase=phase):
                trace = self.begin(phase)
                self.peer(trace, phase)
                first = trace.new_agent(REVIEWER)
                current = dict(first, turn_id="second")
                self.assertEqual(trace.spawn(message=phase, fork_turns="none"), {})
                trace.send("PostToolUse", tool_name="read_file", **first)
                trace.send("SubagentStart", **current)
                trace.finish(**first)
                self.assertIn(phase, trace.send("Stop").get("reason", ""))
                trace.send("SubagentStart", **first)
                trace.finish(**current)
                self.assertEqual(trace.send("Stop").get("decision"), "block")
                status = self.snapshot(trace)
                self.assertEqual(status["stage"], phase)
                self.assertEqual(status["initial" if phase == INITIAL else "final"], 1)

    def test_only_a_complete_launch_earns_a_vote(self):
        for phase in INITIAL, FINAL:
            for order in permutations(("start", "finish", "post")):
                with self.subTest(phase=phase, order=order):
                    trace = self.begin(phase)
                    self.peer(trace, phase)
                    reviewer = trace.new_agent(REVIEWER)
                    call = trace.pending_launch(REVIEWER, phase, identified=True)
                    for step in order:
                        if step == "start":
                            trace.send("SubagentStart", **reviewer)
                        elif step == "finish":
                            trace.finish(**reviewer)
                        else:
                            trace.send("PostToolUse", **call, tool_response={"agent_id": reviewer["agent_id"]})
                        if step != order[-1]:
                            self.assertEqual(self.snapshot(trace)["stage"], phase)
                            self.assertEqual(self.snapshot(trace)["initial" if phase == INITIAL else "final"], 1)
                    self.assertEqual(self.snapshot(trace)["initial" if phase == INITIAL else "final"], 2)
                    if phase == INITIAL:
                        trace.complete_pair(FINAL)
                    self.assertEqual(trace.send("Stop"), {})

    def test_previous_vote_waiting_for_launch_cannot_overwrite_resumed_turn(self):
        for phase in INITIAL, FINAL:
            with self.subTest(phase=phase):
                trace = self.begin(phase)
                self.peer(trace, phase)
                old = trace.new_agent(REVIEWER)
                new = dict(old, turn_id="next")
                call = trace.pending_launch(REVIEWER, phase, identified=True)
                trace.send("SubagentStart", **old)
                trace.finish(**old)
                trace.send("SubagentStart", **new)
                trace.send("PostToolUse", **call, tool_response=old)
                self.assertEqual(self.snapshot(trace)["initial" if phase == INITIAL else "final"], 1)
                trace.assert_blocked()
                trace.finish(**new)
                if phase == INITIAL:
                    trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_replaying_blocked_stop_after_fourth_vote_still_blocks(self):
        trace = self.begin(FINAL)
        first, second = trace.launch_pair(FINAL)
        trace.finish(**first)
        rejected = trace.send("Stop", hook_run_id="old")
        self.assertEqual(rejected["decision"], "block")
        trace.finish(**second)
        self.assertEqual(trace.send("Stop", hook_run_id="old"), rejected)
        self.assertEqual(self.snapshot(trace)["completion"], "READY")
        self.assertEqual(trace.send("Stop", hook_run_id="fresh"), {})
        confirmed = self.snapshot(trace)
        self.assertEqual(confirmed["completion"], "PASS")
        self.assertEqual(trace.send("Stop", hook_run_id="old"), rejected)
        self.assertEqual(self.snapshot(trace), confirmed)

    def test_only_a_fresh_stop_can_approve_work_after_a_question(self):
        trace = self.begin(INITIAL)
        self.assertEqual(trace.send("Stop", hook_run_id="answer"), {})
        self.assertEqual(trace.send("Stop", hook_run_id="answer"), {})
        trace.send("PostToolUse", tool_name="apply_patch")
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop", hook_run_id="answer").get("decision"), "block")
        self.assertEqual(self.snapshot(trace)["completion"], "READY")
        self.assertEqual(trace.send("Stop", hook_run_id="latest"), {})
        self.assertEqual(self.snapshot(trace)["completion"], "PASS")

    def test_reissued_stop_uses_one_budget_across_deliveries(self):
        for phase, stale in product((INITIAL, FINAL), (False, True)):
            with self.subTest(phase=phase, stale=stale):
                trace = self.begin(INITIAL)
                if stale:
                    for identifier in ("first", "second", "third"):
                        self.assertEqual(trace.send("Stop", hook_run_id=identifier), {})
                    trace.send("UserPromptSubmit", prompt="new")
                trace.send("PostToolUse", tool_name="apply_patch")
                if phase == FINAL:
                    trace.complete_pair(INITIAL)
                prompts = set()
                for count, identifier in enumerate(("first", "second"), 1):
                    stop = dict(hook_run_id=identifier if stale else "first")
                    result = trace.send("Stop", **stop)
                    self.assertEqual(result["decision"], "block")
                    self.assertEqual(trace.send("Stop", **stop), result)
                    self.assertNotIn(result["reason"], prompts)
                    prompts.add(result["reason"])
                    trace.send("UserPromptSubmit", prompt=result["reason"])
                    self.assertEqual(self.snapshot(trace)["reminders"], count)
                closed = trace.send("Stop", hook_run_id="third" if stale else "first")
                self.assertIn("systemMessage", closed)
                self.assertIn("Автоповторы остановлены", closed["systemMessage"])
                self.assertNotIn("decision", closed)
                self.assertTrue(self.snapshot(trace)["closed"])

    def test_stop_after_progress_cannot_revive_a_free_reminder(self):
        for phase, consumed, approved in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, consumed=consumed, approved=approved):
                trace = self.begin(INITIAL)
                trace.send("PostToolUse", tool_name="apply_patch")
                first = trace.send("Stop", hook_run_id="s")
                if consumed:
                    trace.send("UserPromptSubmit", prompt=first["reason"])
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                if approved:
                    self.assertEqual(trace.send("Stop", hook_run_id="accepted"), {})
                trace.send("PostToolUse", tool_name="apply_patch")
                if phase == FINAL:
                    trace.complete_pair(INITIAL)
                self.assertEqual(self.snapshot(trace)["reminders"], 0)
                resumed = trace.send("Stop", hook_run_id="s")
                self.assertEqual(resumed != first, consumed)
                trace.send("UserPromptSubmit", prompt=resumed["reason"])
                self.assertEqual(self.snapshot(trace)["reminders"], 1)
                trace.assert_blocked()
                self.assertIn("systemMessage", trace.send("Stop"))
                self.assertTrue(self.snapshot(trace)["closed"])

    def test_stale_delivery_cannot_reserve_a_third_continuation_in_advance(self):
        trace = self.begin(INITIAL)
        self.assertEqual(trace.send("Stop", hook_run_id="past"), {})
        trace.send("UserPromptSubmit", prompt="next")
        trace.send("PostToolUse", tool_name="apply_patch")
        stale = trace.send("Stop", hook_run_id="past")
        self.assertEqual(self.snapshot(trace)["reminders"], 0)
        trace.assert_blocked()
        trace.assert_blocked()
        trace.send("UserPromptSubmit", prompt=stale["reason"])
        self.assertTrue(self.snapshot(trace)["closed"])
        self.assertIn("systemMessage", trace.send("Stop"))

    def test_replayed_stop_preserves_review_on_the_next_turn(self):
        for previous, wrapped in product(("answer", "block", "consumed"), (True, False)):
            with self.subTest(previous=previous, wrapped=wrapped):
                trace = self.begin(INITIAL)
                if previous == "answer":
                    self.assertEqual(trace.send("Stop", hook_run_id="old"), {})
                else:
                    trace.send("PostToolUse", tool_name="apply_patch")
                    blocked = trace.send("Stop", hook_run_id="old")
                    if previous == "consumed":
                        trace.send("UserPromptSubmit", prompt=blocked["reason"])
                        # New votes earn the next two reminders, the edit below revokes the votes.
                        trace.complete_pair(INITIAL)
                    else:
                        trace.complete_pair(INITIAL)
                        trace.complete_pair(FINAL)
                        self.assertEqual(trace.send("Stop", hook_run_id="fresh"), {})
                trace.send("PostToolUse", tool_name="apply_patch")
                prompt = trace.send("Stop", hook_run_id="old")["reason"]
                if wrapped:
                    prompt = f'<hook_prompt hook_run_id="stop:7:path">{prompt}</hook_prompt>'
                trace.root["turn_id"] = "resume"
                trace.send("UserPromptSubmit", prompt=prompt)
                self.assertEqual(trace.send("Stop")["decision"], "block")
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_identified_stop_cannot_approve_another_request_with_the_same_turn(self):
        for previous, interrupt in product(("answer", "block", "pass", "closed"), (True, False)):
            with self.subTest(previous=previous, interrupt=interrupt):
                trace = self.begin(INITIAL)
                if previous != "answer":
                    trace.send("PostToolUse", tool_name="apply_patch")
                if previous == "pass":
                    trace.complete_pair(INITIAL)
                    trace.complete_pair(FINAL)
                if previous == "closed":
                    trace.assert_blocked()
                    trace.assert_blocked()
                result = trace.send("Stop", hook_run_id="first")
                if previous == "closed":
                    self.assertIn("systemMessage", result)
                elif previous == "block":
                    self.assertEqual(result["decision"], "block")
                else:
                    self.assertEqual(result, {})
                if interrupt:
                    trace.send("Interrupt")
                trace.send("UserPromptSubmit", prompt="next")
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                before = self.snapshot(trace)
                self.assertEqual(before["completion"], "READY")
                self.assertEqual(trace.send("Stop", hook_run_id="first").get("decision"), "block")
                self.assertEqual(self.snapshot(trace), before)
                self.assertEqual(trace.send("Stop", hook_run_id="fresh"), {})
                self.assertEqual(self.snapshot(trace)["completion"], "PASS")

    def test_delayed_identified_observations_cannot_reopen_a_completed_request(self):
        for kind in ("PostToolUse", "SubagentStart", "SubagentStop"):
            with self.subTest(kind=kind):
                trace = self.begin(INITIAL)
                if kind == "PostToolUse":
                    previous = dict(tool_name="apply_patch", tool_use_id="old", turn_id=trace.root["turn_id"])
                    trace.send("PreToolUse", **previous)
                    trace.send(kind, **previous)
                else:
                    worker = trace.new_agent("worker")
                    trace.send("SubagentStart", **worker, hook_run_id="start")
                    trace.send("SubagentStop", **worker, hook_run_id="stop")
                    previous = dict(worker, hook_run_id="start" if kind == "SubagentStart" else "stop")
                trace.root["turn_id"] = "next"
                trace.send("UserPromptSubmit", prompt="review")
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})
                proof = self.snapshot(trace)
                self.assertEqual(proof["completion"], "PASS")
                trace.send(kind, **previous)
                self.assertEqual(self.snapshot(trace), proof)

    def test_old_interrupt_never_resets_a_new_request(self):
        for same_turn in (False, True):
            with self.subTest(same_turn=same_turn):
                trace = test_hooks.GateHookTests()
                trace.setUp()
                self.addCleanup(trace.doCleanups)
                old = dict(turn_id=trace.event["turn_id"], hook_run_id="old-interrupt")
                trace.send("Interrupt", **old)
                if not same_turn:
                    trace.event["turn_id"] = "new"
                trace.run_id = trace.submit()
                trace.publish()
                trace.write("PostToolUse")
                trace.pair()
                self.assertEqual(trace.send("Stop")["decision"], "block")
                key = digest(trace.event["session_id"])
                state = review_status(trace.directory, key)
                self.assertEqual((state["run"], state["initial"], state["reminders"]), (trace.run_id, 2, 1))
                trace.send("Interrupt", **old)
                self.assertEqual(review_status(trace.directory, key), state)
                trace.send("Interrupt", turn_id="foreign", hook_run_id="late")
                trace.send("Interrupt", agent_id="child", agent_type="worker")
                self.assertEqual(review_status(trace.directory, key), state)
                trace.pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_two_rejected_launches_exhaust_the_role_once_per_request(self):
        for phase in INITIAL, FINAL:
            with self.subTest(phase=phase):
                trace = self.begin(phase)
                trace.failed_launch(REVIEWER, phase)
                token = trace.retry_marker(REVIEWER, phase)
                retry = trace.pending_launch(REVIEWER, phase, identified=True, marker=token)
                trace.send("PostToolUse", **retry, tool_response={"success": False})
                self.assertIn("не подтверждено", trace.send("Stop").get("systemMessage", ""))
                trace.assert_no_replacement(REVIEWER, phase)
                self.assertTrue(self.snapshot(trace)["closed"])

    def test_read_between_failures_does_not_restore_launch_budget(self):
        for phase in INITIAL, FINAL:
            with self.subTest(phase=phase):
                trace = self.begin(phase)
                trace.failed_launch(REVIEWER, phase)
                trace.send("PostToolUse", tool_name="Bash", tool_input={"command": "git status"})
                if phase == FINAL:
                    trace.complete_marked_pair(REVIEWER, INITIAL)
                trace.failed_marked_launch(REVIEWER, phase)
                self.assertTrue(self.snapshot(trace)["closed"])
                trace.assert_no_replacement(REVIEWER, phase)

    def test_status_tracks_resumption_and_requires_a_new_stop(self):
        for phase, identified in product((INITIAL, FINAL), (False, True)):
            with self.subTest(phase=phase, identified=identified):
                trace = self.begin(INITIAL)
                first = trace.complete_pair(INITIAL, identified=identified)
                last = trace.complete_pair(FINAL, identified=identified)
                self.assertEqual(trace.send("Stop", hook_run_id="initial"), {})
                current = dict((first if phase == INITIAL else last)[1], turn_id="fresh")
                trace.send("SubagentStart", **current)
                status = self.snapshot(trace)
                self.assertEqual((status["initial"], status["final"]),
                                 (1, 0) if phase == INITIAL else (2, 1))
                trace.finish(**current)
                if not identified:
                    self.assertIn("порядка", self.snapshot(trace)["reason"])
                    trace.assert_blocked()
                    continue
                if phase == INITIAL:
                    self.assertEqual(self.snapshot(trace)["final"], 0)
                    trace.complete_pair(FINAL)
                self.assertEqual(self.snapshot(trace)["completion"], "READY")
                self.assertEqual(trace.send("Stop", hook_run_id="initial")["decision"], "block")
                self.assertEqual(trace.send("Stop", hook_run_id="new"), {})

    def test_late_final_start_uses_only_the_unclaimed_launch_of_its_role(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                trace = self.begin(INITIAL)
                first, _ = trace.complete_pair(INITIAL, identified=True)
                final_call = trace.pending_launch(REVIEWER, FINAL, identified=identified)
                continuation = dict(first, turn_id="next")
                trace.send("SubagentStart", **continuation)
                final = trace.new_agent(REVIEWER)
                trace.send("SubagentStart", **final)
                if identified:
                    trace.send("PostToolUse", **final_call, tool_response=final)
                trace.finish(**final)
                trace.assert_blocked()
                trace.finish(**continuation)
                status = self.snapshot(trace)
                self.assertEqual((status["initial"], status["final"]), (2, 0))
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_worker_read_can_precede_every_start_in_the_session(self):
        for event, order in product(("PreToolUse", "PostToolUse"), permutations(("receipt", "start", "end", "read"))):
            if order.index("read") > order.index("start"):
                continue
            with self.subTest(event=event, order=order):
                trace = self.begin(INITIAL)
                first = trace.new_agent("worker")
                second = dict(first, turn_id="second")
                launch = trace.pending_launch("worker", INITIAL, identified=True)
                for step in order:
                    if step == "receipt":
                        trace.send("PostToolUse", **launch, tool_response=first)
                    elif step == "start":
                        trace.send("SubagentStart", **first)
                    elif step == "end":
                        trace.finish(**first)
                    else:
                        trace.send(event, **second, tool_name="read_file")
                self.assertIn("SubagentStart", self.snapshot(trace)["reason"])
                self.assertIn("SubagentStart", trace.denied_launch(REVIEWER, INITIAL))
                trace.root["turn_id"] = "next"
                trace.send("UserPromptSubmit", prompt="review")
                trace.send("SubagentStart", **second)
                self.assertIn("SubagentStop", trace.denied_launch(REVIEWER, INITIAL))
                trace.finish(**second)
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_continuation_wrapper_preserves_request_and_does_not_restore_budget(self):
        trace = self.begin(FINAL)
        for index in range(2):
            reason = trace.send("Stop")["reason"]
            trace.root["turn_id"] = f"continuation-{index}"
            prompt = f'<hook_prompt hook_run_id="stop:7:path">{reason}</hook_prompt>'
            for _ in range(2):
                trace.send("UserPromptSubmit", prompt=prompt)
            self.assertEqual(self.snapshot(trace)["stage"], FINAL)
        self.assertIn("не подтверждено", trace.send("Stop").get("systemMessage", ""))
        trace.send("UserPromptSubmit", prompt=prompt)
        self.assertTrue(self.snapshot(trace)["closed"])


class ManagedParticipantTests(unittest.TestCase):
    def setUp(self):
        self.trace = test_hooks.GateHookTests()
        self.trace.setUp()
        self.addCleanup(self.trace.doCleanups)
        self.bind_client()

    def bind_client(self):
        import time
        from gate import client, contracts
        from review_hook import record_client_event

        trace = self.trace
        self.key = digest(trace.event["session_id"])
        manifest = {"files": {}, "hooks": {}}
        (trace.directory / "installation.json").write_bytes(contracts.canonical(manifest))
        client.binding(trace.directory, self.key).write_bytes(contracts.canonical(
            dict(root=str(trace.root), installation=contracts.digest(manifest),
                 expires_monotonic=time.monotonic() + 60, hooks="verified")))
        self.record = lambda **event: record_client_event(trace.directory, self.key, "verified", event)

    def test_tester_completion_requires_launch_and_current_marker(self):
        import json

        agent = self.trace.start_tester()
        stop = self.trace.send("SubagentStop", **agent, last_assistant_message=json.dumps({"assignment": "token"}))
        self.assertFalse(self.trace.store.read(self.trace.run_id).get("packet_hash"))
        with self.assertRaises(ValueError):
            self.record(kind="stop", agent=agent["agent_id"], parent=False, turn="parent",
                        marker=stop["systemMessage"].split()[1])
        self.assertFalse(self.trace.store.read(self.trace.run_id).get("packet_hash"))

    def test_confirmed_tester_unlocks_only_its_own_ticket(self):
        import json

        agent = self.trace.start_tester()
        self.record(kind="launch", call="spawn", agent=agent["agent_id"], parent_turn="parent")
        packet = {"assignment": "token"}
        stop = self.trace.send("SubagentStop", **agent, last_assistant_message=json.dumps(packet))
        self.record(kind="stop", agent=agent["agent_id"], parent=False, turn="parent",
                    marker=stop["systemMessage"].split()[1])
        state = self.trace.store.read(self.trace.run_id)
        self.assertEqual(state["packet_hash"], self.trace.contracts.digest(packet))

    def test_tester_launch_response_does_not_replace_client_confirmation(self):
        trace = self.trace
        agent = trace.start_tester()
        trace.send("PostToolUse", tool_name="spawn_agent", tool_use_id="spawn", tool_response=agent)
        stop = trace.send("SubagentStop", **agent, last_assistant_message='{"assignment":"token"}')
        with self.assertRaisesRegex(ValueError, "запуск тестировщика"):
            self.record(kind="stop", agent=agent["agent_id"], parent=False, turn="parent",
                        marker=stop["systemMessage"].split()[1])
        self.assertFalse(trace.store.read(trace.run_id).get("packet_hash"))

    def test_tester_response_follows_the_original_call_even_if_it_names_a_retired_agent(self):
        from timmy_gate import run_status

        trace = self.trace
        old = dict(agent_type=REVIEWER, agent_id="retired", turn_id="review")
        previous = trace.pending_launch(REVIEWER, INITIAL, identified=True)
        self.record(kind="launch", call=previous["tool_use_id"], agent="retired", parent_turn="parent")
        trace.send("PostToolUse", **previous, tool_response=old)
        trace.send("SubagentStart", **old)
        stop = trace.send("SubagentStop", **old, last_assistant_message="PASS")
        self.record(kind="stop", agent="retired", turn="review", parent=False,
                    marker=stop["systemMessage"].split()[1])

        trace.event["turn_id"] = "current"
        trace.run_id = trace.submit()
        child = trace.start_tester()
        self.record(kind="launch", call="spawn", agent="child", parent_turn="current")
        stop = trace.send("SubagentStop", **child, last_assistant_message='{"assignment":"token"}')
        self.record(kind="stop", agent="child", turn="current", parent=False,
                    marker=stop["systemMessage"].split()[1])
        trace.send("PostToolUse", tool_name="spawn_agent", tool_use_id="other",
                   tool_input={"agent_type": "timmy_tester"}, tool_response={"success": False})
        receipt = dict(tool_name="spawn_agent", tool_response='{"agent_id":"retired"}')
        trace.send("PostToolUse", **receipt, turn_id="parent", tool_use_id="spawn")
        self.assertEqual(run_status(trace.directory, trace.root, trace.run_id)["next"], "freeze")
        trace.send("PostToolUse", **receipt, tool_use_id="spawn")
        self.assertEqual(review_status(trace.directory, self.key)["completion"], "BLOCKED")
        self.assertFalse(trace.store.read(trace.run_id).get("packet_hash"))

    def test_tester_launch_response_must_agree_with_client_and_start(self):
        responses = (
            ({"agent_id": "child"}, True),
            ({"task_name": "tester_token"}, True),
            ({"agent_id": "other"}, False),
            ({"success": False}, False),
        )
        orders = [(*order, "stop") for order in permutations(("start", "binding", "response"))]
        orders.append(("binding", "start", "stop", "response"))
        for order, (response, accepted) in product(orders, responses):
            with self.subTest(order=order, response=response):
                self.check_tester_launch(order, response, accepted)

    def check_tester_launch(self, order, response, accepted):
        from timmy_gate import run_status

        trace = self.trace
        trace.event["session_id"] = f"{order}-{response}"
        trace.run_id = trace.submit()
        self.bind_client()
        self.assertEqual(trace.write(), {})
        trace.write("PostToolUse")
        state = trace.store.read(trace.run_id)
        trace.store.update(trace.run_id, state["revision"], {"ticket": "token", "requirements": []})
        args = dict(agent_type="timmy_tester", task_name="tester_token", fork_turns="none")
        call = dict(tool_name="spawn_agent", tool_use_id="spawn", tool_input=args)
        self.assertEqual(trace.send("PreToolUse", **call), {})
        child = dict(agent_type="timmy_tester", agent_id="child", turn_id="work")
        packet = {"assignment": "token"}
        for step in order:
            if step == "start":
                trace.send("SubagentStart", **child)
            elif step == "binding":
                try:
                    self.record(kind="launch", call="spawn", agent="child", parent_turn="parent")
                except ValueError as error:
                    self.assertFalse(accepted)
                    self.assertRegex(str(error), "Тестировщик|Неизвестный вызов запуска")
            elif step == "response":
                trace.send("PostToolUse", **call, tool_response=response)
            else:
                message = trace.contracts.canonical(packet).decode()
                stop = trace.send("SubagentStop", **child, last_assistant_message=message)
                self.record(kind="stop", agent="child", turn="work", parent=False,
                            marker=stop["systemMessage"].split()[1])
                self.assertEqual(run_status(trace.directory, trace.root, trace.run_id)["next"], "freeze")
            if review_status(trace.directory, self.key)["completion"] == "BLOCKED":
                break

        status = run_status(trace.directory, trace.root, trace.run_id)
        state = trace.store.read(trace.run_id)
        if accepted:
            self.assertEqual(status["next"], "freeze")
            self.assertEqual(state["packet_hash"], trace.contracts.digest(packet))
        else:
            self.assertEqual(status["review"]["completion"], "BLOCKED")
            self.assertNotIn("next", status)
            self.assertFalse(state.get("packet_hash"))
            trace.denied(trace.write())

    def test_mismatched_role_cannot_replace_the_reviewers_pending_stop(self):
        trace = self.trace
        trace.publish()
        trace.write("PostToolUse")
        launch = trace.pending_launch(REVIEWER, INITIAL, identified=True)
        self.record(kind="launch", call=launch["tool_use_id"], agent="alice", parent_turn="parent")
        child = dict(agent_type=REVIEWER, agent_id="alice", turn_id="first")
        trace.send("PostToolUse", **launch, tool_response=child)
        trace.send("SubagentStart", **child)
        stop = trace.send("SubagentStop", **child, last_assistant_message="PASS")
        wrong = dict(child, agent_type="worker")
        self.assertEqual(trace.send("SubagentStop", **wrong, last_assistant_message="done"), {})
        self.record(kind="stop", agent="alice", turn="first", parent=False,
                    marker=stop["systemMessage"].split()[1])
        self.assertEqual(review_status(trace.directory, self.key)["initial"], 1)

    def test_confirmed_worker_must_first_appear_after_launch_authorization(self):
        trace = self.trace
        child = dict(agent_type="worker", agent_id="a", turn_id="work")
        orders = permutations(("start", "response", "binding"))
        for order, identified, early, read in product(orders, (False, True), (False, True), ("PreToolUse", "PostToolUse")):
            with self.subTest(order=order, identified=identified, early=early, read=read):
                trace.event["session_id"] = f"{order}-{identified}-{early}-{read}"
                trace.run_id = trace.submit()
                self.bind_client()
                if early:
                    trace.send(read, **child, tool_name="read_file")
                launch = trace.pending_launch("worker", INITIAL, identified=True)
                if not early:
                    trace.send(read, **child, tool_name="read_file")
                response = {"task_name": launch["tool_input"]["task_name"]}
                if identified:
                    response["agent_id"] = child["agent_id"]
                refusal = ""
                for event in order:
                    if event == "start":
                        trace.send("SubagentStart", **child)
                    elif event == "response":
                        trace.send("PostToolUse", **launch, tool_response=response)
                    else:
                        try:
                            self.record(kind="launch", call=launch["tool_use_id"], agent="a", parent_turn="parent")
                        except ValueError as error:
                            refusal = str(error)
                write = trace.write(**child)
                if early:
                    self.assertEqual(write.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
                    self.assertIn("Исполнитель не совпадает", refusal)
                else:
                    self.assertEqual(refusal, "")
                    self.assertEqual(write, {})

    def test_other_finished_turn_cannot_confirm_the_initial_worker_start(self):
        for include_origin in (True, False):
            with self.subTest(include_origin=include_origin):
                self.check_initial_worker_start(include_origin)

    def check_initial_worker_start(self, include_origin):
        trace = test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        worker = trace.new_agent("worker")
        launch = trace.pending_launch("worker", INITIAL, identified=True)
        receipt = worker if include_origin else {"agent_id": worker["agent_id"]}
        trace.send("PostToolUse", **launch, tool_response=receipt)
        trace.send("PreToolUse", **worker, tool_name="read_file")
        trace.finish(**worker)
        other = dict(worker, turn_id="other")
        trace.send("SubagentStart", **other)
        trace.finish(**other)
        self.assertIn("SubagentStart", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("SubagentStart", **worker)
        trace.complete_pair(INITIAL, identified=True)
        trace.complete_pair(FINAL, identified=True)
        self.assertEqual(trace.send("Stop"), {})

    def test_first_worker_stop_without_start_still_blocks_review(self):
        trace = test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        worker = trace.new_agent("worker")
        launch = trace.pending_launch("worker", INITIAL, identified=True)
        trace.send("PostToolUse", **launch, tool_response=worker)
        trace.send("PreToolUse", **worker, tool_name="read_file")
        trace.finish(**worker)
        self.assertIn("SubagentStart", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("SubagentStart", **worker)
        trace.complete_pair(INITIAL, identified=True)
        trace.complete_pair(FINAL, identified=True)
        self.assertEqual(trace.send("Stop"), {})

    def test_resumed_worker_stop_cannot_finish_a_pending_command(self):
        trace = test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        worker = trace.new_agent("worker")
        launch = trace.pending_launch("worker", INITIAL, identified=True)
        trace.send("PostToolUse", **launch, tool_response=worker)
        trace.send("SubagentStart", **worker)
        trace.finish(**worker)
        resumed = dict(worker, turn_id="followup")
        command = dict(tool_name="Bash", tool_use_id="work", tool_input={"command": "make check"})
        trace.send("PreToolUse", **resumed, **command)
        trace.finish(**resumed)
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **resumed, **command, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL, identified=True)
        trace.complete_pair(FINAL, identified=True)
        self.assertEqual(trace.send("Stop"), {})

    def test_resumed_worker_stop_without_start_allows_fresh_review(self):
        trace = test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        worker = trace.new_agent("worker")
        launch = trace.pending_launch("worker", INITIAL, identified=True)
        trace.send("PostToolUse", **launch, tool_response=worker)
        trace.send("SubagentStart", **worker)
        trace.finish(**worker)
        resumed = dict(worker, turn_id="followup")
        trace.send("PreToolUse", **resumed, tool_name="read_file")
        trace.finish(**dict(resumed, turn_id="other"))
        self.assertIn("SubagentStart", trace.denied_launch(REVIEWER, INITIAL))
        trace.finish(**resumed)
        trace.complete_pair(INITIAL, identified=True)
        trace.send("SubagentStart", **resumed)
        trace.complete_pair(FINAL, identified=True)
        self.assertEqual(trace.send("Stop"), {})

    def test_resumed_worker_read_revokes_votes_until_the_matching_stop(self):
        trace = test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        orders = (("read", "start", "stop"), ("read", "stop", "start"), ("stop", "read", "start"))
        for read, next_request, order in product(("PreToolUse", "PostToolUse"), (False, True), orders):
            with self.subTest(read=read, next_request=next_request, order=order):
                trace.root.update(session_id=f"{read}-{next_request}-{order}", turn_id="parent")
                trace.send("UserPromptSubmit", prompt="task")
                worker = trace.new_agent("worker")
                launch = trace.pending_launch("worker", INITIAL, identified=True)
                trace.send("PostToolUse", **launch, tool_response=worker)
                trace.send("SubagentStart", **worker)
                trace.send(read, **worker, tool_name="read_file")
                trace.finish(**worker)
                if next_request:
                    trace.root["turn_id"] = "next"
                    trace.send("UserPromptSubmit", prompt="review")
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                trace.send(read, **worker, tool_name="read_file")
                self.assertEqual(trace.send("Stop"), {})
                key = digest(trace.root["session_id"])
                self.assertEqual(review_status(trace.directory, key)["completion"], "PASS")

                resumed = dict(worker, turn_id="resumed")
                for step in order:
                    if step == "read":
                        trace.send(read, **resumed, tool_name="read_file")
                        trace.assert_blocked()
                        status = review_status(trace.directory, key)
                        self.assertEqual((status["initial"], status["final"]), (0, 0))
                        if order[0] == "read":
                            self.assertIn("SubagentStart", status["reason"])
                    elif step == "start":
                        trace.send("SubagentStart", **resumed)
                    else:
                        trace.finish(**resumed)
                    if step == order[1]:
                        if order[2] == "stop":
                            self.assertIn("SubagentStop", trace.denied_launch(REVIEWER, INITIAL))
                        else:
                            self.assertFalse(review_status(trace.directory, key)["busy"])
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_worker_must_match_parent_call_before_writing(self):
        call = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
        child = dict(agent_type="worker", agent_id="worker-1", turn_id="work")
        self.assertEqual(self.trace.send("PreToolUse", **call), {})
        self.trace.send("SubagentStart", **child)
        self.trace.send("PostToolUse", **call)
        self.trace.denied(self.trace.write(**child))
        self.record(kind="launch", call="w", agent="worker-1", parent_turn="parent")
        self.assertEqual(self.trace.write(**child), {})
        self.trace.write("PostToolUse", **child)
        stop = self.trace.send("SubagentStop", **child, last_assistant_message="done")
        self.record(kind="stop", agent="worker-1", parent=False, turn="work",
                    marker=stop["systemMessage"].split()[1])
        self.trace.denied(self.trace.write(**child))

    def test_worker_closed_before_client_confirmation_still_needs_it(self):
        trace = self.trace
        trace.publish()
        trace.write("PostToolUse")
        launch = trace.pending_launch("worker", INITIAL, identified=True)
        trace.send("SubagentStart", agent_type="worker", agent_id="a", turn_id="work")
        trace.send("PostToolUse", **launch, tool_response={"agent_id": "a"})
        trace.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"}, tool_response={"status": "closed"})
        review = trace.launch_call(REVIEWER, INITIAL, identified=True)
        trace.denied(trace.send("PreToolUse", **review))
        self.record(kind="launch", call=launch["tool_use_id"], agent="a", parent_turn="parent")
        self.assertEqual(trace.send("PreToolUse", **review), {})

    def test_confirmed_worker_close_is_independent_of_delivery_order(self):
        trace = self.trace
        for order in permutations(("start", "response", "binding", "close")):
            with self.subTest(order=order):
                trace.event["session_id"] = "-".join(order)
                trace.run_id = trace.submit()
                self.bind_client()
                trace.publish()
                trace.write("PostToolUse")
                launch = trace.pending_launch("worker", INITIAL, identified=True)
                for event in order:
                    if event == "start":
                        trace.send("SubagentStart", agent_type="worker", agent_id="a", turn_id="work")
                    elif event == "response":
                        trace.send("PostToolUse", **launch, tool_response={"agent_id": "a"})
                    elif event == "binding":
                        self.record(kind="launch", call=launch["tool_use_id"], parent_turn="parent", agent="a")
                    else:
                        trace.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"},
                                   tool_response={"status": "closed"})
                trace.pending_launch(REVIEWER, INITIAL, identified=True)

    def test_interrupted_close_requires_the_original_client(self):
        from gate import client

        trace = self.trace
        for role, bound in product((*test_hooks.ROLES, "worker"), (False, True)):
            with self.subTest(role=role, bound=bound):
                trace.event.update(session_id=f"{role}-{bound}", turn_id="parent", cwd=str(trace.root))
                trace.run_id = trace.submit()
                self.bind_client()
                launch = trace.pending_launch(role, INITIAL, identified=True)
                self.record(kind="launch", call=launch["tool_use_id"], agent="a", parent_turn="parent")
                trace.send("SubagentStart", agent_type=role, agent_id="a", turn_id="work")
                trace.send("PostToolUse", **launch, tool_response={"agent_id": "a"})
                trace.send("Interrupt")
                trace.event.update(turn_id="next", cwd=str(trace.root.parent))
                trace.send("UserPromptSubmit", prompt="review")
                status = review_status(trace.directory, self.key)
                self.assertEqual(status["scope"], "review")
                self.assertIn("SubagentStop", status["reason"])
                if not bound:
                    client.binding(trace.directory, self.key).unlink()
                trace.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"},
                           tool_response={"status": "closed"})
                status = review_status(trace.directory, self.key)
                self.assertEqual(status["initial"], 0)
                if bound:
                    self.assertFalse(status["reason"])
                else:
                    self.assertTrue(status["reason"])
                    trace.send("Interrupt")
                    trace.event["turn_id"] = "again"
                    trace.send("UserPromptSubmit", prompt="review again")
                    self.assertIn("SubagentStop", review_status(trace.directory, self.key)["reason"])
                    trace.denied(trace.launch(role if role in test_hooks.ROLES else REVIEWER))

    def test_worker_stop_confirmation_survives_interruption(self):
        self.confirm_interrupted_stop("worker", "")

    def test_review_stop_confirmation_only_releases_the_interrupted_role(self):
        for role, verdict in product(test_hooks.ROLES, ("PASS", "CHANGES\nMissing case", "DISPUTED")):
            with self.subTest(role=role, verdict=verdict):
                trace = self.trace
                trace.event.update(session_id=role + verdict.splitlines()[0], turn_id="parent")
                trace.run_id = trace.submit()
                self.bind_client()
                self.confirm_interrupted_stop(role, verdict)
                trace.publish()
                trace.write("PostToolUse")
                trace.pending_launch(role, INITIAL, identified=True)

    def test_strict_stops_between_interrupt_and_next_request_still_need_the_client(self):
        for role, confirm_first, launch_first in product((*test_hooks.ROLES, "worker"), (False, True), (False, True)):
            with self.subTest(role=role, confirm_first=confirm_first, launch_first=launch_first):
                trace = self.trace
                trace.event.update(session_id=f"{role}-{confirm_first}-{launch_first}", turn_id="parent")
                trace.run_id = trace.submit()
                self.bind_client()
                self.confirm_interrupted_stop(role, "PASS", interrupt_first=True, confirm_first=confirm_first,
                                              launch_first=launch_first)

    def test_project_worker_cannot_claim_an_unresolved_ordinary_start(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                trace = self.trace
                trace.event.update(session_id=f"mixed-{identified}", turn_id="first")
                trace.send("UserPromptSubmit", cwd=str(trace.root.parent), prompt="review")
                old = trace.pending_launch("worker", INITIAL, identified=identified)
                trace.send("Interrupt")
                trace.event["turn_id"] = "next"
                trace.run_id = trace.submit()
                self.bind_client()
                launch = trace.launch_call("worker", INITIAL, identified=True)
                trace.denied(trace.send("PreToolUse", **launch))
                child = dict(agent_type="worker", agent_id="first", turn_id="old")
                trace.send("SubagentStart", **child)
                if identified:
                    trace.send("PostToolUse", **old, turn_id="first", tool_response={"agent_id": "first"})
                self.assertEqual(trace.send("SubagentStop", **child, last_assistant_message="done"), {})
                current = trace.pending_launch("worker", INITIAL, identified=True)
                child = dict(agent_type="worker", agent_id="second", turn_id="work")
                trace.send("SubagentStart", **child)
                trace.send("PostToolUse", **current)
                self.record(kind="launch", call=current["tool_use_id"], agent="second", parent_turn="next")
                self.assertEqual(trace.write(**child), {})
                trace.write("PostToolUse", **child)
                stop = trace.send("SubagentStop", **child, last_assistant_message="done")
                self.record(kind="stop", agent="second", parent=False, turn="work",
                            marker=stop["systemMessage"].split()[1])
                self.assertFalse(review_status(trace.directory, self.key)["reason"])

    def test_interrupted_ordinary_reviewer_refusal_without_arguments(self):
        trace = self.trace
        trace.event.update(session_id="previous-review", turn_id="first")
        trace.send("UserPromptSubmit", cwd=str(trace.root.parent), prompt="review")
        call = trace.pending_launch(REVIEWER, INITIAL, identified=True)
        key = digest(trace.event["session_id"])
        self.assertTrue(review_status(trace.directory, key)["busy"])
        with patch("review_hook.rejected_spawns", side_effect=lambda thread, pending: set(pending), create=True):
            trace.send("PreToolUse", tool_name="read_file")
        self.assertFalse(review_status(trace.directory, key)["busy"])
        trace.send("Interrupt")
        trace.event["turn_id"] = "next"
        trace.run_id = trace.submit()
        self.bind_client()
        trace.send("PostToolUse", tool_name="spawn_agent", tool_use_id=call["tool_use_id"],
                   turn_id="first", tool_response={"success": False})
        self.assertEqual(trace.write(), {})
        trace.write("PostToolUse")

    def test_interrupted_ordinary_worker_refusal_replay(self):
        for delivery in ({}, {"hook_run_id": "retry"}):
            with self.subTest(delivery=delivery):
                trace = self.trace
                trace.event.update(session_id="ordinary-" + str(len(delivery)), turn_id="first")
                trace.send("UserPromptSubmit", cwd=str(trace.root.parent), prompt="review")
                call = trace.pending_launch("worker", INITIAL)
                refusal = dict(call, turn_id="first", tool_response={"success": False})
                trace.send("PostToolUse", **refusal)
                trace.send("Interrupt")
                trace.event["turn_id"] = "next"
                trace.run_id = trace.submit()
                self.bind_client()
                trace.send("PostToolUse", **refusal, **delivery)
                self.assertEqual(trace.write(), {})
                trace.write("PostToolUse")

    def test_interrupted_ordinary_role_keeps_its_protocol_in_a_managed_request(self):
        orders = (("receipt", "start", "interrupt"), ("interrupt", "receipt", "start"), ("interrupt", "start", "receipt"))
        for role, order in product((*test_hooks.ROLES, "worker"), orders):
            with self.subTest(role=role, order=order):
                trace = self.trace
                trace.event.update(session_id="-".join((role, *order)), turn_id="first")
                trace.send("UserPromptSubmit", cwd=str(trace.root.parent), prompt="review")
                call = trace.pending_launch(role, INITIAL, identified=True)
                child = dict(agent_type=role, agent_id="first", turn_id="work")
                for step in order:
                    if step == "receipt":
                        trace.send("PostToolUse", **call, turn_id="first", tool_response={"agent_id": "first"})
                    elif step == "start":
                        trace.send("SubagentStart", **child)
                    else:
                        trace.send("Interrupt")
                        trace.event["turn_id"] = "next"
                        trace.run_id = trace.submit()
                        self.bind_client()
                if role == "worker":
                    trace.denied(trace.write(**child))
                self.assertEqual(trace.send("SubagentStop", **child, last_assistant_message="PASS"), {})
                status = review_status(trace.directory, self.key)
                self.assertFalse(status["reason"])
                self.assertEqual(status["initial"], 0)
                self.assertEqual(trace.write(), {})

    def test_interrupted_ordinary_launch_can_finish_from_its_index_in_a_managed_request(self):
        trace = self.trace
        db = sqlite3.connect(trace.directory / "thread_history_1.sqlite")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, item_json)")
        for role, late in product((*test_hooks.ROLES, "worker"), (False, True)):
            with self.subTest(role=role, late=late), patch.dict("os.environ", CODEX_HOME=str(trace.directory)):
                thread = f"{role}-{late}"
                trace.event.update(session_id=thread, turn_id="first")
                trace.send("UserPromptSubmit", cwd=str(trace.root.parent), prompt="review")
                launch = trace.pending_launch(role, INITIAL, identified=True)
                child = dict(agent_type=role, agent_id="first-child", turn_id="work")
                reply = dict(turn_id="first", tool_response={"task_name": launch["tool_input"]["task_name"]})
                if not late:
                    trace.send("PostToolUse", **launch, **reply)
                trace.send("Interrupt")
                trace.event["turn_id"] = "next"
                trace.run_id = trace.submit()
                self.bind_client()
                trace.send("SubagentStart", **child)
                if late:
                    trace.send("PostToolUse", **launch, **reply)
                trace.finish(child)
                call = launch["tool_use_id"]
                item = dict(type="subAgentActivity", kind="started", id=call, agentThreadId=child["agent_id"])
                for turn in ("next", "first"):
                    with db:
                        db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                                   (thread, turn, call, item["type"], json.dumps(item)))
                    trace.send("PreToolUse", tool_name="read_file")
                    status = review_status(trace.directory, self.key)
                    self.assertEqual(status["busy"], turn != "first", status["reason"])
                    self.assertEqual((status["initial"], status["final"]), (0, 0))
                trace.pending_launch(role, INITIAL, identified=True)

    def confirm_interrupted_stop(self, role, verdict, *, interrupt_first=False, confirm_first=False, launch_first=True):
        trace = self.trace
        if role in test_hooks.ROLES:
            trace.publish()
            trace.write("PostToolUse")
            launch = trace.pending_launch(role, INITIAL, identified=True)
        else:
            launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": role})
            self.assertEqual(trace.send("PreToolUse", **launch), {})
        child = dict(agent_type=role, agent_id="a", turn_id="work")
        proof = dict(kind="launch", call=launch["tool_use_id"], parent_turn="parent", agent="a")
        if launch_first:
            self.record(**proof)
        trace.send("SubagentStart", **child)
        trace.send("PostToolUse", **launch)
        if interrupt_first:
            trace.send("Interrupt")
        stop = trace.send("SubagentStop", **child, last_assistant_message=verdict)
        self.assertIn("timmy-stop/1 ", stop.get("systemMessage", ""))
        if not interrupt_first:
            trace.send("Interrupt")
        if not launch_first:
            self.record(**proof)
        confirmation = dict(kind="stop", agent="a", turn="work", marker=stop["systemMessage"].split()[1], parent=False)
        if confirm_first:
            self.record(**confirmation)
        trace.event["turn_id"] = "next"
        trace.run_id = trace.submit()
        if not confirm_first:
            trace.denied(trace.write())
            self.record(**confirmation)
        status = review_status(trace.directory, self.key)
        self.assertEqual(status["completion"], "WAITING")
        self.assertEqual((status["initial"], status["final"], status["findings"]), (0, 0, []))
        self.assertFalse(status["reason"])
        self.assertEqual(trace.write(), {})
        trace.write("PostToolUse")

    def test_failed_launch_does_not_claim_the_next_worker_or_tester(self):
        import json
        trace = self.trace
        for role in ("worker", "timmy_tester"):
            for binding_first in (True, False):
                with self.subTest(role=role, binding_first=binding_first):
                    trace.event["turn_id"] += "x"
                    trace.run_id = trace.submit()
                    trace.publish()
                    trace.write("PostToolUse")
                    for attempt in ("retry", "new"):
                        args = {"agent_type": role}
                        if role == "timmy_tester":
                            state = trace.store.read(trace.run_id)
                            trace.store.update(trace.run_id, state["revision"], {"ticket": attempt, "failed_ticket": ""})
                            args.update(task_name="tester_" + attempt, fork_turns="none")
                        call = dict(tool_name="spawn_agent", tool_use_id=attempt, tool_input=args)
                        self.assertEqual(trace.send("PreToolUse", **call), {})
                        if attempt == "retry":
                            receipt = call if binding_first else dict(call, tool_input={})
                            trace.send("PostToolUse", **receipt, tool_response={"success": False})
                    agent = role + trace.event["turn_id"]
                    child = dict(agent_type=role, agent_id=agent, turn_id="work")
                    launch = dict(kind="launch", call="new", agent=agent, parent_turn=trace.event["turn_id"])
                    if binding_first:
                        self.record(**launch)
                        trace.send("PostToolUse", **call)
                    trace.send("SubagentStart", **child)
                    if not binding_first:
                        trace.send("PostToolUse", **call)
                        self.record(**launch)
                    stop = trace.send("SubagentStop", **child, last_assistant_message=json.dumps({"assignment": "new"}))
                    self.record(kind="stop", agent=agent, parent=False, turn="work",
                                marker=stop["systemMessage"].split()[1])
                    if role == "timmy_tester":
                        self.assertTrue(trace.store.read(trace.run_id).get("packet_hash"))
                    self.assertEqual(trace.write(), {})
                    trace.write("PostToolUse")


class ProjectOperationTests(unittest.TestCase):
    def setUp(self):
        self.trace = test_hooks.GateHookTests()
        self.trace.setUp()
        self.addCleanup(self.trace.doCleanups)

    def next_request(self):
        trace = self.trace
        trace.send("Interrupt")
        trace.event["turn_id"] += "x"
        trace.run_id = trace.submit()

    def test_unbound_project_review_never_uses_ordinary_history(self):
        trace = self.trace
        call = trace.pending_launch(REVIEWER, INITIAL, identified=True)
        with patch("review_hook.rejected_spawns", side_effect=AssertionError):
            trace.send("PreToolUse", tool_name="read_file")
        child = dict(agent_type=REVIEWER, agent_id="reviewer", turn_id="work")
        trace.send("SubagentStart", **child)
        trace.send("PostToolUse", **call, tool_response={"task_name": call["tool_input"]["task_name"]})
        trace.finish(child)
        with patch("review_hook.started_agents", side_effect=AssertionError):
            trace.send("PreToolUse", tool_name="read_file")
        status = review_status(trace.directory, digest(trace.event["session_id"]))
        self.assertTrue(status["busy"])
        self.assertEqual(status["initial"], 0)

    def test_completed_permission_survives_interruption_with_the_same_parent_turn(self):
        trace = self.trace
        for role in ("", "worker", REVIEWER):
            with self.subTest(role=role):
                trace.event["session_id"] = role or "write"
                trace.run_id = trace.submit()
                call = dict(tool_name="apply_patch", tool_use_id="w")
                if role:
                    call = trace.launch_call(role, INITIAL, identified=True)
                self.assertEqual(trace.send("PreToolUse", **call), {})
                child = dict(agent_type=role, agent_id="first", turn_id="child")
                trace.send("PostToolUse", **call, tool_response=child if role else {})
                if role:
                    trace.send("SubagentStart", **child)
                    trace.finish(child)
                trace.send("Interrupt")
                trace.run_id = trace.submit()
                trace.denied(trace.send("PreToolUse", **call))
                self.assertEqual(trace.send("Stop"), {})
                self.assertEqual(trace.send("PreToolUse", **dict(call, tool_use_id="fresh")), {})

    def test_unobserved_reviewer_write_blocks_even_fresh_review_pairs(self):
        trace = self.trace
        child = trace.start(REVIEWER)
        trace.send("PostToolUse", **child, tool_name="unknown")
        trace.finish(child)
        for phase in INITIAL, FINAL:
            for role in test_hooks.ROLES:
                trace.denied(trace.launch(role, phase))
                fresh = dict(agent_type=role, agent_id=str(trace.sequence), turn_id="child")
                trace.send("SubagentStart", **fresh)
                trace.finish(fresh)
        self.assertIn("доставку событий", trace.send("Stop").get("systemMessage", ""))
        status = review_status(trace.directory, digest(trace.event["session_id"]))
        self.assertEqual(status["completion"], "BLOCKED")
        self.assertIsNone(status["read_only_review"])

    def test_reviewer_reads_and_progress_messages_preserve_read_only_review(self):
        trace = self.trace
        for role, tool in zip(test_hooks.ROLES, ("read_file", "send_message")):
            child = trace.start(role)
            for event in ("PreToolUse", "PostToolUse"):
                self.assertEqual(trace.send(event, **child, tool_name=tool, tool_use_id=tool), {})
            trace.finish(child)
        trace.pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})
        self.assertTrue(review_status(trace.directory, digest(trace.event["session_id"]))["read_only_review"])

    def test_only_the_original_turn_can_finish_the_write(self):
        trace = self.trace
        trace.publish()
        trace.write("PostToolUse", turn_id="other")
        trace.denied(trace.launch(REVIEWER))
        reminder = trace.send("Stop")["reason"]
        trace.event["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt=reminder)
        trace.write("PostToolUse")
        trace.denied(trace.launch(REVIEWER))
        trace.write("PostToolUse", turn_id="parent")
        trace.pair()
        trace.pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_closed_project_request_keeps_its_unconfirmed_write(self):
        trace = self.trace
        trace.write()
        stop = trace.send("Stop", last_assistant_message="DISPUTED\nНет результата команды.")
        self.assertIn("PostToolUse", stop["systemMessage"])
        trace.event["turn_id"] = "next"
        trace.run_id = trace.submit()
        status = review_status(trace.directory, digest(trace.event["session_id"]))
        self.assertTrue(status["busy"])
        self.assertIn("PostToolUse", status["reason"])
        trace.denied(trace.launch(REVIEWER))
        trace.write("PostToolUse", turn_id="parent")
        trace.publish()
        trace.write("PostToolUse")
        trace.pair()
        trace.pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_interrupted_write_waits_for_the_original_owner(self):
        trace = self.trace
        self.assertEqual(trace.write(), {})
        self.next_request()
        trace.write("PostToolUse")
        trace.denied(trace.launch(REVIEWER))
        trace.write("PostToolUse", turn_id="parent")
        trace.publish()
        trace.write("PostToolUse")
        trace.pair()
        trace.pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_interrupted_worker_launch_still_needs_its_own_receipt(self):
        trace = self.trace
        launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
        child = dict(agent_type="worker", agent_id="a", turn_id="work")
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        self.next_request()
        trace.denied(trace.launch(REVIEWER))
        trace.send("SubagentStart", **child)
        trace.denied(trace.write(**child))
        trace.finish(child)
        trace.send("PostToolUse", **launch, tool_response={"success": False})
        trace.denied(trace.launch(REVIEWER))
        trace.send("PostToolUse", **launch, turn_id="parent")
        trace.pair()
        trace.pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_worker_receipt_cannot_name_another_started_agent(self):
        trace = self.trace
        trace.publish()
        trace.write("PostToolUse")
        launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
        child = dict(agent_type="worker", agent_id="a", turn_id="work")
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        trace.send("SubagentStart", **child)
        trace.send("PostToolUse", **launch, tool_response={"agent_id": "other"})
        trace.finish(child)
        trace.denied(trace.launch(REVIEWER))
        trace.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"}, tool_response={"status": "closed"})
        trace.denied(trace.launch(REVIEWER))

    def test_worker_closed_before_receipt_waits_for_matching_agent(self):
        trace = self.trace
        for agent in ("a", "other"):
            with self.subTest(agent=agent):
                trace.event["session_id"] = agent
                trace.run_id = trace.submit()
                trace.publish()
                trace.write("PostToolUse")
                launch = trace.pending_launch("worker", INITIAL, identified=True)
                trace.send("SubagentStart", agent_type="worker", agent_id="a", turn_id="work")
                trace.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"},
                           tool_response={"status": "closed"})
                trace.denied(trace.launch(REVIEWER))
                trace.send("PostToolUse", **launch, tool_response={"agent_id": agent})
                if agent == "a":
                    self.assertEqual(trace.launch(REVIEWER), {})
                else:
                    trace.denied(trace.launch(REVIEWER))

    def test_worker_and_write_need_separate_completion_after_interruption(self):
        trace = self.trace
        for write_first in (True, False):
            with self.subTest(write_first=write_first):
                trace.event["session_id"] = str(write_first)
                trace.run_id = trace.submit()
                launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
                child = dict(agent_type="worker", agent_id="a", turn_id="work")
                self.assertEqual(trace.send("PreToolUse", **launch), {})
                trace.send("SubagentStart", **child)
                trace.send("PostToolUse", **launch)
                self.assertEqual(trace.write(**child), {})
                self.next_request()
                trace.write("PostToolUse", **dict(child, turn_id="other"))
                for finish_write in (write_first, not write_first):
                    trace.denied(trace.launch(REVIEWER))
                    if finish_write:
                        trace.write("PostToolUse", **child)
                    else:
                        trace.finish(child)
                trace.publish()
                trace.write("PostToolUse")
                trace.pair()
                trace.pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_late_post_releases_work_but_never_reopens_a_closed_session(self):
        trace = self.trace
        self.assertEqual(trace.write(), {})
        for _ in range(2):
            self.assertEqual(trace.send("Stop")["decision"], "block")
        warning = trace.send("Stop")
        self.assertIn("systemMessage", warning)
        trace.write("PostToolUse")
        self.assertEqual(trace.send("Stop"), warning)
        self.next_request()
        trace.publish()
        trace.write("PostToolUse")
        trace.pair()
        trace.pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.trace = test_hooks.HookTests()
        self.trace.setUp()
        self.addCleanup(self.trace.doCleanups)

    def test_confirmed_launch_cannot_reuse_the_other_role(self):
        trace = self.trace
        reviews = [trace.pending_launch(role, INITIAL, identified=True) for role in test_hooks.ROLES]
        for role, launch in zip(test_hooks.ROLES, reviews):
            participant = dict(agent_type=role, agent_id="shared", turn_id=role)
            trace.send("PostToolUse", **launch, tool_response={"agent_id": "shared"})
            trace.send("SubagentStart", **participant)
            trace.finish(**participant)
        status = review_status(trace.directory, digest(trace.root["session_id"]))
        self.assertLess(status["initial"], 2)
        self.assertNotEqual(trace.send("Stop"), {})

    def test_changed_content_cannot_reuse_a_successful_delivery_id(self):
        trace = self.trace
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop", hook_run_id="once"), {})
        result = trace.send("Stop", hook_run_id="once", last_assistant_message="changed")
        self.assertIn("не подтверждено", result["systemMessage"])

    def test_denial_does_not_consume_a_launch_permission(self):
        trace = self.trace
        call = trace.launch_call(REVIEWER, FINAL, identified=True)
        denied = trace.send("PreToolUse", **call)
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        trace.complete_pair(INITIAL)
        self.assertEqual(trace.send("PreToolUse", **call), {})
        child = trace.new_agent(REVIEWER)
        trace.send("PostToolUse", **call, tool_response=child)
        trace.send("SubagentStart", **child)
        trace.finish(**child)
        trace.send("Interrupt")
        trace.send("UserPromptSubmit", prompt="next")
        trace.complete_pair(INITIAL)
        replay = trace.send("PreToolUse", **call)
        self.assertEqual(replay["hookSpecificOutput"]["permissionDecision"], "deny")
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_repeated_operation_authorization_is_denied_even_after_completion(self):
        for identifier in ("tool_use_id", "hook_run_id"):
            edit = {"tool_name": "apply_patch", identifier: "patch"}
            self.assertNotIn("permissionDecision", self.trace.send("PreToolUse", **edit).get("hookSpecificOutput", {}))
            for timing in ("busy", "done"):
                with self.subTest(identifier=identifier, timing=timing):
                    if timing == "done":
                        self.trace.send("PostToolUse", **edit)
                    reply = self.trace.send("PreToolUse", **edit)
                    self.assertEqual(reply.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
        self.trace.complete_pair(INITIAL)
        self.trace.complete_pair(FINAL)
        self.assertEqual(self.trace.send("Stop"), {})

    def test_completed_write_cannot_be_authorized_by_an_old_delivery(self):
        trace = self.trace
        for identifier in ("tool_use_id", "hook_run_id"):
            for next_turn in ("second", "first"):
                with self.subTest(identifier=identifier, next_turn=next_turn):
                    trace.root.update(session_id=identifier + next_turn, turn_id="first")
                    trace.send("UserPromptSubmit", prompt="edit", hook_run_id="a")
                    edit = {"tool_name": "apply_patch", "turn_id": "first", identifier: "w"}
                    receipt = trace.send("PreToolUse", **edit)
                    self.assertNotIn("permissionDecision", receipt.get("hookSpecificOutput", {}))
                    trace.send("PostToolUse", **edit)
                    if next_turn == "first":
                        trace.send("Interrupt")
                    trace.root["turn_id"] = next_turn
                    trace.send("UserPromptSubmit", prompt="review", hook_run_id="b")
                    replay = trace.send("PreToolUse", **edit)
                    self.assertEqual(replay.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
                    self.assertEqual(trace.send("Stop"), {})
                    fresh = {"tool_name": "apply_patch", identifier: "new" if next_turn == "first" else "w"}
                    self.assertEqual(trace.send("PreToolUse", **fresh), receipt)
                    trace.send("PostToolUse", **fresh)
                    trace.send("SessionEnd")
                    trace.root["turn_id"] = "first"
                    trace.send("UserPromptSubmit", prompt="edit", hook_run_id="a")
                    self.assertEqual(trace.send("PreToolUse", **edit), receipt)

    def test_new_request_rejects_old_permissions_but_accepts_pending_result(self):
        trace = self.trace
        edit = dict(tool_name="apply_patch", tool_use_id="w", turn_id="turn-1")
        trace.send("PreToolUse", **edit)
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="review")
        for tool in ("apply_patch", "spawn_agent"):
            with self.subTest(tool=tool):
                reply = trace.send("PreToolUse", tool_name=tool, tool_use_id=tool, turn_id="turn-1")
                self.assertEqual(reply.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
        trace.send("PostToolUse", **dict(edit, turn_id="next"))
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **edit)
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_late_prompt_delivery_cannot_reset_another_request(self):
        trace = self.trace
        for next_turn in ("first", "second"):
            with self.subTest(next_turn=next_turn):
                trace.root.update(session_id=next_turn, turn_id="first")
                original = dict(prompt="task", turn_id="first", hook_run_id="a")
                trace.send("UserPromptSubmit", **original)
                trace.root["turn_id"] = next_turn
                trace.send("UserPromptSubmit", prompt="task", hook_run_id="b")
                trace.complete_pair(INITIAL)
                trace.send("UserPromptSubmit", **original)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_identical_prompt_without_identifier_still_starts_a_request(self):
        trace = self.trace
        trace.send("UserPromptSubmit", prompt="task")
        trace.send("PostToolUse", tool_name="apply_patch")
        trace.assert_blocked()
        trace.send("UserPromptSubmit", prompt="task")
        self.assertEqual(trace.send("Stop"), {})

    def test_status_and_other_reads_do_not_extend_an_expired_assignment(self):
        from unittest.mock import patch
        trace = self.trace
        reviewer = trace.new_agent(REVIEWER)
        with patch("time.time", return_value=1000):
            trace.launch(reviewer, start_id="same")
        with patch("time.time", return_value=1899):
            trace.send("SubagentStart", **reviewer, hook_run_id="same")
            self.assertFalse(review_status(trace.directory, digest(trace.root["session_id"]))["closed"])
        with patch("time.time", return_value=1900):
            self.assertTrue(review_status(trace.directory, digest(trace.root["session_id"]))["closed"])
            trace.finish(**reviewer)
            self.assertIn("Срок", trace.send("Stop")["systemMessage"])

    def test_expired_reviewer_can_be_closed_on_the_next_request(self):
        from unittest.mock import patch
        trace = self.trace
        reviewer = trace.new_agent(REVIEWER)
        with patch("time.time", return_value=1000):
            trace.launch(reviewer)
        with patch("time.time", return_value=1900):
            self.assertIn("Срок", trace.send("Stop")["systemMessage"])
            trace.root["turn_id"] = "next-request"
            trace.send("UserPromptSubmit", prompt="new change")
            trace.assert_no_replacement(REVIEWER, INITIAL)
            close = dict(tool_name="close_agent", tool_input={"id": reviewer["agent_id"]})
            self.assertEqual(trace.send("PreToolUse", **close), {})
            trace.send("PostToolUse", **close, tool_response={"status": "closed"})
            trace.complete_marked_pair(REVIEWER, INITIAL)
            trace.complete_marked_pair(REVIEWER, FINAL)
            self.assertEqual(trace.send("Stop"), {})

    def test_previous_request_end_can_release_but_never_judge_a_new_request(self):
        for verdict in ("CHANGES", "DISPUTED", "PASS"):
            with self.subTest(verdict=verdict):
                trace = self.trace
                trace.send("UserPromptSubmit", prompt="old request")
                old = trace.new_agent(REVIEWER)
                trace.launch(old)
                trace.root["turn_id"] += "x"
                trace.send("UserPromptSubmit", prompt="new request")
                other = trace.new_agent(ARCHITECT)
                trace.launch(other)
                trace.finish(**other)
                trace.finish(verdict, **old)
                status = review_status(trace.directory, digest(trace.root["session_id"]))
                self.assertEqual(status["initial"], 1)
                self.assertFalse(status["closed"])
                new = trace.new_agent(REVIEWER)
                trace.launch(new)
                trace.finish(**new)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_desktop_dispute_ends_wait_for_missing_post_without_approving(self):
        trace = self.trace
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop", hook_run_id="verified"), {})
        for name in ("first", "second"):
            trace.send("PreToolUse", tool_name="Bash", tool_use_id=name,
                       tool_input={"command": "make check"})
        for repeat in range(2):
            stop = trace.send("Stop", hook_run_id=f"stop-{repeat}", stop_hook_active=bool(repeat),
                              last_assistant_message="DISPUTED\nНет результата команды.")
            self.assertNotIn("decision", stop)
            self.assertIn("PostToolUse", stop["systemMessage"])
        status = review_status(trace.directory, digest(trace.root["session_id"]))
        self.assertEqual(status["completion"], "BLOCKED")
        self.assertTrue(status["busy"])
        trace.send("PostToolUse", tool_name="Bash", tool_use_id="first", tool_response={"exit_code": 0})
        self.assertEqual(trace.send("Stop"), stop)
        self.assertNotEqual(review_status(trace.directory, digest(trace.root["session_id"]))["completion"], "PASS")

    def test_desktop_refresh_uses_the_same_wait_instruction_as_stop(self):
        trace = self.trace
        request = dict(prompt="task", hook_run_id="request")
        trace.send("UserPromptSubmit", **request)
        call = dict(tool_name="Bash", tool_use_id="job", tool_input={"command": "make check"})
        trace.send("PreToolUse", **call)
        for event, fields in (("UserPromptSubmit", request), ("SessionStart", {"source": "compact"})):
            with self.subTest(event=event):
                message = trace.send(event, **fields)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("PostToolUse", message)
                self.assertNotIn("spawn_agent", message)
        trace.send("PostToolUse", **call, tool_response={"exit_code": 0})
        message = trace.send("SessionStart", source="compact")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("spawn_agent", message)

    def test_desktop_wait_does_not_request_review_until_the_original_post_arrives(self):
        trace = self.trace
        call = dict(tool_name="Bash", tool_use_id="build", tool_input={"command": "make check"})
        trace.send("PreToolUse", **call)
        wait = trace.send("Stop", hook_run_id="wait")
        self.assertEqual(wait["decision"], "block")
        self.assertIn("PostToolUse", wait["reason"])
        self.assertNotIn("spawn_agent", wait["reason"])
        trace.root["turn_id"] = "resume"
        prompt = f'<hook_prompt hook_run_id="stop:7:path">{wait["reason"]}</hook_prompt>'
        context = trace.send("UserPromptSubmit", prompt=prompt)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("PostToolUse", context)
        self.assertNotIn("spawn_agent", context)
        trace.send("PostToolUse", **call, tool_response={"exit_code": 0})
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **call, turn_id="turn-1", tool_response={"exit_code": 0})
        self.assertIn("spawn_agent", trace.send("Stop", hook_run_id="ready")["reason"])
        trace.complete_pair(INITIAL)
        self.assertIn(FINAL, trace.send("Stop", hook_run_id="next")["reason"])
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop", hook_run_id="done"), {})
        self.assertEqual(trace.send("Stop", hook_run_id="done"), {})

    def report_missing_command(self, name="old"):
        trace = self.trace
        call = dict(tool_name="Bash", tool_use_id=name, tool_input={"command": "make check"},
                    turn_id=trace.root["turn_id"])
        trace.send("PreToolUse", **call)
        stop = trace.send("Stop", last_assistant_message="DISPUTED\nНет результата команды.")
        self.assertIn("PostToolUse", stop["systemMessage"])
        self.assertEqual(trace.send("Stop"), stop)
        return call

    def test_unrelated_closure_cannot_release_an_unreported_command(self):
        trace = self.trace
        call = dict(tool_name="Bash", tool_use_id="job", tool_input={"command": "make check"},
                    turn_id=trace.root["turn_id"])
        trace.send("PreToolUse", **call)
        trace.send("PreToolUse", **dict(call, tool_input={"command": "make test"}))
        trace.assert_closed("Повтор события")
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="Проверь новую версию")
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **call, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_pending_post_cannot_consume_the_answer_to_a_later_question(self):
        trace = self.trace
        call = self.report_missing_command()
        trace.root["turn_id"] = "question"
        trace.send("UserPromptSubmit", prompt="Сколько осталось?")
        self.assertEqual(trace.send("Stop", last_assistant_message="Жду результат команды."), {})
        self.assertNotEqual(review_status(trace.directory, digest(trace.root["session_id"]))["completion"], "PASS")
        trace.send("PostToolUse", **call, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_question_with_read_after_missing_post_does_not_consume_a_review(self):
        trace = self.trace
        self.report_missing_command()
        trace.root["turn_id"] = "question"
        trace.send("UserPromptSubmit", prompt="Какие изменения в проекте?")
        lookup = dict(tool_name="functions.exec_command", tool_use_id="lookup")
        trace.send("PreToolUse", **lookup, tool_input={"cmd": "git diff --stat"})
        trace.send("PostToolUse", **lookup, tool_response="2 files changed")
        reply = dict(last_assistant_message="Изменены два файла.", hook_run_id="reply")
        self.assertEqual(trace.send("Stop", **reply), {})
        self.assertEqual(trace.send("Stop", **reply), {})
        status = review_status(trace.directory, digest(trace.root["session_id"]))
        self.assertEqual((status["stage"], status["reminders"]), ("question", 0))
        trace.send("PreToolUse", tool_name="apply_patch", tool_use_id="patch")
        trace.send("PostToolUse", tool_name="apply_patch", tool_use_id="patch")
        trace.assert_blocked()

    def test_desktop_new_request_can_finish_both_pairs_after_two_reported_missing_posts(self):
        trace = self.trace
        first = self.report_missing_command("first")
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="Ещё одна проверка")
        self.report_missing_command("second")
        trace.root["turn_id"] = "review"
        trace.send("UserPromptSubmit", prompt="Проверь новую версию")
        reused = trace.send("PreToolUse", **dict(first, turn_id="review"))
        self.assertEqual(reused["hookSpecificOutput"]["permissionDecision"], "deny")
        trace.complete_pair(INITIAL, identified=True)
        status = review_status(trace.directory, digest(trace.root["session_id"]))
        self.assertEqual((status["stage"], status["initial"], status["final"]), (FINAL, 2, 0))
        self.assertIn(FINAL, trace.send("Stop", hook_run_id="next-phase")["reason"])
        trace.complete_pair(FINAL, identified=True)
        self.assertEqual(trace.send("Stop", hook_run_id="complete"), {})
        self.assertEqual(trace.send("Stop", hook_run_id="complete"), {})
        self.assertEqual(review_status(trace.directory, digest(trace.root["session_id"]))["completion"], "PASS")

    def test_desktop_late_post_revokes_new_votes_and_tracks_the_original_process(self):
        trace = self.trace
        old = self.report_missing_command()
        trace.root["turn_id"] = "review"
        trace.send("UserPromptSubmit", prompt="Новая задача")
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop", hook_run_id="approved"), {})
        trace.send("PostToolUse", **old, tool_response={"session_id": 47})
        status = review_status(trace.directory, digest(trace.root["session_id"]))
        self.assertEqual((status["initial"], status["final"], status["busy"]), (0, 0, True))
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        self.assertNotEqual(trace.send("Stop", hook_run_id="approved"), {})
        poll = dict(tool_name="write_stdin", tool_use_id="poll", tool_input={"session_id": 47, "chars": ""})
        trace.send("PreToolUse", **poll)
        trace.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop", hook_run_id="fresh"), {})

    def test_desktop_reported_gap_cannot_release_an_unrelated_command_or_live_process(self):
        trace = self.trace
        self.report_missing_command()
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="Другая задача")
        call = dict(tool_name="Bash", tool_use_id="current", tool_input={"command": "make check"})
        trace.send("PreToolUse", **call)
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **call, tool_response={"session_id": 47})
        trace.send("Stop", last_assistant_message="DISPUTED\nПроцесс пока работает.")
        trace.root["turn_id"] = "later"
        trace.send("UserPromptSubmit", prompt="Продолжай")
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        self.assertTrue(review_status(trace.directory, digest(trace.root["session_id"]))["busy"])

    def test_lost_write_result_blocks_review_until_matching_post(self):
        trace = self.trace
        patch = dict(tool_name="apply_patch", tool_use_id="editing")
        trace.send("PreToolUse", **patch)
        trace.send("PostToolUse", **dict(patch, tool_use_id="unrelated"))
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        self.assertIn("PostToolUse", trace.send("Stop")["reason"])
        trace.send("PostToolUse", **patch)
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_delivery_id_keeps_an_unconfirmed_write_busy(self):
        trace = self.trace
        patch = dict(tool_name="apply_patch", hook_run_id="write")
        trace.send("PreToolUse", **patch)
        trace.send("PostToolUse", **dict(patch, hook_run_id="other"))
        trace.send("PostToolUse", tool_name="apply_patch", tool_use_id="write")
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **patch)
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_late_write_result_does_not_unlock_the_closed_request(self):
        trace = self.trace
        patch = dict(tool_name="apply_patch", tool_use_id="write")
        trace.send("PreToolUse", **patch)
        trace.assert_blocked()
        trace.assert_blocked()
        warning = trace.send("Stop")
        self.assertIn("systemMessage", warning)
        trace.send("PostToolUse", **patch)
        self.assertEqual(trace.send("Stop"), warning)
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="review")
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_unfinished_shell_blocks_approval_until_the_right_process_exits(self):
        trace = self.trace
        run = dict(tool_name="exec_command", tool_use_id="editing", tool_input={"cmd": "generate"})
        trace.send("PreToolUse", **run)
        trace.send("PostToolUse", **run, tool_response={"session_id": 47})
        for process in (48, 47):
            self.assertIn("заверш", trace.denied_launch(REVIEWER, INITIAL))
            poll = dict(tool_name="write_stdin", tool_use_id=str(process),
                        tool_input={"session_id": process, "chars": ""})
            trace.send("PreToolUse", **poll)
            trace.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_unnumbered_process_poll_and_named_poll_share_the_same_owner_check(self):
        for named_start, named_poll, interrupted, direct in product((False, True), repeat=4):
            scenario = f"{named_start}/{named_poll}/{interrupted}/{direct}"
            with self.subTest(scenario=scenario):
                trace = self.trace
                trace.root.update(session_id=scenario, turn_id="first")
                trace.send("UserPromptSubmit", prompt="generate")
                run = dict(tool_name="exec_command", tool_input={"cmd": "generate"})
                if named_start:
                    run["tool_use_id"] = "run"
                trace.send("PreToolUse", **run)
                trace.send("PostToolUse", **run, tool_response={"session_id": 47})
                if interrupted:
                    trace.send("Interrupt")
                    trace.root["turn_id"] = "next"
                    trace.send("UserPromptSubmit", prompt="finish")
                polls = []
                if not direct:
                    polls.extend(((48, False, {"exit_code": 0}), (47, True, {"exit_code": 0}),
                                  (47, False, {"status": "running"}), (47, False, {"session_id": 47})))
                polls.append((47, False, {"exit_code": 0}))
                for i, (process, other, result) in enumerate(polls):
                    self.assertIn("заверш", trace.denied_launch(REVIEWER, INITIAL))
                    poll = dict(tool_name="write_stdin", tool_input={"session_id": process, "chars": ""})
                    if other:
                        poll.update(agent_id="other", agent_type="worker")
                    if named_poll:
                        poll["tool_use_id"] = f"poll-{i}"
                    trace.send("PreToolUse", **poll)
                    trace.send("PostToolUse", **poll, tool_response=result)
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_only_a_redelivered_stop_repeats_a_resolved_reason(self):
        trace = self.trace
        patch = dict(tool_name="apply_patch", tool_use_id="w")
        trace.send("PreToolUse", **patch)
        previous = trace.send("Stop", hook_run_id="waiting")
        self.assertIn("PostToolUse", previous["reason"])
        trace.send("PostToolUse", **patch)
        self.assertEqual(trace.send("Stop", hook_run_id="waiting"), previous)
        key = digest(trace.root["session_id"])
        self.assertNotIn("PostToolUse", review_status(trace.directory, key)["reason"])
        fresh = trace.send("Stop", hook_run_id="resolved")
        self.assertIn("Текущий этап — [review]", fresh["reason"])
        self.assertNotIn("PostToolUse", fresh["reason"])
        self.assertEqual(review_status(trace.directory, key)["reminders"], 2)
        closed = trace.send("Stop", hook_run_id="budget")
        self.assertIn("Автоповторы остановлены", closed["systemMessage"])
        self.assertNotIn("PostToolUse", closed["systemMessage"])

    def test_interruption_preserves_the_call_owner_and_then_the_process(self):
        trace = self.trace
        run = dict(tool_name="exec_command", tool_use_id="generate", tool_input={"cmd": "generate"})
        trace.send("PreToolUse", **run)
        trace.send("Interrupt")
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="review")
        trace.send("PostToolUse", **run, tool_response={"exit_code": 0})
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **run, turn_id="turn-1", tool_response={"session_id": 47})
        trace.send("Interrupt")
        trace.root["turn_id"] = "last"
        trace.send("UserPromptSubmit", prompt="continue")
        trace.assert_blocked()
        duplicate = trace.send("PreToolUse", **run)
        self.assertEqual(duplicate.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
        for actor in (dict(agent_id="other", agent_type="worker"), {}):
            self.assertIn("заверш", trace.denied_launch(REVIEWER, INITIAL))
            poll = dict(tool_name="write_stdin", tool_use_id=actor.get("agent_id", "parent"),
                        tool_input={"session_id": 47, "chars": ""}, **actor)
            trace.send("PreToolUse", **poll)
            trace.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_interrupted_review_shell_can_still_report_its_exit(self):
        trace = self.trace
        trace.complete_pair(INITIAL)
        run = dict(tool_name="Bash", tool_use_id="status", turn_id="turn-1", tool_input={"command": "git status"})
        self.assertEqual(trace.send("PreToolUse", **run), {})
        trace.send("Interrupt")
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="inspect")
        trace.assert_blocked()
        trace.send("PostToolUse", **run, tool_response={"exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})
        trace.root["turn_id"] = "turn-1"
        trace.send("UserPromptSubmit", prompt="inspect again")
        trace.complete_pair(INITIAL)
        replay = trace.send("PreToolUse", **run)
        self.assertEqual(replay.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_running_result_never_claims_completion(self):
        trace = self.trace
        run = dict(tool_name="Bash", tool_use_id="job", tool_input={"command": "generate"})
        trace.send("PreToolUse", **run)
        trace.send("PostToolUse", **run, tool_response={"status": "running"})
        status = review_status(trace.directory, digest(trace.root["session_id"]))
        self.assertIn("PostToolUse", status["reason"])
        trace.assert_no_replacement(REVIEWER, INITIAL)
        self.assertNotEqual(trace.send("Stop"), {})
        for update in ({"stdout": "first"}, {"stdout": "second"}, {"session_id": True}, {"exit_code": False}):
            trace.send("PostToolUse", **run, tool_response=update)
            self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.send("PostToolUse", **run, tool_response={"status": "completed", "exit_code": 0})
        trace.complete_pair(INITIAL)
        trace.send("PostToolUse", **run, tool_response={"stdout": "first"})
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})
        trace.send("PostToolUse", **run, tool_response={"exit_code": 1})
        trace.assert_closed("Повтор события")

    def test_stdout_alone_completes_a_command_without_a_running_report(self):
        trace = self.trace
        run = dict(tool_name="Bash", tool_use_id="job", tool_input={"command": "generate"})
        trace.send("PreToolUse", **run)
        trace.send("PostToolUse", **run, tool_response={"stdout": "done"})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_worker_launch_and_start_reopen_a_completed_review(self):
        for event in ("PreToolUse", "PostToolUse", "SubagentStart"):
            with self.subTest(event=event):
                trace = self.trace
                trace.root["session_id"] = event
                trace.send("UserPromptSubmit", prompt="task")
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})
                worker = trace.new_agent("worker")
                if event == "SubagentStart":
                    trace.send(event, **worker)
                else:
                    trace.send(event, tool_name="spawn_agent", tool_input={"agent_type": "worker"})
                trace.assert_blocked()
                trace.assert_no_replacement(REVIEWER, INITIAL)
                if event != "SubagentStart":
                    trace.send("SubagentStart", **worker)
                trace.finish(**dict(worker, turn_id="other"))
                trace.finish(**dict(worker, agent_type="explorer"))
                trace.assert_no_replacement(ARCHITECT, INITIAL)
                trace.finish(**worker)
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_worker_authorization_waits_for_matching_launch_and_finish(self):
        trace = self.trace
        for role in ("worker", "explorer", "default"):
            for order in permutations(("start", "finish", "post")):
                with self.subTest(role=role, order=order):
                    trace.root["session_id"] = role + "-".join(order)
                    trace.send("UserPromptSubmit", prompt="inspect")
                    worker = trace.new_agent(role)
                    launch = dict(tool_name="spawn_agent", tool_use_id="w")
                    request = dict(launch, tool_input={"agent_type": role} if role != "default" else {})
                    self.assertEqual(trace.send("PreToolUse", **request), {})
                    trace.assert_blocked()
                    for step in order:
                        trace.assert_no_replacement(REVIEWER, INITIAL)
                        if step == "start":
                            trace.send("SubagentStart", **worker)
                        elif step == "finish":
                            trace.finish(**worker)
                        else:
                            trace.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
                    trace.complete_pair(INITIAL)
                    trace.complete_pair(FINAL)
                    self.assertEqual(trace.send("Stop"), {})

    def test_duplicate_worker_delivery_without_a_call_id_cannot_reserve_a_second_worker(self):
        trace = self.trace
        launch = dict(tool_name="spawn_agent", tool_input={"agent_type": "worker"}, hook_run_id="delivery")
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        duplicate = trace.send("PreToolUse", **launch)
        self.assertEqual(duplicate.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
        worker = trace.new_agent("worker")
        trace.send("SubagentStart", **worker)
        trace.finish(**worker)
        self.assertEqual(trace.send("Stop"), {})

    def test_worker_launch_is_consumed_once_even_on_failure(self):
        trace = self.trace
        launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        for timing in ("pending", "failed"):
            with self.subTest(timing=timing):
                if timing == "failed":
                    trace.send("PostToolUse", **launch, tool_response={"success": False})
                reply = trace.send("PreToolUse", **launch)
                self.assertEqual(reply.get("hookSpecificOutput", {}).get("permissionDecision"), "deny")
        self.assertEqual(trace.send("Stop"), {})
        self.assertEqual(trace.send("PreToolUse", **dict(launch, tool_use_id="retry")), {})
        trace.assert_blocked()

    def test_task_name_cannot_identify_the_worker_of_a_known_call(self):
        trace = self.trace
        launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        trace.send("PostToolUse", **launch, tool_response={"task_name": "/team/work"})
        worker = trace.new_agent("worker")
        trace.send("SubagentStart", **worker)
        trace.finish(**worker)
        self.assertIn("PostToolUse", trace.denied_launch(REVIEWER, INITIAL))
        trace.assert_blocked()

    def test_read_only_worker_does_not_require_a_review(self):
        trace = self.trace
        launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "explorer"})
        worker = trace.new_agent("explorer")
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        trace.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
        trace.send("SubagentStart", **worker)
        trace.assert_blocked()
        trace.finish(**worker)
        self.assertEqual(trace.send("Stop"), {})
        duplicate = trace.send("PreToolUse", **launch)
        self.assertEqual(duplicate["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_launch_receipt_without_arguments_preserves_the_reviewer(self):
        trace = self.trace
        launch = trace.pending_launch(REVIEWER, INITIAL, identified=True)
        child = trace.new_agent(REVIEWER)
        trace.send("SubagentStart", **child)
        trace.finish(**child)
        trace.send("PostToolUse", tool_name="spawn_agent", tool_use_id=launch["tool_use_id"],
                   tool_response={"agent_id": child["agent_id"]})
        other = trace.new_agent(ARCHITECT)
        trace.launch(other)
        trace.finish(**other)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_only_parent_can_cancel_a_named_worker_after_interruption(self):
        trace = self.trace
        launch = dict(tool_name="spawn_agent", tool_use_id="w", tool_input={"agent_type": "worker"})
        self.assertEqual(trace.send("PreToolUse", **launch), {})
        trace.send("Interrupt")
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="new task")
        trace.send("PostToolUse", **launch, tool_response={"status": "failed"})
        trace.assert_no_replacement(REVIEWER, INITIAL)
        trace.send("PostToolUse", **launch, turn_id="turn-1", tool_response='{"agent_id":"chosen"}')
        close = dict(tool_name="close_agent", tool_input={"id": "chosen"})
        trace.send("PostToolUse", **close, tool_response={"status": "closed"}, agent_id="other")
        trace.send("PostToolUse", **close, tool_response={"status": "closed", "agent_id": "other"})
        trace.send("PostToolUse", **close, tool_response={"status": "running"})
        trace.assert_no_replacement(ARCHITECT, INITIAL)
        trace.send("PostToolUse", **close, tool_response={"status": "closed"})
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def reserve_two_anonymous_workers(self):
        launch = dict(tool_name="spawn_agent", tool_input={"agent_type": "worker"})
        for _ in range(2):
            self.assertEqual(self.trace.send("PreToolUse", **launch), {})
        return launch

    def test_each_anonymous_worker_needs_its_own_start_and_end(self):
        trace = self.trace
        self.reserve_two_anonymous_workers()
        first, second = trace.new_agent("worker"), trace.new_agent("worker")
        for _ in range(2):
            trace.send("SubagentStart", **first)
        trace.finish(**first)
        trace.assert_no_replacement(REVIEWER, INITIAL)
        trace.send("SubagentStart", **second)
        trace.assert_no_replacement(REVIEWER, INITIAL)
        trace.finish(**second)
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_anonymous_worker_receipts_match_the_agent_in_any_order(self):
        trace = self.trace
        for order in permutations(product(("start", "receipt"), ("a", "b"))):
            with self.subTest(order=order):
                trace.root["session_id"] = str(order)
                trace.send("UserPromptSubmit", prompt="task")
                launch = self.reserve_two_anonymous_workers()
                workers = {name: trace.new_agent("worker") for name in ("a", "b")}
                for event, name in order:
                    worker = workers[name]
                    if event == "start":
                        trace.send("SubagentStart", **worker)
                    else:
                        trace.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
                trace.finish(**workers["a"])
                trace.assert_no_replacement(REVIEWER, INITIAL)
                trace.finish(**workers["b"])
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})

    def test_repeated_anonymous_receipt_keeps_the_other_launch_free(self):
        trace = self.trace
        launch = self.reserve_two_anonymous_workers()
        first, second = trace.new_agent("worker"), trace.new_agent("worker")
        receipt = {"agent_id": first["agent_id"]}
        for _ in range(2):
            trace.send("PostToolUse", **launch, tool_response=receipt)
        trace.send("SubagentStart", **first)
        trace.finish(**first)
        trace.assert_no_replacement(REVIEWER, INITIAL)
        trace.send("PostToolUse", **launch, tool_response={"agent_id": second["agent_id"]})
        trace.send("SubagentStart", **second)
        trace.finish(**second)
        trace.send("PostToolUse", **launch, tool_response=receipt)
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_anonymous_failure_releases_only_the_unassigned_launch(self):
        trace = self.trace
        launch = self.reserve_two_anonymous_workers()
        worker = trace.new_agent("worker")
        trace.send("SubagentStart", **worker)
        trace.send("PostToolUse", **launch, tool_response={"success": False})
        trace.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
        trace.assert_no_replacement(REVIEWER, INITIAL)
        trace.finish(**worker)
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_repeated_anonymous_failure_keeps_the_other_worker_pending(self):
        trace = self.trace
        for named in (True, False):
            with self.subTest(named=named):
                trace.root["session_id"] = str(named)
                trace.send("UserPromptSubmit", prompt="task")
                if named:
                    first = trace.pending_launch("worker", INITIAL)
                    trace.pending_launch("worker", INITIAL)
                else:
                    first = self.reserve_two_anonymous_workers()
                for _ in range(2):
                    trace.send("PostToolUse", **first, tool_response={"success": False})
                    trace.assert_blocked()
                worker = trace.new_agent("worker")
                trace.send("SubagentStart", **worker)
                trace.finish(**worker)
                self.assertEqual(trace.send("Stop"), {})

    def test_identified_failure_without_its_id_cannot_release_another_worker(self):
        for identity in ({"hook_run_id": "first"}, {"tool_use_id": "first"}):
            with self.subTest(identity=identity):
                trace = self.trace
                trace.root["session_id"] = str(identity)
                trace.send("UserPromptSubmit", prompt="two tasks")
                launch = dict(tool_name="spawn_agent", tool_input={"agent_type": "worker"})
                first = dict(launch, tool_use_id="first") if "tool_use_id" in identity else launch
                self.assertEqual(trace.send("PreToolUse", **first), {})
                self.assertEqual(trace.send("PreToolUse", **launch), {})
                refusal = dict(launch, tool_response={"success": False})
                trace.send("PostToolUse", **refusal, **identity)
                trace.send("PostToolUse", **refusal)
                trace.assert_blocked()
                trace.send("PostToolUse", **refusal, hook_run_id="other")
                self.assertEqual(trace.send("Stop"), {})

    def test_distinct_anonymous_failures_release_both_workers(self):
        trace = self.trace
        first = trace.pending_launch("worker", INITIAL)
        second = trace.pending_launch("worker", INITIAL)
        trace.send("PostToolUse", **second, tool_response={"success": False})
        trace.assert_blocked()
        trace.send("PostToolUse", **first, tool_response={"success": False})
        self.assertEqual(trace.send("Stop"), {})

    def test_late_anonymous_worker_receipt_preserves_approval(self):
        trace = self.trace
        for order in permutations(("start", "finish")):
            with self.subTest(order=order):
                trace.root["session_id"] = "-".join(order)
                trace.send("UserPromptSubmit", prompt="task")
                launch = trace.pending_launch("worker", INITIAL)
                worker = trace.new_agent("worker")
                for event in order:
                    if event == "start":
                        trace.send("SubagentStart", **worker)
                    else:
                        trace.finish(**worker)
                trace.complete_pair(INITIAL)
                trace.complete_pair(FINAL)
                self.assertEqual(trace.send("Stop"), {})
                key = digest(trace.root["session_id"])
                approved = review_status(trace.directory, key)
                self.assertEqual((approved["completion"], approved["initial"], approved["final"]), ("PASS", 2, 2))
                for _ in range(2):
                    trace.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
                    self.assertEqual(review_status(trace.directory, key), approved)

    def test_late_anonymous_failure_releases_work_for_the_next_request(self):
        trace = self.trace
        launch = trace.pending_launch("worker", INITIAL)
        trace.assert_blocked()
        trace.assert_blocked()
        warning = trace.send("Stop")
        self.assertIn("systemMessage", warning)
        trace.send("PostToolUse", **launch, tool_response={"success": False})
        self.assertEqual(trace.send("Stop"), warning)
        trace.root["turn_id"] = "next"
        trace.send("UserPromptSubmit", prompt="review")
        trace.complete_pair(INITIAL)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_duplicate_prompt_delivery_does_not_clear_a_recorded_edit(self):
        trace = self.trace
        delivery = dict(prompt="fix the issue", hook_run_id="submitted")
        trace.send("UserPromptSubmit", **delivery)
        trace.send("PostToolUse", tool_name="apply_patch")
        trace.send("UserPromptSubmit", **delivery)
        trace.assert_blocked()
        trace.complete_pair(INITIAL)
        trace.send("UserPromptSubmit", **delivery)
        trace.complete_pair(FINAL)
        self.assertEqual(trace.send("Stop"), {})

    def test_idle_budget_needs_a_matching_test_and_a_successful_edit(self):
        import subprocess
        trace = self.trace
        root = trace.directory / "fixture"
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        trace.root["cwd"] = str(root)
        export = "python3 -m unittest test_export"
        checks = f"CHANGES\nExport loses the last row\nreview-check: app.py | {export}"
        cases = ("failed", "unpaired", "compound", "unmodified", "unmarked", "stale",
                 "wrong-test", "wrong-file", "unrelated", "extra", "partial", "both", "control")
        for index, fault in enumerate(cases):
            with self.subTest(fault=fault):
                trace.root["session_id"] = fault
                trace.send("UserPromptSubmit", prompt="fix")
                source = root / ("logging.py" if fault in ("wrong-file", "unrelated") else "app.py")
                (root / "app.py").write_text("stale" if fault == "stale" else "before")
                (root / "logging.py").write_text("before")
                verdict = checks
                if fault == "unmarked":
                    verdict = "CHANGES"
                elif fault in ("partial", "both"):
                    verdict = checks.replace("app.py", "app.py, logging.py")
                trace.complete_pair(INITIAL, verdict)
                trace.assert_blocked()
                source.write_text("before")
                command = {
                    "unmarked": "python3 -m unittest",
                    "compound": export + "; true",
                    "wrong-test": "python3 -m unittest test_logging",
                    "unrelated": "python3 -m unittest test_logging",
                }.get(fault, export)
                for code in (1, 0):
                    call = dict(tool_name="Bash", tool_input={"command": command}, tool_use_id=f"{index}-{code}")
                    if fault != "unpaired":
                        trace.send("PreToolUse", **call)
                    trace.send("PostToolUse", **call, tool_response={"exit_code": code})
                    if code:
                        targets = [source, root / "logging.py"] if fault in ("partial", "both") else [source]
                        patch = "*** Begin Patch\n" + "".join(
                            f"*** Update File: {target.name}\n@@\n-before\n+after\n" for target in targets
                        ) + "*** End Patch"
                        change = dict(tool_name="apply_patch", tool_input={"command": patch}, tool_use_id=f"edit-{index}")
                        trace.send("PreToolUse", **change)
                        if fault == "unmodified":
                            (root / "log").write_text("extra output")
                        else:
                            source.write_text("after")
                        if fault in ("extra", "both"):
                            (root / "logging.py").write_text("after")
                        outcome = "failed" if fault == "failed" else "completed"
                        trace.send("PostToolUse", **change, tool_response={"status": outcome})
                status = review_status(trace.directory, digest(trace.root["session_id"]))
                self.assertEqual(status["reminders"], int(fault not in ("control", "both")))


class MissingEvidenceTests(unittest.TestCase):
    def test_loss_of_each_start_or_stop_keeps_approval_closed_in_both_modes(self):
        for use_gate in (False, True):
            for phase in INITIAL, FINAL:
                for missing in ("SubagentStart", "SubagentStop"):
                    for roles in ((REVIEWER,), (ARCHITECT,), (REVIEWER, ARCHITECT)):
                        with self.subTest(gate=use_gate, phase=phase, missing=missing, roles=roles):
                            self.replay(use_gate, phase, missing, roles)

    def replay(self, use_gate, phase, missing, roles):
        trace = test_hooks.GateHookTests() if use_gate else test_hooks.HookTests()
        trace.setUp()
        self.addCleanup(trace.doCleanups)
        if use_gate:
            trace.publish()
            trace.write("PostToolUse")
        if phase == FINAL:
            if use_gate:
                trace.pair()
            else:
                trace.complete_pair(INITIAL)
        for role in test_hooks.ROLES:
            trace.pending_launch(role, phase)
            agent = dict(agent_type=role, agent_id="active-" + role, turn_id="active-turn")
            for event in ("SubagentStart", "SubagentStop"):
                if event == missing and role in roles:
                    continue
                trace.send(event, **agent, last_assistant_message="PASS")
        key = digest(trace.event["session_id"] if use_gate else trace.root["session_id"])
        status = review_status(trace.directory, key)
        self.assertIn(missing, status["reason"])
        self.assertEqual(status["stage"], phase)
        self.assertEqual(status["initial" if phase == INITIAL else "final"], 2 - len(roles))
        for _ in range(2):
            self.assertEqual(trace.send("Stop", last_assistant_message="Both PASS")["decision"], "block")
        self.assertIn(missing, trace.send("Stop")["systemMessage"])
        self.assertEqual(review_status(trace.directory, key)["completion"], "BLOCKED")
