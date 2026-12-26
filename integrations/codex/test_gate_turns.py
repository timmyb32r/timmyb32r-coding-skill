"""Votes follow confirmed turn order, independent of delivery order."""

from itertools import permutations, product
import unittest

import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER, ARCHITECT = test_hooks.ROLES


class ReviewTurnTests(unittest.TestCase):
    def begin(self, phase):
        hooks = test_hooks.HookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        if phase == FINAL:
            hooks.complete_pair(INITIAL)
        peer = hooks.new_agent(ARCHITECT)
        hooks.launch(peer, phase)
        hooks.finish(**peer)
        return hooks

    def status(self, hooks):
        return review_status(hooks.directory, digest(hooks.root["session_id"]))

    def assert_votes(self, hooks, initial, final, completion):
        status = self.status(hooks)
        self.assertEqual((status["initial"], status["final"], status["completion"]), (initial, final, completion))

    def test_unmarked_stop_identifies_a_new_turn_even_before_the_marked_vote(self):
        cases = [(order, "PASS") for order in permutations(("receipt", "start", "marked", "unmarked"))]
        # Until the marker identifies the reviewer, a stop proves only the turn.
        for reply in ("CHANGES", "DISPUTED", "invalid"):
            cases.append((("receipt", "start", "unmarked", "marked"), reply))
        for phase, (order, reply) in product((INITIAL, FINAL), cases):
            with self.subTest(phase=phase, order=order, reply=reply):
                hooks = self.begin(phase)
                hooks.failed_launch(REVIEWER, phase)
                marker = hooks.retry_marker(REVIEWER, phase)
                launch = hooks.pending_launch(REVIEWER, phase, identified=True, marker=marker)
                first = hooks.new_agent(REVIEWER)
                second = dict(first, turn_id="second")
                for step in order:
                    if step == "receipt":
                        hooks.send("PostToolUse", **launch, tool_response=first)
                    elif step == "start":
                        hooks.send("SubagentStart", **first)
                    elif step == "marked":
                        hooks.finish("PASS\n" + marker, **first)
                    else:
                        hooks.finish(reply, **second)
                votes = (1, 0) if phase == INITIAL else (2, 1)
                self.assert_votes(hooks, *votes, "WAITING")
                hooks.assert_blocked()
                hooks.send("SubagentStart", **second)
                self.assert_votes(hooks, *votes, "WAITING")
                hooks.finish("PASS\n" + marker, **second)
                if phase == INITIAL:
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assert_votes(hooks, 2, 2, "READY")
                self.assertEqual(hooks.send("Stop"), {})

    def test_unmarked_stop_from_another_agent_cannot_claim_the_retry(self):
        for reply in ("PASS", "CHANGES", "DISPUTED", "invalid"):
            with self.subTest(reply=reply):
                hooks = self.begin(FINAL)
                hooks.failed_launch(REVIEWER, FINAL)
                reviewer = hooks.new_agent(REVIEWER)
                marker = hooks.retry(REVIEWER, FINAL, origin=reviewer)
                hooks.send("SubagentStart", **reviewer)
                hooks.finish(reply, **hooks.new_agent(REVIEWER))
                self.assert_votes(hooks, 2, 1, "WAITING")
                hooks.finish("PASS\n" + marker, **reviewer)
                self.assert_votes(hooks, 2, 2, "READY")
                self.assertEqual(hooks.send("Stop"), {})

    def assign_reviewer(self, phase):
        hooks = self.begin(phase)
        launch = hooks.pending_launch(REVIEWER, phase, identified=True)
        first = hooks.new_agent(REVIEWER)
        hooks.send("PostToolUse", **launch, tool_response=first)
        return hooks, first

    def test_progress_message_identifies_a_new_turn_before_start(self):
        for phase, event in product((INITIAL, FINAL), ("PreToolUse", "PostToolUse")):
            with self.subTest(phase=phase, event=event):
                hooks, first = self.assign_reviewer(phase)
                hooks.send("SubagentStart", **first)
                hooks.finish(**first)
                if phase == INITIAL:
                    hooks.complete_pair(FINAL)
                self.assert_votes(hooks, 2, 2, "READY")
                for sender in (first, dict(first, turn_id=None)):
                    self.assertEqual(hooks.send(event, **sender, tool_name="send_message"), {})
                    self.assert_votes(hooks, 2, 2, "READY")

                second = dict(first, turn_id="second")
                self.assertEqual(hooks.send(event, **second, tool_name="send_message"), {})
                hooks.assert_blocked()
                votes = (1, 0) if phase == INITIAL else (2, 1)
                self.assert_votes(hooks, *votes, "WAITING")
                hooks.send("SubagentStart", **second)
                self.assert_votes(hooks, *votes, "WAITING")
                hooks.finish(**second)
                if phase == INITIAL:
                    self.assert_votes(hooks, 2, 0, "WAITING")
                    hooks.assert_blocked()
                    hooks.complete_pair(FINAL)
                self.assert_votes(hooks, 2, 2, "READY")
                self.assertEqual(hooks.send("Stop"), {})

    def approve_second_turn(self, phase, *, read=True):
        hooks, first = self.assign_reviewer(phase)
        second = dict(first, turn_id="second")
        if read:
            hooks.send("PostToolUse", **first, tool_name="read_file")
        hooks.send("SubagentStart", **second)
        hooks.finish(**second)
        if phase == INITIAL:
            hooks.complete_pair(FINAL)
        self.assert_votes(hooks, 2, 2, "READY")
        return hooks, first

    def test_late_pass_from_the_first_turn_preserves_both_pairs(self):
        self.assert_late_reply_preserves_both_pairs("PASS")

    def test_late_invalid_reply_from_the_first_turn_preserves_both_pairs(self):
        self.assert_late_reply_preserves_both_pairs("неясно")

    def assert_late_reply_preserves_both_pairs(self, reply):
        orders = permutations(("start", "reply"))
        for phase, read, order, approved in product((INITIAL, FINAL), (False, True), orders, (False, True)):
            with self.subTest(phase=phase, read=read, order=order, approved=approved):
                hooks, first = self.approve_second_turn(phase, read=read)
                if approved:
                    self.assertEqual(hooks.send("Stop"), {})
                for step in order:
                    if step == "start":
                        hooks.send("SubagentStart", **first)
                    else:
                        hooks.finish(reply, **first)
                    self.assert_votes(hooks, 2, 2, "PASS" if approved else "READY")
                self.assertEqual(hooks.send("Stop"), {})

    def test_invalid_reply_on_the_current_turn_revokes_dependent_approvals(self):
        hooks, first = self.approve_second_turn(INITIAL)
        second = dict(first, turn_id="second")
        hooks.finish("неясно", **second)
        self.assert_votes(hooks, 1, 0, "WAITING")
        hooks.assert_blocked()
        hooks.finish("PASS\nChecked again", **second)
        self.assert_votes(hooks, 2, 0, "WAITING")
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_new_delivery_can_revoke_and_restore_a_vote_with_the_same_text(self):
        for phase in (INITIAL, FINAL):
            with self.subTest(phase=phase):
                hooks = self.begin(phase)
                reviewer = hooks.new_agent(REVIEWER)
                hooks.launch(reviewer, phase)
                hooks.finish("неясно", **reviewer, hook_run_id="first")
                hooks.finish("PASS", **reviewer, hook_run_id="second")
                if phase == INITIAL:
                    hooks.complete_pair(FINAL)
                hooks.finish("неясно", **reviewer, hook_run_id="first")
                self.assert_votes(hooks, 2, 2, "READY")

                hooks.finish("неясно", **reviewer, hook_run_id="third")
                votes = (1, 0) if phase == INITIAL else (2, 1)
                self.assert_votes(hooks, *votes, "WAITING")
                hooks.finish("PASS", **reviewer, hook_run_id="second")
                self.assert_votes(hooks, *votes, "WAITING")
                hooks.assert_blocked()

                hooks.finish("PASS", **reviewer, hook_run_id="fourth")
                if phase == INITIAL:
                    self.assert_votes(hooks, 2, 0, "WAITING")
                    hooks.complete_pair(FINAL)
                self.assert_votes(hooks, 2, 2, "READY")
                self.assertEqual(hooks.send("Stop"), {})

    def test_unidentified_duplicate_pass_cannot_restore_a_revoked_vote(self):
        for original, early in product(({}, {"hook_run_id": "first"}), (False, True)):
            with self.subTest(original=original, early=early):
                hooks = self.begin(FINAL)
                reviewer = hooks.new_agent(REVIEWER)
                if early:
                    call = hooks.pending_launch(REVIEWER, FINAL, identified=True)
                    hooks.send("PostToolUse", **call, tool_response=reviewer)
                else:
                    hooks.launch(reviewer, FINAL)
                hooks.finish("PASS", **reviewer, **original)
                if early:
                    hooks.send("SubagentStart", **reviewer)
                self.assert_votes(hooks, 2, 2, "READY")
                hooks.finish("неясно", **reviewer)
                hooks.finish("PASS", **reviewer)
                self.assert_votes(hooks, 2, 1, "WAITING")
                hooks.assert_blocked()
                hooks.finish("PASS", **reviewer, hook_run_id="corrected")
                self.assertEqual(hooks.send("Stop"), {})

    def test_late_objection_from_the_first_turn_still_revokes_approval(self):
        for phase, verdict, start_first in product((INITIAL, FINAL), ("CHANGES", "DISPUTED"), (False, True)):
            with self.subTest(phase=phase, verdict=verdict, start_first=start_first):
                hooks, first = self.approve_second_turn(phase)
                if start_first:
                    hooks.send("SubagentStart", **first)
                hooks.finish(verdict, **first)
                if not start_first:
                    self.assertEqual(self.status(hooks)["completion"], "WAITING")
                    hooks.send("SubagentStart", **first)
                if verdict == "CHANGES":
                    self.assert_votes(hooks, 0, 0, "WAITING")
                    hooks.assert_blocked()
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})
                else:
                    self.assertEqual(self.status(hooks)["completion"], "DISPUTED")
                    self.assertIn("systemMessage", hooks.send("Stop"))
