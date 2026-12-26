"""Assignment evidence must survive reordered Codex hook deliveries."""

from itertools import permutations, product
import unittest
from unittest.mock import patch

import test_gate_mcp
import test_gate_session
import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER, ARCHITECT = test_hooks.ROLES


class AssignmentTests(unittest.TestCase):
    def begin(self, phase):
        hooks = test_hooks.HookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        if phase == FINAL:
            hooks.complete_pair(INITIAL)
        return hooks

    def votes(self, hooks, phase):
        status = review_status(hooks.directory, digest(hooks.root["session_id"]))
        return status["initial" if phase == INITIAL else "final"]

    def test_two_agents_claiming_one_anonymous_launch_close_the_request_in_either_order(self):
        for phase, pass_first, peer_first, early in product((INITIAL, FINAL), (False, True), (False, True), (False, True)):
            with self.subTest(phase=phase, pass_first=pass_first, peer_first=peer_first, early=early):
                hooks = self.begin(phase)
                reviewer, peer = hooks.launch_pair(phase)
                rival = hooks.new_agent(REVIEWER)
                if pass_first:
                    hooks.finish(**reviewer)
                    self.assertEqual(self.votes(hooks, phase), 1)
                if peer_first:
                    hooks.finish(**peer)
                    self.assertEqual(self.votes(hooks, phase), 2 if pass_first else 1)
                if early:
                    hooks.finish("CHANGES", **rival)
                    self.assertEqual(self.votes(hooks, phase), int(pass_first) + int(peer_first))
                hooks.send("SubagentStart", **rival)
                if not pass_first:
                    hooks.finish(**reviewer)
                if not early:
                    hooks.finish("CHANGES", **rival)
                if not peer_first:
                    hooks.finish(**peer)
                hooks.assert_closed("Несколько агентов")

    def test_first_read_during_a_pair_preserves_a_competing_verdict_until_start(self):
        for phase in (INITIAL, FINAL):
            with self.subTest(phase=phase):
                hooks = self.begin(phase)
                reviewer, peer = hooks.launch_pair(phase)
                hooks.finish(**reviewer)
                rival = hooks.new_agent(REVIEWER)
                hooks.send("PostToolUse", **rival, tool_name="read_file")
                hooks.finish("CHANGES", **rival)
                hooks.finish(**peer)
                self.assertEqual(self.votes(hooks, phase), 2)
                hooks.send("SubagentStart", **rival)
                hooks.assert_closed("Несколько агентов")

    def test_anonymous_assignment_checks_the_agent_when_the_launch_replies(self):
        for phase, timing, same in product((INITIAL, FINAL), ("before_start", "after_vote", "after_stop"),
                                           (False, True)):
            with self.subTest(phase=phase, timing=timing, same=same):
                hooks = self.begin(phase)
                launch = hooks.pending_launch(REVIEWER, phase)
                child = hooks.new_agent(REVIEWER)
                actual = child if same else hooks.new_agent(REVIEWER)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                if timing == "before_start":
                    hooks.send("PostToolUse", **launch, tool_response=actual)
                hooks.send("SubagentStart", **child)
                hooks.finish(**child)
                if timing == "after_stop":
                    if phase == INITIAL:
                        hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})
                if timing != "before_start":
                    hooks.send("PostToolUse", **launch, tool_response=actual)
                if not same:
                    hooks.assert_closed("Ревью не подтверждено")
                else:
                    if phase == INITIAL and timing != "after_stop":
                        hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_anonymous_failure_matches_only_the_original_parent_and_arguments(self):
        for phase in (INITIAL, FINAL):
            with self.subTest(phase=phase):
                hooks = self.begin(phase)
                launch = hooks.pending_launch(REVIEWER, phase)
                old = hooks.root["turn_id"]
                reason = hooks.send("Stop")["reason"]
                hooks.root["turn_id"] = "resume"
                hooks.send("UserPromptSubmit", prompt=reason)
                failed = dict(launch, tool_response={"status": "failed"})
                hooks.send("PostToolUse", **failed)
                hooks.send("PostToolUse", **dict(failed, tool_input=dict(launch["tool_input"], task_name="other")),
                           turn_id=old)
                hooks.assert_no_replacement(REVIEWER, phase)
                hooks.send("PostToolUse", **failed, turn_id=old)
                retry = hooks.pending_launch(REVIEWER, phase, marker=hooks.retry_marker(REVIEWER, phase))
                hooks.send("PostToolUse", **failed, turn_id=old, hook_run_id="duplicate")
                hooks.assert_no_replacement(REVIEWER, phase)
                hooks.send("PostToolUse", **retry, tool_response={"status": "failed"})
                hooks.assert_closed("Повтор")

    def test_anonymous_agent_identity_settles_a_close_before_start(self):
        for first in ("response", "close"):
            with self.subTest(first=first):
                hooks = self.begin(FINAL)
                launch = hooks.pending_launch(REVIEWER, FINAL)
                response = dict(launch, tool_response=hooks.new_agent(REVIEWER))
                if first == "response":
                    hooks.send("PostToolUse", **response)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": response["tool_response"]["agent_id"]},
                           tool_response={"status": "closed"})
                if first == "close":
                    hooks.assert_no_replacement(REVIEWER, FINAL)
                    hooks.send("PostToolUse", **response)
                hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_ambiguous_reply_cannot_settle_identical_anonymous_assignments(self):
        for reset, failed in product(("edit", "request"), (False, True)):
            with self.subTest(reset=reset, failed=failed):
                hooks = self.begin(INITIAL)
                first = hooks.pending_launch(REVIEWER, INITIAL)
                child = hooks.new_agent(REVIEWER)
                hooks.send("SubagentStart", **child)
                hooks.finish(**child)
                if reset == "edit":
                    hooks.send("PostToolUse", tool_name="apply_patch")
                else:
                    hooks.send("UserPromptSubmit", prompt="another request")
                self.assertEqual(hooks.send("PreToolUse", **first), {})
                response = {"status": "failed"} if failed else hooks.new_agent(REVIEWER)
                hooks.send("PostToolUse", **first, tool_response=response)
                hooks.assert_closed("task_name")

    def test_receipt_for_a_marked_launch_still_allows_proven_obsolete_starts(self):
        for early, match in product((False, True), repeat=2):
            with self.subTest(early=early, match=match):
                hooks = self.begin(INITIAL)
                hooks.failed_launch(REVIEWER, INITIAL)
                old = hooks.complete_marked_pair(REVIEWER, INITIAL)
                hooks.send("PostToolUse", tool_name="apply_patch")
                hooks.complete_marked_pair(REVIEWER, INITIAL)
                marker = hooks.retry_marker(REVIEWER, FINAL)
                launch = hooks.pending_launch(REVIEWER, FINAL, marker=marker)
                active, stale = hooks.new_agent(REVIEWER), hooks.new_agent(REVIEWER)
                actual = active if match else stale
                if early:
                    hooks.send("PostToolUse", **launch, tool_response=actual)
                hooks.send("SubagentStart", **stale)
                hooks.send("SubagentStart", **active)
                hooks.finish("PASS\n" + old, **stale)
                hooks.finish("PASS\n" + marker, **active)
                if not early:
                    hooks.send("PostToolUse", **launch, tool_response=actual)
                if match:
                    hooks.launch_architect()
                    self.assertEqual(hooks.send("Stop"), {})
                else:
                    hooks.assert_closed("Ревью не подтверждено")

    def test_fresh_final_vote_clears_the_reason_for_a_blocked_stop(self):
        hooks = self.begin(FINAL)
        reviewer, _ = hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})
        resumed = dict(reviewer, turn_id="resumed")
        hooks.send("SubagentStart", **resumed)
        self.assertIn("SubagentStop", hooks.send("Stop")["reason"])
        key = digest(hooks.root["session_id"])
        self.assertIn("SubagentStop", review_status(hooks.directory, key)["reason"])
        hooks.finish(**resumed)
        for completion in ("READY", "PASS"):
            with self.subTest(completion=completion):
                if completion == "PASS":
                    self.assertEqual(hooks.send("Stop"), {})
                status = review_status(hooks.directory, key)
                self.assertEqual(status["completion"], completion)
                self.assertEqual(status["reason"], "")

    def test_unassigned_reader_start_revokes_only_the_current_request(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                hooks = self.begin(FINAL)
                hooks.complete_pair(FINAL, identified=identified)
                self.assertEqual(hooks.send("Stop"), {})
                reader = hooks.new_agent(REVIEWER)
                hooks.send("PostToolUse", **reader, tool_name="read_file")
                self.assertEqual(hooks.send("Stop"), {})
                hooks.send("SubagentStart", **reader)
                self.assertNotEqual(hooks.send("Stop"), {})

                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="another request")
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                hooks.send("PostToolUse", **reader, tool_name="read_file")
                hooks.send("SubagentStart", **reader)
                self.assertEqual(hooks.send("Stop"), {})

    def test_only_a_reader_first_seen_after_launch_can_vote(self):
        for phase, event in product((INITIAL, FINAL), ("PreToolUse", "PostToolUse")):
            with self.subTest(phase=phase, event=event):
                hooks = self.begin(phase)
                old = hooks.new_agent(REVIEWER)
                hooks.send(event, **old, tool_name="read_file")
                hooks.pending_launch(REVIEWER, phase)
                hooks.send("SubagentStart", **old)
                hooks.finish(**old)
                self.assertEqual(self.votes(hooks, phase), 0)

                current = hooks.new_agent(REVIEWER)
                hooks.send(event, **current, tool_name="read_file")
                hooks.send("SubagentStart", **current)
                hooks.finish(**current)
                self.assertEqual(self.votes(hooks, phase), 1)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                if phase == INITIAL:
                    hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_read_and_start_do_not_establish_turn_order(self):
        for phase, read_first, late_start in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, read_first=read_first, late_start=late_start):
                hooks = self.begin(phase)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                hooks.pending_launch(REVIEWER, phase)
                first = hooks.new_agent(REVIEWER)
                second = dict(first, turn_id="second")
                if read_first:
                    hooks.send("PostToolUse", **first, tool_name="read_file")
                hooks.send("SubagentStart", **second)
                if not read_first:
                    hooks.send("PostToolUse", **first, tool_name="read_file")
                if not late_start:
                    hooks.send("SubagentStart", **first)
                hooks.finish(**first)
                self.assertEqual(self.votes(hooks, phase), 1)
                hooks.assert_blocked()
                if late_start:
                    hooks.send("SubagentStart", **first)
                hooks.finish(**second)
                self.assertEqual(self.votes(hooks, phase), 1)
                hooks.assert_blocked()

    def test_resumed_vote_invalidates_dependent_approvals_even_when_delivered_before_start(self):
        for phase, early in product((INITIAL, FINAL), (False, True)):
            with self.subTest(phase=phase, early=early):
                hooks = self.begin(phase)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                launch = hooks.pending_launch(REVIEWER, phase, identified=True)
                first = hooks.new_agent(REVIEWER)
                hooks.send("PostToolUse", **launch, tool_response=first)
                hooks.send("SubagentStart", **first)
                hooks.finish(**first)
                if phase == INITIAL:
                    hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})
                second = dict(first, turn_id="second")
                if early:
                    hooks.finish(**second)
                    waiting = review_status(hooks.directory, digest(hooks.root["session_id"]))
                    self.assertEqual(waiting["completion"], "WAITING")
                    self.assertEqual((waiting["initial"], waiting["final"]),
                                     (1, 0) if phase == INITIAL else (2, 1))
                    hooks.assert_blocked()
                hooks.send("SubagentStart", **second)
                if not early:
                    self.assertEqual(self.votes(hooks, phase), 1)
                    hooks.finish(**second)
                self.assertEqual(self.votes(hooks, INITIAL), 2)
                self.assertEqual(self.votes(hooks, FINAL), 0 if phase == INITIAL else 2)
                self.assertEqual(review_status(hooks.directory, digest(hooks.root["session_id"]))["completion"],
                                 "WAITING" if phase == INITIAL else "READY")
                if phase == INITIAL:
                    hooks.assert_blocked()
                    hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_two_started_turns_require_proof_of_order(self):
        for phase, origin in product((INITIAL, FINAL), ("before", "after", "unknown")):
            with self.subTest(phase=phase, origin=origin):
                hooks = self.begin(phase)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                call = hooks.pending_launch(REVIEWER, phase, identified=origin != "unknown")
                first = hooks.new_agent(REVIEWER)
                current = dict(first, turn_id="current")
                if origin == "before":
                    hooks.send("PostToolUse", **call, tool_response=first)
                hooks.send("SubagentStart", **current)
                hooks.send("SubagentStart", **first)
                hooks.finish(**first)
                if origin == "after":
                    hooks.send("PostToolUse", **call, tool_response=first)
                self.assertEqual(self.votes(hooks, phase), 1)
                hooks.assert_blocked()
                hooks.finish(**current)
                if origin == "unknown":
                    self.assertEqual(self.votes(hooks, phase), 1)
                    hooks.assert_blocked()
                    continue
                hooks.send("SubagentStart", **first)
                self.assertEqual(self.votes(hooks, phase), 2)
                if phase == INITIAL:
                    hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_early_verdict_needs_the_matching_start_even_without_a_call_id(self):
        for marked, verdict in product((False, True), ("PASS", "CHANGES", "DISPUTED")):
            with self.subTest(marked=marked, verdict=verdict):
                hooks = self.begin(FINAL)
                hooks.launch_architect()
                message = verdict
                if marked:
                    hooks.failed_launch(REVIEWER, FINAL)
                    message += "\n" + hooks.retry(REVIEWER, FINAL)
                else:
                    hooks.pending_launch(REVIEWER, FINAL)
                reviewer = hooks.new_agent(REVIEWER)
                hooks.finish(message, **reviewer)
                hooks.assert_blocked()
                hooks.send("SubagentStart", **reviewer)
                if verdict == "PASS":
                    self.assertEqual(hooks.send("Stop"), {})
                elif verdict == "CHANGES":
                    self.assertEqual(self.votes(hooks, INITIAL), 0)
                    hooks.assert_blocked()
                else:
                    self.assertIn("systemMessage", hooks.send("Stop"))

    def test_one_agent_cannot_fill_both_roles_after_an_early_observation(self):
        for evidence, reverse in product(("read", "launch"), (False, True)):
            with self.subTest(evidence=evidence, reverse=reverse):
                hooks = self.begin(INITIAL)
                call = hooks.pending_launch(REVIEWER, INITIAL, identified=evidence == "launch")
                hooks.pending_launch(ARCHITECT, INITIAL)
                reviewer = hooks.new_agent(REVIEWER)
                architect = dict(reviewer, agent_type=ARCHITECT, turn_id="other")
                if evidence == "read":
                    hooks.send("PostToolUse", **reviewer, tool_name="read_file")
                else:
                    hooks.send("PostToolUse", **call, tool_response=reviewer)
                for agent in ((reviewer, architect) if reverse else (architect, reviewer)):
                    hooks.send("SubagentStart", **agent)
                    hooks.finish(**agent)
                self.assertLess(self.votes(hooks, INITIAL), 2)
                hooks.assert_no_replacement(REVIEWER, FINAL)
                self.assertNotEqual(hooks.send("Stop"), {})

    def test_an_unrelated_close_cannot_hold_a_confirmed_review(self):
        for phase in (INITIAL, FINAL):
            with self.subTest(phase=phase):
                hooks = self.begin(phase)
                launch = hooks.pending_launch(REVIEWER, phase, identified=True)
                close = dict(tool_name="close_agent", tool_use_id="elsewhere", tool_input={"id": "unrelated"})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                child = hooks.new_agent(REVIEWER)
                hooks.send("PostToolUse", **launch, tool_response=child)
                hooks.send("SubagentStart", **child)
                hooks.finish(**child)
                self.assertEqual(self.votes(hooks, phase), 1)
                hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                self.assertEqual(self.votes(hooks, phase), 1)

    def test_closing_an_unrelated_reader_cannot_cancel_the_assigned_reviewer(self):
        for before, marked in product((False, True), repeat=2):
            with self.subTest(early_read=before, marked=marked):
                hooks = self.begin(FINAL)
                hooks.launch_architect()
                if marked:
                    hooks.failed_launch(REVIEWER, FINAL)
                    verdict = "PASS\n" + hooks.retry(REVIEWER, FINAL)
                else:
                    hooks.pending_launch(REVIEWER, FINAL)
                    verdict = "PASS"
                current, unrelated = [hooks.new_agent(REVIEWER) for _ in range(2)]
                if not before:
                    hooks.send("SubagentStart", **current)
                hooks.send("PostToolUse", **unrelated, tool_name="read_file")
                if before:
                    hooks.send("SubagentStart", **current)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": unrelated["agent_id"]},
                           tool_response={"status": "closed"})
                hooks.assert_no_replacement(REVIEWER, FINAL)
                hooks.finish(verdict, **current)
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_after_verdict_preserves_it_in_either_launch_confirmation_order(self):
        cases = product((INITIAL, FINAL), ("PASS", "CHANGES"), (False, True), (False, True))
        for phase, verdict, retry, close_first in cases:
            with self.subTest(phase=phase, verdict=verdict, retry=retry, close_first=close_first):
                hooks = self.begin(phase)
                marker = ""
                if retry:
                    hooks.failed_launch(REVIEWER, phase)
                    marker = hooks.retry_marker(REVIEWER, phase)
                call = hooks.pending_launch(REVIEWER, phase, identified=True, marker=marker)
                reviewer = hooks.new_agent(REVIEWER)
                hooks.send("SubagentStart", **reviewer)
                hooks.finish(verdict + "\n" + marker, **reviewer)
                if not close_first:
                    hooks.send("PostToolUse", **call, tool_response=reviewer)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": reviewer["agent_id"]},
                           tool_response={"status": "closed"})
                key = digest(hooks.root["session_id"])
                if close_first:
                    self.assertEqual(review_status(hooks.directory, key)["roles"][REVIEWER], "CHECKING")
                    hooks.send("PostToolUse", **call, tool_response=reviewer)
                status = review_status(hooks.directory, key)
                self.assertFalse(status["closed"])
                self.assertEqual(status["roles"][REVIEWER], verdict)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                if verdict == "CHANGES":
                    self.assertEqual((self.votes(hooks, INITIAL), self.votes(hooks, FINAL)), (0, 0))
                    hooks.assert_blocked()
                    remaining = (INITIAL, FINAL)
                else:
                    remaining = (FINAL,) if phase == INITIAL else ()
                for stage in remaining:
                    if retry:
                        hooks.complete_marked_pair(REVIEWER, stage)
                    else:
                        hooks.complete_pair(stage)
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_after_a_finished_turn_cannot_cancel_a_later_turn(self):
        hooks = self.begin(FINAL)
        reviewer, _ = hooks.complete_pair(FINAL, identified=True)
        hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": reviewer["agent_id"]},
                   tool_response={"status": "closed"})
        resumed = dict(reviewer, turn_id="resumed")
        hooks.send("SubagentStart", **resumed)
        self.assertIn("SubagentStop", hooks.send("Stop")["reason"])
        hooks.finish(**resumed)
        self.assertEqual(hooks.send("Stop"), {})

    def test_close_releases_only_the_cancelled_turn_even_after_replacement(self):
        for phase, late_start, replaced in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, late_start=late_start, replaced=replaced):
                hooks = test_hooks.GateHookTests()
                self.addCleanup(hooks.doCleanups)
                hooks.setUp()
                hooks.publish()
                hooks.write("PostToolUse")
                if phase == FINAL:
                    hooks.pair()
                launch = hooks.pending_launch(REVIEWER, phase, identified=True)
                first = dict(agent_type=REVIEWER, agent_id="a", turn_id="first")
                hooks.send("PostToolUse", **launch, tool_response=first)
                if not late_start:
                    hooks.send("SubagentStart", **first)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"},
                           tool_response={"status": "closed"})
                key = digest(hooks.event["session_id"])
                self.assertEqual(review_status(hooks.directory, key)["roles"][REVIEWER], "CANCELLED")
                if replaced:
                    marker = hooks.retry(REVIEWER, phase)
                    fresh = dict(agent_type=REVIEWER, agent_id="b", turn_id="replacement")
                    hooks.send("SubagentStart", **fresh)
                    hooks.finish(fresh, "PASS\n" + marker)
                    hooks.finish(hooks.start(ARCHITECT, phase))

                resumed = dict(first, turn_id="second")
                hooks.send("SubagentStart", **resumed)
                if late_start:
                    hooks.send("SubagentStart", **first)
                hooks.finish(first)
                hooks.denied(hooks.write())
                self.assertIn("SubagentStop", hooks.send("Stop")["reason"])
                if not replaced:
                    hooks.assert_no_replacement(REVIEWER, phase)
                hooks.finish(resumed)
                if not replaced:
                    hooks.retry_marker(REVIEWER, phase)
                elif phase == FINAL:
                    self.assertEqual(hooks.send("Stop"), {})
                self.assertEqual(hooks.write(), {})

    def test_closing_a_superseded_reviewer_again_keeps_the_replacement(self):
        hooks = self.begin(FINAL)
        first, peer = hooks.launch_pair(FINAL, identified=True)
        hooks.finish(**peer)
        close = dict(tool_name="close_agent", tool_input={"id": first["agent_id"]},
                     tool_response={"status": "closed"})
        hooks.send("PostToolUse", **close)
        marker = hooks.retry(REVIEWER, FINAL)
        fresh = hooks.new_agent(REVIEWER)
        hooks.send("SubagentStart", **fresh)
        hooks.finish("PASS\n" + marker, **fresh)
        hooks.send("SubagentStart", **dict(first, turn_id="second"))
        hooks.assert_blocked()
        hooks.send("PostToolUse", **close)
        hooks.assert_blocked()
        hooks.send("PostToolUse", **close, tool_use_id="close-resumed")
        self.assertEqual(hooks.send("Stop"), {})

    def test_identified_launch_needs_both_closure_and_a_matching_response_for_retry(self):
        for phase, close_first in product((INITIAL, FINAL), (False, True)):
            with self.subTest(phase=phase, close_first=close_first):
                hooks = self.begin(phase)
                call = hooks.pending_launch(REVIEWER, phase, identified=True)
                reviewer = hooks.new_agent(REVIEWER)
                hooks.send("SubagentStart", **reviewer)
                if not close_first:
                    hooks.send("PostToolUse", **call, tool_response=reviewer)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": reviewer["agent_id"]},
                           tool_response={"status": "closed"})
                if close_first:
                    hooks.assert_no_replacement(REVIEWER, phase)
                    self.assertIn("подтверждения запуска ревьюера", hooks.send("Stop")["reason"])
                    hooks.send("PostToolUse", **call, tool_response=reviewer)
                hooks.complete_marked_pair(REVIEWER, phase)
                if phase == INITIAL:
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_before_launch_evidence_applies_only_to_an_already_open_call(self):
        for phase, first, target in product((INITIAL, FINAL), ("close", "start", "response"), ("a", "other")):
            with self.subTest(phase=phase, first=first, target=target):
                hooks = self.begin(phase)
                child = dict(agent_type=REVIEWER, agent_id="a", turn_id="first")
                close = dict(tool_name="close_agent", tool_input={"id": target}, tool_response={"status": "closed"})
                if first == "close":
                    hooks.send("PostToolUse", **close)
                call = hooks.pending_launch(REVIEWER, phase, identified=True)
                if first != "close":
                    hooks.send("PostToolUse", **close)
                hooks.assert_no_replacement(REVIEWER, phase)
                if first == "start":
                    hooks.send("SubagentStart", **child)
                    hooks.assert_no_replacement(REVIEWER, phase)
                hooks.send("PostToolUse", **call, tool_response=child)
                if first != "start":
                    hooks.send("SubagentStart", **child)
                if first == "close" or target != "a":
                    hooks.assert_no_replacement(REVIEWER, phase)
                    hooks.finish(**child)
                    peer = hooks.new_agent(ARCHITECT)
                    hooks.launch(peer, phase)
                    hooks.finish(**peer)
                else:
                    hooks.complete_marked_pair(REVIEWER, phase)
                if phase == INITIAL:
                    if first == "close" or target != "a":
                        hooks.complete_pair(FINAL)
                    else:
                        hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_close_before_anonymous_start_waits_for_the_matching_agent(self):
        for target in ("a", "other"):
            with self.subTest(target=target):
                hooks = self.begin(FINAL)
                hooks.pending_launch(REVIEWER, FINAL)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": target},
                           tool_response={"status": "closed"})
                hooks.assert_no_replacement(REVIEWER, FINAL)
                child = dict(agent_type=REVIEWER, agent_id="a", turn_id="first")
                hooks.send("SubagentStart", **child)
                if target == "a":
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                else:
                    hooks.assert_no_replacement(REVIEWER, FINAL)
                    hooks.finish(**child)
                    hooks.launch_architect()
                self.assertEqual(hooks.send("Stop"), {})

    def test_closed_reviewer_must_match_the_launch_response(self):
        hooks = self.begin(INITIAL)
        call = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
        reviewer = hooks.new_agent(REVIEWER)
        hooks.send("SubagentStart", **reviewer)
        hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": reviewer["agent_id"]},
                   tool_response={"status": "closed"})
        hooks.send("PostToolUse", **call, tool_response=hooks.new_agent(REVIEWER))
        hooks.assert_closed("не совпадает")

    def strict_launch(self):
        hooks = test_gate_mcp.GateMcpTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        hooks.bind_client()
        args = dict(agent_type=REVIEWER, task_name="review_first", message=INITIAL, fork_turns="none")
        call = hooks.call(args, "spawn_agent")
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        return hooks, call

    def test_strict_close_waits_for_client_launch_and_releases_the_pending_stop(self):
        hooks, call = self.strict_launch()
        child = dict(agent_type=REVIEWER, agent_id="first", turn_id="turn")
        hooks.send("SubagentStart", **child)
        hooks.send("PostToolUse", **call, tool_response={"agent_id": "first"})
        stop = hooks.send("SubagentStop", **child, last_assistant_message="PASS")
        self.assertIn("timmy-stop/1", stop["systemMessage"])
        hooks.send("PostToolUse", **hooks.call(dict(id="first"), "close_agent"), tool_response={"status": "closed"})
        self.assertNotIn("review-id:", hooks.review()["hookSpecificOutput"]["permissionDecisionReason"])
        hooks.client_event("launch", call=call["tool_use_id"], agent="first", parent_turn="parent")
        self.assertIn("review-id:", hooks.review()["hookSpecificOutput"]["permissionDecisionReason"])
        hooks.denied(hooks.send("PreToolUse", **hooks.call(hooks.begin)))
        hooks.confirm(stop, child)
        self.assertEqual(hooks.invoke(hooks.begin)["status"], "PASS")

    def test_strict_close_before_start_accepts_a_late_matching_observation(self):
        hooks, call = self.strict_launch()
        hooks.client_event("launch", call=call["tool_use_id"], agent="first", parent_turn="parent")
        hooks.send("PostToolUse", **hooks.call(dict(id="first"), "close_agent"), tool_response={"status": "closed"})
        hooks.send("PostToolUse", **call, tool_response={"agent_id": "first"})
        self.assertIn("review-id:", hooks.review()["hookSpecificOutput"]["permissionDecisionReason"])

    def test_strict_close_keeps_a_confirmed_stop_until_the_client_confirms_launch(self):
        hooks, call = self.strict_launch()
        child = dict(agent_type=REVIEWER, agent_id="first", turn_id="turn")
        hooks.send("SubagentStart", **child)
        hooks.send("PostToolUse", **call, tool_response={"agent_id": "first"})
        stop = hooks.send("SubagentStop", **child, last_assistant_message="PASS")
        hooks.confirm(stop, child)
        hooks.send("PostToolUse", **hooks.call(dict(id="first"), "close_agent"), tool_response={"status": "closed"})
        key = digest(hooks.event["session_id"])
        self.assertEqual(review_status(hooks.directory, key)["initial"], 0)
        hooks.client_event("launch", call=call["tool_use_id"], agent="first", parent_turn="parent")
        self.assertEqual(review_status(hooks.directory, key)["initial"], 1)

    def test_new_pass_does_not_erase_a_prior_objection(self):
        for phase, late, identified in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, late=late, identified=identified):
                hooks = self.begin(phase)
                first, peer = hooks.launch_pair(phase, identified=identified)
                current = dict(first, turn_id="current")
                hooks.finish("PASS" if late else "CHANGES", **first)
                hooks.send("SubagentStart", **current)
                if late:
                    hooks.finish("CHANGES", **first)
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                hooks.finish(**current)
                hooks.finish(**peer)
                if not identified:
                    hooks.assert_blocked()
                    hooks.assert_no_replacement(REVIEWER, INITIAL)
                    continue
                self.assertEqual(self.votes(hooks, INITIAL), 0)
                hooks.assert_blocked()
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_cancelling_a_resumed_reviewer_preserves_the_objection(self):
        for phase, cancel_first, identified in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, cancel_first=cancel_first, identified=identified):
                hooks = self.begin(phase)
                reviewer, peer = hooks.launch_pair(phase, identified=identified)
                hooks.finish("CHANGES\nExport loses a row", **reviewer)
                hooks.send("SubagentStart", **dict(reviewer, turn_id="resumed"))
                if not cancel_first:
                    hooks.finish(**peer)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": reviewer["agent_id"]},
                           tool_response={"status": "closed"})
                if cancel_first:
                    hooks.assert_no_replacement(REVIEWER, phase)
                    hooks.finish(**peer)
                self.assertEqual((self.votes(hooks, INITIAL), self.votes(hooks, FINAL)), (0, 0))
                hooks.assert_no_replacement(REVIEWER, FINAL)

                marker = hooks.retry(REVIEWER, INITIAL)
                replacement = hooks.new_agent(REVIEWER)
                hooks.send("SubagentStart", **replacement)
                hooks.finish("PASS\n" + marker, **replacement)
                self.assertEqual(self.votes(hooks, INITIAL), 1)
                hooks.assert_blocked()
                fresh_peer = hooks.new_agent(ARCHITECT)
                hooks.launch(fresh_peer, INITIAL)
                hooks.finish(**fresh_peer)
                hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_corrected_verdict_must_arrive_before_the_assignment_deadline(self):
        for phase, elapsed in product((INITIAL, FINAL), (899, 900)):
            with self.subTest(phase=phase, elapsed=elapsed):
                with patch("time.time", return_value=1000):
                    hooks = self.begin(phase)
                    reviewer, peer = hooks.launch_pair(phase)
                    hooks.finish(**peer)
                with patch("time.time", return_value=1898):
                    hooks.finish("not a verdict", **reviewer)
                    self.assertEqual(self.votes(hooks, phase), 1)
                    hooks.assert_blocked()
                with patch("time.time", return_value=1000 + elapsed):
                    hooks.finish(**reviewer)
                    if elapsed == 900:
                        hooks.assert_closed("Срок ожидания timmy_reviewer истёк. Нет корректного вердикта")
                    else:
                        if phase == INITIAL:
                            hooks.complete_pair(FINAL)
                        self.assertEqual(hooks.send("Stop"), {})

    def test_superseded_invalid_verdict_does_not_expire_the_replacement(self):
        with patch("time.time", return_value=1000):
            hooks = self.begin(FINAL)
            reviewer, peer = hooks.launch_pair(FINAL)
            hooks.finish(**peer)
            hooks.finish("not a verdict", **reviewer)
        with patch("time.time", return_value=1100):
            replacement = hooks.new_agent(REVIEWER)
            hooks.launch(replacement, FINAL)
        with patch("time.time", return_value=1999):
            hooks.finish(**replacement)
            self.assertEqual(hooks.send("Stop"), {})

    def test_every_pass_after_recovery_must_repeat_the_marker(self):
        for wrong, identified in product(("", "\nreview-id: 0000000000000000"), (False, True)):
            with self.subTest(wrong=wrong, identified=identified):
                hooks = self.begin(FINAL)
                hooks.launch_architect()
                hooks.failed_launch(REVIEWER, FINAL)
                first = hooks.new_agent(REVIEWER)
                marker = hooks.retry(REVIEWER, FINAL, origin=first if identified else None)
                hooks.send("SubagentStart", **first)
                hooks.finish("PASS\n" + marker, **first)
                self.assertEqual(hooks.send("Stop"), {})
                current = dict(first, turn_id="current")
                hooks.send("SubagentStart", **current)
                hooks.finish("PASS" + wrong, **current)
                hooks.assert_blocked()
                hooks.finish("PASS\n" + marker, **current)
                if not identified:
                    hooks.assert_blocked()
                    continue
                self.assertEqual(hooks.send("Stop"), {})

    def test_consumed_marker_still_identifies_a_second_claimant(self):
        for phase, early, old in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, early=early, old=old):
                hooks = self.begin(phase)
                if old:
                    # An earlier phase had its own, now obsolete, ticket.
                    if phase == INITIAL:
                        hooks.complete_pair(INITIAL)
                        hooks.failed_launch(REVIEWER, FINAL)
                        previous = hooks.complete_marked_pair(REVIEWER, FINAL)
                        hooks.send("PostToolUse", tool_name="apply_patch")
                    else:
                        hooks.send("PostToolUse", tool_name="apply_patch")
                        hooks.failed_launch(REVIEWER, INITIAL)
                        previous = hooks.complete_marked_pair(REVIEWER, INITIAL)
                        hooks.send("PostToolUse", tool_name="apply_patch")
                        hooks.complete_marked_pair(REVIEWER, INITIAL)
                else:
                    hooks.failed_launch(REVIEWER, phase)
                marker = hooks.retry(REVIEWER, phase)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                first, second = hooks.new_agent(REVIEWER), hooks.new_agent(REVIEWER)
                hooks.send("SubagentStart", **first)
                hooks.finish("PASS\n" + marker, **first)
                if not early:
                    hooks.send("SubagentStart", **second)
                    self.assertEqual(self.votes(hooks, phase), 0)
                hooks.finish("PASS\n" + (previous if old else marker), **second)
                if early:
                    hooks.send("SubagentStart", **second)
                hooks.finish(**peer)
                if old:
                    self.assertEqual(self.votes(hooks, phase), 2)
                    if phase == INITIAL:
                        hooks.complete_marked_pair(REVIEWER, FINAL)
                    self.assertEqual(hooks.send("Stop"), {})
                else:
                    hooks.assert_closed("Метка")

    def test_invalid_early_pass_on_an_assigned_turn_suspends_the_previous_approval(self):
        for phase, suffix in product((INITIAL, FINAL), ("", "\nreview-id: 0000000000000000")):
            with self.subTest(phase=phase, suffix=suffix):
                hooks = self.begin(phase)
                hooks.failed_launch(REVIEWER, phase)
                first = hooks.new_agent(REVIEWER)
                marker = hooks.retry(REVIEWER, phase, origin=first)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                hooks.send("SubagentStart", **first)
                hooks.finish("PASS\n" + marker, **first)
                if phase == INITIAL:
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})
                second = dict(first, turn_id="next")
                hooks.finish("PASS" + suffix, **second)
                self.assertEqual(self.votes(hooks, phase), 1)
                hooks.assert_blocked()
                hooks.send("SubagentStart", **second)
                self.assertEqual(self.votes(hooks, phase), 1)
                hooks.finish("PASS\n" + marker, **second)
                self.assertEqual(self.votes(hooks, phase), 2)
                if phase == INITIAL:
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_retired_reviewer_activity_requires_a_fresh_stop(self):
        hooks = self.begin(INITIAL)
        first, _ = hooks.complete_pair(INITIAL, identified=True)
        hooks.send("PostToolUse", tool_name="apply_patch")
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        key = digest(hooks.root["session_id"])
        self.assertEqual(hooks.send("Stop"), {})
        self.assertEqual(review_status(hooks.directory, key)["completion"], "PASS")
        resumed = dict(first, turn_id="resumed")
        hooks.send("SubagentStart", **resumed)
        self.assertEqual(review_status(hooks.directory, key)["completion"], "WAITING")
        hooks.finish(**resumed)
        self.assertEqual(review_status(hooks.directory, key)["completion"], "READY")
        self.assertEqual(hooks.send("Stop"), {})

    def test_cancelled_reviewer_start_cannot_claim_a_launch_in_the_next_request(self):
        for phase, interrupt, start_first in product((INITIAL, FINAL), (False, True), (False, True)):
            with self.subTest(phase=phase, interrupt=interrupt, start_first=start_first):
                hooks = self.begin(phase)
                previous = hooks.new_agent(REVIEWER)
                launch = hooks.pending_launch(REVIEWER, phase, identified=True)
                hooks.send("PostToolUse", **launch, tool_response=previous)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": previous["agent_id"]},
                           tool_response={"status": "closed"})
                if interrupt:
                    hooks.send("Interrupt")
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="another request")

                current = hooks.new_agent(REVIEWER)
                marker = hooks.retry_marker(REVIEWER, INITIAL)
                replacement = hooks.pending_launch(REVIEWER, INITIAL, identified=True, marker=marker)
                if start_first:
                    hooks.send("SubagentStart", **previous)
                hooks.send("PostToolUse", **replacement, tool_response=current)
                if not start_first:
                    hooks.send("SubagentStart", **previous)
                hooks.finish(**previous)
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertFalse(status["closed"], status["reason"])
                self.assertEqual((status["initial"], status["final"]), (0, 0))

                hooks.send("SubagentStart", **current)
                hooks.finish("PASS\n" + marker, **current)
                self.assertEqual(self.votes(hooks, INITIAL), 1)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer)
                hooks.finish(**peer)
                hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_uncancelled_launch_keeps_its_role_until_the_previous_reviewer_finishes(self):
        hooks = self.begin(INITIAL)
        previous = hooks.new_agent(REVIEWER)
        launch = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
        hooks.send("PostToolUse", **launch, tool_response=previous)
        hooks.send("Interrupt")
        hooks.root["turn_id"] = "next"
        hooks.send("UserPromptSubmit", prompt="another request")
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        hooks.send("SubagentStart", **previous)
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        hooks.finish(**previous)
        self.assertEqual(self.votes(hooks, INITIAL), 0)
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_late_launch_result_frees_only_the_role_in_a_closed_request(self):
        for phase, failure in product((INITIAL, FINAL), (True, False)):
            with self.subTest(phase=phase, failure=failure):
                hooks = self.begin(phase)
                launch = hooks.pending_launch(REVIEWER, phase, identified=True)
                hooks.assert_blocked()
                hooks.assert_blocked()
                refusal = hooks.send("Stop")
                self.assertIn("systemMessage", refusal)
                if failure:
                    hooks.send("PostToolUse", **launch, tool_response={"status": "failed"})
                else:
                    child = hooks.new_agent(REVIEWER)
                    hooks.send("SubagentStart", **child)
                    hooks.finish(**child)
                    hooks.send("PostToolUse", **launch, tool_response=child)
                self.assertEqual(hooks.send("Stop"), refusal)
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="another request")
                self.assertEqual(self.votes(hooks, INITIAL), 0)
                if failure:
                    hooks.complete_marked_pair(REVIEWER, INITIAL)
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                else:
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_dispute_is_visible_in_the_public_status(self):
        hooks = self.begin(INITIAL)
        reviewer, peer = hooks.launch_pair(INITIAL)
        hooks.finish("DISPUTED\nunresolved contract", **reviewer)
        hooks.finish(**peer)
        self.assertIn("systemMessage", hooks.send("Stop"))
        status = review_status(hooks.directory, digest(hooks.root["session_id"]))
        self.assertTrue(status["closed"])
        self.assertEqual(status["completion"], "DISPUTED")


class WorkerAssignmentTests(unittest.TestCase):
    def begin(self):
        hooks = test_hooks.HookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        return hooks

    def finish_last_worker_and_review(self, hooks, worker):
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        hooks.finish(**worker)
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_closed_worker_resuming_on_another_turn_needs_a_fresh_stop(self):
        timings = ("before_close", "after_close", "after_resume")
        for response, first_start, evidence in product(timings, timings, ("stop", "origin", "unknown")):
            with self.subTest(response=response, first_start=first_start, evidence=evidence):
                hooks = self.begin()
                launch = hooks.pending_launch("worker", INITIAL, identified=True)
                worker = hooks.new_agent("worker")
                receipt = {"agent_id": worker["agent_id"]}
                if evidence == "origin":
                    receipt["turn_id"] = worker["turn_id"]
                if first_start == "before_close":
                    hooks.send("SubagentStart", **worker)
                if response == "before_close":
                    hooks.send("PostToolUse", **launch, tool_response=receipt)
                if evidence == "stop":
                    hooks.finish(**worker)
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": worker["agent_id"]},
                           tool_response={"status": "closed"})
                if response == "after_close":
                    hooks.send("PostToolUse", **launch, tool_response=receipt)
                if response != "after_resume":
                    self.assertEqual(hooks.send("Stop"), {})
                if first_start == "after_close":
                    hooks.send("SubagentStart", **worker)
                resumed = dict(worker, turn_id="resumed")
                hooks.send("SubagentStart", **resumed)
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                if first_start == "after_resume":
                    hooks.send("SubagentStart", **worker)
                if response == "after_resume":
                    hooks.send("PostToolUse", **launch, tool_response=receipt)
                if evidence == "unknown":
                    hooks.finish(**worker)
                self.finish_last_worker_and_review(hooks, resumed)

    def test_completed_worker_can_resume_after_a_new_request(self):
        for interrupted, identified in product((False, True), repeat=2):
            with self.subTest(interrupted=interrupted, identified=identified):
                hooks = self.begin()
                worker = hooks.new_agent("worker")
                if identified:
                    launch = hooks.pending_launch("worker", INITIAL, identified=True)
                    hooks.send("PostToolUse", **launch, tool_response=worker)
                hooks.send("SubagentStart", **worker, hook_run_id="start")
                hooks.finish(**worker, hook_run_id="stop")
                if interrupted:
                    hooks.send("Interrupt")
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="review")
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                for suffix in ("", "-again"):
                    hooks.send("SubagentStart", **worker, hook_run_id="start" + suffix)
                    hooks.finish(**worker, hook_run_id="stop" + suffix)
                    self.assertEqual(hooks.send("Stop"), {})
                resumed = dict(worker, turn_id="resumed")
                hooks.send("SubagentStart", **resumed)
                hooks.assert_blocked()
                hooks.finish(**worker, hook_run_id="late-stop")
                self.finish_last_worker_and_review(hooks, resumed)

    def test_resumed_worker_cannot_write_in_another_project_request(self):
        for ordinary in (False, True):
            with self.subTest(ordinary=ordinary):
                hooks = test_hooks.GateHookTests()
                self.addCleanup(hooks.doCleanups)
                hooks.setUp()
                if ordinary:
                    hooks.event.update(cwd=str(hooks.root.parent), turn_id="outside")
                    hooks.send("UserPromptSubmit", prompt="inspect")
                worker = dict(agent_type="worker", agent_id="a", turn_id="work")
                launch = hooks.pending_launch("worker", INITIAL, identified=True)
                hooks.send("PostToolUse", **launch, tool_response=worker)
                hooks.send("SubagentStart", **worker)
                hooks.finish(worker)
                hooks.event.update(cwd=str(hooks.root), turn_id="next")
                hooks.run_id = hooks.submit()
                resumed = dict(worker, turn_id="resumed")
                hooks.send("SubagentStart", **resumed)
                hooks.denied(hooks.write(**resumed))
                hooks.denied(hooks.launch(REVIEWER))
                hooks.finish(worker)
                hooks.denied(hooks.launch(REVIEWER))
                hooks.finish(resumed)
                hooks.pair()
                hooks.pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_worker_stop_cannot_consume_a_reviewer_turn(self):
        hooks = self.begin()
        reviewer, architect = hooks.launch_pair(INITIAL)
        hooks.finish(**architect)
        hooks.finish(**dict(reviewer, agent_type="worker"))
        hooks.assert_blocked()
        hooks.finish(**reviewer)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_unannounced_default_worker_receipt_invalidates_both_pairs_before_start(self):
        requests = (dict(tool_input={"task_name": "work"}), dict(tool_use_id="launch"),
                    dict(tool_use_id="launch", tool_input={}),
                    dict(tool_use_id="launch", tool_input={"task_name": "work"}))
        for tool, request in product(("spawn_agent", "Agent"), requests):
            with self.subTest(tool=tool, request=request):
                hooks = self.begin()
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})
                worker = hooks.new_agent("default")
                hooks.send("PostToolUse", tool_name=tool, **request, tool_response={"agent_id": worker["agent_id"]})
                hooks.assert_blocked()
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.send("SubagentStart", **worker)
                self.finish_last_worker_and_review(hooks, worker)

    def test_strict_worker_close_cannot_erase_an_early_stop(self):
        for early_stop in (False, True):
            with self.subTest(early_stop=early_stop):
                client = test_gate_session.ManagedParticipantTests()
                self.addCleanup(client.doCleanups)
                client.setUp()
                hooks = client.trace
                launch = hooks.pending_launch("worker", INITIAL, identified=True)
                call = launch["tool_use_id"]
                client.record(kind="launch", call=call, agent="a", parent_turn="parent")
                hooks.send("PostToolUse", **launch, tool_response={"agent_id": "a"})
                if early_stop:
                    hooks.send("SubagentStop", agent_type="worker", agent_id="a", turn_id="work")
                hooks.event["turn_id"] = "next"
                hooks.run_id = hooks.submit()
                hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": "a"},
                           tool_response={"status": "closed"})
                response = hooks.send("Stop")
                self.assertNotIn("decision", response)
                stop = dict(kind="stop", agent="parent", parent=True, request=2, turn="next", unstarted={"a": call},
                            marker=response["systemMessage"].split()[1])
                if early_stop:
                    with self.assertRaisesRegex(ValueError, "до старта"):
                        client.record(**stop)
                else:
                    client.record(**stop)

    def test_only_a_worker_first_seen_after_reservation_can_cover_it(self):
        for event in ("PreToolUse", "PostToolUse"):
            with self.subTest(event=event):
                hooks = self.begin()
                old = hooks.new_agent("worker")
                hooks.send(event, **old, tool_name="read_file")
                hooks.pending_launch("worker", INITIAL)
                hooks.send("SubagentStart", **old)
                hooks.finish(**old)
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertIn("SubagentStart", status["reason"])
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))

                current = hooks.new_agent("worker")
                hooks.send(event, **current, tool_name="read_file")
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.send("SubagentStart", **current)
                self.finish_last_worker_and_review(hooks, current)

    def test_early_stop_cannot_cover_a_reservation_before_the_delayed_start(self):
        hooks = self.begin()
        old = hooks.new_agent("worker")
        hooks.finish(**old)
        hooks.pending_launch("worker", INITIAL)
        hooks.send("SubagentStart", **old)
        self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
        current = hooks.new_agent("worker")
        hooks.send("SubagentStart", **current)
        self.finish_last_worker_and_review(hooks, current)

    def test_early_stop_after_reservation_counts_only_with_the_matching_start(self):
        hooks = self.begin()
        hooks.pending_launch("worker", INITIAL)
        worker = hooks.new_agent("worker")
        hooks.finish(**worker)
        self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.send("SubagentStart", **worker)
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_worker_close_follows_the_agent_when_anonymous_launches_are_confirmed(self):
        for order in permutations(("a", "b", "close")):
            with self.subTest(order=order):
                hooks = self.begin()
                launches = {name: hooks.pending_launch("worker", INITIAL) for name in ("a", "b")}
                workers = {name: hooks.new_agent("worker") for name in launches}
                hooks.send("SubagentStart", **workers["a"])
                close = dict(tool_name="close_agent", tool_use_id="close", tool_input={"id": workers["a"]["agent_id"]})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                for event in order:
                    if event == "close":
                        hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                    else:
                        hooks.send("PostToolUse", **launches[event], tool_response=workers[event])
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.send("SubagentStart", **workers["b"])
                self.finish_last_worker_and_review(hooks, workers["b"])

    def test_tentative_worker_match_preserves_the_other_agents_close(self):
        for finish_first in (False, True):
            with self.subTest(finish_first=finish_first):
                hooks = self.begin()
                launches = {name: hooks.pending_launch("worker", INITIAL) for name in ("a", "b")}
                workers = {name: hooks.new_agent("worker") for name in launches}
                hooks.send("SubagentStart", **workers["a"])
                for name in ("b", "a"):
                    close = dict(tool_name="close_agent", tool_use_id="close-" + name,
                                 tool_input={"id": workers[name]["agent_id"]})
                    self.assertEqual(hooks.send("PreToolUse", **close), {})
                    if name == "a" and finish_first:
                        hooks.finish(**workers["a"])
                    hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                for name in launches:
                    hooks.send("PostToolUse", **launches[name], tool_response=workers[name])
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_an_old_start_cannot_satisfy_a_later_reservation(self):
        for identified in (False, True):
            with self.subTest(identified=identified):
                hooks = self.begin()
                old = hooks.new_agent("worker")
                hooks.send("SubagentStart", **old)
                hooks.finish(**old)
                launch = hooks.pending_launch("worker", INITIAL, identified=identified)
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                if identified:
                    hooks.send("PostToolUse", **launch, tool_response={"agent_id": old["agent_id"]})
                    self.assertIn("привязки", hooks.denied_launch(REVIEWER, INITIAL))
                else:
                    current = hooks.new_agent("worker")
                    hooks.send("SubagentStart", **current)
                    self.finish_last_worker_and_review(hooks, current)

    def test_later_receipt_does_not_take_the_only_reservation_of_an_earlier_start(self):
        for finish_first, outcome in product((False, True), ("refused", "other")):
            with self.subTest(finish_first=finish_first, outcome=outcome):
                hooks = self.begin()
                launch = dict(tool_name="spawn_agent", tool_input={"agent_type": "worker"})
                self.assertEqual(hooks.send("PreToolUse", **launch), {})
                first = hooks.new_agent("worker")
                hooks.send("SubagentStart", **first)
                if finish_first:
                    hooks.finish(**first)
                self.assertEqual(hooks.send("PreToolUse", **launch), {})
                if outcome == "refused":
                    hooks.send("PostToolUse", **launch, tool_response={"success": False})
                else:
                    other = hooks.new_agent("worker")
                    hooks.send("PostToolUse", **launch, tool_response={"agent_id": other["agent_id"]})
                    hooks.assert_no_replacement(REVIEWER, INITIAL)
                    hooks.send("SubagentStart", **other)
                    hooks.finish(**other)
                if not finish_first:
                    hooks.assert_no_replacement(REVIEWER, INITIAL)
                    hooks.finish(**first)
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_old_worker_deliveries_leave_fresh_votes_untouched(self):
        for later_request, event in product((False, True), ("start", "receipt")):
            with self.subTest(later_request=later_request, event=event):
                hooks = self.begin()
                launch = hooks.pending_launch("worker", INITIAL)
                launch["turn_id"] = hooks.root["turn_id"]
                worker = hooks.new_agent("worker")
                hooks.send("SubagentStart", **worker)
                hooks.finish(**worker)
                if later_request:
                    hooks.root["turn_id"] = "next"
                    hooks.send("UserPromptSubmit", prompt="review")
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})
                if event == "start":
                    hooks.send("SubagentStart", **worker)
                else:
                    hooks.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
                self.assertEqual(hooks.send("Stop"), {})

    def test_cancelled_turn_does_not_cover_a_new_worker_turn(self):
        hooks = self.begin()
        launch = hooks.pending_launch("worker", INITIAL, identified=True)
        worker = hooks.new_agent("worker")
        hooks.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
        hooks.send("SubagentStart", **worker)
        hooks.send("PostToolUse", tool_name="close_agent", tool_input={"id": worker["agent_id"]},
                   tool_response={"status": "closed"})
        resumed = dict(worker, turn_id="next")
        hooks.send("SubagentStart", **resumed)
        self.finish_last_worker_and_review(hooks, resumed)

    def test_worker_stop_between_interrupt_and_launch_receipt_is_not_lost(self):
        for reserved in (False, True):
            with self.subTest(reserved=reserved):
                hooks = self.begin()
                worker = hooks.new_agent("worker")
                if reserved:
                    launch = hooks.pending_launch("worker", INITIAL, identified=True)
                    launch["turn_id"] = hooks.root["turn_id"]
                hooks.send("SubagentStart", **worker)
                hooks.send("Interrupt")
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="review")
                hooks.assert_no_replacement(REVIEWER, INITIAL)
                hooks.finish(**worker)
                if reserved:
                    hooks.assert_no_replacement(REVIEWER, INITIAL)
                    hooks.send("PostToolUse", **launch, tool_response={"agent_id": worker["agent_id"]})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_mixed_worker_call_ids_accept_every_start_and_receipt_order(self):
        self.check_worker_orders(identified=True)

    def test_anonymous_worker_receipts_across_interrupt_accept_every_order(self):
        self.check_worker_orders(interrupted=True)

    def check_worker_orders(self, *, identified=False, interrupted=False):
        for order in permutations(product(("start", "receipt"), ("a", "b"))):
            with self.subTest(order=order):
                hooks = self.begin()
                first = hooks.pending_launch("worker", INITIAL, identified=identified)
                first["turn_id"] = hooks.root["turn_id"]
                if interrupted:
                    hooks.send("Interrupt")
                    hooks.root["turn_id"] = "turn-2"
                    hooks.send("UserPromptSubmit", prompt="another task")
                launches = {"a": first, "b": hooks.pending_launch("worker", INITIAL)}
                workers = {name: hooks.new_agent("worker") for name in launches}
                for event, name in order:
                    worker = workers[name]
                    if event == "start":
                        hooks.send("SubagentStart", **worker)
                    else:
                        hooks.send("PostToolUse", **launches[name], tool_response={"agent_id": worker["agent_id"]})
                hooks.finish(**workers["a"])
                self.finish_last_worker_and_review(hooks, workers["b"])
