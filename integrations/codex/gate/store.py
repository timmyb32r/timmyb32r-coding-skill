"""Private review sessions, attempts and completion records shared by the hook and CLI."""

import fcntl
import os
import re
import secrets
import shutil
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import snapshot
from .contracts import canonical, decode, digest, measured, remember_baseline
from .session import ReviewSession


SESSION_WAIT_SECONDS = 2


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
    "pause_obligations": None,
    "continue_from": None,
    "continued_by": None,
}
_HOOK_FIELDS = {"environment", "original_request"}
_RESERVED = _INITIAL.keys() | {
    "run", "session", "root", "baseline", "previous_frozen", "previous_requirements", "failures",
    "protected_tests", "protected_files", "baseline_history", "replay_paths",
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


def _unconfirmed_files(evidence, baseline_results):
    """Keep only files whose missing declarations still lack independent evidence editable."""
    unconfirmed = evidence.get("unconfirmed_declarations")
    if not unconfirmed or not evidence.get("observed_dirs"):
        return set()
    baseline_names = {name for row in baseline_results if row["id"] == "tests"
                      for name in row["evidence"].get("discovered", [])}
    new_tests = set(evidence.get("discovered", [])) - baseline_names
    for name in new_tests:
        package, _, test = name.partition(":")
        if f"{package}:{test.partition('/')[0]}" not in unconfirmed:
            return set()
    replay = evidence["baseline_regression"]["evidence"]
    declarations = replay["missing_declarations"]
    editable = set()
    protected = set()
    for name, paths in replay.get("declaration_files", {}).items():
        if set(unconfirmed.get(name, ())) == set(declarations[name]):
            editable.update(paths)
        else:
            protected.update(paths)
    return editable - protected


class Store:
    """Keep one record per run. Each call opens and closes its own connection.

    Read a revision, do slow work outside the store, then submit that revision.
    A successful mutation returns the new state. A conflict leaves it untouched.
    Runs expire after ttl_seconds without a write. Cleanup also removes orphaned snapshots.
    """

    def __init__(self, directory: Path, *, ttl_seconds: int = 86400, create=True):
        self.database = directory / "review.sqlite3"
        self.ttl_seconds = ttl_seconds
        try:
            if not create:
                self._check_storage()
                return
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._check_private(directory, stat.S_ISDIR, 0o700)
            # Closing a second descriptor for an open SQLite file can release
            # the process's locks. Open a raw descriptor only for a new file.
            try:
                flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW
                os.close(os.open(self.database, flags, 0o600))
            except FileExistsError:
                pass
            with self._transaction(write=True) as db:
                self._schema(db)
        except FileNotFoundError as cause:
            raise MissingRun("Gate storage missing") from cause
        except OSError as cause:
            raise StoreError("Cannot open private gate storage") from cause

    @staticmethod
    def _schema(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                run TEXT PRIMARY KEY, session TEXT NOT NULL,
                expires REAL NOT NULL, data TEXT NOT NULL, checksum TEXT NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS session_runs ON runs(session)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS receipts (
                run TEXT PRIMARY KEY, expires REAL NOT NULL, data TEXT NOT NULL,
                checksum TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS reviews (
                key TEXT PRIMARY KEY, data TEXT NOT NULL, checksum TEXT NOT NULL
            )
        """)

    @classmethod
    def check_existing(cls, directory):
        """Check storage before a pilot starts, without creating or repairing it."""
        try:
            store = cls(directory, create=False)
        except MissingRun:
            return
        with store._transaction() as db:
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                raise StoreError("Corrupt gate database")
            # An empty file passes quick_check, but cannot serve any operation.
            db.execute("SELECT run, session, expires, data, checksum FROM runs LIMIT 0")
            db.execute("SELECT run, expires, data, checksum FROM receipts LIMIT 0")
            db.execute("SELECT key, data, checksum FROM reviews LIMIT 0")

    def create(self, session, root, baseline=None, *, run=None) -> str:
        """Allocate a fresh run. The hook may defer the snapshot until the first write."""
        state = self._new_run(session, root, baseline, run)
        with self._transaction(write=True) as db:
            expired = self._expire(db)
            self._insert(db, state)
        if expired:
            self._collect_files()
        return state["run"]

    def read(self, run) -> dict:
        with self._transaction() as db:
            return self._read(db, run)

    def record_tester(self, run, attempt):
        """Append one public tester exchange privately, even if the run has since expired."""
        if not re.fullmatch(r"[a-f0-9]{32}", run):
            raise StoreError("Invalid run identifier")
        directory = self.database.parent / "tester"
        path = directory / f"{run}.json"
        # The store's write lock also serializes retries after a lost response.
        with self._transaction(write=True):
            directory.mkdir(mode=0o700, exist_ok=True)
            self._check_private(directory, stat.S_ISDIR, 0o700)
            try:
                self._check_private(path, stat.S_ISREG, 0o600)
            except FileNotFoundError:
                history = {"run": run, "attempts": []}
            else:
                history = decode(path.read_bytes())
                if history["run"] != run or not isinstance(history["attempts"], list):
                    raise StoreError("Invalid tester history")
            history["attempts"].append(attempt)
            pending = directory / f".{run}-{secrets.token_hex(16)}"
            descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(canonical(history))
                os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)

    @contextmanager
    def prepare(self, key, *, wait_seconds=SESSION_WAIT_SECONDS):
        """Stage a single event. Only commit() makes its changes visible.

        Snapshot this session's runs in memory so the hook can use the normal
        Store API, including reads of its own writes, during slow file checks.
        No SQLite lock on the live database is held across the callback.
        """
        with self._session_lock(key, wait_seconds), closing(sqlite3.connect(":memory:")) as staging:
            with self._transaction() as db:
                review = self.read_review(db, key)
                runs = self._runs(db, key)
            draft = _Draft(self, key, review, runs, staging)
            yield draft
        if draft.collect:
            self._collect_files()

    @staticmethod
    def read_review(db, key):
        row = db.execute("SELECT data, checksum FROM reviews WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        raw, checksum = row
        if digest([key, raw]) != checksum:
            raise StoreError("Corrupt review record")
        return raw

    @staticmethod
    def _save_review(db, key, data):
        db.execute("INSERT OR REPLACE INTO reviews VALUES (?, ?, ?)", (key, data, digest([key, data])))

    @staticmethod
    def _runs(db, key):
        return {row[0]: row for row in db.execute("SELECT * FROM runs WHERE session=?", (key,))}

    def review_current(self, state) -> bool:
        """Recheck the revision last, after all slow reads of review material."""
        try:
            match = "base_path" not in state or snapshot.review_copies_match(state)
        except (OSError, ValueError):
            match = False
        if self.read(state["run"])["revision"] != state["revision"]:
            raise Conflict("review superseded during verification")
        return match

    def receipt_copies_match(self, run, verdict):
        """Only SessionEnd may retain an approval without its run and copies."""
        try:
            state = self.read(run)
        except MissingRun:
            return True
        if state["revision"] != verdict.get("revision") or digest(state["result"]) != verdict.get("checks"):
            return False
        try:
            return self.review_current(state)
        except (Conflict, MissingRun):
            return False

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
                            if result["status"] == "PASS" and replay["status"] == "FAIL" and result.get("replay_paths"):
                                state["replay_paths"] = result["replay_paths"]
                                state.setdefault("protected_files", {}).update(
                                    {path: result["test_files"][path] for path in state["replay_paths"]})
                        evidence = row["evidence"]
                        for control in evidence.get("package_baselines", {}).values():
                            if "key" in control:
                                history = state["baseline_history"].setdefault(control["key"], {})
                                remember_baseline(history, [control["result"]])
                        observed = evidence.get("discovered", []) + evidence.get("observed_tests", [])
                        if observed:
                            state["protected_tests"] = sorted(set(state.get("protected_tests", ())) | set(observed))
                            directories = evidence.get("observed_dirs")
                            files = evidence.get("observed_files")
                            editable = _unconfirmed_files(evidence, result.get("baseline_results", []))
                            protected = state.setdefault("protected_files", {})
                            for path, fingerprint in result.get("test_files", {}).items():
                                parent = Path(path).parent
                                if "testdata" in parent.parts:
                                    protected[path] = fingerprint
                                elif path not in editable and (files is None or path in files) and (
                                        directories is None or parent.as_posix() in directories):
                                    protected[path] = fingerprint
            return self._save(db, state, result=result)

    def revoke(self, run, revision) -> dict:
        with self._transaction(write=True) as db:
            state = self._active(db, run, revision)
            return self._save(db, state, key=None, result=None)

    def revoke_approval(self, run, session, root, environment):
        """A failed command invalidates only the approval it observed."""
        with self._transaction(write=True) as db:
            self._revoke_approval(db, run, session, root, environment)

    def _revoke_approval(self, db, run, session, root, environment):
        state = self._read(db, run)
        if state["session"] != session or state["root"] != root or state["environment"] != environment:
            raise Conflict("Изменились задача или профиль")
        if state["result"] and state["result"]["status"] == "PASS":
            self._save(db, state, key=None, result=None)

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

    def confirm_pause(self, run, revision, *, obligations=None):
        """Only a successful Stop with the exact question can authorize continuation."""
        with self._transaction(write=True) as db:
            state = self._read(db, run)
            if not state["pause"] or state["continued_by"] or state["revision"] != revision:
                raise Conflict("Expected current unclaimed pause")
            if state["pause_confirmed"]:
                return state
            return self._save(db, state, pause_confirmed=True, pause_obligations=obligations)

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

    def require_continuation(self, state, previous=None):
        """A confirmed pause must be claimed before starting a new review."""
        paused = self.paused(state["session"], state["root"])
        if paused and paused != [previous]:
            raise StoreError("Укажи continue_from для подтверждённой паузы.")

    def continue_from(self, previous, session, root, tree, *, run=None, fields=None) -> str:
        """Claim a pause and publish the successor's application fields together."""
        if fields is None:
            fields = {}
        if not isinstance(fields, dict) or (_RESERVED | _HOOK_FIELDS).intersection(fields):
            raise StoreError("Expected continuation application fields only")
        # A continuation can change both the active review and its run.
        with self._session_lock(session), self._transaction(write=True) as db:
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
            if parent["pause_obligations"] is not None:
                self._resume_review(db, session, child["run"], parent["pause_obligations"])
            self._save(db, parent, continued_by=child["run"])
            if run is None:
                self._insert(db, child)
            else:
                self._save(db, child)
        return child["run"]

    def _resume_review(self, db, session, run, obligations):
        data = self.read_review(db, session)
        review = ReviewSession.load(data) if data else None
        if not review or not review.gate or review.gate.run != run:
            raise Conflict("Expected the active successor of a paused review")
        review.resume_obligations(obligations)
        self._save_review(db, session, review.dump())

    def _successor(self, db, parent, tree, run):
        session, root = parent["session"], parent["root"]
        child = self._new_run(session, root, parent["baseline"], run)
        if run is not None:
            # UserPromptSubmit allocated R. Its first snapshot must match the pause.
            target = self._read(db, run)
            expected = self._new_run(session, root, tree, run)
            expected["revision"] = 1
            if "environment" in target:
                binding = {name: target[name] for name in _HOOK_FIELDS if name in target}
                child.update(binding)
                expected.update(binding, revision=2)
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
            self.supersede(db, run)
            db.execute("DELETE FROM runs WHERE run=?", (run,))
        self._collect_files()

    def cleanup(self, session) -> None:
        """Check approved copies one last time before removing them."""
        with self._session_lock(session):
            stale = self._stale_approvals(session)
            with self._transaction(write=True) as db:
                for run, row in stale:
                    if self.read_receipt(db, run) == row:
                        self.save_receipt(db, run, row[0], {"status": "STALE", "reason": "Снимок ревью изменился."})
                db.execute("DELETE FROM reviews WHERE key=?", (session,))
                db.execute("DELETE FROM runs WHERE session=?", (session,))
                self._expire(db)
        self._collect_files()

    def _stale_approvals(self, session):
        # File checks must not hold a SQLite lock against other sessions.
        with self._transaction() as db:
            runs = db.execute("SELECT run FROM runs WHERE session=?", (session,))
            receipts = [(run, self.read_receipt(db, run)) for (run,) in runs]
        return [(run, row) for run, row in receipts if row and row[1]["status"] == "PASS"
                and not self.receipt_copies_match(run, row[1])]

    def _collect_files(self):
        # List candidates first so a newly created snapshot cannot race the lookup.
        candidates = list(self.database.parent.iterdir())
        with self._transaction() as db:
            states = [self._decode(row) for row in db.execute("SELECT * FROM runs")]
        runs = {state["run"] for state in states}
        referenced = {Path(state["base_path"]).name for state in states if state.get("base_path")}
        for path in candidates:
            if re.fullmatch(r"review-[0-9a-f]{64}\.lock", path.name):
                # Acquiring and releasing an abandoned lock removes its file.
                with self._try_lock(path, create=False):
                    continue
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
        self._collect_files()
        return count

    @staticmethod
    def _expire(db):
        db.execute("DELETE FROM receipts WHERE expires<=?", (time.time(),))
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
    def _session_lock(self, key, wait_seconds=SESSION_WAIT_SECONDS):
        """Serialize hook events for one session without locking the database."""
        path = self.database.with_name(f"review-{digest(key)}.lock")
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            with self._try_lock(path, create=True) as acquired:
                if acquired:
                    yield
                    return
            time.sleep(0.01)
        raise Conflict("Timed out waiting for another review event")

    @contextmanager
    def _try_lock(self, path, *, create):
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if create:
            flags |= os.O_CREAT
        try:
            descriptor = os.open(path, flags, 0o600)
        except FileNotFoundError:
            yield False
            return
        with os.fdopen(descriptor, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            # The preceding owner may have unlinked this inode between
            # open and flock. Retry by name instead of entering on a stale fd.
            if not os.fstat(descriptor).st_nlink:
                yield False
                return
            self._check_private(path, stat.S_ISREG, 0o600)
            try:
                yield True
            finally:
                path.unlink(missing_ok=True)

    def _check_storage(self):
        self._check_private(self.database.parent, stat.S_ISDIR, 0o700)
        self._check_private(self.database, stat.S_ISREG, 0o600)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.database.with_name(self.database.name + suffix)
            try:
                self._check_private(sidecar, stat.S_ISREG, 0o600)
            except FileNotFoundError:
                continue

    @contextmanager
    def _connection(self, write):
        self._check_storage()
        mode = "rw" if write else "ro"
        uri = self.database.absolute().as_uri() + "?mode=" + mode
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            yield db

    @contextmanager
    def _transaction(self, *, write=False):
        try:
            with self._connection(write) as db, db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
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
        self.supersede(db, state["run"])
        db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", self._record(state))

    @staticmethod
    def read_receipt(db, run):
        row = db.execute("SELECT expires, data, checksum FROM receipts WHERE run=? AND expires>?",
                         (run, time.time())).fetchone()
        if not row:
            return None
        expires, raw, checksum = row
        if digest([run, expires, raw]) != checksum:
            raise StoreError("Повреждённая запись о завершении")
        return expires, decode(raw)

    @staticmethod
    def save_receipt(db, run, expires, data):
        expires = float(expires)
        raw = canonical(data).decode()
        checksum = digest([run, expires, raw])
        db.execute("INSERT OR REPLACE INTO receipts VALUES (?, ?, ?, ?)", (run, expires, raw, checksum))

    def supersede(self, db, run):
        # A later cleanup must never turn a superseded attempt into an approval.
        receipt = self.read_receipt(db, run)
        if receipt:
            self.save_receipt(db, run, receipt[0], {"status": "STALE", "reason": "Проверка заменена"})

    def publish(self, db, key, run, data, previous_stop):
        """Bind a decision to its live attempt without extending it on redelivery."""
        now = time.time()
        row = db.execute("SELECT session, expires FROM runs WHERE run=?", (run,)).fetchone()
        if not row or row[0] != key:
            raise Conflict("Нет привязки запуска к сессии")
        if not data:
            db.execute("DELETE FROM receipts WHERE run=?", (run,))
            return
        expires = now + self.ttl_seconds
        current = self.read_receipt(db, run)
        if data.get("stop"):
            expires = min(expires, row[1])
            if expires <= now:
                raise Conflict("Срок действия попытки истёк")
            if data["stop"] == previous_stop:
                if not current or current[1].get("stop") != previous_stop:
                    raise Conflict("Нет действующего подтверждения Stop")
                expires = current[0]
        if not current or current[1] != data:
            self.save_receipt(db, run, expires, data)

    def _save(self, db, state, **changes):
        state.update(changes, revision=state["revision"] + 1)
        self.supersede(db, state["run"])
        db.execute("REPLACE INTO runs VALUES (?, ?, ?, ?, ?)", self._record(state))
        return state


class _Draft(Store):
    """Unpublished run changes for one review event."""

    def __init__(self, store, key, review, runs, db):
        self.database = store.database
        self.ttl_seconds = store.ttl_seconds
        self.live = store
        self.key = key
        self.review = review
        self.original = runs
        self.collect = False
        self.depends_on_runs = False
        self.staging = db
        with db:
            self._schema(db)
            db.executemany("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", runs.values())

    @contextmanager
    def _connection(self, write):
        self.depends_on_runs = True
        yield self.staging

    def revoke_approval(self, run, session, root, environment):
        # A concurrent check supersedes this revocation, never the fact that
        # the command ended. Keep this conditional change out of the read set.
        with self.staging:
            self._revoke_approval(self.staging, run, session, root, environment)

    def _collect_files(self):
        # A rollback may still need the old snapshot.
        self.collect = True

    @contextmanager
    def commit(self, data):
        """Publish the session, its attempts and its verdict in one transaction."""
        runs = self._runs(self.staging, self.key)
        if self.staging.execute("SELECT 1 FROM runs WHERE session!=?", (self.key,)).fetchone():
            raise Conflict("Чужая задача")
        changed = {run for run in runs.keys() | self.original.keys()
                   if runs.get(run) != self.original.get(run)}
        with self.live._transaction(write=True) as db:
            if self.read_review(db, self.key) != self.review:
                raise Conflict("Задача изменилась во время обработки события")
            # Session-only facts (notably PostToolUse) can commit against a
            # newer attempt. Decisions based on a run still require that run.
            if self.depends_on_runs or changed:
                current = self._runs(db, self.key)
                if self.depends_on_runs and current != self.original:
                    raise Conflict("Попытка изменилась во время обработки события")
                changed = {run for run in changed if current.get(run) == self.original.get(run)}
            for run in changed:
                self.live.supersede(db, run)
                if run in self.original:
                    db.execute("DELETE FROM runs WHERE run=?", (run,))
                if run in runs:
                    db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)", runs[run])
            if changed and self._expire(db):
                self.collect = True
            if data != self.review:
                self._save_review(db, self.key, data)
            yield db
