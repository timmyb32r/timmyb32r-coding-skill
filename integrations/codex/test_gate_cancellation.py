"""A close_agent receipt must not release a later turn of the same agent."""

from itertools import permutations, product
import unittest

import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER, ARCHITECT = test_hooks.ROLES
ASSIGNMENTS = (("worker", INITIAL), (REVIEWER, INITIAL), (REVIEWER, FINAL))


class CancellationTests(unittest.TestCase):
    def begin(self, phase):
        hooks = test_hooks.GateHookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        hooks.publish()
        hooks.write("PostToolUse")
        if phase == FINAL:
            hooks.pair()
        return hooks

    def status(self, hooks):
        return review_status(hooks.directory, digest(hooks.event["session_id"]))

    def assert_waiting_for_stop(self, hooks, role, phase):
        status = self.status(hooks)
        self.assertIn("SubagentStop", status["reason"])
        hooks.assert_no_replacement(REVIEWER, phase)
        if role == REVIEWER:
            self.assertEqual(status["roles"][REVIEWER], "CHECKING")
            hooks.denied(hooks.write())

    def test_confirmed_close_after_a_shell_read_keeps_the_other_vote(self):
        for phase, order in product((INITIAL, FINAL), permutations(("start", "launch", "read", "close"))):
            with self.subTest(phase=phase, order=order):
                hooks = test_hooks.HookTests()
                self.addCleanup(hooks.doCleanups)
                hooks.setUp()
                if phase == FINAL:
                    hooks.complete_pair(INITIAL)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                call = hooks.pending_launch(REVIEWER, phase, identified=True)
                child = hooks.new_agent(REVIEWER)
                for event in order:
                    if event == "start":
                        hooks.send("SubagentStart", **child)
                    elif event == "launch":
                        hooks.send("PostToolUse", **call, tool_response=child)
                    elif event == "read":
                        hooks.send("PostToolUse", **child, tool_name="Bash", tool_input={"command": "git diff"})
                    else:
                        hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": child["agent_id"]},
                                   tool_response={"status": "closed"})
                key = digest(hooks.root["session_id"])
                votes = "initial" if phase == INITIAL else "final"
                self.assertEqual(review_status(hooks.directory, key)[votes], 1)
                marker = hooks.retry(REVIEWER, phase)
                replacement = hooks.new_agent(REVIEWER)
                hooks.send("SubagentStart", **replacement)
                hooks.finish("PASS\n" + marker, **replacement)
                self.assertEqual(review_status(hooks.directory, key)[votes], 2)
                if phase == INITIAL:
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_only_a_valid_vote_can_restore_the_reminder_budget(self):
        for phase, early, cancelled in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, early=early, cancelled=cancelled):
                hooks = test_hooks.HookTests()
                self.addCleanup(hooks.doCleanups)
                hooks.setUp()
                if phase == FINAL:
                    hooks.complete_pair(INITIAL)
                hooks.pending_launch(REVIEWER, phase)
                child = hooks.new_agent(REVIEWER)
                hooks.assert_blocked()
                hooks.assert_blocked()
                state = "closed" if cancelled else "failed"
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": child["agent_id"]},
                           tool_response={"status": state})
                if early:
                    hooks.finish(**child)
                hooks.send("SubagentStart", **child)
                if not early:
                    hooks.finish(**child)
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                if cancelled:
                    self.assertEqual(status["roles"][REVIEWER], "CANCELLED")
                    self.assertEqual(status["reminders"], 2)
                    hooks.assert_closed("Автоповторы остановлены")
                else:
                    self.assertEqual(status["roles"][REVIEWER], "PASS")
                    self.assertEqual(status["reminders"], 0)
                    hooks.assert_blocked()

    def test_partial_close_receipt_cannot_recapture_resumed_work(self):
        for (role, phase), pre_id in product(ASSIGNMENTS, (True, False)):
            with self.subTest(role=role, phase=phase, pre_id=pre_id):
                hooks = self.begin(phase)
                child = hooks.start(role, phase, identified=True)
                close = dict(tool_name="close_agent", tool_input={"id": child["agent_id"]})
                named = dict(close, tool_use_id="c")
                request, partial = (named, close) if pre_id else (close, named)
                self.assertEqual(hooks.send("PreToolUse", **request), {})
                hooks.finish(child)
                resumed = dict(child, turn_id="second")
                hooks.send("SubagentStart", **resumed)
                hooks.send("PostToolUse", **partial, tool_response={"status": "closed"})
                hooks.assert_no_replacement(REVIEWER, phase)
                if role == REVIEWER:
                    self.assertEqual(self.status(hooks)["roles"][role], "CHECKING")
                hooks.send("PostToolUse", **request, tool_response={"status": "closed"})
                self.assert_waiting_for_stop(hooks, role, phase)
                hooks.finish(resumed)
                if role == "worker":
                    self.assertEqual(hooks.launch(REVIEWER), {})
                else:
                    hooks.retry_marker(REVIEWER, phase)

    def test_anonymous_and_identified_closes_cannot_overlap_for_one_target(self):
        for first_named in (False, True):
            with self.subTest(first_named=first_named):
                hooks = self.begin(INITIAL)
                child = hooks.start(REVIEWER, identified=True)
                close = dict(tool_name="close_agent", tool_input={"id": child["agent_id"]})
                named = dict(close, tool_use_id="c")
                first, other = (named, close) if first_named else (close, named)
                self.assertEqual(hooks.send("PreToolUse", **first), {})
                self.assertEqual(hooks.send("PreToolUse", **other).get("hookSpecificOutput", {}).get("permissionDecision"),
                                 "deny")
                hooks.send("PostToolUse", **first, tool_response={"status": "failed"})
                self.assertEqual(hooks.send("PreToolUse", **other), {})
                hooks.send("PostToolUse", **other, tool_response={"status": "closed"})
                hooks.retry_marker(REVIEWER, INITIAL)

    def ordinary_launch(self, role, phase):
        hooks = test_hooks.HookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        if phase == FINAL:
            hooks.complete_pair(INITIAL)
        launch = hooks.pending_launch(role, phase)
        child = hooks.new_agent(role)
        close = dict(tool_name="close_agent", tool_input={"id": child["agent_id"]}, tool_use_id="close")
        self.assertEqual(hooks.send("PreToolUse", **close), {})
        return hooks, launch, child, close

    def test_launch_receipt_identifies_the_closed_turn_even_for_an_anonymous_launch(self):
        for (role, phase), order in product(ASSIGNMENTS, permutations(("receipt", "start", "close"))):
            with self.subTest(role=role, phase=phase, order=order):
                hooks, launch, child, close = self.ordinary_launch(role, phase)
                resumed = dict(child, turn_id="second")
                started = False
                for event in order:
                    if event == "receipt":
                        hooks.send("PostToolUse", **launch, tool_response=child)
                    elif event == "start":
                        hooks.send("SubagentStart", **resumed)
                        started = True
                    else:
                        hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                    if started:
                        hooks.assert_no_replacement(REVIEWER, phase)
                hooks.send("SubagentStart", **child)
                hooks.assert_no_replacement(REVIEWER, phase)
                hooks.finish(**resumed)
                if role == "worker":
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                else:
                    hooks.complete_marked_pair(REVIEWER, phase)
                    if phase == INITIAL:
                        hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_cancelled_worker_with_a_late_origin_needs_no_stop_for_the_original_turn(self):
        for order in permutations(("start", "receipt", "close")):
            with self.subTest(order=order):
                hooks, launch, child, close = self.ordinary_launch("worker", INITIAL)
                for event in order:
                    if event == "receipt":
                        hooks.send("PostToolUse", **launch, tool_response=child)
                    elif event == "start":
                        hooks.send("SubagentStart", **child)
                    else:
                        hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_before_launch_receipt_covers_only_the_original_reviewer_turn(self):
        for phase, late_receipt in product((INITIAL, FINAL), (False, True)):
            with self.subTest(phase=phase, late_receipt=late_receipt):
                hooks = self.begin(phase)
                launch = hooks.pending_launch(REVIEWER, phase, identified=True)
                first = dict(agent_type=REVIEWER, agent_id="a", turn_id="first")
                resumed = dict(first, turn_id="second")
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": first["agent_id"]},
                           tool_response={"status": "closed"})
                if not late_receipt:
                    hooks.send("PostToolUse", **launch, tool_response=first)
                hooks.send("SubagentStart", **resumed)
                if late_receipt:
                    hooks.send("PostToolUse", **launch, tool_response=first)
                self.assert_waiting_for_stop(hooks, REVIEWER, phase)

                hooks.send("SubagentStart", **first)
                hooks.finish(first)
                self.assert_waiting_for_stop(hooks, REVIEWER, phase)
                hooks.finish(resumed)
                hooks.retry_marker(REVIEWER, phase)
                self.assertEqual(hooks.write(), {})

    def test_delayed_or_repeated_close_receipt_cannot_cancel_a_resumed_turn(self):
        for (role, phase), finished, late_receipt in product(ASSIGNMENTS, (False, True), (False, True)):
            with self.subTest(role=role, phase=phase, finished=finished, late_receipt=late_receipt):
                hooks = self.begin(phase)
                first = hooks.start(role, phase, identified=True)
                if finished:
                    hooks.finish(first)
                close = dict(tool_name="close_agent", tool_use_id="close", tool_input={"id": first["agent_id"]})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                receipt = dict(close, tool_response={"status": "closed"})
                if not late_receipt:
                    hooks.send("PostToolUse", **receipt)
                resumed = dict(first, turn_id="second")
                hooks.send("SubagentStart", **resumed)
                if late_receipt:
                    hooks.send("PostToolUse", **receipt)
                self.assert_waiting_for_stop(hooks, role, phase)
                hooks.send("PostToolUse", **receipt)
                self.assert_waiting_for_stop(hooks, role, phase)

                hooks.finish(resumed)
                if role == "worker":
                    self.assertEqual(hooks.launch(REVIEWER), {})
                elif not finished:
                    hooks.retry_marker(REVIEWER, phase)
                else:
                    hooks.finish(hooks.start(ARCHITECT, phase))
                    if phase == INITIAL:
                        hooks.pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_only_distinct_call_ids_allow_overlapping_closes_of_one_agent(self):
        for (role, phase), identified in product(ASSIGNMENTS, (False, True)):
            with self.subTest(role=role, phase=phase, identified=identified):
                hooks = self.begin(phase)
                child = hooks.start(role, phase, identified=True)
                close = dict(tool_name="close_agent", tool_input={"id": child["agent_id"]})
                first = dict(close, tool_use_id="first") if identified else close
                second = dict(close, tool_use_id="second") if identified else close
                self.assertEqual(hooks.send("PreToolUse", **first, hook_run_id="pre-1"), {})
                overlap = hooks.send("PreToolUse", **second, hook_run_id="pre-2")
                if identified:
                    self.assertEqual(overlap, {})
                else:
                    hooks.denied(overlap)
                hooks.send("PostToolUse", **first, hook_run_id="post-1", tool_response={"status": "failed"})
                if not identified:
                    self.assertEqual(hooks.send("PreToolUse", **second, hook_run_id="pre-2"), {})
                hooks.send("PostToolUse", **second, hook_run_id="progress", tool_response={"status": "pending"})
                if not identified:
                    hooks.denied(hooks.send("PreToolUse", **close, hook_run_id="pre-3"))

                resumed = dict(child, turn_id="second")
                hooks.send("SubagentStart", **resumed)
                hooks.send("PostToolUse", **second, hook_run_id="post-2", tool_response={"status": "closed"})
                self.assert_waiting_for_stop(hooks, role, phase)
                hooks.finish(resumed)
                if role == "worker":
                    self.assertEqual(hooks.launch(REVIEWER), {})
                else:
                    hooks.retry_marker(REVIEWER, phase)

    def test_replaying_a_close_without_ids_cannot_release_a_resumed_turn(self):
        call = {"tool_use_id": "close"}
        delivery = {"hook_run_id": "post-close"}
        replays = (({}, {}), (call, {}), (delivery, {}), (call, call), (delivery, delivery))
        cases = product(ASSIGNMENTS, replays, ("SubagentStop", "close_agent"))
        for (role, phase), (first_ids, replay_ids), release in cases:
            with self.subTest(role=role, phase=phase, original=first_ids, replay=replay_ids, release=release):
                hooks = self.begin(phase)
                first = hooks.start(role, phase, identified=True)
                receipt = dict(tool_name="close_agent", tool_input={"id": first["agent_id"]},
                               tool_response={"status": "closed"})
                hooks.send("PostToolUse", **receipt, **first_ids)
                if role == "worker":
                    self.assertFalse(self.status(hooks)["reason"])
                else:
                    self.assertEqual(self.status(hooks)["roles"][REVIEWER], "CANCELLED")
                resumed = dict(first, turn_id="second")
                hooks.send("SubagentStart", **resumed)
                if replay_ids:
                    stop = hooks.send("Stop")
                    self.assertEqual(stop.get("decision"), "block")
                    hooks.event["turn_id"] = "next"
                    hooks.send("UserPromptSubmit", prompt=stop["reason"])
                self.assert_waiting_for_stop(hooks, role, phase)
                hooks.send("PostToolUse", **receipt, **replay_ids)
                self.assert_waiting_for_stop(hooks, role, phase)

                if release == "SubagentStop":
                    hooks.finish(resumed)
                else:
                    hooks.send("PostToolUse", **receipt, tool_use_id="new-close")
                if role == "worker":
                    self.assertEqual(hooks.launch(REVIEWER), {})
                else:
                    hooks.retry_marker(REVIEWER, phase)

    def resume_while_closing(self, phase, *, finished=False):
        hooks = self.begin(phase)
        hooks.finish(hooks.start(ARCHITECT, phase))
        first = hooks.start(REVIEWER, phase, identified=True)
        if finished:
            hooks.finish(first)
        close = dict(tool_name="close_agent", tool_input={"id": first["agent_id"]}, tool_use_id="close")
        self.assertEqual(hooks.send("PreToolUse", **close), {})
        resumed = dict(first, turn_id="second")
        hooks.send("SubagentStart", **resumed)
        return hooks, close, resumed

    def test_late_progress_cannot_reopen_a_failed_close(self):
        hooks, close, resumed = self.resume_while_closing(INITIAL)
        hooks.send("PostToolUse", **close, tool_response={"status": "failed"})
        hooks.send("PostToolUse", **close, tool_response={"status": "running"})
        hooks.finish(resumed)
        hooks.pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_pending_close_of_an_active_turn_withholds_the_resumed_vote_until_failure(self):
        for phase in (INITIAL, FINAL):
            with self.subTest(phase=phase):
                hooks, close, resumed = self.resume_while_closing(phase)
                hooks.finish(resumed)
                self.assertEqual(self.status(hooks)["stage"], phase)
                hooks.assert_no_replacement(REVIEWER, phase)
                if phase == INITIAL:
                    hooks.denied(hooks.launch(ARCHITECT, FINAL))
                self.assertEqual(hooks.send("Stop").get("decision"), "block")
                hooks.send("PostToolUse", **close, tool_response={"status": "failed"})
                if phase == INITIAL:
                    hooks.pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_requested_after_the_first_vote_does_not_hold_the_resumed_vote(self):
        for phase in (INITIAL, FINAL):
            with self.subTest(phase=phase):
                hooks, close, resumed = self.resume_while_closing(phase, finished=True)
                hooks.finish(resumed)
                if phase == INITIAL:
                    hooks.pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})
                hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_of_an_active_turn_requires_replacement_in_either_delivery_order(self):
        for phase, close_first in product((INITIAL, FINAL), (False, True)):
            with self.subTest(phase=phase, close_first=close_first):
                hooks, close, resumed = self.resume_while_closing(phase)
                receipt = dict(close, tool_response={"status": "closed"})
                if close_first:
                    hooks.send("PostToolUse", **receipt)
                    self.assert_waiting_for_stop(hooks, REVIEWER, phase)
                hooks.finish(resumed)
                if not close_first:
                    hooks.send("PostToolUse", **receipt)
                self.assertEqual(hooks.send("Stop").get("decision"), "block")
                self.replace_reviewer(hooks, phase)
                if phase == INITIAL:
                    self.replace_reviewer(hooks, FINAL)
                    hooks.finish(hooks.start(ARCHITECT, FINAL))
                self.assertEqual(hooks.send("Stop"), {})

    def replace_reviewer(self, hooks, phase):
        marker = hooks.retry(REVIEWER, phase)
        child = dict(agent_type=REVIEWER, agent_id="replacement-" + phase, turn_id="child")
        hooks.send("SubagentStart", **child)
        hooks.finish(child, "PASS\n" + marker)

    def test_close_cannot_target_a_launch_authorized_after_the_request(self):
        for role in (REVIEWER, "worker"):
            with self.subTest(role=role):
                hooks = test_hooks.HookTests()
                self.addCleanup(hooks.doCleanups)
                hooks.setUp()
                child = hooks.new_agent(role)
                close = dict(tool_name="close_agent", tool_use_id="c", tool_input={"id": child["agent_id"]})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                launch = hooks.pending_launch(role, INITIAL, identified=True)
                hooks.send("PostToolUse", **launch, tool_response=child)
                hooks.send("SubagentStart", **child)
                hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                hooks.finish(**child)
                if role == REVIEWER:
                    peer = hooks.new_agent(ARCHITECT)
                    hooks.launch(peer)
                    hooks.finish(**peer)
                else:
                    hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_interruption_preserves_only_the_identified_close_of_the_original_turn(self):
        for role in (REVIEWER, "worker"):
            with self.subTest(role=role):
                hooks = test_hooks.HookTests()
                self.addCleanup(hooks.doCleanups)
                hooks.setUp()
                child = hooks.new_agent(role)
                launch = hooks.pending_launch(role, INITIAL, identified=True)
                hooks.send("PostToolUse", **launch, tool_response=child)
                hooks.send("SubagentStart", **child)
                close = dict(tool_name="close_agent", tool_use_id="c", tool_input={"id": child["agent_id"]})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                parent = hooks.root["turn_id"]
                hooks.send("Interrupt")
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="another task")
                receipt = dict(close, tool_response={"status": "closed"})
                hooks.send("PostToolUse", **receipt, turn_id="foreign")
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                hooks.send("PostToolUse", **receipt, turn_id=parent)
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertFalse(status["reason"])
                for phase in (INITIAL, FINAL):
                    if role == REVIEWER:
                        hooks.complete_marked_pair(REVIEWER, phase)
                    else:
                        hooks.complete_pair(phase)
                self.assertEqual(hooks.send("Stop"), {})
