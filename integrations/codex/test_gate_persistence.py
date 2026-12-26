"""Check what survives simultaneous hook, client and CLI calls."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

from gate import contracts
from gate.hook import Hook, Turn
from gate.persistence import claim_mcp_call, receipt, review_status, update_session
from gate.session import Observation, digest
from gate.store import Conflict, MissingRun, Store, StoreError


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name).resolve() / "private"
        self.root = self.directory.with_name("project")
        self.store = Store(self.directory)
        self.key = digest("session")
        self.run = self.store.create(self.key, self.root, "base")

    def update(self, apply):
        return update_session(self.directory, self.key, apply)

    def current(self):
        return receipt(self.directory, self.root, self.run)["status"]

    def approve(self, session, store):
        session.skip = False
        session.gate = Turn(self.run, str(self.root))
        for phase in ("first", "final"):
            for role in ("timmy_reviewer", "timmy_architect"):
                agent = digest(phase + role)
                session.launch(role, "", "", time.time())
                session.apply(Observation("start", role, agent, "turn"))
                session.apply(Observation("finish", role, agent, "turn", "PASS"))
        store.update(self.run, 0, {"environment": "env"})
        store.begin(self.run, 1, "key")
        result = dict(status="PASS", inputs=dict(candidate="tree", environment="env"))
        store.finish(self.run, 2, 1, "key", result)
        proof = dict(revision=3, attempt=1, key="key", root=digest(str(self.root)),
                     checks=contracts.digest(result), candidate="tree", environment="env", client="")
        self.assertEqual(session.stop(proof, "", "stop"), "")
        return "published"

    def test_each_hook_process_recovers_the_command_and_the_reviewers_turn(self):
        script = Path(__file__).with_name("review_hook.py")
        root = dict(session_id="test", turn_id="first", cwd=str(self.root))

        def invoke(*args, event=None):
            result = subprocess.run([sys.executable, "-I", "-B", str(script), *args],
                                    env=dict(os.environ, HOME=str(self.directory.parent)),
                                    input=json.dumps(event), text=True, capture_output=True, check=True)
            return json.loads(result.stdout)

        def send(name, **values):
            return invoke(event={**root, "hook_event_name": name, **values})

        def votes():
            return invoke("--status", root["session_id"])["initial"]

        send("UserPromptSubmit", prompt="generate")
        command = dict(tool_name="exec_command", tool_use_id="write", tool_input={"cmd": "generate"})
        send("PreToolUse", **command)
        send("PostToolUse", **command, tool_response={"session_id": 47})
        send("Interrupt")
        root["turn_id"] = "next"
        send("UserPromptSubmit", prompt="review")
        launch = dict(tool_name="spawn_agent", tool_use_id="spawn", tool_input=dict(
            agent_type="timmy_reviewer", message="[review]", fork_turns="none", task_name="review_first"))
        denied = send("PreToolUse", **launch)["hookSpecificOutput"]
        self.assertEqual(denied["permissionDecision"], "deny")
        poll = dict(tool_name="write_stdin", tool_use_id="poll", tool_input={"session_id": 47, "chars": ""})
        send("PreToolUse", **poll)
        send("PostToolUse", **poll, tool_response={"exit_code": 0})
        launch["tool_use_id"] = "retry"
        self.assertEqual(send("PreToolUse", **launch), {})
        child = dict(agent_type="timmy_reviewer", agent_id="alice", turn_id="one")
        send("PostToolUse", **launch, tool_response=child)
        send("SubagentStart", **child)
        send("SubagentStop", **child, last_assistant_message="PASS")
        self.assertEqual(votes(), 1)
        child["turn_id"] = "two"
        send("SubagentStop", **child, last_assistant_message="PASS")
        self.assertEqual(votes(), 0)
        send("SubagentStart", **child)
        self.assertEqual(votes(), 1)

    def test_reads_and_cleanup_do_not_initialize_missing_storage(self):
        missing = self.directory / "missing"
        for path in (missing, self.directory):
            with self.assertRaises(ValueError):
                review_status(path, self.key)
            self.assertEqual(receipt(path, self.root, self.run)["status"], "BLOCKED")
        self.assertEqual(update_session(missing, self.key, None, end=True), {})
        self.assertFalse(missing.exists())
        self.assertEqual(list(self.directory.iterdir()), [self.store.database])
        self.assertEqual(self.store.read(self.run)["revision"], 0)

    def test_publication_failure_rolls_back_session_and_attempt_then_recovers(self):
        with closing(sqlite3.connect(self.store.database)) as db:
            db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON receipts
                          BEGIN SELECT RAISE(FAIL, 'interrupted'); END""")
            with self.assertRaises(StoreError) as caught:
                self.update(self.approve)
            self.assertEqual(str(caught.exception.__cause__), "interrupted")
            self.assertEqual(self.store.read(self.run)["revision"], 0)
            with self.assertRaises(ValueError):
                review_status(self.directory, self.key)
            self.assertEqual(self.current(), "BLOCKED")
            db.execute("DROP TRIGGER reject_receipt")

        with patch("gate.persistence._profile", return_value={"root": str(self.root)}), \
                patch("gate.contracts.environment_hash", return_value="env"), \
                patch("gate.snapshot.fingerprint", return_value="tree") as fingerprint:
            self.assertEqual(self.update(self.approve), "published")
            self.assertEqual(self.current(), "PASS")
            fingerprint.return_value = "other"
            self.assertEqual(self.current(), "STALE")
            fingerprint.return_value = "tree"
            self.assertEqual(self.current(), "PASS")
            self.update(lambda session, store: session.revoke())
            self.assertEqual(self.current(), "BLOCKED")
            update_session(self.directory, self.key, None, end=True)
            self.assertEqual(self.current(), "BLOCKED")

    def test_another_process_can_replace_the_attempt_during_slow_work(self):
        calls = []

        def verify(session, store):
            calls.append(self.approve(session, store))
            subprocess.run([sys.executable, "-B", "-c", """
import sys
from pathlib import Path
from gate.store import Store
Store(Path(sys.argv[1]), create=False).begin(sys.argv[2], 0, "winner")
""", str(self.directory), self.run], cwd=Path(__file__).parent, check=True, timeout=5)

        with self.assertRaises(Conflict):
            self.update(verify)
        self.assertEqual(calls, ["published"])
        self.assertEqual(self.store.read(self.run)["key"], "winner")
        self.assertEqual(self.current(), "BLOCKED")
        with self.assertRaises(ValueError):
            review_status(self.directory, self.key)

    def test_post_tool_use_survives_a_concurrent_attempt(self):
        from review_hook import handle_event

        self.root.mkdir()
        profile = self.directory / "profile.json"
        profile.touch(mode=0o600)
        profile.write_bytes(contracts.canonical([{"root": str(self.root)}]))

        def command(name, call, **fields):
            tool = dict(tool_name="exec_command", tool_use_id=call,
                        tool_input={"command": "timmy-gate check"})
            return handle_event(dict(event, hook_event_name=name, **tool, **fields), self.directory)

        def pending():
            with self.store._transaction() as db:
                session = contracts.decode(self.store.read_review(db, self.key))
            return [call for call, item in session["operations"].items() if item["phase"] != "FINISHED"]

        for phase in ("begin", "finish", "replace"):
            with self.subTest(phase=phase):
                event = dict(session_id="session", turn_id=phase, cwd=str(self.root))
                handle_event(dict(event, hook_event_name="UserPromptSubmit", prompt="edit"), self.directory)
                run = review_status(self.directory, self.key)["run"]
                with patch("gate.snapshot.fingerprint", return_value="base"):
                    self.assertEqual(command("PreToolUse", "first"), {})
                    self.assertEqual(command("PreToolUse", "second"), {})
                initial = self.store.read(run)
                if phase != "begin":
                    initial = self.store.begin(run, initial["revision"], "checks")
                if phase == "replace":
                    initial = self.store.finish(run, initial["revision"], 1, "checks", {"status": "PASS"})
                finish_write = Hook.finish_write
                winners = []

                def complete(*args):
                    finish_write(*args)
                    if phase == "finish":
                        winner = self.store.finish(run, initial["revision"], 1, "checks", {"status": "PASS"})
                    else:
                        winner = self.store.begin(run, initial["revision"], "new")
                    winners.append(winner)

                with patch.object(Hook, "finish_write", complete):
                    response = {"exit_code": 1 if phase == "replace" else 0}
                    self.assertEqual(command("PostToolUse", "first", tool_response=response), {})
                self.assertEqual(len(winners), 1)
                self.assertEqual(self.store.read(run), winners[0])
                self.assertEqual(pending(), [digest("second")])
                self.assertEqual(command("PostToolUse", "second", tool_response={"exit_code": 0}), {})
                self.assertEqual(pending(), [])
                self.assertEqual(self.store.read(run), winners[0])

    def test_session_decision_based_on_a_read_still_requires_the_same_revision(self):
        self.store.begin(self.run, 0, "first")

        def reserve(session, store):
            state = store.read(self.run)
            session.gate = Turn(self.run, str(self.root), prompt_hash="prompt")
            session.gate.mcp_call = dict(id="tool", arguments="check", revision=state["revision"])
            self.store.begin(self.run, state["revision"], "second")

        with self.assertRaises(Conflict):
            self.update(reserve)
        self.assertEqual(self.store.read(self.run)["key"], "second")
        with self.assertRaises(ValueError):
            review_status(self.directory, self.key)

    def test_crash_before_commit_and_lost_reply_after_commit(self):
        interrupt = """
import os
import sys
from pathlib import Path
from gate.hook import Turn
from gate.persistence import update_session
from gate.store import Store

directory, key, run, phase = sys.argv[1:]
def event(session, store):
    session.gate = Turn(run, store.read(run)["root"])
    session.closed = "not verified"
    store.begin(run, 0, "key")

if phase == "before":
    Store.save_receipt = lambda *args: os._exit(10)
update_session(Path(directory), key, event)
os._exit(11)
"""
        for phase, code in [("before", 10), ("after", 11)]:
            process = subprocess.run([sys.executable, "-B", "-c", interrupt, str(self.directory),
                                      self.key, self.run, phase], cwd=Path(__file__).parent, timeout=5)
            self.assertEqual(process.returncode, code)
            if phase == "before":
                self.assertEqual(Store(self.directory).read(self.run)["revision"], 0)
                with self.assertRaises(ValueError):
                    review_status(self.directory, self.key)
                self.assertEqual(self.current(), "BLOCKED")
        self.assertEqual(self.store.read(self.run)["revision"], 1)
        self.assertEqual(review_status(self.directory, self.key)["reason"], "not verified")
        update_session(self.directory, self.key, None, end=True)
        self.assertEqual(receipt(self.directory, self.root, self.run),
                         {"status": "BLOCKED", "reason": "not verified"})
        self.assertEqual(list(self.directory.iterdir()), [self.store.database])

    def test_continuation_does_not_replace_a_concurrent_session_event(self):
        paused = self.store.pause(self.run, 0, "C1", "Which format?", "edited")
        successor = self.store.create(self.key, self.root)
        self.store.bind_baseline(successor, 0, "edited")

        def register(session, store):
            session.gate = Turn(successor, str(self.root))
            return dict(session.pause_obligations(), idle_reminders=1)

        self.store.confirm_pause(self.run, paused["revision"], obligations=self.update(register))
        started = Event()

        concurrent_finish = Event()

        def resume():
            started.set()
            result = self.store.continue_from(self.run, self.key, self.root, "edited", run=successor)
            concurrent_finish.set()
            return result

        def finish_tool(session, store):
            session.turn = "successor"
            session.worker_event("worker", "writer", "writing", True)
            future = pool.submit(resume)
            self.assertTrue(started.wait(3))
            # Give an unsynchronized claim a chance to replace our snapshot.
            concurrent_finish.wait(0.1)
            return future

        with ThreadPoolExecutor(1) as pool:
            self.assertEqual(self.update(finish_tool).result(timeout=3), successor)
        report = review_status(self.directory, self.key)
        self.assertIn("SubagentStop", report["reason"])
        self.assertEqual(report["reminders"], 1)

    def test_session_events_are_serialized_while_other_sessions_make_progress(self):
        started = Event()
        finish = Event()

        def slow(session, store):
            session.idle_reminders += 1
            started.set()
            self.assertTrue(finish.wait(3))

        def fast(session, store):
            session.idle_reminders += 1
            return session.idle_reminders

        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.update, slow)
            self.assertTrue(started.wait(3))
            second = pool.submit(self.update, fast)
            try:
                self.assertEqual(update_session(self.directory, "other", fast), 1)
            finally:
                finish.set()
            first.result(timeout=3)
            self.assertEqual(second.result(timeout=3), 2)
        self.assertEqual(review_status(self.directory, self.key)["reminders"], 2)
        self.assertEqual(list(self.directory.iterdir()), [self.store.database])

    def test_mcp_authorization_is_bound_to_attempt_and_consumed_once(self):
        args = dict(run=self.run, action="check")

        def authorize(session, store):
            session.gate = Turn(self.run, str(self.root), prompt_hash="prompt")
            session.gate.mcp_call = dict(id="tool", arguments=contracts.digest(args),
                                         revision=store.read(self.run)["revision"])

        self.update(authorize)
        stale = self.store.read(self.run)
        current = self.store.begin(self.run, 0, "key")
        with self.assertRaises(ValueError):
            claim_mcp_call(self.directory, stale, args)
        with self.assertRaises(ValueError):
            claim_mcp_call(self.directory, current, args)
        self.update(authorize)
        with self.assertRaises(ValueError):
            claim_mcp_call(self.directory, current, dict(args, action="freeze"))
        barrier = Barrier(2, timeout=3)

        def consume():
            barrier.wait()
            try:
                claim_mcp_call(self.directory, current, args)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: consume(), range(2)))
        self.assertCountEqual(results, [True, False])
        with self.assertRaises(ValueError):
            claim_mcp_call(self.directory, current, args)

    def test_expired_pending_stop_cannot_be_confirmed_or_refreshed(self):
        def wait_for_client(session, store):
            self.approve(session, store)
            session.gate.client = "trusted"
            session.outcome.update(client="trusted", status="PENDING")

        def confirm(session, store):
            session.outcome.update(status="PASS")

        with patch("time.time", return_value=100):
            self.update(wait_for_client)
            self.assertEqual(review_status(self.directory, self.key)["completion"], "PENDING")
            self.assertEqual(self.current(), "BLOCKED")
        with patch("time.time", return_value=100 + self.store.ttl_seconds):
            self.assertEqual(review_status(self.directory, self.key)["completion"], "BLOCKED")
            with self.assertRaises(StoreError):
                self.update(confirm)
            self.assertEqual(self.current(), "BLOCKED")
            update_session(self.directory, self.key, None, end=True)
            self.assertEqual(self.current(), "BLOCKED")

    def test_stale_after_revision_change_during_receipt_verification(self):
        def supersede(root):
            self.assertEqual(root, self.root)
            self.store.begin(self.run, 3, "new")
            return "tree"

        self.update(self.approve)
        with patch("gate.persistence._profile", return_value={"root": str(self.root)}), \
                patch("gate.contracts.environment_hash", return_value="env"), \
                patch("gate.snapshot.fingerprint", side_effect=supersede):
            status = review_status(self.directory, self.key)
        self.assertEqual(status["completion"], "STALE")
        self.assertEqual(status["historical"], "PASS")
        update_session(self.directory, self.key, None, end=True)
        self.assertEqual(self.current(), "STALE")

    def test_other_session_cannot_revoke_this_sessions_receipt(self):
        self.update(self.approve)

        def impersonate(session, store):
            session.gate = Turn(self.run, str(self.root))

        with self.assertRaises(StoreError):
            update_session(self.directory, "other", impersonate)
        with patch("gate.persistence._profile", return_value={"root": str(self.root)}), \
                patch("gate.contracts.environment_hash", return_value="env"), \
                patch("gate.snapshot.fingerprint", return_value="tree"):
            self.assertEqual(self.current(), "PASS")

    def test_missing_status_and_mismatched_proof_do_not_create_receipts(self):
        for field in ("status", "stop", "attempt", "key", "revision", "checks", "environment"):
            with self.subTest(field=field):
                def invalid(session, store):
                    self.approve(session, store)
                    session.outcome[field] = None

                with self.assertRaises(StoreError):
                    self.update(invalid)
                self.assertEqual(self.current(), "BLOCKED")
                self.assertEqual(self.store.read(self.run)["revision"], 0)

    def test_end_while_the_same_session_is_busy_has_a_deadline(self):
        def nested(session, store):
            with patch("gate.store.time.monotonic", side_effect=[0, 0, 3]):
                with self.assertRaises(Conflict):
                    update_session(self.directory, self.key, None, end=True)

        self.update(nested)
        self.assertEqual(self.store.read(self.run)["revision"], 0)
        update_session(self.directory, self.key, None, end=True)
        with self.assertRaises(MissingRun):
            self.store.read(self.run)

    def test_collection_removes_abandoned_locks_but_keeps_live_owners(self):
        stale = self.directory / f"review-{contracts.digest('stopped')}.lock"
        stale.touch(mode=0o600)

        def active(session, store):
            self.store.expire()
            self.assertFalse(stale.exists())
            with patch("gate.store.time.monotonic", side_effect=[0, 0, 3]):
                with self.assertRaises(Conflict):
                    self.update(lambda *args: self.fail("Concurrent event entered"))

        self.update(active)
        self.assertEqual(list(self.directory.iterdir()), [self.store.database])

    def test_linked_lock_is_rejected_without_touching_target(self):
        lock = self.directory / f"review-{contracts.digest(self.key)}.lock"
        target = self.directory / "keep"
        target.write_text("unchanged")
        lock.symlink_to(target)
        with self.assertRaises((OSError, StoreError)):
            self.update(lambda *args: self.fail("Unexpected event"))
        self.assertTrue(lock.is_symlink())
        self.assertEqual(target.read_text(), "unchanged")

    def test_failed_replacement_preserves_old_run_and_snapshot(self):
        snapshot = self.directory / ("base-" + self.run)
        snapshot.mkdir()

        def replace(session, store):
            store.discard(self.run, 0)
            new = store.create(self.key, self.root)
            store.bind_baseline(new, 0, "next")
            self.assertEqual(store.read(new)["baseline"], "next")
            raise RuntimeError(new)

        with self.assertRaises(RuntimeError) as caught:
            self.update(replace)
        self.assertEqual(self.store.read(self.run)["baseline"], "base")
        with self.assertRaises(MissingRun):
            self.store.read(str(caught.exception))
        self.assertTrue(snapshot.is_dir())
        self.update(lambda session, store: store.discard(self.run, 0))
        self.assertFalse(snapshot.exists())


if __name__ == "__main__":
    unittest.main()
