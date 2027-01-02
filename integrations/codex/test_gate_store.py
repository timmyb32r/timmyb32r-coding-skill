"""Exercise gate persistence across independent hook and command connections."""

import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from gate.contracts import observation
from gate.store import Conflict, MissingRun, Store, StoreError
from timmy_gate import compare_baseline


class StoreTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.directory = Path(workspace.name) / "private"
        self.store = Store(self.directory)
        self.run_id = self.store.create("s", "/project", "B")

    def test_unconfirmed_scheduler_regression_can_be_corrected_until_confirmed(self):
        entry = "pkg/worker/tasks/table_part_provider"
        name = f"github.com/transferia/transferia/{entry}:TestStage01"
        diagnostic = f"{entry}/diagnostic_test.go"
        other = f"{entry}/scheduler_test.go"
        replay = observation("tests", "FAIL", {
            "missing_declarations": {name: ["NewScheduler"]}, "declaration_files": {name: [diagnostic]},
        })
        smoke = name.replace("TestStage01", "TestPublicPackage")
        proof = dict(discovered=[smoke, name, name + "/distributed_publication"], passed=[smoke, name],
                     observed_dirs=[entry], baseline_regression=replay)
        unconfirmed = dict(proof, unconfirmed_declarations={name: ["NewScheduler"]})

        def finish(key, evidence, status, files):
            current = self.store.read(self.run_id)
            attempt = self.store.begin(self.run_id, current["revision"], key)
            result = dict(status=status, test_files=files, results=[observation("tests", status, evidence)],
                          baseline_results=[observation("tests", "PASS", {"discovered": [smoke]})])
            return self.store.finish(self.run_id, attempt["revision"], attempt["attempt"], key, result)

        first = finish("first", unconfirmed, "BLOCKED", {diagnostic: "draft", other: "other"})
        self.assertEqual(first["protected_tests"], proof["discovered"])
        self.assertEqual(first["protected_files"], {other: "other"})
        moved = name.replace("TestStage01", "TestDistributedSchedule")
        renamed = [observation("tests", "PASS", {"discovered": [smoke, name, moved]})]
        compare_baseline(first["result"]["baseline_results"], renamed, None, first["protected_tests"])
        self.assertEqual(renamed[0]["status"], "BLOCKED")
        self.assertEqual(renamed[0]["missing_tests"], [name + "/distributed_publication"])

        files = {diagnostic: "corrected", other: "other"}
        confirmed = finish("second", proof, "PASS", files)
        self.assertEqual(confirmed["protected_files"], files)
        blocked = finish("third", unconfirmed, "BLOCKED", files)
        self.assertEqual(blocked["protected_files"], files)

    def test_only_executed_reader_package_is_protected(self):
        entry = "pkg/providers/s3/reader"
        name = f"github.com/transferia/transferia/{entry}:TestStage01"
        diagnostic = f"{entry}/diagnostic_test.go"
        nested = f"{entry}/registry/proto/reader_stream_test.go"
        files = {diagnostic: "executed", nested: "new"}
        proof = {"discovered": [name], "observed_dirs": [entry]}
        result = dict(status="FAIL", results=[observation("tests", "PASS", proof)], test_files=files)
        attempt = self.store.begin(self.run_id, 0, "first")
        state = self.store.finish(self.run_id, attempt["revision"], attempt["attempt"], "first", result)
        self.assertEqual(state["protected_files"], {diagnostic: "executed"})
        self.assertEqual(state["protected_tests"], [name])

    def test_baseline_is_bound_once_before_checks(self):
        run = self.store.create("s", "/project")
        with self.assertRaisesRegex(StoreError, "baseline"):
            self.store.begin(run, 0, "K")
        state = self.store.bind_baseline(run, 0, "B")
        with self.assertRaises(Conflict):
            self.store.bind_baseline(run, state["revision"], "new")
        self.assertEqual(self.store.read(run), state)

    def test_late_attempt_cannot_replace_or_revive_a_result(self):
        first = self.store.begin(self.run_id, 0, "K")
        second = self.store.begin(self.run_id, first["revision"], "K")
        self.assertEqual(second["attempt"], 2)
        hook = Store(self.directory)
        for revision, attempt, key in [(1, 1, "K"), (2, 1, "K"), (2, 2, "other")]:
            with self.assertRaises(Conflict):
                hook.finish(self.run_id, revision, attempt, key, "PASS")
        self.assertIsNone(hook.read(self.run_id)["result"])
        latest = self.store.finish(self.run_id, 2, 2, "K", "FAIL")
        with self.assertRaises(Conflict):
            hook.finish(self.run_id, 1, 1, "K", "PASS")
        self.assertEqual(hook.read(self.run_id), latest)
        self.store.begin(self.run_id, latest["revision"], "K")
        self.assertIsNone(Store(self.directory).read(self.run_id)["result"])
        retry = hook.finish(self.run_id, latest["revision"] + 1, 3, "K", "PASS")
        self.assertEqual(retry["result"], {"status": "BLOCKED", "prior_failure": "FAIL"})

    def test_failure_survives_other_keys_retries_and_late_results(self):
        failed = {"status": "FAIL", "evidence": "wrong exit"}
        first = self.store.begin(self.run_id, 0, "A")
        state = self.store.finish(self.run_id, first["revision"], first["attempt"], "A", failed)
        self.assertEqual(state["failures"], {"A": failed})
        other = self.store.begin(self.run_id, state["revision"], "B")
        self.assertEqual(other["failures"], {"A": failed})
        state = self.store.finish(self.run_id, other["revision"], other["attempt"], "B", {"status": "PASS"})
        self.assertEqual(state["result"]["status"], "PASS")
        for _ in range(2):
            retry = self.store.begin(self.run_id, state["revision"], "A")
            with self.assertRaises(Conflict):
                self.store.finish(self.run_id, first["revision"], first["attempt"], "A", {"status": "PASS"})
            passed = {"status": "PASS", "evidence": "correct exit"}
            state = self.store.finish(self.run_id, retry["revision"], retry["attempt"], "A", passed)
            self.assertEqual(state["result"], {"status": "BLOCKED", "evidence": "correct exit",
                                               "prior_failure": failed})
            self.assertEqual(passed["status"], "PASS")
            self.assertEqual(self.store.read(self.run_id), state)
        with self.assertRaises(StoreError):
            self.store.update(self.run_id, state["revision"], {"failures": {}})

    def test_blocked_with_failed_check_prevents_later_pass_only_for_same_key(self):
        state = self.store.read(self.run_id)
        for key, outcome in (("mixed", "FAIL"), ("blocked", "BLOCKED")):
            result = {"status": "BLOCKED", "results": [{"status": "BLOCKED"}, {"status": outcome}]}
            attempt = self.store.begin(self.run_id, state["revision"], key)
            state = self.store.finish(self.run_id, attempt["revision"], attempt["attempt"], key, result)
            retry = self.store.begin(self.run_id, state["revision"], key)
            state = self.store.finish(self.run_id, retry["revision"], retry["attempt"], key, {"status": "PASS"})
            if outcome == "FAIL":
                self.assertEqual(state["result"], {"status": "BLOCKED", "prior_failure": result})
            else:
                self.assertEqual(state["result"], {"status": "PASS"})

    def test_first_conclusive_baseline_results_survive_retries_and_continuation(self):
        first = {"id": "test", "status": "FAIL", "evidence": "wrong exit"}
        blocked = {"id": "build", "status": "BLOCKED"}
        passed = {"id": "build", "status": "PASS"}
        changed = {"id": "test", "status": "PASS"}
        state = self.store.read(self.run_id)
        for key, baseline_key, observations in (
                ("A", "B1", [first, blocked]), ("B", "B1", [changed, passed]),
                ("C", "B2", [changed])):
            attempt = self.store.begin(self.run_id, state["revision"], key)
            result = dict(status="BLOCKED", baseline_key=baseline_key, baseline_results=observations)
            state = self.store.finish(self.run_id, attempt["revision"], attempt["attempt"], key, result)
        expected = {"B1": {"test": first, "build": passed}, "B2": {"test": changed}}
        self.assertEqual(state["baseline_history"], expected)
        with self.assertRaises(StoreError):
            self.store.update(self.run_id, state["revision"], {"baseline_history": {}})
        pause = self.store.pause(self.run_id, state["revision"], "C1", "Which format?", "S")
        self.store.confirm_pause(pause["run"], pause["revision"])
        child = self.store.continue_from(self.run_id, "s", "/project", "S")
        self.assertEqual(self.store.read(child)["baseline_history"], expected)

    def test_passing_regression_on_baseline_blocks_retry_for_same_key(self):
        failure = {"status": "BLOCKED", "results": [
            {"id": "tests", "status": "BLOCKED",
             "evidence": {"baseline_regression": {"status": "PASS"}}}
        ]}
        self.store.begin(self.run_id, 0, "K")
        self.store.finish(self.run_id, 1, 1, "K", failure)
        self.store.begin(self.run_id, 2, "K")
        retry = self.store.finish(self.run_id, 3, 2, "K", {"status": "PASS"})
        self.assertEqual(retry["result"], {"status": "BLOCKED", "prior_failure": failure})

    def test_changes_and_revocation_invalidate_checks(self):
        self.store.begin(self.run_id, 0, "K")
        self.store.finish(self.run_id, 1, 1, "K", "PASS")
        state = self.store.update(self.run_id, 2, {"frozen": {"cases": [1]}})
        self.assertIsNone(state["result"])
        with self.assertRaises(Conflict):
            self.store.update(self.run_id, 2, {"frozen": {}})
        with self.assertRaises(StoreError):
            self.store.update(self.run_id, 3, {"result": "PASS"})
        self.store.begin(self.run_id, 3, "K")
        self.store.revoke(self.run_id, 4)
        with self.assertRaises(Conflict):
            self.store.finish(self.run_id, 5, 2, "K", "PASS")
        self.assertEqual(self.store.read(self.run_id)["frozen"], {"cases": [1]})

    def test_failed_write_can_only_revoke_a_matching_approval(self):
        self.store.update(self.run_id, 0, {"environment": "profile"})
        self.store.begin(self.run_id, 1, "key")
        passed = self.store.finish(self.run_id, 2, 1, "key", {"status": "PASS"})
        for binding in [("other", "/project", "profile"), ("s", "/other", "profile"), ("s", "/project", "changed")]:
            with self.subTest(binding=binding), self.assertRaises(Conflict):
                self.store.revoke_approval(self.run_id, *binding)
        self.assertEqual(self.store.read(self.run_id), passed)
        for _ in range(2):
            self.store.revoke_approval(self.run_id, "s", "/project", "profile")
            self.assertEqual(self.store.read(self.run_id), dict(passed, result=None, key=None, revision=4))

    def test_pause_and_continue_from_hook_binding(self):
        fields = {"ticket": "t", "frozen": {"id": 7}, "votes": ["PASS"]}
        self.store.update(self.run_id, 0, fields)
        self.store.begin(self.run_id, 1, "K")
        self.store.finish(self.run_id, 2, 1, "K", "FAIL")
        args = (self.run_id, 3, "C1", "  Which format?  ", "S")
        paused = self.store.pause(*args)
        self.assertEqual(self.store.pause(*args), paused)
        self.assertEqual(self.store.paused("s", "/project"), [])
        with self.assertRaises(Conflict):
            self.store.continue_from(self.run_id, "s", "/project", "S")
        paused = self.store.confirm_pause(self.run_id, paused["revision"])
        self.assertEqual(paused["pause"], {"status": "PAUSED", "requirement": "C1",
                                           "question": "Which format?", "tree": "S"})
        self.assertIsNone(paused["result"])
        self.assertNotIn("ticket", paused)
        with self.assertRaises(Conflict):
            self.store.begin(self.run_id, paused["revision"], "K")
        self.assertEqual(self.store.paused("s", "/project"), [self.run_id])
        for session, root, tree in [("other", "/project", "S"), ("s", "/other", "S"),
                                    ("s", "/project", "modified")]:
            with self.assertRaises(Conflict):
                self.store.continue_from(self.run_id, session, root, tree)
        target = self.store.create("s", "/project")
        with self.assertRaises(Conflict):
            self.store.continue_from(self.run_id, "s", "/project", "S", run=target)
        self.store.update(target, 0, {"environment": "profile", "original_request": "Keep JSON.\n"})
        self.store.bind_baseline(target, 1, "S")
        successor = self.store.continue_from(self.run_id, "s", "/project", "S", run=target)
        self.assertEqual(target, successor)
        self.assertEqual(self.store.paused("s", "/project"), [])
        state = self.store.read(successor)
        self.assertEqual(state["baseline"], "B")
        self.assertEqual(state["environment"], "profile")
        self.assertEqual(state["original_request"], "Keep JSON.\n")
        self.assertEqual(state["previous_frozen"], fields["frozen"])
        self.assertEqual(state["failures"], {"K": "FAIL"})
        self.assertEqual(state["continue_from"], self.run_id)
        self.assertEqual(state["attempt"], 0)
        self.assertIsNone(state["result"])
        self.assertNotIn("votes", state)
        self.assertNotIn("frozen", state)
        self.assertEqual(self.store.continue_from(self.run_id, "s", "/project", "S", run=target),
                         target)
        self.assertEqual(self.store.read(target), state)
        with self.assertRaises(Conflict):
            self.store.continue_from(self.run_id, "s", "/project", "S")

    def test_continuation_fields_commit_with_claim_and_replay_once(self):
        paused = self.store.pause(self.run_id, 0, "C1", "Which format?", "S")
        paused = self.store.confirm_pause(self.run_id, paused["revision"])
        target = self.store.create("s", "/project")
        fresh = self.store.bind_baseline(target, 0, "S")
        args = (self.run_id, "s", "/project", "S")
        for bad in ({"baseline": "other"}, {"failures": {}}, {"ticket": object()},
                    {"original_request": "replacement"}):
            with self.assertRaises(StoreError):
                self.store.continue_from(*args, run=target, fields=bad)
            self.assertEqual(self.store.read(self.run_id), paused)
            self.assertEqual(self.store.read(target), fresh)
        fields = {"ticket": "issued", "requirements": ["C1"]}
        self.assertEqual(self.store.continue_from(*args, run=target, fields=fields), target)
        state = self.store.read(target)
        self.assertEqual(state["ticket"], "issued")
        self.assertEqual(state["requirements"], ["C1"])
        self.assertEqual(self.store.continue_from(*args, run=target, fields=fields), target)
        with self.assertRaises(Conflict):
            self.store.continue_from(*args, run=target, fields={"ticket": "changed"})
        self.assertEqual(self.store.read(target), state)

    def test_two_pauses_preserve_evidence_before_next_freeze(self):
        for name, value in (("requirements", [{"id": "C1"}]), ("frozen", {"packet": {"cases": []}})):
            with self.subTest(name=name):
                run = self.store.create("s", "/project", "B")
                state = self.store.update(run, 0, {name: value})
                for tree in ("S1", "S2"):
                    pause = self.store.pause(run, state["revision"], "C1", "Which format?", tree)
                    self.store.confirm_pause(pause["run"], pause["revision"])
                    run = self.store.continue_from(run, "s", "/project", tree)
                    state = self.store.read(run)
                    self.assertEqual(state["previous_" + name], value)
                    self.assertNotIn(name, state)

    def test_discard_preserves_pauses_and_rejects_late_results(self):
        run = self.store.create("s", "/project", "B")
        pause = self.store.pause(self.run_id, 0, "C1", "Which format?", "S")
        self.store.confirm_pause(pause["run"], pause["revision"])
        self.store.begin(run, 0, "K")
        with self.assertRaises(Conflict):
            self.store.discard(self.run_id, 1)
        with self.assertRaises(Conflict):
            self.store.discard(run, 0)
        self.store.discard(run, 1)
        with self.assertRaises(StoreError):
            self.store.finish(run, 1, 1, "K", "PASS")
        self.assertEqual(self.store.paused("s", "/project"), [self.run_id])

    def test_discard_and_identifier_reuse_cannot_inherit_an_approval(self):
        for action in ("discard", "reuse"):
            with self.subTest(action=action):
                run = self.store.create(action, "/project", "B")
                with self.store._transaction(write=True) as db:
                    self.store.save_receipt(db, run, time.time() + 60, {"status": "PASS"})
                if action == "discard":
                    self.store.discard(run, 0)
                else:
                    self.store.cleanup(action)
                    self.store.create("new", "/project", "B", run=run)
                with self.store._transaction() as db:
                    self.assertEqual(self.store.read_receipt(db, run)[1]["status"], "STALE")

    def test_only_one_concurrent_successor(self):
        pause = self.store.pause(self.run_id, 0, "C1", "Which format?", "S")
        self.store.confirm_pause(pause["run"], pause["revision"])
        barrier = Barrier(2, timeout=2)

        def claim():
            barrier.wait()
            try:
                return self.store.continue_from(self.run_id, "s", "/project", "S")
            except Conflict:
                return None

        with ThreadPoolExecutor(2) as pool:
            claims = list(pool.map(lambda _: claim(), range(2)))
        self.assertEqual(claims.count(None), 1)
        winner = self.store.read(self.run_id)["continued_by"]
        self.assertIn(winner, claims)
        self.assertEqual(self.store.read(winner)["baseline"], "B")

    def test_busy_and_failed_writes_leave_the_attempt_recoverable(self):
        state = self.store.begin(self.run_id, 0, "K")
        with closing(sqlite3.connect(self.store.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(StoreError) as caught:
                self.store.finish(self.run_id, 1, 1, "K", "PASS")
            self.assertIsInstance(caught.exception.__cause__, sqlite3.OperationalError)
            db.rollback()
            db.execute("""CREATE TRIGGER reject_result BEFORE INSERT ON runs
                          BEGIN SELECT RAISE(FAIL, 'interrupted'); END""")
            with self.assertRaises(StoreError):
                self.store.finish(self.run_id, 1, 1, "K", "PASS")
            self.assertEqual(self.store.read(self.run_id), state)
            db.execute("DROP TRIGGER reject_result")
        self.store.finish(self.run_id, 1, 1, "K", "PASS")
        self.assertEqual(self.store.read(self.run_id)["result"], "PASS")

    def test_corrupt_record_fails_closed_even_for_valid_json(self):
        self.store.begin(self.run_id, 0, "K")
        self.store.finish(self.run_id, 1, 1, "K", "FAIL")
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute("UPDATE runs SET data=replace(data, 'FAIL', 'PASS')")
        with self.assertRaisesRegex(StoreError, "Corrupt"):
            self.store.read(self.run_id)

    def test_cleanup_is_session_scoped_and_leaves_project_alone(self):
        project = self.directory.parent / "project"
        project.mkdir()
        regression = project / "test.py"
        regression.write_text("persistent")
        other = self.store.create("other", project, "B")
        self.store.cleanup("s")
        with self.assertRaises(StoreError):
            self.store.read(self.run_id)
        self.assertEqual(self.store.read(other)["session"], "other")
        self.assertEqual(regression.read_text(), "persistent")

    def test_expired_parent_snapshot_is_kept_until_successor_closes(self):
        base = self.directory / f"base-{self.run_id}"
        base.mkdir()
        (base / "source").write_text("original")
        with patch("gate.store.time.time", return_value=100):
            store = Store(self.directory, ttl_seconds=60)
            store.update(self.run_id, 0, {"base_path": str(base)})
            pause = store.pause(self.run_id, 1, "C1", "Which format?", "S")
            store.confirm_pause(pause["run"], pause["revision"])
            child = store.continue_from(self.run_id, "s", "/project", "S")
        with patch("gate.store.time.time", return_value=130):
            updated = store.update(child, 0, {"ticket": "new"})
        with patch("gate.store.time.time", return_value=160):
            self.assertEqual(store.expire(), 1)
            self.assertEqual((base / "source").read_text(), "original")
            self.assertEqual(store.read(child)["base_path"], str(base))
            store.discard(child, updated["revision"])
            self.assertFalse(base.exists())

    def test_expiry_blocks_resume_even_before_cleanup(self):
        with patch("gate.store.time.time", return_value=100):
            store = Store(self.directory, ttl_seconds=60)
            run = store.create("other", "/project", "B")
            pause = store.pause(run, 0, "C1", "Which format?", "S")
            store.confirm_pause(pause["run"], pause["revision"])
        with patch("gate.store.time.time", return_value=160):
            with self.assertRaisesRegex(StoreError, "expired"):
                store.continue_from(run, "other", "/project", "S")
            self.assertEqual(store.expire(), 1)
            self.assertEqual(store.expire(), 0)
            self.assertEqual(store.read(self.run_id)["baseline"], "B")

    def test_create_reclaims_only_expired_snapshots(self):
        with patch("gate.store.time.time", return_value=100):
            run = Store(self.directory, ttl_seconds=1).create("old", "/project")
        expired = self.directory / ("base-" + run)
        active = self.directory / ("base-" + self.run_id)
        expired.mkdir()
        active.mkdir()
        self.store.create("new", "/project")
        self.assertFalse(expired.exists())
        self.assertTrue(active.is_dir())

    def test_private_modes_and_links(self):
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.store.database.stat().st_mode & 0o777, 0o600)
        self.directory.chmod(0o755)
        with self.assertRaises(StoreError):
            self.store.read(self.run_id)
        self.directory.chmod(0o700)
        backup = self.store.database.rename(self.directory / "backup")
        self.store.database.symlink_to(backup)
        with self.assertRaises(StoreError):
            self.store.read(self.run_id)
        with self.assertRaises(StoreError):
            Store(self.directory)

    def test_read_only_access_never_initializes_storage(self):
        missing = self.directory / "missing"
        with self.assertRaises(MissingRun):
            Store(missing, create=False).read(self.run_id)
        self.assertFalse(missing.exists())
        missing.mkdir(mode=0o700)
        with self.assertRaises(MissingRun):
            Store(missing, create=False).read(self.run_id)
        self.assertEqual(list(missing.iterdir()), [])
        self.assertEqual(Store(self.directory, create=False).read(self.run_id), self.store.read(self.run_id))


if __name__ == "__main__":
    unittest.main()
