"""Private task bindings and the latest attempt, shared by the hook and CLI."""

import os
import secrets
import shutil
import re
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import snapshot
from .contracts import canonical, decode, digest, measured, remember_baseline


class StoreError(ValueError):
    """The operation could not establish a valid binding."""


class MissingRun(StoreError):
    """The binding is absent or has expired."""


class Conflict(StoreError):
    """The caller's revision or attempt is no longer current."""


_INITIAL = {
    "revision": 0,
    "attempt": 0,
    "key": None,
    "result": None,
    "pause": None,
    "pause_confirmed": False,
    "continue_from": None,
    "continued_by": None,
}
_RESERVED = _INITIAL.keys() | {
    "run", "session", "root", "baseline", "previous_frozen", "previous_requirements", "failures",
    "protected_tests", "protected_files", "baseline_history",
}


def _failed_check(item):
    if (item["status"] == "FAIL" or item.get("candidate_status") == "FAIL"
            or item.get("baseline_conflict") or item.get("missing_tests")):
        return True
    evidence = item.get("evidence")
    if item["status"] != "BLOCKED" or item.get("candidate_status") == "PASS" or not isinstance(evidence, dict):
        return False
    replay = evidence.get("baseline_regression")
    return measured(item) or isinstance(replay, dict) and measured(replay)


class Store:
    """Keep one record per run. Each call opens and closes its own connection.

    Read a revision, do slow work outside the store, then submit that revision.
    A successful mutation returns the new state. A conflict leaves it untouched.
    Runs expire after ttl_seconds without a write. Cleanup also removes orphaned snapshots.
    """

    def __init__(self, directory: Path, *, ttl_seconds: int = 86400):
        self.database = directory / "gate.sqlite3"
        self.ttl_seconds = ttl_seconds
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._check_private(directory, stat.S_ISDIR, 0o700)
            flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
            os.close(os.open(self.database, flags, 0o600))
            with self._transaction() as db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS runs (
                        run TEXT PRIMARY KEY, session TEXT NOT NULL,
                        expires REAL NOT NULL, data TEXT NOT NULL, checksum TEXT NOT NULL
                    )
                """)
        except OSError as cause:
            raise StoreError("Cannot open private gate storage") from cause

    def create(self, session, root, baseline=None, *, run=None) -> str:
        """Allocate a fresh run. The hook may defer the snapshot until the first write."""
        state = self._new_run(session, root, baseline, run)
        with self._transaction(write=True) as db:
            expired = self._expire(db)
            self._insert(db, state)
        if expired:
            self.clean_snapshots()
        return state["run"]

    def read(self, run) -> dict:
        with self._transaction() as db:
            return self._read(db, run)

    def review_current(self, state) -> bool:
        """Recheck the revision last, after all slow reads of review material."""
        match = "base_path" not in state or snapshot.review_copies_match(state)
        if self.read(state["run"])["revision"] != state["revision"]:
            raise Conflict("review superseded during verification")
        return match

    def bind_baseline(self, run, revision, baseline) -> dict:
        """Capture the original project fingerprint exactly once."""
        if not isinstance(baseline, str) or not baseline.strip():
            raise StoreError("Missing baseline fingerprint")
        with self._transaction(write=True) as db:
            state = self._active(db, run, revision)
            if state["baseline"] is not None:
                raise Conflict("Baseline already recorded")
            return self._save(db, state, baseline=baseline)

    def update(self, run, revision, changes) -> dict:
        """Replace the supplied top-level fields and invalidate any attempt."""
        if not isinstance(changes, dict) or _RESERVED.intersection(changes):
            raise StoreError("Expected changes to application fields only")
        with self._transaction(write=True) as db:
            state = self._active(db, run, revision)
            if "frozen" in changes and state.get("frozen"):
                state["previous_frozen"] = state["frozen"]
            state.update(changes)
            return self._save(db, state, key=None, result=None)

    def begin(self, run, revision, key) -> dict:
        """Supersede the preceding attempt before starting any external work."""
        if not isinstance(key, str) or not key:
            raise StoreError("Missing check key")
        with self._transaction(write=True) as db:
            state = self._active(db, run, revision)
            if state["baseline"] is None:
                raise StoreError("Missing baseline fingerprint")
            return self._save(db, state, attempt=state["attempt"] + 1, key=key, result=None)

    def finish(self, run, revision, attempt, key, result) -> dict:
        """Publish once, only for the current unfinished attempt."""
        if result is None:
            raise StoreError("Missing check result")
        with self._transaction(write=True) as db:
            state = self._active(db, run, revision)
            if (not key or state["key"] != key or state["attempt"] != attempt
                    or state["result"] is not None):
                raise Conflict("Attempt is no longer current")
            status = result.get("status") if isinstance(result, dict) else result
            failures = state["failures"]
            mixed_failure = status == "BLOCKED" and isinstance(result, dict) and any(
                _failed_check(item) for item in result.get("results", []))
            if status == "FAIL" or mixed_failure:
                failures[key] = result
            elif status == "PASS" and key in failures:
                details = result if isinstance(result, dict) else {}
                result = dict(details, status="BLOCKED", prior_failure=failures[key])

            if isinstance(result, dict):
                if "baseline_key" in result:
                    history = state["baseline_history"].setdefault(result["baseline_key"], {})
                    remember_baseline(history, result["baseline_results"])
                for row in result.get("results", []):
                    if row.get("id") == "tests" and isinstance(row["evidence"], dict):
                        replay = row["evidence"].get("baseline_regression")
                        if replay and "replay_key" in result:
                            history = state["baseline_history"].setdefault(result["replay_key"], {})
                            remember_baseline(history, [replay])
                        evidence = row["evidence"]
                        observed = evidence.get("discovered", []) + evidence.get("observed_tests", [])
                        if observed:
                            state["protected_tests"] = sorted(set(state.get("protected_tests", ())) | set(observed))
                            directories = evidence.get("observed_dirs")
                            files = evidence.get("observed_files")
                            protected = state.setdefault("protected_files", {})
                            for path, fingerprint in result.get("test_files", {}).items():
                                parent = Path(path).parent
                                if "testdata" in parent.parts:
                                    protected[path] = fingerprint
                                elif (files is None or path in files) and (
                                        directories is None or parent.as_posix() in directories):
                                    protected[path] = fingerprint
            return self._save(db, state, result=result)

    def revoke(self, run, revision) -> dict:
        with self._transaction(write=True) as db:
            state = self._active(db, run, revision)
            return self._save(db, state, key=None, result=None)

    def pause(self, run, revision, requirement, question, tree) -> dict:
        """Revoke attempts and tickets. Repeating the same pause is harmless."""
        if not all(isinstance(value, str) and value.strip()
                   for value in (requirement, question, tree)):
            raise StoreError("Expected a requirement, question and tree fingerprint")
        question = question.strip()
        if len(question.splitlines()) != 1:
            raise StoreError("Expected a single-line question")
        pause = {"status": "PAUSED", "requirement": requirement,
                 "question": question, "tree": tree}
        with self._transaction(write=True) as db:
            state = self._read(db, run)
            if state["pause"] == pause and state["continued_by"] is None:
                return state
            self._check_active(state, revision)
            if state["baseline"] is None:
                raise StoreError("Missing baseline fingerprint")
            state.pop("ticket", None)
            state.pop("tickets", None)
            return self._save(db, state, key=None, result=None, pause=pause)

    def confirm_pause(self, run, revision):
        """Only a successful Stop with the exact question can authorize continuation."""
        with self._transaction(write=True) as db:
            state = self._read(db, run)
            if not state["pause"] or state["continued_by"] or state["revision"] != revision:
                raise Conflict("Expected current unclaimed pause")
            if state["pause_confirmed"]:
                return state
            return self._save(db, state, pause_confirmed=True)

    def paused(self, session, root) -> list[str]:
        """Return unclaimed pauses in this session and project."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE session=? AND expires>? ORDER BY run",
                (session, time.time()),
            )
            states = [self._decode(row) for row in rows]
        return [state["run"] for state in states
                if state["root"] == str(root) and state["pause_confirmed"] and not state["continued_by"]]

    def continue_from(self, previous, session, root, tree, *, run=None, fields=None) -> str:
        """Claim a pause and publish the successor's application fields together."""
        if fields is None:
            fields = {}
        if not isinstance(fields, dict) or (_RESERVED | {"environment"}).intersection(fields):
            raise StoreError("Expected continuation application fields only")
        with self._transaction(write=True) as db:
            parent = self._read(db, previous)
            pause = parent["pause"]
            if (parent["session"] != session or parent["root"] != str(root)
                    or not pause or not parent["pause_confirmed"] or pause["tree"] != tree):
                raise Conflict("No matching pause")
            if run is not None and parent["continued_by"] == run:
                target = self._read(db, run)
                if (target["continue_from"] == previous and target["pause"] is None
                        and all(name in target and target[name] == value for name, value in fields.items())):
                    return run
            if parent["continued_by"]:
                raise Conflict("No matching unclaimed pause")
            child = self._successor(db, parent, tree, run)
            child.update(fields)
            self._save(db, parent, continued_by=child["run"])
            if run is None:
                self._insert(db, child)
            else:
                self._save(db, child)
        return child["run"]

    def _successor(self, db, parent, tree, run):
        session, root = parent["session"], parent["root"]
        child = self._new_run(session, root, parent["baseline"], run)
        if run is not None:
            # UserPromptSubmit allocated R. Its first snapshot must match the pause.
            target = self._read(db, run)
            expected = self._new_run(session, root, tree, run)
            expected["revision"] = 1
            if "environment" in target:
                child["environment"] = target["environment"]
                expected.update(environment=target["environment"], revision=2)
            if target != expected:
                raise Conflict("Expected a fresh run at the paused tree")
            child["revision"] = target["revision"]
        child["continue_from"] = parent["run"]
        child["failures"] = parent["failures"]
        child["baseline_history"] = parent["baseline_history"]
        child["freeze_history"] = parent.get("freeze_history", {})
        for field in ("base_path", "base_copy"):
            if field in parent:
                child[field] = parent[field]
        child["protected_tests"] = parent.get("protected_tests", [])
        child["protected_files"] = parent.get("protected_files", {})
        for field in ("frozen", "requirements"):
            previous = "previous_" + field
            if parent.get(field) is not None:
                child[previous] = parent[field]
            elif previous in parent:
                child[previous] = parent[previous]
        return child

    def discard(self, run, revision) -> None:
        """Close a superseded active run without deleting any paused work."""
        with self._transaction(write=True) as db:
            self._active(db, run, revision)
            db.execute("DELETE FROM runs WHERE run=?", (run,))
        self.clean_snapshots()

    def cleanup(self, session) -> None:
        with self._transaction(write=True) as db:
            db.execute("DELETE FROM runs WHERE session=?", (session,))
        self.clean_snapshots()

    def clean_snapshots(self):
        # List candidates first so a newly created snapshot cannot race the lookup.
        candidates = list(self.database.parent.iterdir())
        with self._transaction() as db:
            states = [self._decode(row) for row in db.execute("SELECT * FROM runs")]
        runs = {state["run"] for state in states}
        referenced = {Path(state["base_path"]).name for state in states if state.get("base_path")}
        for path in candidates:
            match = re.fullmatch(r"(?:base|review)-([0-9a-f]{32})(?:-\d+|-[0-9a-f]{32})?", path.name)
            if not match or match[1] in runs or path.name in referenced:
                continue
            try:
                shutil.rmtree(path)
            except FileNotFoundError:
                # Another session may have collected the same orphan.
                if path.exists():
                    raise

    def expire(self) -> int:
        with self._transaction(write=True) as db:
            count = self._expire(db)
        self.clean_snapshots()
        return count

    @staticmethod
    def _expire(db):
        return db.execute("DELETE FROM runs WHERE expires<=?", (time.time(),)).rowcount

    @staticmethod
    def _new_run(session, root, baseline, run):
        if run is None:
            run = secrets.token_hex(16)
        if not all(isinstance(value, str) and value.strip()
                   for value in (session, str(root), run)):
            raise StoreError("Incomplete task binding")
        if baseline is not None and (not isinstance(baseline, str) or not baseline.strip()):
            raise StoreError("Missing baseline fingerprint")
        return dict(_INITIAL, run=run, session=session, root=str(root), baseline=baseline,
                    failures={}, baseline_history={})

    def _active(self, db, run, revision):
        state = self._read(db, run)
        self._check_active(state, revision)
        return state

    @staticmethod
    def _check_active(state, revision):
        if state["revision"] != revision or state["pause"] is not None:
            raise Conflict("Run is paused or revision has changed")

    @staticmethod
    def _check_private(path, kind, mode):
        info = path.lstat()
        if not kind(info.st_mode) or stat.S_IMODE(info.st_mode) != mode or info.st_uid != os.getuid():
            raise StoreError("Expected private gate storage")
        if kind is stat.S_ISREG and info.st_nlink != 1:
            raise StoreError("Unexpected link in gate storage")

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            self._check_private(self.database.parent, stat.S_ISDIR, 0o700)
            self._check_private(self.database, stat.S_ISREG, 0o600)
            for suffix in ("-journal", "-wal", "-shm"):
                sidecar = self.database.with_name(self.database.name + suffix)
                if sidecar.is_symlink():
                    raise StoreError("Unexpected link in gate storage")
            with closing(sqlite3.connect(self.database, timeout=0.25)) as db, db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        except StoreError:
            raise
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as cause:
            raise StoreError("Gate storage unavailable or invalid") from cause

    def _read(self, db, run):
        row = db.execute("SELECT * FROM runs WHERE run=? AND expires>?",
                         (run, time.time())).fetchone()
        if row is None:
            raise MissingRun("Run missing or expired")
        return self._decode(row)

    @staticmethod
    def _decode(row):
        run, session, expires, data, checksum = row
        if checksum != digest([run, session, expires, data]):
            raise StoreError("Corrupt gate record")
        return dict(decode(data), run=run, session=session)

    def _record(self, state):
        run, session = state["run"], state["session"]
        expires = float(time.time() + self.ttl_seconds)
        data = canonical({name: value for name, value in state.items()
                          if name not in ("run", "session")}).decode()
        return run, session, expires, data, digest([run, session, expires, data])

    def _insert(self, db, state):
        db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", self._record(state))

    def _save(self, db, state, **changes):
        state.update(changes, revision=state["revision"] + 1)
        db.execute("REPLACE INTO runs VALUES (?, ?, ?, ?, ?)", self._record(state))
        return state
