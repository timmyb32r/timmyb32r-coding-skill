"""An acknowledged cancellation cannot consume a client's Stop marker."""

from itertools import product
import unittest

import test_gate_session
import test_hooks
from review_hook import review_status

REVIEWER, ARCHITECT = test_hooks.ROLES
INITIAL = "[review]"


class CancellationConfirmationTests(unittest.TestCase):
    def begin(self):
        client = test_gate_session.ManagedParticipantTests()
        self.addCleanup(client.doCleanups)
        client.setUp()
        hooks = client.trace
        hooks.publish()
        hooks.write("PostToolUse")
        return client

    def start(self, client, role):
        hooks = client.trace
        launch = hooks.pending_launch(role, INITIAL, identified=True)
        child = dict(agent_type=role, agent_id=role, turn_id="active")
        client.record(kind="launch", call=launch["tool_use_id"], agent=role, parent_turn="parent")
        hooks.send("PostToolUse", **launch, tool_response=child)
        hooks.send("SubagentStart", **child)
        return child

    def stop(self, client, child, message):
        response = client.trace.send("SubagentStop", **child, last_assistant_message=message)
        self.assertIn("systemMessage", response)
        return dict(kind="stop", agent=child["agent_id"], parent=False, turn=child["turn_id"],
                    marker=response["systemMessage"].split()[1])

    def test_worker_stop_is_confirmed_once_without_restoring_write_access(self):
        for order in ("confirm_first", "close_first", "close_before_stop"):
            with self.subTest(order=order):
                client = self.begin()
                hooks = client.trace
                child = self.start(client, "worker")
                close = dict(tool_name="close_agent", tool_use_id="c", tool_input={"id": "worker"})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                if order != "close_before_stop":
                    receipt = self.stop(client, child, "done")
                if order == "confirm_first":
                    client.record(**receipt)
                hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                hooks.denied(hooks.write(**child))
                if order == "close_before_stop":
                    receipt = self.stop(client, child, "done")
                if order != "confirm_first":
                    hooks.denied(hooks.send("PreToolUse", **hooks.launch_call(REVIEWER, INITIAL, identified=True)))
                    client.record(**receipt)
                hooks.denied(hooks.write(**child))
                hooks.pending_launch(REVIEWER, INITIAL, identified=True)
                with self.assertRaisesRegex(ValueError, "последней остановки"):
                    client.record(**receipt)

    def test_confirmed_cancellation_keeps_objections_but_never_grants_a_vote(self):
        for order, message in product(("confirm_first", "close_first", "close_before_stop"),
                                      ("PASS", "CHANGES\nwrong result", "DISPUTED")):
            with self.subTest(order=order, message=message):
                client = self.begin()
                hooks = client.trace
                peer = self.start(client, ARCHITECT)
                client.record(**self.stop(client, peer, "PASS"))
                child = self.start(client, REVIEWER)
                close = dict(tool_name="close_agent", tool_use_id="c", tool_input={"id": REVIEWER})
                self.assertEqual(hooks.send("PreToolUse", **close), {})
                if order != "close_before_stop":
                    receipt = self.stop(client, child, message)
                if order == "confirm_first":
                    client.record(**receipt)
                hooks.send("PostToolUse", **close, tool_response={"status": "closed"})
                if order == "close_before_stop":
                    receipt = self.stop(client, child, message)
                if order != "confirm_first":
                    client.record(**receipt)
                status = review_status(hooks.directory, client.key)
                if message == "PASS":
                    self.assertEqual(status["initial"], 1)
                    self.assertEqual(status["roles"][REVIEWER], "CANCELLED")
                elif message.startswith("CHANGES"):
                    self.assertEqual(status["initial"], 0)
                    self.assertEqual(len(status["findings"]), 1)
                else:
                    self.assertEqual(status["completion"], "DISPUTED")
