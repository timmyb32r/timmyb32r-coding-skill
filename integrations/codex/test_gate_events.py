"""An app-server operation requires its own hook deliveries before approval."""

import unittest
from itertools import product

import test_gate_client
from gate.persistence import receipt


class OperationTests(unittest.TestCase):
    def fixture(self):
        hooks = test_gate_client.ClientTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        return hooks

    def operation(self, kind="commandExecution", *, owner="parent", turn="turn", call="call", **fields):
        item = dict(type=kind, id=call, **fields)
        for stage in ("started", "completed"):
            yield dict(method="item/" + stage, params=dict(threadId=owner, turnId=turn, item=item))

    def test_missing_tool_deliveries_cannot_confirm_an_answer(self):
        for kind, fields in (("commandExecution", {"command": "make"}),
                             ("fileChange", {"changes": []}),
                             ("mcpToolCall", {"server": "service", "tool": "save"}),
                             ("dynamicToolCall", {"tool": "save"})):
            with self.subTest(kind=kind):
                hooks = self.fixture()

                def trace():
                    yield from self.operation(kind, **fields)
                    yield from hooks.stop()
                    yield test_gate_client.finish()

                with self.assertRaisesRegex(ValueError, "PreToolUse"):
                    hooks.run_review(trace())
                report = hooks.status()
                self.assertEqual(report["completion"], "BLOCKED")
                self.assertFalse(report["parent_confirmed"])
                self.assertEqual(receipt(hooks.directory, hooks.root, report["run"])["status"], "BLOCKED")

    def test_only_the_two_matching_hooks_can_confirm_a_read(self):
        for missing, mismatch in product(("", "PreToolUse", "PostToolUse"), ("", "owner", "turn", "call", "kind")):
            if missing and mismatch:
                continue
            with self.subTest(missing=missing, mismatch=mismatch):
                hooks = self.fixture()

                def trace():
                    call = dict(tool_name="Bash", tool_use_id="call", tool_input={"command": "cat file"})
                    if mismatch == "owner":
                        call.update(agent_id="peer", agent_type="worker")
                    if mismatch == "call":
                        call.update(tool_use_id="other")
                    if missing != "PreToolUse":
                        hooks.send("PreToolUse", **call)
                    yield from self.operation("fileChange" if mismatch == "kind" else "commandExecution", command="cat file")
                    if missing != "PostToolUse":
                        hooks.send("PostToolUse", **dict(call, turn_id="other" if mismatch == "turn" else "turn"),
                                   tool_response={"exit_code": 0})
                    yield from hooks.stop()
                    yield test_gate_client.finish()

                if missing or mismatch:
                    with self.assertRaisesRegex(ValueError, missing or "ToolUse"):
                        hooks.run_review(trace())
                    self.assertFalse(hooks.status()["parent_confirmed"])
                else:
                    self.assertEqual(hooks.run_review(trace())["status"], "ANSWER")

    def test_dynamic_read_is_observable_and_not_a_write(self):
        hooks = self.fixture()

        def trace():
            call = dict(tool_name="functions.read_file", tool_use_id="call", tool_input={"path": "file"})
            self.assertEqual(hooks.send("PreToolUse", **call), {})
            yield from self.operation("dynamicToolCall", namespace="functions", tool="read_file")
            hooks.send("PostToolUse", **call, tool_response={})
            yield from hooks.stop()
            yield test_gate_client.finish()

        self.assertEqual(hooks.run_review(trace())["status"], "ANSWER")

    def test_allowed_status_after_rejection_keeps_the_reason_and_the_message(self):
        for action, verdict in product(("status", "doctor"), ("DISPUTED", "CHANGES")):
            with self.subTest(action=action, verdict=verdict):
                hooks = self.fixture()

                def trace():
                    yield from hooks.review("[review]", "timmy_reviewer", verdict + "\nCannot accept")
                    if verdict == "CHANGES":
                        yield from hooks.review("[review]", "timmy_architect", "PASS")
                    call = dict(tool_name="mcp__timmy__gate", tool_use_id="call", tool_input={"action": action})
                    self.assertEqual(hooks.send("PreToolUse", **call), {})
                    yield from self.operation("mcpToolCall", server="timmy", tool="gate")
                    hooks.send("PostToolUse", **call, tool_response={"status": "BLOCKED"})
                    yield from self.operation("agentMessage", call="explanation", text="Review blocked")
                    yield from hooks.stop()
                    yield test_gate_client.finish()

                result = hooks.run_review(trace())
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn("предмет спора" if verdict == "DISPUTED" else "замечаниями", result["reason"])
                self.assertEqual(result["messages"], ["Review blocked"])
                self.assertTrue(hooks.status()["parent_confirmed"])

    def test_child_command_is_checked_even_after_the_thread_closed(self):
        actions = (
            ("Bash", {"command": "cat file"}, "commandExecution", {"command": "cat file"}),
            ("collaboration.send_message", {"target": "parent", "message": "Progress"},
             "dynamicToolCall", {"namespace": "collaboration", "tool": "send_message"}),
        )
        for (tool, args, kind, fields), pre, post in product(actions, (False, True), (False, True)):
            with self.subTest(tool=tool, pre=pre, post=post):
                hooks = self.fixture()

                def trace():
                    role = "timmy_reviewer"
                    agent, launch = hooks.review_call("[review]", role)
                    yield test_gate_client.launch(agent)
                    child = dict(agent_type=role, agent_id=agent, turn_id="child-turn")
                    hooks.send("SubagentStart", **child)
                    yield from hooks.hook("subagentStart", agent, "child-turn")
                    hooks.send("PostToolUse", **launch, tool_response={"agent_id": agent})
                    call = dict(child, tool_name=tool, tool_input=args, tool_use_id="child-call")
                    if pre:
                        self.assertEqual(hooks.send("PreToolUse", **call), {})
                    yield from self.operation(kind, owner=agent, turn="child-turn", call="child-call", **fields)
                    if post:
                        hooks.send("PostToolUse", **call, tool_response={"exit_code": 0} if tool == "Bash" else {})
                    stop = hooks.send("SubagentStop", **child, last_assistant_message="PASS")
                    yield from hooks.hook("subagentStop", agent, "child-turn", stop["systemMessage"].split()[1])
                    yield test_gate_client.finish(agent, "child-turn")
                    yield dict(method="thread/closed", params={"threadId": agent})
                    yield from hooks.review("[review]", "timmy_architect", "PASS")
                    yield from hooks.pair("[final-review]")
                    yield from hooks.stop()
                    yield test_gate_client.finish()

                if pre and post:
                    self.assertEqual(hooks.run_review(trace())["status"], "REVIEWED")
                else:
                    with self.assertRaisesRegex(ValueError, "PostToolUse" if pre else "PreToolUse"):
                        hooks.run_review(trace())
                    self.assertFalse(hooks.status()["parent_confirmed"])
