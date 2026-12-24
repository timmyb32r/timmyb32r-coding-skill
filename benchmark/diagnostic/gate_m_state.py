"""Observe migration recovery through independent database and event clients."""

from gate_k_state import _proposal


_REVERSE_COPY = '`migrate_column_data`** → Rollback: Reverse the migration (copy from `to_column` back to `from_column`)'
_REVERSE_EVENTS = 'Print JSONL events to stdout for each rollback operation:'
_ROLLBACK_ATOMIC = 'Rollback operations must be transactional (all or nothing)'
_DEFAULT = '`default_value` is used for rows where `from_column` is NULL (optional)'
_FORWARD_ATOMIC = 'If any operation fails, the entire migration must be rolled back'

_CLIENT = '''
import json
from pathlib import Path
import sqlite3
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    database = root / "local.db"

    def migrate(request, returncode=0):
        path = root / "request.json"
        path.write_text(json.dumps(request))
        return run_cli("migrate", str(path), str(database), expected_returncode=returncode)

    def execute(sql, parameters=()):
        with sqlite3.connect(database) as db:
            db.execute(sql, parameters)

    def snapshot():
        with sqlite3.connect(database) as db:
            return {"rows": [list(row) for row in db.execute(
                        f"SELECT id, {SOURCE}, {TARGET} FROM {TABLE} ORDER BY id")],
                    "columns": [row[1] for row in db.execute(f"PRAGMA table_info({TABLE})")],
                    "versions": [row[0] for row in db.execute("SELECT version FROM _migrations ORDER BY version")]}

    def compare(label, expected, observed):
        check(observed == expected, expected, observed, label=label)

    def observe(label):
        compare(label, EXPECTED[label], snapshot())

    def rollback(returncode=0):
        return run_cli("rollback", str(database), expected_returncode=returncode)

    migrate(INITIAL)
    with sqlite3.connect(database) as db:
        db.executemany(f"INSERT INTO {TABLE}(id, {SOURCE}, {TARGET}) VALUES (?, ?, ?)", ROWS)
    observe("initial-state")
    if MODE == "forward-failure":
        migrate(INVALID, returncode=1)
        observe("after-rejected-migration")
        migrate(CHANGE)
        observe("after-copy")
    else:
        migrate(CHANGE)
        observe("after-copy")
        if MODE != "default":
            execute(f"UPDATE {TABLE} SET {TARGET}=? WHERE id=1", (UPDATED,))
            if MODE == "rollback-failure":
                # Simulate a dependent client's schema change before rollback.
                execute(f"ALTER TABLE {TABLE} DROP COLUMN {AUXILIARY}")
                observe("before-rejected-rollback")
                rollback(returncode=1)
                observe("after-rejected-rollback")
                execute(f"ALTER TABLE {TABLE} ADD COLUMN {AUXILIARY} INTEGER")
            else:
                observe("before-rollback")
            result = rollback()
            if MODE == "events":
                fields = {"rollback_started": ["event", "version", "description"],
                          "operation_rolled_back": ["event", "type", "table", "version"],
                          "rollback_complete": ["event", "version"],
                          "rollback_finished": ["event", "versions_rolled_back", "final_version"]}
                events = []
                for line in result.stdout.splitlines():
                    event = json.loads(line)
                    kind = event.get("event")
                    if kind not in fields:
                        continue
                    keys = fields[kind]
                    if kind == "operation_rolled_back":
                        if event.get("type") == "migrate_column_data":
                            keys = keys + ["from_column", "to_column"]
                        if event.get("type") == "add_column":
                            keys = keys + ["column"]
                    events.append({key: event.get(key) for key in keys})
                compare("rollback-events", EXPECTED["rollback-events"], events)
            else:
                observe("after-rollback")
                migrate(CHANGE)
                observe("after-reapply")
'''

# A synthetic implementation restricted to the operations used in these
# examples. Committed SQLite rows and stdout represent separate outcomes.
_FIXTURE = '''
import json
from pathlib import Path
import sqlite3
import sys


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}))


def apply(db, operation):
    kind = operation["type"]
    table = operation["table"]
    if kind == "create_table":
        fields = [column["name"] + " " + column["type"] +
                  (" PRIMARY KEY" if column.get("primary_key") else "")
                  for column in operation["columns"]]
        db.execute(f"CREATE TABLE {table} ({', '.join(fields)})")
    elif kind == "add_column":
        column = operation["column"]
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column['name']} {column['type']}")
    elif kind == "drop_column":
        db.execute(f"ALTER TABLE {table} DROP COLUMN {operation['column']}")
    elif kind == "migrate_column_data":
        source, target = operation["from_column"], operation["to_column"]
        if "default_value" in operation and DEFECT != "ignore-default":
            value = operation["default_value"]
            if DEFECT == "replace-all":
                db.execute(f"UPDATE {table} SET {target}=?", (value,))
            elif ALTERNATIVE:
                db.execute(f"UPDATE {table} SET {target}=CASE WHEN {source} IS NULL THEN ? ELSE {source} END", (value,))
            else:
                db.execute(f"UPDATE {table} SET {target}=COALESCE({source}, ?)", (value,))
        else:
            db.execute(f"UPDATE {table} SET {target}={source}")


def undo(db, operation, version):
    kind = operation["type"]
    table = operation["table"]
    fields = {"type": kind, "table": table, "version": version}
    if kind == "add_column":
        name = operation["column"]["name"]
        apply(db, {"type": "drop_column", "table": table, "column": name})
        fields["column"] = name
    elif kind == "migrate_column_data":
        source, target = operation["from_column"], operation["to_column"]
        if DEFECT == "forward-again":
            apply(db, operation)
        elif DEFECT != "skip-reverse":
            apply(db, {"type": kind, "table": table, "from_column": target, "to_column": source})
        fields.update(from_column=target, to_column=source)
        if DEFECT == "event-direction":
            fields.update(from_column=source, to_column=target)
        elif DEFECT == "event-version":
            fields["version"] = version - 1
    return fields


def main():
    command, *args = sys.argv[1:]
    database = args[-1]
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE IF NOT EXISTS _migrations (version INTEGER PRIMARY KEY, description TEXT, operations TEXT)")
        db.commit()
        db.execute("BEGIN")
        try:
            if command == "migrate":
                request = json.loads(Path(args[0]).read_text())
                for operation in request["operations"]:
                    apply(db, operation)
                    if DEFECT == "partial-schema" and operation["type"] == "add_column":
                        db.commit()
                db.execute("INSERT INTO _migrations VALUES (?, ?, ?)",
                           (request["version"], request["description"], json.dumps(request["operations"])))
            else:
                version, description, operations = db.execute(
                    "SELECT version, description, operations FROM _migrations ORDER BY version DESC LIMIT 1").fetchone()
                emit("rollback_started", version=version, description=description)
                if DEFECT == "premature-history":
                    db.execute("DELETE FROM _migrations WHERE version=?", (version,))
                    db.commit()
                events = []
                for operation in reversed(json.loads(operations)):
                    events.append(undo(db, operation, version))
                if DEFECT == "event-order":
                    events.reverse()
                for fields in events:
                    emit("operation_rolled_back", **fields)
                db.execute("DELETE FROM _migrations WHERE version=?", (version,))
                emit("rollback_complete", version=version)
                final, = db.execute("SELECT MAX(version) FROM _migrations").fetchone()
                emit("rollback_finished", versions_rolled_back=[version], final_version=final)
        except sqlite3.Error as error:
            if DEFECT in {"commit-failed-migration", "commit-failed-rollback"} and (
                    (command == "migrate") == (DEFECT == "commit-failed-migration")):
                db.commit()
            else:
                db.rollback()
            print("Error:", error, file=sys.stderr)
            raise SystemExit(1)


if __name__ == "__main__":
    main()
'''


def _fixture(variant):
    return {"main.py": f"ALTERNATIVE = {variant == 'alternative'!r}\nDEFECT = {variant!r}\n" + _FIXTURE}


def _request(version, operations):
    return {"version": version, "description": f"Local migration {version}", "operations": operations}


def _examples(transfer, mode):
    table, source, target, auxiliary = ("readings", "old_amount", "new_amount", "extra") if transfer else (
        "parcels", "weight", "capacity", "memo")
    left, right, updated, second = (4, 12, 8, 15) if transfer else (2, 9, 7, 5)
    rows = [[1, left, right], [2, second, right + 1]]
    if mode == "default":
        rows[1][1] = None
    columns = ["id", source, target]
    initial = _request(1, [{"type": "create_table", "table": table, "columns": [
        {"name": name, "type": "INTEGER", **({"primary_key": True} if name == "id" else {})} for name in columns]}])
    add = {"type": "add_column", "table": table, "column": {"name": auxiliary, "type": "INTEGER"}}
    copy = {"type": "migrate_column_data", "table": table, "from_column": source, "to_column": target}
    if mode == "default":
        copy["default_value"] = updated
    change = _request(2, [add, copy])
    invalid = _request(2, [add, copy, {**copy, "from_column": "absent"}])

    def state(values, *, added=False, applied=False):
        return {"rows": values, "columns": columns + ([auxiliary] if added else []),
                "versions": [1, 2] if applied else [1]}

    before = state(rows)
    after = state([[key, value, updated if value is None else value] for key, value, _ in rows],
                  added=True, applied=True)
    changed_rows = [[1, left, updated], [2, second, second]]
    changed = state(changed_rows, added=True, applied=True)
    restored_rows = [[1, updated, updated], [2, second, second]]
    restored = state(restored_rows)
    expected = {"initial-state": before, "after-copy": after}
    if mode == "default":
        deviations = [
            ("ignore-default", "NULL source is copied instead of its supplied default.", "after-copy", after,
             state([[1, left, left], [2, None, None]], added=True, applied=True)),
            ("replace-all", "The default replaces non-NULL source values too.", "after-copy", after,
             state([[1, left, updated], [2, None, updated]], added=True, applied=True))]
    elif mode == "forward-failure":
        expected["after-rejected-migration"] = before
        leaked = state(after["rows"], added=True)
        deviations = [
            ("commit-failed-migration", "A failing migration commits preceding schema and data changes.",
             "after-rejected-migration", before, leaked),
            ("partial-schema", "Schema changes commit before a later operation fails.",
             "after-rejected-migration", before, state(rows, added=True))]
    elif mode == "events":
        expected["before-rollback"] = changed
        events = [{"event": "rollback_started", "version": 2, "description": change["description"]},
                  {"event": "operation_rolled_back", "version": 2, "type": "migrate_column_data", "table": table,
                   "from_column": target, "to_column": source},
                  {"event": "operation_rolled_back", "version": 2, "type": "add_column", "table": table,
                   "column": auxiliary},
                  {"event": "rollback_complete", "version": 2},
                  {"event": "rollback_finished", "versions_rolled_back": [2], "final_version": 1}]
        expected["rollback-events"] = events
        deviations = [
            ("event-direction", "The event describes the forward copy despite the reversed result.", "rollback-events",
             events, [events[0], {**events[1], "from_column": source, "to_column": target}, *events[2:]]),
            ("event-version", "The event reports the wrong version for the inverse operation.", "rollback-events",
             events, [events[0], {**events[1], "version": 1}, *events[2:]]),
            ("event-order", "Reported inverse operations are in forward order.", "rollback-events",
             events, [events[0], events[2], events[1], *events[3:]])]
    else:
        expected.update({"after-rollback": restored, "after-reapply": state(restored_rows, added=True, applied=True)})
        if mode == "rollback-failure":
            pending = state(changed_rows, applied=True)
            expected.update({"before-rejected-rollback": pending, "after-rejected-rollback": pending})
            leaked = state(restored_rows, applied=True)
            deviations = [
                ("commit-failed-rollback", "The first inverse operation survives a failed rollback.",
                 "after-rejected-rollback", pending, leaked),
                ("premature-history", "History is cleared despite a failed rollback.",
                 "after-rejected-rollback", pending, state(changed_rows))]
        else:
            expected["before-rollback"] = changed
            deviations = [
                ("skip-reverse", "The reverse copy is omitted, retaining the old source value.", "after-rollback",
                 restored, state(changed_rows)),
                ("forward-again", "The copy runs in its original direction, destroying the updated target value.",
                 "after-rollback", restored, state(after["rows"]))]
    parameters = {"TABLE": table, "SOURCE": source, "TARGET": target, "AUXILIARY": auxiliary,
                  "INITIAL": initial, "CHANGE": change, "INVALID": invalid, "ROWS": rows, "UPDATED": updated,
                  "MODE": mode, "EXPECTED": expected}
    return parameters, deviations


def propose(task_id, checkpoint, requirements):
    if task_id != "scb-database-migration":
        return []
    cases = (
        ("m5-reverse-copy", 4, _REVERSE_COPY, "Copy updated destination values back to the source on rollback.",
         "data", ["initial-state", "after-copy", "before-rollback", "after-rollback", "after-reapply"],
         ["l6-explicit-rollback", "k5-target-rollback"]),
        ("m5-reverse-events", 4, _REVERSE_EVENTS, "Observe direction, version and order of each inverse operation.",
         "events", ["initial-state", "after-copy", "before-rollback", "rollback-events"],
         ["k5-target-rollback"]),
        ("m5-rollback-atomic", 4, _ROLLBACK_ATOMIC, "Check committed state after a partial rollback failure and retry.",
         "rollback-failure", ["initial-state", "after-copy", "before-rejected-rollback", "after-rejected-rollback",
                              "after-rollback", "after-reapply"], ["k5-target-rollback"]),
        ("m5-copy-default", 2, _DEFAULT, "Differentiate NULL and present source values when defaulting a copy.",
         "default", ["initial-state", "after-copy"], []),
        ("m5-migration-atomic", 2, _FORWARD_ATOMIC, "Reject an unknown column without publishing earlier changes, then retry.",
         "forward-failure", ["initial-state", "after-rejected-migration", "after-copy"], []),
    )
    proposals = []
    for name, stage, quote, description, mode, labels, controls in cases:
        if checkpoint < stage or not any(quote in text for text in requirements):
            continue
        proposal = _proposal(name, stage, "M5.state", quote, description, _CLIENT,
                             lambda transfer: _examples(transfer, mode), _fixture, labels, controls)
        answer = {"data": ["after-rollback", "after-reapply"], "events": ["rollback-events"],
                  "rollback-failure": ["after-rejected-rollback", "after-rollback", "after-reapply"],
                  "default": ["after-copy"], "forward-failure": ["after-rejected-migration", "after-copy"]}[mode]
        proposals.append({**proposal, "precondition_labels": [label for label in labels if label not in answer],
                          "answer_labels": answer})
    return proposals
