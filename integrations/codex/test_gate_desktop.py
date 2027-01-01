"""Exercise rejected Desktop launches through the installed hook's event boundary."""

import json
import sqlite3
import unittest
from itertools import permutations, product
from unittest.mock import patch

import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER, ARCHITECT = test_hooks.ROLES
ROOT_AGENT = "/root"


def patch_request(home, event, call, *, wrapped=False, duplicate=False):
    """Codex writes the request before PreToolUse and the refusal after it."""
    thread, turn = event["session_id"], event["turn_id"]
    path = home / "sessions/2026/12/29" / f"rollout-2026-12-29T15-52-17-{thread}.jsonl"
    path.parent.mkdir(parents=True)
    event["transcript_path"] = str(path)
    command = "*** Begin Patch\n*** Update File: fixture\n@@\n-missing\n+new\n*** End Patch"
    if duplicate:
        command = command.replace("*** End Patch", "*** Update File: fixture\n@@\n-new\n+other\n*** End Patch")
    request = dict(tool_name="apply_patch", tool_use_id=call, tool_input={"command": command})
    session = dict(type="session_meta", ordinal=0, payload=dict(id=thread, session_id=thread, cwd=event["cwd"]))
    metadata = dict(internal_chat_message_metadata_passthrough=dict(turn_id=turn),
                    call_id="outer" if wrapped else call)
    item = dict(type="custom_tool_call", name="apply_patch", input=command, **metadata)
    if wrapped:
        item.update(name="exec", input=f"text(await tools.apply_patch(`{command}`))\n")
    entry = dict(type="response_item", ordinal=13, payload=item,
                 metadata=dict(history_sequence=8, client_authored=False))
    path.write_text(json.dumps(session) + "\n" + json.dumps(entry) + "\n")
    error = f"apply_patch verification failed: Failed to find expected lines in {event['cwd']}/fixture:\nmissing"
    if duplicate:
        error = f"apply_patch verification failed: invalid patch: multiple operations target {event['cwd']}/fixture"
    if wrapped:
        error = [dict(type="input_text", text="Script failed\nWall time 0.1 seconds\nOutput:\n"),
                 dict(type="input_text", text="Script error:\n" + error)]
    output = dict(type="custom_tool_call_output", output=error, **metadata)
    refusal = dict(type="response_item", ordinal=14, payload=output,
                   metadata=dict(history_sequence=9, client_authored=False))
    return request, path, refusal


class DesktopLaunchTests(unittest.TestCase):
    def trace(self, phase=INITIAL):
        hooks = test_hooks.HookTests()
        hooks.setUp()
        self.addCleanup(hooks.doCleanups)
        self.enterContext(patch.dict("os.environ", CODEX_HOME=str(hooks.directory)))
        if phase == FINAL:
            hooks.complete_pair(INITIAL)
        return hooks

    def test_patch_refusal_releases_only_the_original_call(self):
        for fault in ("", "turn", "call", "error", "incomplete", "rotated", "unsafe", "command", "thread", "late"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                hooks.root["cwd"] = str(hooks.directory.resolve())
                hooks.send("UserPromptSubmit", prompt="Edit fixture")
                request, path, refusal = patch_request(hooks.directory, hooks.root, "edit")
                if fault in ("command", "thread"):
                    path.write_text(path.read_text().replace("missing" if fault == "command" else "session-a", "other"))
                hooks.send("PreToolUse", **request)
                self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                output = refusal["payload"]
                if fault == "turn":
                    output["internal_chat_message_metadata_passthrough"]["turn_id"] = "other"
                if fault == "call":
                    output["call_id"] = "other"
                if fault == "error":
                    output["output"] = "patch failed after writing"
                if fault == "rotated":
                    path.rename(path.with_suffix(".old"))
                    path.write_bytes(path.with_suffix(".old").read_bytes())
                if fault == "unsafe":
                    path.chmod(0o666)
                with path.open("a") as log:
                    log.write(json.dumps(refusal) + ("" if fault == "incomplete" else "\n"))
                if fault == "late":
                    hooks.complete_pair(INITIAL)
                    hooks.send("PostToolUse", **request, tool_response={"status": "completed"})
                    self.assertTrue(review_status(hooks.directory, digest(hooks.root["session_id"]))["closed"])
                elif fault:
                    self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                else:
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_escaped_go_patch_refusal_releases_only_the_exact_command(self):
        for fault in ("", "different", "interpolation", "unsupported"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                hooks.root["cwd"] = str(hooks.directory.resolve())
                hooks.send("UserPromptSubmit", prompt="Edit fixture")
                request, path, refusal = patch_request(hooks.directory, hooks.root, "exec-inner", wrapped=True)
                lines = path.read_text().splitlines()
                entry = json.loads(lines[1])
                command = request["tool_input"]["command"].replace("new", r'`id` + "\n"')
                literal = command.replace("\\", "\\\\").replace("`", "\\`")
                if fault == "different":
                    literal = literal.replace("id", "other")
                if fault == "interpolation":
                    command += "\u0024{value}"
                    literal += "\u0024{value}"
                if fault == "unsupported":
                    literal = literal.replace("id", r"\x69d")
                entry["payload"]["input"] = "text(await tools.apply_patch(`" + literal + "`))"
                path.write_text(lines[0] + "\n" + json.dumps(entry) + "\n")
                request["tool_input"]["command"] = command
                hooks.send("PreToolUse", **request)
                with path.open("a") as log:
                    log.write(json.dumps(refusal) + "\n")
                if fault:
                    self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                else:
                    hooks.complete_pair(INITIAL)

    def test_double_quoted_patch_refusal_requires_the_exact_literal_and_linked_usage(self):
        for fault in ("", "different", "dynamic", "extra"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                hooks.root["cwd"] = str(hooks.directory.resolve())
                hooks.send("UserPromptSubmit", prompt="Edit fixture")
                request, path, refusal = patch_request(hooks.directory, hooks.root, "exec-inner", wrapped=True)
                lines = path.read_text().splitlines()
                entry = json.loads(lines[1])
                command = request["tool_input"]["command"]
                literal = json.dumps(command)
                if fault == "different":
                    literal = json.dumps(command.replace("new", "other"))
                if fault == "dynamic":
                    literal = json.dumps(command[:-1]) + ' + "h"'
                script = "text(await tools.apply_patch(" + literal + "));\n"
                if fault == "extra":
                    script += "text(1);"
                entry["payload"]["input"] = script
                path.write_text(lines[0] + "\n" + json.dumps(entry) + "\n")
                hooks.send("PreToolUse", **request)
                thread, turn = hooks.root["session_id"], hooks.root["turn_id"]
                usage = dict(type="token_usage_record", ordinal=14, payload=dict(
                    session_id=thread, thread_id=thread, turn_id=turn, root_turn_id=turn))
                refusal["ordinal"] += 1
                with path.open("a") as log:
                    log.write(json.dumps(usage) + "\n" + json.dumps(refusal) + "\n")
                if fault:
                    self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                else:
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_direct_await_patch_refusal_releases_only_one_literal_call(self):
        for form in ("direct", "formatted", "two_calls", "dynamic", "extra"):
            with self.subTest(form=form):
                hooks = self.trace()
                hooks.root["cwd"] = str(hooks.directory.resolve())
                hooks.send("UserPromptSubmit", prompt="Edit fixture")
                request, path, refusal = patch_request(hooks.directory, hooks.root, "exec-inner", wrapped=True)
                lines = path.read_text().splitlines()
                entry = json.loads(lines[1])
                literal = json.dumps(request["tool_input"]["command"])
                call = f"await tools.apply_patch({literal})"
                script = {
                    "direct": call + ";",
                    "formatted": f"text(\n  await tools.apply_patch(\n    {literal}\n  )\n);",
                    "two_calls": call + "; " + call,
                    "dynamic": "await tools.apply_patch(load('patch'))",
                    "extra": f"text({call}, 1)",
                }[form]
                entry["payload"]["input"] = script
                path.write_text(lines[0] + "\n" + json.dumps(entry) + "\n")
                hooks.send("PreToolUse", **request)
                with path.open("a") as log:
                    log.write(json.dumps(refusal) + "\n")
                if form in {"direct", "formatted"}:
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})
                else:
                    self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))

    def test_only_a_single_literal_exec_patch_can_release_its_inner_call(self):
        invalid_ids = {"null_id": None, "numeric_id": 0, "empty_id": "", "blank_id": "  "}
        for fault in ("", "extra", "interpolation", "different", "other_call", "other_turn", "extra_output", "usage",
                      *invalid_ids):
            with self.subTest(fault=fault):
                hooks = self.trace()
                hooks.root["cwd"] = str(hooks.directory.resolve())
                hooks.send("UserPromptSubmit", prompt="Edit fixture")
                request, path, refusal = patch_request(hooks.directory, hooks.root, "exec-inner", wrapped=True)
                script = path.read_text()
                if fault in invalid_ids:
                    outer = invalid_ids[fault]
                    path.write_text(script.replace('"outer"', json.dumps(outer)))
                    refusal["payload"]["call_id"] = outer
                if fault == "extra":
                    path.write_text(script.replace("text(await", "text(1); text(await"))
                if fault == "interpolation":
                    request["tool_input"]["command"] += "${expression}"
                    path.write_text(script.replace("`))", "${expression}`))"))
                if fault == "different":
                    request["tool_input"]["command"] += "\n"
                hooks.send("PreToolUse", **request)
                output = refusal["payload"]
                if fault == "other_call":
                    output["call_id"] = "other"
                if fault == "other_turn":
                    output["internal_chat_message_metadata_passthrough"]["turn_id"] = "other"
                if fault == "extra_output":
                    output["output"].insert(1, dict(type="input_text", text="another operation"))
                if fault == "usage":
                    refusal["ordinal"] += 1
                    usage = dict(type="token_usage_record", ordinal=14, payload=dict(
                        session_id="session-a", thread_id="session-a", turn_id="other", root_turn_id="turn-1"))
                    with path.open("a") as log:
                        log.write(json.dumps(usage) + "\n")
                with path.open("a") as log:
                    log.write(json.dumps(refusal) + "\n")
                if fault:
                    self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                else:
                    hooks.complete_pair(INITIAL)

    def test_duplicate_target_refusal_allows_retry_only_for_the_duplicated_path(self):
        for fault in ("", "single", "wrong_path", "partial"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                hooks.root["cwd"] = str(hooks.directory.resolve())
                hooks.send("UserPromptSubmit", prompt="Edit fixture")
                request, path, refusal = patch_request(hooks.directory, hooks.root, "exec-edit",
                                                       wrapped=True, duplicate=fault != "single")
                hooks.send("PreToolUse", **request)
                answer = refusal["payload"]["output"][1]
                if fault == "single":
                    answer["text"] = ("Script error:\napply_patch verification failed: invalid patch: "
                                      f"multiple operations target {hooks.root['cwd']}/fixture")
                elif fault == "wrong_path":
                    answer["text"] = answer["text"].replace("/fixture", "/unrelated")
                elif fault == "partial":
                    answer["text"] += "\npartial write"
                with path.open("a") as log:
                    log.write(json.dumps(refusal) + "\n")
                if fault:
                    self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                else:
                    hooks.complete_pair(INITIAL)

    def test_one_exec_refusal_cannot_release_two_inner_calls(self):
        hooks = self.trace()
        hooks.root["cwd"] = str(hooks.directory.resolve())
        hooks.send("UserPromptSubmit", prompt="Edit fixture")
        request, path, refusal = patch_request(hooks.directory, hooks.root, "exec-first", wrapped=True)
        other = dict(request, tool_use_id="exec-second")
        hooks.send("PreToolUse", **request)
        hooks.send("PreToolUse", **other)
        with path.open("a") as log:
            log.write(json.dumps(refusal) + "\n")
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.send("PostToolUse", **other, tool_response={"status": "completed"})
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))

    def worker_commands(self, hooks, count=1):
        worker = hooks.new_agent("worker")
        launch = hooks.pending_launch("worker", INITIAL, identified=True)
        hooks.send("PostToolUse", **launch, tool_response=worker)
        hooks.send("SubagentStart", **worker)
        calls = [dict(worker, tool_name="exec_command", tool_use_id=f"job-{i}", tool_input={"cmd": "make check"})
                 for i in range(count)]
        for call in calls:
            self.assertEqual(hooks.send("PreToolUse", **call), {})
        return worker, calls

    def index_command(self, hooks, call, **changes):
        item = dict(type="commandExecution", id=call["tool_use_id"], source="unifiedExecStartup",
                    status="completed", exitCode=0)
        item.update(changes)
        db = sqlite3.connect(hooks.directory / "thread_history_1.sqlite")
        self.addCleanup(db.close)
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS thread_items(thread_id, turn_id, item_id, item_type, item_json)")
            db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                       (call["agent_id"], call["turn_id"], call["tool_use_id"], "commandExecution", json.dumps(item)))

    def index_turn(self, hooks, parent, child=None, *, status="completed", end=10, marker=True, **fields):
        thread, turn = parent["session_id"], parent["turn_id"]
        agent = child["agent_id"] if child else thread
        work = child["turn_id"] if child else turn
        db = sqlite3.connect(hooks.directory / "thread_history_1.sqlite")
        self.addCleanup(db.close)
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS thread_turns("
                       "thread_id, turn_id, root_turn_id, status, completed_at, PRIMARY KEY(thread_id,turn_id))")
            db.execute("INSERT OR REPLACE INTO thread_turns VALUES (?,?,?,?,?)", (agent, work, turn, status, end))
            if child and marker:
                item_id = "subagent-completed-" + work
                item = dict(type="subAgentActivity", kind="completed", id=item_id, agentThreadId=agent)
                item.update(fields)
                db.execute("CREATE TABLE IF NOT EXISTS thread_items(thread_id, turn_id, item_id, item_type, item_json)")
                db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                           (thread, turn, item_id, "subAgentActivity", json.dumps(item)))

    def test_current_parent_recovers_only_matching_exits_before_review(self):
        hooks = self.trace()
        parent = dict(agent_id=hooks.root["session_id"], turn_id=hooks.root["turn_id"])
        for name in ("first", "second"):
            call = dict(tool_name="exec_command", tool_use_id=name, tool_input={"cmd": "make check"})
            hooks.send("PreToolUse", **call)
            self.index_command(hooks, dict(call, **parent))
        self.assertIn("spawn_agent", hooks.send("Stop", hook_run_id="review")["reason"])
        hooks.complete_pair(INITIAL, identified=True)
        call = dict(call, tool_use_id="last")
        hooks.send("PreToolUse", **call)
        self.index_command(hooks, dict(call, agent_id=parent["agent_id"], turn_id="other"))
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        self.index_command(hooks, dict(call, **parent), status="failed", exitCode=1)
        hooks.complete_pair(INITIAL, identified=True)
        hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})
        self.assertEqual(review_status(hooks.directory, digest(parent["agent_id"]))["completion"], "PASS")

    def test_next_parent_call_reconciles_only_the_indexed_exit(self):
        hooks = self.trace()
        parent = dict(agent_id=hooks.root["session_id"], turn_id=hooks.root["turn_id"])
        call = dict(tool_name="exec_command", tool_use_id="build", tool_input={"cmd": "make check"})
        hooks.send("PreToolUse", **call)
        self.index_command(hooks, dict(call, **parent), status="failed", exitCode=1)
        hooks.send("PreToolUse", tool_name="view_image", tool_use_id="inspect", tool_input={"path": "result"})
        state = review_status(hooks.directory, digest(parent["agent_id"]))
        self.assertFalse(state["busy"])
        self.assertEqual((state["initial"], state["final"]), (0, 0))
        hooks.complete_pair(INITIAL, identified=True)
        hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})
        self.assertEqual(review_status(hooks.directory, digest(parent["agent_id"]))["completion"], "PASS")

    def test_parent_read_does_not_release_unknown_or_running_commands(self):
        hooks = self.trace()
        parent = dict(agent_id=hooks.root["session_id"], turn_id=hooks.root["turn_id"])
        call = dict(tool_name="exec_command", tool_use_id="build", tool_input={"cmd": "make check"})
        hooks.send("PreToolUse", **call)
        self.index_command(hooks, {**call, **parent, "turn_id": "other"})
        hooks.send("PreToolUse", tool_name="view_image", tool_use_id="inspect", tool_input={"path": "result"})
        self.assertTrue(review_status(hooks.directory, digest(parent["agent_id"]))["busy"])
        hooks.send("PostToolUse", **call, tool_response={"session_id": 9})
        self.index_command(hooks, dict(call, **parent))
        hooks.send("PreToolUse", tool_name="view_image", tool_use_id="again", tool_input={"path": "result"})
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))

    def test_completed_worker_and_previous_parent_recover_before_both_reviews(self):
        hooks = self.trace()
        worker, (job,) = self.worker_commands(hooks)
        self.index_command(hooks, job)
        parent = hooks.root.copy()
        calls = []
        for name in ("first", "second"):
            call = dict(tool_name="exec_command", tool_use_id=name, tool_input={"cmd": "make check"})
            self.assertEqual(hooks.send("PreToolUse", **call), {})
            calls.append(dict(call, agent_id=parent["session_id"], turn_id=parent["turn_id"]))
        self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.root["turn_id"] = "next"
        hooks.send("UserPromptSubmit", prompt="Finish review")
        for call in calls:
            self.index_command(hooks, call)
        self.index_turn(hooks, parent, worker)
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        self.index_turn(hooks, parent)
        hooks.complete_pair(INITIAL, identified=True)
        hooks.finish(**worker)  # Delayed real notification does not withdraw either vote.
        self.assertIn(FINAL, hooks.send("Stop")["reason"])
        hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})
        status = review_status(hooks.directory, digest(parent["session_id"]))
        self.assertEqual((status["initial"], status["final"], status["completion"]), (2, 2, "PASS"))

    def test_interrupted_previous_pair_frees_roles_without_votes(self):
        self.check_interrupted_pair(marked=False)

    def test_interrupted_previous_pair_frees_roles_with_a_marked_retry(self):
        self.check_interrupted_pair(marked=True)

    def check_interrupted_pair(self, *, marked):
        hooks = self.trace()
        hooks.complete_pair(INITIAL, "CHANGES")
        if marked:
            hooks.failed_launch(REVIEWER, INITIAL)
            reviewer = hooks.new_agent(REVIEWER)
            hooks.retry(REVIEWER, INITIAL, origin=reviewer)
            hooks.send("SubagentStart", **reviewer)
            previous = [reviewer]
        else:
            previous = hooks.launch_pair(INITIAL, identified=True)
        parent = hooks.root.copy()
        self.index_turn(hooks, parent)
        for reviewer in previous:
            self.index_turn(hooks, parent, reviewer, status="interrupted", marker=False)
        self.assertIn("уже участвует", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.root["turn_id"] = "next"
        hooks.send("UserPromptSubmit", prompt="Finish review")
        if marked:
            current = [hooks.new_agent(REVIEWER), hooks.new_agent(ARCHITECT)]
            marker = hooks.retry(REVIEWER, INITIAL, origin=current[0])
            hooks.send("SubagentStart", **current[0])
            hooks.launch(current[1])
        else:
            current = hooks.launch_pair(INITIAL, identified=True)
        for reviewer in previous:
            hooks.finish(**reviewer)
        status = review_status(hooks.directory, digest(parent["session_id"]))
        self.assertEqual((status["initial"], status["final"], status["rejected_rounds"]), (0, 0, 1))
        hooks.finish("PASS\n" + marker if marked else "PASS", **current[0])
        hooks.finish(**current[1])
        if marked:
            hooks.complete_marked_pair(REVIEWER, FINAL)
        else:
            hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})

    def test_only_the_interrupted_previous_reviewer_turn_can_free_a_role(self):
        for fault in ("session", "parent", "agent", "turn", "active", "end", "completed", "resumed"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                reviewer, _ = hooks.launch_pair(INITIAL, identified=True)
                parent = hooks.root.copy()
                if fault == "session":
                    parent["session_id"] = "other"
                if fault == "parent":
                    parent["turn_id"] = "other"
                if fault == "agent":
                    reviewer["agent_id"] = "other"
                if fault == "turn":
                    reviewer["turn_id"] = "other"
                self.index_turn(hooks, parent)
                status = {"active": "inProgress", "completed": "completed"}.get(fault, "interrupted")
                self.index_turn(hooks, parent, reviewer, status=status, end=None if fault == "end" else 10, marker=False)
                if fault == "resumed":
                    self.index_turn(hooks, parent, dict(reviewer, turn_id="again"),
                                    status="inProgress", end=None, marker=False)
                hooks.root["turn_id"] = "next"
                hooks.send("UserPromptSubmit", prompt="Finish review")
                self.assertIn("уже участвует", hooks.denied_launch(REVIEWER, INITIAL))

    def test_indexed_resume_blocks_recovery_before_its_start_arrives(self):
        hooks = self.trace()
        worker, _ = self.worker_commands(hooks, 0)
        self.index_turn(hooks, hooks.root, worker)
        resumed = dict(worker, turn_id="resumed")
        self.index_turn(hooks, hooks.root, resumed, status="inProgress", end=None, marker=False)
        self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.send("SubagentStart", **resumed)
        self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
        self.index_turn(hooks, hooks.root, resumed)
        hooks.complete_pair(INITIAL, identified=True)
        hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})

    def test_only_the_completed_worker_turn_is_recovered(self):
        hooks = self.trace()
        worker, _ = self.worker_commands(hooks, 0)
        self.index_turn(hooks, hooks.root, worker)
        hooks.complete_pair(INITIAL)
        resumed = dict(worker, turn_id="resumed")
        hooks.send("SubagentStart", **resumed)
        self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
        self.index_turn(hooks, hooks.root, resumed)
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_indexed_resume_after_recovery_invalidates_both_reviews(self):
        for boundary, same_turn in product(("launch", "stop"), (True, False)):
            with self.subTest(boundary=boundary, same_turn=same_turn):
                hooks = self.trace()
                worker, _ = self.worker_commands(hooks, 0)
                self.index_turn(hooks, hooks.root, worker)
                self.index_turn(hooks, hooks.root, dict(worker, agent_id="other", turn_id="parallel"),
                                status="inProgress", end=None, marker=False)
                hooks.complete_pair(INITIAL)
                if boundary == "stop":
                    hooks.complete_pair(FINAL)
                resumed = worker if same_turn else dict(worker, turn_id="resumed")
                self.index_turn(hooks, hooks.root, resumed, status="inProgress", end=None, marker=False)
                if boundary == "launch":
                    hooks.denied_launch(REVIEWER, FINAL)
                else:
                    self.assertEqual(hooks.send("Stop", hook_run_id="waiting")["decision"], "block")
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertEqual((status["initial"], status["final"], status["busy"]), (0, 0, True))
                hooks.send("SubagentStart", **resumed)
                self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
                self.index_turn(hooks, hooks.root, resumed)
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop", hook_run_id="done"), {})

    def test_completion_cannot_replace_the_first_start_or_a_second_worker_stop(self):
        hooks = self.trace()
        active, _ = self.worker_commands(hooks, 0)
        child = hooks.new_agent("explorer")
        call = hooks.pending_launch("explorer", INITIAL, identified=True)
        hooks.send("PostToolUse", **call, tool_response={"task_name": call["tool_input"]["task_name"]})
        self.index_turn(hooks, hooks.root, child)
        db = sqlite3.connect(hooks.directory / "thread_history_1.sqlite")
        self.addCleanup(db.close)
        item = dict(type="subAgentActivity", kind="started", id=call["tool_use_id"], agentThreadId=child["agent_id"])
        with db:
            db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                       (hooks.root["session_id"], hooks.root["turn_id"], item["id"], item["type"], json.dumps(item)))
        self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.send("SubagentStart", **child)
        self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.finish(**active)
        hooks.complete_pair(INITIAL)

    def test_stop_rechecks_a_late_exit_after_the_worker_finished(self):
        hooks = self.trace()
        worker, (job,) = self.worker_commands(hooks)
        self.index_turn(hooks, hooks.root, worker)
        self.assertIn("PostToolUse", hooks.send("Stop", hook_run_id="waiting")["reason"])
        self.index_command(hooks, job, status="failed", exitCode=1)
        self.assertIn("spawn_agent", hooks.send("Stop", hook_run_id="retry")["reason"])
        hooks.complete_pair(INITIAL)

    def test_worker_stop_needs_matching_desktop_evidence(self):
        for fault in ("session", "worker", "turn", "marker", "kind", "id", "agent", "type", "running", "end"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                worker, _ = self.worker_commands(hooks, 0)
                parent = dict(hooks.root, session_id="unrelated") if fault == "session" else hooks.root
                child = dict(worker, **{"worker": dict(agent_id="other"), "turn": dict(turn_id="earlier")}.get(fault, {}))
                fields = {"marker": dict(marker=False), "kind": dict(kind="started"), "id": dict(id="other"),
                          "agent": dict(agentThreadId="other"), "type": dict(type="agentMessage"),
                          "running": dict(status="inProgress"), "end": dict(end=None)}
                self.index_turn(hooks, parent, child, **fields.get(fault, {}))
                self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))

    def test_completed_worker_neither_stops_a_process_nor_counts_as_a_review(self):
        hooks = self.trace()
        worker, (job,) = self.worker_commands(hooks)
        hooks.send("PostToolUse", **job, tool_response={"session_id": 47})
        self.index_command(hooks, job)
        self.index_turn(hooks, hooks.root, worker)
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        poll = dict(worker, tool_name="write_stdin", tool_use_id="poll", tool_input={"session_id": 47, "chars": ""})
        hooks.send("PreToolUse", **poll)
        hooks.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        reviewer = hooks.new_agent(REVIEWER)
        hooks.launch(reviewer)
        self.index_turn(hooks, hooks.root, reviewer)
        self.assertIn("SubagentStop", hooks.send("Stop")["reason"])
        self.assertEqual(review_status(hooks.directory, digest(hooks.root["session_id"]))["initial"], 0)

    def test_old_parent_needs_the_original_command_exit(self):
        hooks = self.trace()
        call = dict(tool_name="exec_command", tool_use_id="old", tool_input={"cmd": "make check"})
        self.assertIn("PostToolUse", hooks.send("PreToolUse", **call)["hookSpecificOutput"]["additionalContext"])
        parent = hooks.root.copy()
        self.index_turn(hooks, parent)
        self.index_command(hooks, dict(call, agent_id=parent["session_id"], turn_id="different"))
        hooks.root["turn_id"] = "next"
        hooks.send("UserPromptSubmit", prompt="Finish review")
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        self.index_command(hooks, dict(call, agent_id=parent["session_id"], turn_id=parent["turn_id"]))
        hooks.complete_pair(INITIAL)
        hooks.send("PostToolUse", **call, turn_id=parent["turn_id"], tool_response={"session_id": 9})
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        self.assertEqual(review_status(hooks.directory, digest(parent["session_id"]))["initial"], 0)

    def test_worker_stop_recovers_three_missing_posts_before_both_reviews(self):
        hooks = self.trace()
        worker, calls = self.worker_commands(hooks, 3)
        for call in calls:
            self.index_command(hooks, call)
        self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.finish(**worker)
        hooks.complete_pair(INITIAL, identified=True)
        self.assertIn(FINAL, hooks.send("Stop")["reason"])
        hooks.complete_pair(FINAL, identified=True)
        self.assertEqual(hooks.send("Stop"), {})
        self.assertEqual(review_status(hooks.directory, digest(hooks.root["session_id"]))["completion"], "PASS")

    def test_worker_exit_cannot_hide_a_late_process_or_supply_a_vote(self):
        hooks = self.trace()
        worker, (call,) = self.worker_commands(hooks)
        self.index_command(hooks, call, status="failed", exitCode=1)
        hooks.finish(**worker)
        hooks.complete_pair(INITIAL)
        hooks.send("PostToolUse", **call, tool_response={"session_id": 47})
        key = digest(hooks.root["session_id"])
        self.assertEqual(review_status(hooks.directory, key)["initial"], 0)
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        poll = dict(worker, tool_name="write_stdin", tool_use_id="poll", tool_input={"session_id": 47, "chars": ""})
        hooks.send("PreToolUse", **poll)
        hooks.send("PostToolUse", **poll, tool_response={"exit_code": 0})
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_project_worker_must_deliver_the_actual_post(self):
        hooks = test_hooks.GateHookTests()
        self.addCleanup(hooks.doCleanups)
        hooks.setUp()
        self.enterContext(patch.dict("os.environ", CODEX_HOME=str(hooks.directory)))
        hooks.publish()
        hooks.write("PostToolUse")
        worker = dict(agent_type="worker", agent_id="alice", turn_id="work")
        launch = dict(tool_name="spawn_agent", tool_use_id="launch", tool_input={"agent_type": "worker"})
        self.assertEqual(hooks.send("PreToolUse", **launch), {})
        hooks.send("SubagentStart", **worker)
        hooks.send("PostToolUse", **launch, tool_response=worker)
        self.index_turn(hooks, hooks.event, worker)
        hooks.denied(hooks.launch(REVIEWER))
        self.assertIn("SubagentStop", review_status(hooks.directory, digest(hooks.event["session_id"]))["reason"])
        call = dict(worker, tool_name="Bash", tool_use_id="job", tool_input={"command": "make check"})
        self.assertEqual(hooks.send("PreToolUse", **call), {})
        self.index_command(hooks, call)
        with patch("review_hook.command_exits", side_effect=AssertionError):
            hooks.finish(worker)
            hooks.denied(hooks.launch(REVIEWER))
        hooks.send("PostToolUse", **call, tool_response={"exit_code": 0})
        hooks.pair()
        hooks.pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_worker_history_must_prove_each_exit_for_the_original_call(self):
        for fault in ("thread", "turn", "call", "id", "type", "source", "status", "code", "duplicate", "running", "missing"):
            with self.subTest(fault=fault):
                hooks = self.trace()
                worker, (first, last) = self.worker_commands(hooks, 2)
                self.index_command(hooks, first)
                fields = {"thread": {"agent_id": "other"}, "turn": {"turn_id": "other"},
                          "call": {"tool_use_id": "other"}}
                invalid = {"id": {"id": "other"}, "type": {"type": "agentMessage"},
                           "source": {"source": "unifiedExecInteraction"}, "status": {"status": "inProgress"},
                           "code": {"exitCode": False}}
                if fault != "missing":
                    self.index_command(hooks, {**last, **fields.get(fault, {})}, **invalid.get(fault, {}))
                if fault == "duplicate":
                    self.index_command(hooks, last, status="inProgress")
                if fault == "running":
                    hooks.send("PostToolUse", **last, tool_response={"session_id": 47})
                hooks.finish(**worker)
                self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
                if fault != "running":
                    hooks.send("PostToolUse", **last, tool_response={"exit_code": 0})
                    hooks.complete_pair(INITIAL)

    def reject(self, hooks, call, *, thread=None, turn=None, tool="collaborationspawn_agent",
               target="codex_core::tools::router", level="ERROR", error=None):
        # Codex Desktop dispatch errors can skip PostToolUse entirely.
        thread = thread or hooks.root["session_id"]
        turn = turn or hooks.root["turn_id"]
        task = call["tool_input"]["task_name"]
        error = error or f"agent path `{ROOT_AGENT}/{task}` already exists"
        body = (
            f"session_loop{{thread_id={thread}}}:dispatch_tool_call_with_code_mode_result{{"
            f"otel.name={tool} tool_name={tool} thread.id={thread} conversation.id={thread} "
            f'turn.id={turn} turn_id={turn} tool_source="direct" call_id="{call["tool_use_id"]}" '
            f'codex.tool.phase="dispatch" aborted=false}}:dispatch_tool_call_with_state: error={error}'
        )
        log = sqlite3.connect(hooks.directory / "logs_2.sqlite")
        self.addCleanup(log.close)
        with log:
            log.execute("CREATE TABLE IF NOT EXISTS logs(thread_id, target, level, feedback_log_body)")
            log.execute("INSERT INTO logs VALUES (?,?,?,?)", (thread, target, level, body))

    def test_refused_reviewer_can_be_replaced_without_losing_the_peer_or_accepting_a_stale_vote(self):
        for phase in INITIAL, FINAL:
            with self.subTest(phase=phase):
                hooks = self.trace(phase)
                peer = hooks.new_agent(ARCHITECT)
                hooks.launch(peer, phase)
                hooks.finish(**peer)
                call = hooks.pending_launch(REVIEWER, phase, identified=True)
                hooks.assert_no_replacement(REVIEWER, phase)
                self.reject(hooks, call)
                reviewer = hooks.new_agent(REVIEWER)
                marker = hooks.retry(REVIEWER, phase, opaque=True, origin=reviewer)
                self.reject(hooks, call)
                hooks.assert_no_replacement(REVIEWER, phase)
                hooks.send("SubagentStart", **reviewer)
                hooks.finish("PASS", **reviewer)
                hooks.assert_blocked()
                hooks.finish("PASS\n" + marker, **reviewer)
                if phase == INITIAL:
                    hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertEqual((status["initial"], status["final"], status["completion"]), (2, 2, "PASS"))

    def test_refused_worker_does_not_block_replacement_and_review(self):
        for late_reply in (False, True):
            with self.subTest(late_reply=late_reply):
                hooks = self.trace()
                refused = hooks.pending_launch("explorer", INITIAL, identified=True)
                self.reject(hooks, refused)
                replacement = hooks.pending_launch("explorer", INITIAL, identified=True)
                if late_reply:
                    # A late refusal can echo the original task name without reporting a new agent.
                    hooks.send("PostToolUse", **refused,
                               tool_response={"success": False, "task_name": refused["tool_input"]["task_name"]})
                worker = hooks.new_agent("explorer")
                hooks.send("PostToolUse", **replacement, tool_response=worker)
                hooks.send("SubagentStart", **worker)
                self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.finish(**worker)
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_one_rejection_cannot_release_an_identical_anonymous_worker(self):
        for log_first, delivery in product((False, True), ({}, {"hook_run_id": "first"})):
            with self.subTest(log_first=log_first, delivery=delivery):
                hooks = self.trace()
                call = hooks.pending_launch("worker", INITIAL, identified=True)
                anonymous = {key: value for key, value in call.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **anonymous), {})
                if log_first:
                    self.reject(hooks, call)
                    hooks.send("PreToolUse", tool_name="read_file")
                for _ in range(2):
                    hooks.send("PostToolUse", **anonymous, **delivery, tool_response={"success": False})
                if not log_first:
                    self.reject(hooks, call)
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.send("PostToolUse", **anonymous, tool_response={"success": False}, hook_run_id="other")
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_refusal_without_arguments_still_identifies_its_anonymous_replay(self):
        hooks = self.trace()
        launch = hooks.pending_launch("worker", INITIAL, identified=True)
        other = {key: value for key, value in launch.items() if key != "tool_use_id"}
        self.assertEqual(hooks.send("PreToolUse", **other), {})
        self.reject(hooks, launch)
        hooks.send("PreToolUse", tool_name="read_file")
        hooks.send("PostToolUse", tool_name="spawn_agent", tool_use_id=launch["tool_use_id"],
                   tool_response={"success": False})
        hooks.send("PostToolUse", **other, tool_response={"success": False})
        self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.send("PostToolUse", **other, hook_run_id="other", tool_response={"success": False})
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_confirmed_worker_resolves_the_other_refusal_even_when_its_arguments_are_missing(self):
        for first, with_args in product(("refusal", "receipt"), (False, True)):
            with self.subTest(first=first, with_args=with_args):
                hooks = self.trace()
                call = hooks.pending_launch("worker", INITIAL, identified=True)
                anonymous = {key: value for key, value in call.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **anonymous), {})
                worker = hooks.new_agent("worker")
                if not with_args:
                    del call["tool_input"]
                for step in (first, "receipt" if first == "refusal" else "refusal"):
                    if step == "receipt":
                        hooks.send("PostToolUse", **call, tool_response=worker)
                        hooks.send("SubagentStart", **worker)
                        hooks.finish(**worker)
                    else:
                        hooks.send("PostToolUse", **anonymous, tool_response={"success": False})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_only_confirmed_calls_can_exclude_themselves_from_a_shared_refusal(self):
        for rejected in (None, 0, 1):
            with self.subTest(rejected=rejected):
                hooks = self.trace()
                first = hooks.pending_launch("worker", INITIAL, identified=True)
                second = dict(first, tool_use_id="second")
                self.assertEqual(hooks.send("PreToolUse", **second), {})
                anonymous = {key: value for key, value in first.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **anonymous), {})
                hooks.send("PostToolUse", **anonymous, tool_response={"success": False})
                for index, call in enumerate((first, second)):
                    if index == rejected:
                        self.reject(hooks, call)
                        continue
                    agent = hooks.new_agent("worker")
                    hooks.send("PostToolUse", **call, tool_response=agent)
                    hooks.send("SubagentStart", **agent)
                    hooks.finish(**agent)
                if rejected is not None:
                    self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                    hooks.send("PostToolUse", **anonymous, hook_run_id="other", tool_response={"success": False})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_empty_replay_cannot_reject_a_default_worker(self):
        for first in ("empty", "identified"):
            with self.subTest(first=first):
                hooks = self.trace()
                call = hooks.pending_launch("worker", INITIAL, identified=True)
                self.assertEqual(hooks.send("PreToolUse", tool_name="spawn_agent", tool_input={}), {})
                ids = ({}, {"tool_use_id": call["tool_use_id"]})
                for identity in ids if first == "empty" else reversed(ids):
                    hooks.send("PostToolUse", tool_name="spawn_agent", tool_response={"success": False}, **identity)
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                worker = hooks.new_agent("default")
                hooks.send("SubagentStart", **worker)
                hooks.finish(**worker)
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_identical_workers_need_distinct_refusals_in_either_order(self):
        for order, separate in product((False, True), (False, True)):
            with self.subTest(reverse=order, separate=separate):
                hooks = self.trace()
                call = hooks.pending_launch("worker", INITIAL, identified=True)
                other = {key: value for key, value in call.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **other), {})
                replies = (dict(call, hook_run_id="a"), dict(other, hook_run_id="b" if separate else "a"))
                for reply in reversed(replies) if order else replies:
                    hooks.send("PostToolUse", **reply, tool_response={"success": False})
                if not separate:
                    self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                    hooks.send("PostToolUse", **other, hook_run_id="b", tool_response={"success": False})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_partial_replays_never_free_the_last_worker(self):
        for count, events in (
            (2, ((None, "x"), (None, "y"), (0, None), (1, "y"))),
            (1, ((None, "x"), (None, "y"), (0, "y"))),
        ):
            for sequence in permutations(events):
                with self.subTest(count=count, sequence=sequence):
                    hooks = self.trace()
                    anonymous = hooks.launch_call("worker", INITIAL)
                    launches = [dict(anonymous, tool_use_id=f"call-{i}") for i in range(count)]
                    for launch in launches + [anonymous] * (3 - count):
                        self.assertEqual(hooks.send("PreToolUse", **launch), {})
                    for index, delivery in sequence:
                        reply = dict(anonymous if index is None else launches[index])
                        if delivery:
                            reply["hook_run_id"] = delivery
                        hooks.send("PostToolUse", **reply, tool_response={"success": False})
                    self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                    hooks.send("PostToolUse", **anonymous, hook_run_id="z", tool_response={"success": False})
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_refusals_follow_admission_order_across_retries(self):
        # All interleavings of three launches and their three distinct replies.
        for schedule in ("+++xyz", "++x+yz", "++xy+z", "+x++yz", "+x+y+z"):
            for named in ({0}, {0, 1}, {0, 2}):
                with self.subTest(schedule=schedule, named=named):
                    hooks = self.trace()
                    anonymous = hooks.launch_call("worker", INITIAL)
                    launched = 0
                    for event in schedule:
                        if event == "+":
                            call = dict(anonymous)
                            if launched in named:
                                call["tool_use_id"] = str(launched)
                            self.assertEqual(hooks.send("PreToolUse", **call), {})
                            if launched in named:
                                self.reject(hooks, call)
                                hooks.send("PreToolUse", tool_name="read_file")
                            launched += 1
                        else:
                            hooks.send("PostToolUse", **anonymous, hook_run_id=event, tool_response={"success": False})
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_two_deliveries_of_the_same_call_are_one_refusal(self):
        for sequence in permutations(("x", "y", "named-x", "named-y")):
            with self.subTest(sequence=sequence):
                hooks = self.trace()
                call = hooks.pending_launch("worker", INITIAL, identified=True)
                other = {key: value for key, value in call.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **other), {})
                for step in sequence:
                    reply = call if step.startswith("named") else other
                    hooks.send("PostToolUse", **reply, hook_run_id=step[-1], tool_response={"success": False})
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.send("PostToolUse", **other, hook_run_id="z", tool_response={"success": False})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_positive_worker_identity_replaces_a_tentative_refusal(self):
        for sequence in permutations(("x", "y", "success", "link")):
            with self.subTest(sequence=sequence):
                hooks = self.trace()
                named = hooks.pending_launch("worker", INITIAL, identified=True)
                other = {key: value for key, value in named.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **other), {})
                worker = hooks.new_agent("worker")
                for step in sequence:
                    if step == "success":
                        hooks.send("PostToolUse", **other, tool_response=worker)
                    else:
                        reply = other if step == "y" else named
                        delivery = "x" if step == "x" else "y"
                        hooks.send("PostToolUse", **reply, hook_run_id=delivery, tool_response={"success": False})
                hooks.send("SubagentStart", **worker)
                self.assertIn("SubagentStop", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.finish(**worker)
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_refined_call_receipt_counts_once_regardless_of_delivery_order(self):
        for events, complete in (
            (("weak", "delivery", "both"), False),
            (("call", "both", "other"), True),
            (("weak", "call", "delivery", "both"), False),
            (("weak", "both", "delivery", "other"), True),
        ):
            for sequence in permutations(events):
                with self.subTest(sequence=sequence):
                    hooks = self.trace()
                    named = hooks.pending_launch("worker", INITIAL, identified=True)
                    anonymous = {key: value for key, value in named.items() if key != "tool_use_id"}
                    self.assertEqual(hooks.send("PreToolUse", **anonymous), {})
                    replies = {
                        "weak": anonymous, "call": named,
                        "delivery": dict(anonymous, hook_run_id="x"),
                        "both": dict(named, hook_run_id="x"),
                        "other": dict(anonymous, hook_run_id="y"),
                    }
                    for event in sequence:
                        hooks.send("PostToolUse", **replies[event], tool_response={"success": False})
                    if not complete:
                        self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                        hooks.send("PostToolUse", **replies["other"], tool_response={"success": False})
                    hooks.complete_pair(INITIAL)
                    hooks.complete_pair(FINAL)
                    self.assertEqual(hooks.send("Stop"), {})

    def test_new_identified_attempt_cannot_claim_an_earlier_anonymous_refusal(self):
        for logged in (False, True):
            with self.subTest(logged=logged):
                hooks = self.trace()
                anonymous = hooks.pending_launch("worker", INITIAL)
                hooks.send("PostToolUse", **anonymous, tool_response={"success": False})
                retry = dict(anonymous, tool_use_id="replacement")
                self.assertEqual(hooks.send("PreToolUse", **retry), {})
                if logged:
                    self.reject(hooks, retry)
                    hooks.send("PreToolUse", tool_name="read_file")
                hooks.send("PostToolUse", **(anonymous if logged else retry), hook_run_id="new",
                           tool_response={"success": False})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_refined_refusal_revokes_votes_before_another_attempt(self):
        for reuse in (None, "worker", "patch"):
            with self.subTest(reuse=reuse):
                hooks = self.trace()
                named = hooks.pending_launch("worker", INITIAL, identified=True)
                other = {key: value for key, value in named.items() if key != "tool_use_id"}
                self.assertEqual(hooks.send("PreToolUse", **other), {})
                for reply in (named, other, dict(other, hook_run_id="x")):
                    hooks.send("PostToolUse", **reply, tool_response={"success": False})
                original = hooks.root["turn_id"]
                if reuse:
                    hooks.send("Interrupt")
                    hooks.root["turn_id"] = "next"
                    hooks.send("UserPromptSubmit", prompt="next request")
                    # The same call ID belongs to an independent operation in the new request.
                    if reuse == "worker":
                        self.assertEqual(hooks.send("PreToolUse", **named), {})
                        hooks.send("PostToolUse", **named, hook_run_id="next", tool_response={"success": False})
                    else:
                        edit = dict(tool_name="apply_patch", tool_use_id=named["tool_use_id"])
                        hooks.send("PreToolUse", **edit)
                        hooks.send("PostToolUse", **edit)
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                # The two observations now turn out to refer to the same worker.
                hooks.send("PostToolUse", **named, turn_id=original, hook_run_id="x", tool_response={"success": False})
                self.assertIn("SubagentStart", hooks.denied_launch(REVIEWER, INITIAL))
                hooks.send("PostToolUse", **other, turn_id=original, hook_run_id="y", tool_response={"success": False})
                hooks.complete_pair(INITIAL)
                hooks.complete_pair(FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_positive_receipt_after_a_logged_rejection_blocks_approval(self):
        for role, name_only in product(("worker", REVIEWER), (False, True)):
            with self.subTest(role=role, name_only=name_only):
                hooks = self.trace()
                call = hooks.pending_launch(role, INITIAL, identified=True)
                self.reject(hooks, call)
                hooks.send("PreToolUse", tool_name="read_file")
                result = {"task_name": call["tool_input"]["task_name"]} if name_only else hooks.new_agent(role)
                hooks.send("PostToolUse", **call, tool_response=result)
                self.assertIn("Противоречивый результат запуска", hooks.denied_launch(ARCHITECT, INITIAL))
                hooks.assert_closed("Противоречивый результат запуска")

    def test_only_the_rejection_of_this_pending_spawn_releases_a_role(self):
        hooks = self.trace()
        call = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
        self.reject(hooks, dict(call, tool_use_id="elsewhere"))
        for mismatch in (dict(thread="unrelated"), dict(turn="earlier"), dict(tool="wait_agent"),
                         dict(level="INFO"), dict(target="test"), dict(error="not a confirmed rejection")):
            self.reject(hooks, call, **mismatch)
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        child = hooks.new_agent(REVIEWER)
        hooks.send("SubagentStart", **child)
        self.reject(hooks, call)
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        hooks.send("PostToolUse", **call, tool_response=child)
        hooks.finish(**child)
        peer = hooks.new_agent(ARCHITECT)
        hooks.launch(peer, INITIAL)
        hooks.finish(**peer)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_used_task_name_is_rejected_before_reserving_any_role(self):
        for role, phase in ((REVIEWER, INITIAL), (ARCHITECT, FINAL), ("worker", INITIAL)):
            with self.subTest(role=role, phase=phase):
                hooks = self.trace(phase)
                call = hooks.launch_call(role, phase, identified=True)
                name = call["tool_input"]["task_name"]
                db = sqlite3.connect(hooks.directory / "thread_history_1.sqlite")
                self.addCleanup(db.close)
                item = dict(type="subAgentActivity", kind="started", id="old", agentThreadId="earlier",
                            agentPath=f"{ROOT_AGENT}/{name}")
                with db:
                    db.execute("CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, item_json)")
                    db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                               (hooks.root["session_id"], "previous", "old", item["type"], json.dumps(item)))
                answer = hooks.send("PreToolUse", **call).get("hookSpecificOutput", {})
                self.assertEqual(answer.get("permissionDecision"), "deny")
                self.assertIn("task_name", answer["permissionDecisionReason"])
                status = review_status(hooks.directory, digest(hooks.root["session_id"]))
                self.assertFalse(status["busy"])
                hooks.complete_pair(phase, identified=True)
                if phase == INITIAL:
                    hooks.complete_pair(FINAL, identified=True)
                self.assertEqual(hooks.send("Stop"), {})

    def test_rejection_after_reminder_uses_original_parent_and_only_releases_its_own_role(self):
        hooks = self.trace()
        launch = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
        other = hooks.pending_launch(ARCHITECT, INITIAL, identified=True)
        old = hooks.root["turn_id"]
        reminder = hooks.send("Stop")["reason"]
        hooks.root["turn_id"] = "resume"
        hooks.send("UserPromptSubmit", prompt=reminder)
        self.reject(hooks, launch)
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        self.reject(hooks, launch, turn=old)
        self.assertIn("review-id:", hooks.denied_launch(REVIEWER, INITIAL))
        hooks.assert_no_replacement(ARCHITECT, INITIAL)
        peer = hooks.new_agent(ARCHITECT)
        hooks.send("PostToolUse", **other, tool_response=peer, turn_id=old)
        hooks.send("SubagentStart", **peer)
        hooks.finish(**peer)
        self.assertEqual(review_status(hooks.directory, digest(hooks.root["session_id"]))["initial"], 1)

    def test_unavailable_or_untrusted_log_cannot_release_an_unanswered_launch(self):
        hooks = self.trace()
        call = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
        log = hooks.directory / "logs_2.sqlite"
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        self.assertFalse(log.exists())
        self.reject(hooks, call)
        log.chmod(0o666)
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        log.unlink()
        log.write_bytes(b"invalid")
        hooks.assert_no_replacement(REVIEWER, INITIAL)

    def test_explicit_rejections_use_the_same_retry_when_the_tool_does_reply(self):
        for reason in (f"agent path `{ROOT_AGENT}/review_1` already exists", "collab spawn failed: agent thread limit reached"):
            with self.subTest(reason=reason):
                hooks = self.trace()
                call = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
                hooks.send("PostToolUse", **call, tool_response=reason)
                hooks.complete_marked_pair(REVIEWER, INITIAL)
                hooks.complete_marked_pair(REVIEWER, FINAL)
                self.assertEqual(hooks.send("Stop"), {})

    def test_thread_limit_releases_the_worker_but_an_unconfirmed_failure_does_not(self):
        hooks = self.trace()
        call = hooks.pending_launch("worker", INITIAL, identified=True)
        self.reject(hooks, call, error="collab spawn failed: timed out")
        self.assertIn("PostToolUse", hooks.denied_launch(REVIEWER, INITIAL))
        self.reject(hooks, call, error="collab spawn failed: agent thread limit reached")
        hooks.complete_pair(INITIAL)
        hooks.complete_pair(FINAL)
        self.assertEqual(hooks.send("Stop"), {})

    def test_name_only_receipt_is_not_an_unanswered_launch(self):
        hooks = self.trace()
        call = hooks.pending_launch(REVIEWER, INITIAL, identified=True)
        hooks.send("PostToolUse", **call, tool_response={"task_name": call["tool_input"]["task_name"]})
        self.reject(hooks, call)
        hooks.assert_no_replacement(REVIEWER, INITIAL)
        self.assertTrue(review_status(hooks.directory, digest(hooks.root["session_id"]))["busy"])

    def test_second_collision_exhausts_the_existing_retry_budget(self):
        hooks = self.trace()
        self.reject(hooks, hooks.pending_launch(REVIEWER, INITIAL, identified=True))
        marker = hooks.retry_marker(REVIEWER, INITIAL)
        self.reject(hooks, hooks.pending_launch(REVIEWER, INITIAL, identified=True, marker=marker))
        hooks.assert_closed("Повтор")
