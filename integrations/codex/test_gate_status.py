"""A stored result cannot replace the original tool completion event."""

import re
import unittest
from unittest.mock import patch

import test_gate_mcp
import test_hooks
from gate.contracts import canonical
from timmy_gate import execute, run_status


class GateStatusTests(unittest.TestCase):
    def start(self, fixture=test_gate_mcp.GateMcpTests):
        hooks = fixture()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        return hooks

    def status(self, hooks):
        report = hooks.invoke(dict(action="status", run=hooks.run_id))
        self.assertEqual(report, run_status(hooks.directory, hooks.root, hooks.run_id))
        return report

    def pending_call(self, hooks, arguments, expected="PASS"):
        call = hooks.call(arguments)
        with patch.object(hooks, "call", return_value=call):
            result = hooks.invoke(arguments, complete=False)
        self.assertEqual(result["status"], expected)
        report = self.status(hooks)
        self.assertEqual(report.get("next"), "wait")
        self.assertTrue(report["review"]["busy"])
        self.assertEqual(report["review"]["completion"], "WAITING")
        self.assertIn("PostToolUse", report["review"]["reason"])
        self.assertIn(arguments["action"], report["review"]["reason"])
        self.assertEqual(self.status(hooks), report)
        return dict(call, tool_response={"structuredContent": result})

    def resume_pending(self, hooks):
        origin = hooks.event["turn_id"]
        stop = hooks.send("Stop")
        self.assertEqual(stop["decision"], "block")
        hooks.event["turn_id"] = origin + "-next"
        context = hooks.send("UserPromptSubmit", prompt=stop["reason"])
        self.assertIn(hooks.run_id, context["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.status(hooks)["next"], "wait")
        return origin

    def test_original_parent_turn_can_finish_only_its_pending_call_after_continuation(self):
        hooks = self.start()
        freeze = dict(action="freeze", run=hooks.run_id)
        for args, following in ((hooks.begin, "freeze"), (freeze, "check")):
            post = self.pending_call(hooks, args)
            origin = self.resume_pending(hooks)
            hooks.send("PostToolUse", **post, turn_id=origin, agent_id="peer", agent_type="worker")
            self.assertEqual(self.status(hooks)["next"], "wait")
            hooks.send("PostToolUse", **post, turn_id=origin)
            self.assertEqual(self.status(hooks)["next"], following)
            call = hooks.call(dict(action=following, run=hooks.run_id))
            hooks.denied(hooks.send("PreToolUse", **call, turn_id=origin))
        hooks.tester.assert_called_once()

    def test_new_parent_turn_cannot_confirm_the_previous_check(self):
        hooks = self.start()
        hooks.bind_client()
        post = self.pending_call(hooks, hooks.submit_candidate())
        origin = self.resume_pending(hooks)
        hooks.send("PostToolUse", **post)
        self.assertTrue(self.status(hooks)["review"]["busy"])
        hooks.denied(hooks.review())
        hooks.send("PostToolUse", **post, turn_id=origin)
        self.assertEqual(hooks.review(), {})

    def test_late_post_from_replaced_request_preserves_the_new_call_in_the_same_turn(self):
        hooks = self.start()
        old_post = self.pending_call(hooks, hooks.begin)
        context = hooks.send("UserPromptSubmit", prompt=hooks.prompt)["hookSpecificOutput"]["additionalContext"]
        hooks.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        self.assertNotEqual(hooks.run_id, hooks.begin["run"])
        post = self.pending_call(hooks, dict(hooks.begin, run=hooks.run_id))
        hooks.send("PostToolUse", **old_post)
        self.assertEqual(self.status(hooks)["review"]["completion"], "WAITING")
        hooks.send("PostToolUse", **post)
        self.assertEqual(self.status(hooks)["next"], "freeze")

    def test_begin_and_freeze_wait_for_their_own_post_without_regenerating_cases(self):
        hooks = self.start()
        freeze = dict(action="freeze", run=hooks.run_id)
        begin_post = self.pending_call(hooks, hooks.begin)
        hooks.denied(hooks.send("PreToolUse", **hooks.call(freeze)))
        hooks.send("PostToolUse", **begin_post)
        report = self.status(hooks)
        self.assertEqual(report["next"], "freeze")
        self.assertNotIn("ticket", report)
        self.assertNotIn("requirements", report)
        self.assertNotIn("data", report)
        freeze_post = self.pending_call(hooks, freeze)
        hooks.send("PostToolUse", **begin_post)
        self.assertEqual(self.status(hooks)["next"], "wait")
        hooks.send("PostToolUse", **freeze_post)
        report = self.status(hooks)
        self.assertEqual(report["next"], "check")
        self.assertEqual(report["cases"], [hooks.case])
        self.assertFalse(report["review"]["reason"])
        hooks.tester.assert_called_once()

    def test_begin_cannot_be_retried_before_execution_or_after_unverified_result(self):
        hooks = self.start()
        call = hooks.call(hooks.begin)
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        report = self.status(hooks)
        self.assertEqual(report["next"], "wait")
        self.assertIn("begin", report["review"]["reason"])
        hooks.denied(hooks.send("PreToolUse", **hooks.call(hooks.begin)))
        hooks.send("PostToolUse", **call, tool_response={"isError": True})
        report = self.status(hooks)
        self.assertNotIn("next", report)
        self.assertEqual(report["review"]["completion"], "BLOCKED")
        hooks.denied(hooks.send("PreToolUse", **hooks.call(hooks.begin)))
        hooks.tester.assert_not_called()

    def test_check_result_does_not_authorize_review_until_post(self):
        hooks = self.start()
        post = self.pending_call(hooks, hooks.submit_candidate())
        hooks.denied(hooks.review())
        hooks.send("PostToolUse", **post)
        self.assertNotIn("next", self.status(hooks))
        self.assertEqual(hooks.review(), {})

    def test_pause_waits_for_post_before_asking_the_question(self):
        for resume in (False, True):
            with self.subTest(resume=resume):
                self.check_pause(resume)

    def check_pause(self, resume):
        hooks = self.start()
        self.assertEqual(hooks.invoke(hooks.begin)["status"], "PASS")
        question = "Which format?"
        pause = dict(action="pause", run=hooks.run_id, data=dict(requirement="C1", question=question))
        post = self.pending_call(hooks, pause, "PAUSED")
        if resume:
            post["turn_id"] = self.resume_pending(hooks)
        hooks.send("PostToolUse", **post)
        report = self.status(hooks)
        self.assertNotIn("next", report)
        self.assertEqual(report["question"], question)
        self.assertEqual(hooks.send("Stop", last_assistant_message=question), {})

    def test_started_reviewer_waits_for_client_confirmation_of_stop(self):
        hooks = self.start()
        hooks.bind_client()
        args = dict(agent_type="timmy_reviewer", task_name="review_first", message="[review]", fork_turns="none")
        call = hooks.call(args, "spawn_agent")
        child = dict(agent_type="timmy_reviewer", agent_id="first", turn_id="turn")
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        hooks.client_event("launch", call=call["tool_use_id"], agent="first", parent_turn="parent")
        hooks.send("SubagentStart", **child)
        hooks.send("PostToolUse", **call, tool_response=child)
        stop = hooks.send("SubagentStop", **child, last_assistant_message="PASS")
        report = self.status(hooks)
        self.assertEqual(report["next"], "wait")
        self.assertIn("клиент", report["review"]["reason"])
        self.assertIn("SubagentStop", report["review"]["reason"])
        hooks.confirm(stop, child)
        self.assertEqual(self.status(hooks)["next"], "begin")

    def test_objections_in_either_read_only_pair_preclude_implementation(self):
        for phase in ("[review]", "[final-review]"):
            with self.subTest(phase=phase):
                hooks = self.start()
                hooks.bind_client()
                if phase == "[final-review]":
                    for role in test_hooks.ROLES:
                        hooks.strict_vote("[review]", role, "PASS")
                hooks.strict_vote(phase, "timmy_reviewer", "CHANGES\nMissing case")
                hooks.strict_vote(phase, "timmy_architect", "PASS")
                report = self.status(hooks)
                self.assertEqual(report["review"]["completion"], "BLOCKED")
                self.assertIn("замечаниями", report["review"]["reason"])
                self.assertEqual(len(report["review"]["findings"]), 1)
                self.assertNotIn("next", report)
                hooks.denied(hooks.send("PreToolUse", **hooks.call(hooks.begin)))
                hooks.denied(hooks.review())
                hooks.confirm(hooks.send("Stop"))
                self.assertTrue(self.status(hooks)["review"]["parent_confirmed"])
                self.assertIsNone(hooks.store.read(hooks.run_id)["baseline"])
                hooks.tester.assert_not_called()

    def test_author_cannot_replace_the_second_reader_with_implementation(self):
        hooks = self.start()
        hooks.bind_client()
        hooks.strict_vote("[review]", "timmy_reviewer", "CHANGES\nMissing case")
        hooks.denied(hooks.send("PreToolUse", **hooks.call(hooks.begin)))
        self.assertEqual(self.status(hooks)["next"], "wait")
        hooks.strict_vote("[review]", "timmy_architect", "PASS")
        self.assertEqual(self.status(hooks)["review"]["completion"], "BLOCKED")
        hooks.tester.assert_not_called()

    def test_clean_read_only_review_cannot_supply_votes_for_implementation(self):
        hooks = self.start()
        hooks.bind_client()
        hooks.approve_reviews(client=True)
        self.assertEqual(self.status(hooks)["review"]["completion"], "READY")
        self.assertEqual(hooks.invoke(hooks.begin)["status"], "PASS")
        status = self.status(hooks)["review"]
        self.assertEqual((status["initial"], status["final"]), (0, 0))

    def test_parent_stop_waits_for_a_receipt_after_all_participants_finished(self):
        hooks = self.start()
        hooks.bind_client()
        self.assertEqual(hooks.invoke(hooks.submit_candidate())["status"], "PASS")
        hooks.approve_reviews(client=True)
        stop = hooks.send("Stop")
        report = self.status(hooks)
        self.assertEqual(report["next"], "wait")
        self.assertFalse(report["review"]["busy"])
        self.assertEqual(report["review"]["completion"], "PENDING")
        self.assertIn("Stop родителя", report["review"]["reason"])
        hooks.confirm(stop)
        report = self.status(hooks)
        self.assertNotIn("next", report)
        self.assertEqual(report["review"]["completion"], "PASS")

    def test_cli_tester_and_write_must_finish_before_another_command(self):
        hooks = self.start(test_hooks.GateHookTests)

        def status():
            return run_status(hooks.directory, hooks.root, hooks.run_id)

        tester = hooks.start_tester()
        self.assertEqual(status()["next"], "wait")
        self.assertIn("SubagentStop", status()["review"]["reason"])
        hooks.finish(tester, '{"assignment":"token","cases":[]}')
        self.assertEqual(status()["next"], "freeze")
        self.assertEqual(hooks.write(), {})
        waiting = status()
        self.assertEqual(waiting["next"], "wait")
        self.assertNotIn("ticket", waiting)
        self.assertNotIn("requirements", waiting)
        self.assertIn("PostToolUse", waiting["review"]["reason"])
        hooks.write("PostToolUse")
        self.assertEqual(status()["next"], "freeze")


class CliTicketTests(unittest.TestCase):
    def setUp(self):
        self.hooks = test_gate_mcp.GateMcpTests()
        self.addCleanup(self.hooks.doCleanups)
        self.hooks.setUp(transport="cli")
        self.requirements = [self.hooks.requirement]
        self.assertEqual(self.status()["next"], "begin")
        self.ticket = self.cli("begin", requirements=self.requirements)["ticket"]

    def cli(self, action, **data):
        hooks = self.hooks
        call = hooks.call(dict(command=f"timmy-gate {action} --run {hooks.run_id}"), "Bash")
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        result = execute(hooks.directory, hooks.root, action, hooks.run_id, data)
        hooks.send("PostToolUse", **call, tool_response={"exit_code": 0})
        self.assertEqual(result["status"], "PASS")
        return result

    def status(self):
        hooks = self.hooks
        return run_status(hooks.directory, hooks.root, hooks.run_id)

    def compact(self):
        context = self.hooks.send("SessionStart", source="compact")["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"timmy-gate status --run {self.hooks.run_id}", context)
        return self.status()

    def launch(self, ticket):
        args = dict(agent_type="timmy_tester", task_name="tester_" + ticket, fork_turns="none")
        call = self.hooks.call(args, "spawn_agent")
        self.assertEqual(self.hooks.send("PreToolUse", **call), {})
        return call

    def receive_packet(self, report, ticket):
        self.assertEqual(report["next"], "spawn_tester")
        self.assertEqual(report["ticket"], ticket)
        self.assertEqual(report["requirements"], self.requirements)
        hooks = self.hooks
        call = self.launch(report["ticket"])
        child = dict(agent_type="timmy_tester", agent_id=call["tool_use_id"], turn_id="test")
        hooks.send("SubagentStart", **child)
        hooks.send("PostToolUse", **call, tool_response=child)
        context = hooks.send("SessionStart", source="compact", **child)
        self.assertNotIn(ticket, str(context))
        self.assertNotIn(hooks.requirement["expect"], str(context))
        waiting = self.status()
        self.assertEqual(waiting["next"], "wait")
        self.assertNotIn("ticket", waiting)
        packet = dict(assignment=ticket, gaps=[], questions=[], cases=[hooks.case])
        hooks.send("SubagentStop", **child, last_assistant_message=canonical(packet).decode())
        pending = self.compact()
        self.assertEqual(pending["next"], "freeze")
        self.assertEqual(pending.get("requirements"), self.requirements)
        self.assertEqual(pending.get("ticket"), ticket)
        self.assertNotIn("packet", pending)
        self.assertNotIn("cases", pending)
        self.assertNotIn("data", pending)
        return packet

    def finish_tester(self, report, ticket):
        packet = self.receive_packet(report, ticket)
        self.cli("freeze", packet=packet, requirements=report["requirements"])
        self.assertEqual(self.status()["next"], "check")

    def test_compaction_after_begin_recovers_unused_ticket(self):
        self.finish_tester(self.compact(), self.ticket)

    def test_new_tester_does_not_inherit_the_replaced_frozen_packet(self):
        self.finish_tester(self.status(), self.ticket)
        replacement = self.cli("begin", requirements=self.requirements, replace_ticket=self.ticket,
                               reason="Missing edge case")
        self.assertNotEqual(replacement["ticket"], self.ticket)
        self.finish_tester(self.compact(), replacement["ticket"])

    def test_lost_packet_can_be_replaced_before_edits(self):
        self.receive_packet(self.status(), self.ticket)
        pending = self.compact()
        registration = self.cli("begin", requirements=pending["requirements"])
        self.assertTrue(registration["reuse_packet"])
        self.assertEqual(registration["ticket"], self.ticket)
        replacement = self.cli("begin", requirements=pending["requirements"], replace_ticket=pending["ticket"],
                               reason="Lost original packet")
        self.assertNotEqual(replacement["ticket"], self.ticket)
        self.finish_tester(self.status(), replacement["ticket"])

    def test_begin_cannot_reissue_a_rejected_ticket(self):
        hooks = self.hooks
        call = self.launch(self.ticket)
        hooks.send("PostToolUse", **call, tool_response={"error": "agent unavailable"})
        with self.assertRaisesRegex(ValueError, "replace_ticket"):
            execute(hooks.directory, hooks.root, "begin", hooks.run_id, {"requirements": self.requirements})

    def test_compaction_after_failed_launch_recovers_replacement_input(self):
        call = self.launch(self.ticket)
        self.hooks.send("PostToolUse", **call, tool_response={"error": "agent unavailable"})
        report = self.compact()
        self.assertEqual(report["next"], "replace_ticket")
        self.assertNotIn("ticket", report)
        self.assertEqual(report["data"]["replace_ticket"], self.ticket)
        self.assertTrue(report["data"]["reason"].strip())
        replacement = self.cli("begin", **report["data"])
        self.assertNotEqual(replacement["ticket"], self.ticket)
        self.finish_tester(self.status(), replacement["ticket"])
