"""Public migration rollback semantics observed by independent SQLite clients."""

from gate_k_state import _proposal


_INDEX = "`drop_index`** → Rollback: Re-create the index (requires storing original definition)"
_CONSTRAINT = "`drop_check_constraint`** → Rollback: Re-add the check constraint (requires storing original definition)"
_EXPLICIT = "If `rollback_operations` are provided, use them instead of automatic rollback."

_CLIENT = '''
import json
from pathlib import Path
import sqlite3
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    db_path = root / "state.db"

    def migrate(request):
        path = root / f"{request['version']}.json"
        path.write_text(json.dumps(request))
        run_cli("migrate", str(path), str(db_path), expected_returncode=0)

    def accepted(connection, value):
        # The probe itself leaves committed rows untouched.
        connection.execute("SAVEPOINT candidate")
        try:
            connection.execute(f"INSERT INTO {TABLE}(id, value) VALUES (9, ?)", (value,))
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            connection.execute("ROLLBACK TO candidate")
            connection.execute("RELEASE candidate")

    def snapshot():
        with sqlite3.connect(db_path) as connection:
            rows = [list(row) for row in connection.execute(f"SELECT id, value FROM {TABLE} ORDER BY id")]
            versions = [row[0] for row in connection.execute("SELECT version FROM _migrations ORDER BY version")]
            if KIND == "explicit":
                return {"rows": rows, "versions": versions}
            if KIND == "index":
                details = [[row[1], bool(row[2])] for row in connection.execute(f"PRAGMA index_list({TABLE})")
                           if row[1] == OBJECT]
                extra = {"index": details}
            else:
                extra = {}
            return {"rows": rows, "versions": versions, "invalid_accepted": accepted(connection, INVALID),
                    "valid_accepted": accepted(connection, VALID), **extra}

    def compare(label, expected):
        observed = snapshot()
        check(observed == expected, expected, observed, label=label)

    for request in INITIAL:
        migrate(request)
    with sqlite3.connect(db_path) as connection:
        connection.executemany(f"INSERT INTO {TABLE}(id, value) VALUES (?, ?)", ROWS)
    compare("before-change", BEFORE)
    migrate(CHANGE)
    compare("after-change", CHANGED)
    run_cli("rollback", str(db_path), expected_returncode=0)
    compare("after-rollback", BEFORE)
    migrate(CHANGE)
    compare("after-reapply", CHANGED)
'''

# Calibration fixture uses actual SQLite constraints, indexes and committed
# migration records. It implements only the local public operations exercised by
# these witnesses and the ordinary table migration controls.
_FIXTURE = '''
import json
from pathlib import Path
import sqlite3
import sys

def recreate(db, table, expression=None):
    columns = db.execute(f"PRAGMA table_info({table})").fetchall()
    fields = [column[1] for column in columns]
    definitions = [column[1] + " " + column[2] +
                   (" PRIMARY KEY" if column[5] else "") +
                   (" NOT NULL" if column[3] else "") for column in columns]
    if expression is not None:
        definitions.append("CHECK(" + expression + ")")
    db.execute(f"CREATE TABLE rebuilt ({', '.join(definitions)})")
    names = ", ".join(fields)
    db.execute(f"INSERT INTO rebuilt ({names}) SELECT {names} FROM {table}")
    db.execute(f"DROP TABLE {table}")
    db.execute(f"ALTER TABLE rebuilt RENAME TO {table}")

def apply(db, op):
    kind = op["type"]
    table = op.get("table")
    if kind == "create_table":
        fields = [column["name"] + " " + column["type"] + (" PRIMARY KEY" if column.get("primary_key") else "")
                  + (" NOT NULL" if column.get("not_null") else "") for column in op["columns"]]
        db.execute(f"CREATE TABLE {table} ({', '.join(fields)})")
        return {"type": "delete_table", "table": table}
    if kind == "add_column":
        column = op["column"]
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column['name']} {column['type']}")
        return {"type": "drop_column", "table": table, "column": column["name"]}
    if kind == "delete_table":
        db.execute(f"DROP TABLE {table}")
    if kind == "drop_column":
        db.execute(f"ALTER TABLE {table} DROP COLUMN {op['column']}")
    if kind == "create_index":
        unique = "UNIQUE " if op.get("unique") else ""
        db.execute(f"CREATE {unique}INDEX {op['name']} ON {table} ({', '.join(op['columns'])})")
        return {"type": "drop_index", "name": op["name"]}
    if kind == "drop_index":
        name = op["name"]
        source, = db.execute("SELECT tbl_name FROM sqlite_master WHERE name=?", (name,)).fetchone()
        unique = next(bool(item[2]) for item in db.execute(f"PRAGMA index_list({source})") if item[1] == name)
        columns = [item[2] for item in db.execute(f"PRAGMA index_info({name})")]
        db.execute(f"DROP INDEX {name}")
        return {"type": "create_index", "table": source, "name": name, "unique": unique, "columns": columns}
    if kind == "add_check_constraint":
        recreate(db, table, op["expression"])
        return {"type": "drop_check_constraint", "table": table, "name": op["name"]}
    if kind == "drop_check_constraint":
        # Retrieve the original public metadata from the earlier successful migration.
        operations = [json.loads(row[0]) for row in db.execute("SELECT request FROM _migrations ORDER BY version")]
        original = next(item for request in reversed(operations) for item in request["operations"]
                        if item["type"] == "add_check_constraint" and item["name"] == op["name"]
                        and item["table"] == table)
        recreate(db, table)
        return original
    if kind == "transform_data":
        for transform in op["transformations"]:
            db.execute(f"UPDATE {table} SET {transform['column']}={transform['expression']}")
    if kind == "backfill_data":
        db.execute(f"UPDATE {table} SET {op['column']}=?", (op["value"],))

def main():
    arguments = sys.argv[1:]
    command, database = arguments[0], arguments[2] if arguments[0] == "migrate" else arguments[1]
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE IF NOT EXISTS _migrations (version INTEGER PRIMARY KEY, description TEXT, request TEXT, reverse TEXT)")
        db.commit()
        db.execute("BEGIN")
        try:
            if command == "migrate":
                request = json.loads(Path(arguments[1]).read_text())
                reverse = []
                for op in request["operations"]:
                    inverse = apply(db, op)
                    if inverse is not None:
                        if ALTERNATIVE:
                            reverse.insert(0, inverse)
                        else:
                            reverse.append(inverse)
                if not ALTERNATIVE:
                    reverse.reverse()
                if "rollback_operations" in request:
                    reverse = request["rollback_operations"]
                db.execute("INSERT INTO _migrations VALUES (?, ?, ?, ?)",
                           (request["version"], request["description"], json.dumps(request), json.dumps(reverse)))
            else:
                rows = db.execute("SELECT version, reverse FROM _migrations ORDER BY version DESC").fetchall()
                if "--to-version" in arguments:
                    target = int(arguments[arguments.index("--to-version") + 1])
                    rows = [row for row in rows if row[0] > target]
                elif "--count" in arguments:
                    rows = rows[:int(arguments[arguments.index("--count") + 1])]
                else:
                    rows = rows[:1]
                for version, reverse in rows:
                    for op in json.loads(reverse):
                        if op["type"] == "create_index":
                            if DEFECT == "omit-index":
                                continue
                            if DEFECT == "nonunique-index":
                                op["unique"] = False
                        if op["type"] == "add_check_constraint":
                            if DEFECT == "omit-check":
                                continue
                            if DEFECT == "wrong-check":
                                op["expression"] = "value > 0 AND value % 2 = 0"
                        if op["type"] == "transform_data":
                            if DEFECT == "omit-explicit":
                                continue
                            if DEFECT == "incorrect-explicit":
                                op["transformations"][0]["expression"] = "value + 1"
                        apply(db, op)
                    db.execute("DELETE FROM _migrations WHERE version=?", (version,))
        except sqlite3.Error as error:
            db.rollback()
            print(error, file=sys.stderr)
            raise SystemExit(1)

if __name__ == "__main__":
    main()
'''


def _fixture(variant):
    return {"main.py": f"ALTERNATIVE = {variant == 'alternative'!r}\nDEFECT = {variant!r}\n" + _FIXTURE}


def _request(version, operations, **fields):
    return {"version": version, "description": "local change", "operations": operations, **fields}


def _initial(table, operation=None):
    requests = [_request(1, [{"type": "create_table", "table": table, "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True},
        {"name": "value", "type": "INTEGER", "not_null": True}]}])]
    if operation is not None:
        requests.append(_request(2, [operation]))
    return requests


def _index_example(transfer):
    table, index, values, valid = ("ships", "idx_capacity", [5, 8], 7) if transfer else (
        "books", "idx_copies", [2, 4], 3)
    rows = [[1, values[0]], [2, values[1]]]
    before = {"rows": rows, "versions": [1, 2], "invalid_accepted": False, "valid_accepted": True,
              "index": [[index, True]]}
    changed = {**before, "versions": [1, 2, 3], "invalid_accepted": True, "index": []}
    return {"TABLE": table, "KIND": "index", "OBJECT": index, "ROWS": rows, "INVALID": values[0], "VALID": valid,
            "INITIAL": _initial(table, {"type": "create_index", "table": table, "name": index, "columns": ["value"],
                                       "unique": True}),
            "CHANGE": _request(3, [{"type": "drop_index", "name": index}]),
            "BEFORE": before, "CHANGED": changed}, [
                ("omit-index", "Rollback records change but never restores the removed index.", "after-rollback",
                 before, {**before, "index": [], "invalid_accepted": True}),
                ("nonunique-index", "The restored index no longer enforces uniqueness.", "after-rollback",
                 before, {**before, "index": [[index, False]], "invalid_accepted": True})]


def _constraint_example(transfer):
    table, name, values, valid = ("boxes", "chk_units", [6, 8], 7) if transfer else (
        "shelves", "chk_stock", [2, 4], 3)
    rows = [[1, values[0]], [2, values[1]]]
    before = {"rows": rows, "versions": [1, 2], "invalid_accepted": False, "valid_accepted": True}
    changed = {**before, "versions": [1, 2, 3], "invalid_accepted": True}
    # Existing rows are even, so a stricter erroneous predicate only changes
    # the result of the independent insertion probe.
    return {"TABLE": table, "KIND": "constraint", "ROWS": rows, "INVALID": 0, "VALID": valid,
            "INITIAL": _initial(table, {"type": "add_check_constraint", "table": table, "name": name,
                                       "expression": "value > 0"}),
            "CHANGE": _request(3, [{"type": "drop_check_constraint", "table": table, "name": name}]),
            "BEFORE": before, "CHANGED": changed}, [
                ("omit-check", "Rollback omits the original check constraint.", "after-rollback",
                 before, {**before, "invalid_accepted": True}),
                ("wrong-check", "Rollback restores a different constraint that rejects a valid new value.",
                 "after-rollback", before, {**before, "valid_accepted": False})]


def _explicit_example(transfer):
    table, values, increment = ("stores", [8, 13], 5) if transfer else ("counters", [3, 10], 4)
    rows = [[1, values[0]], [2, values[1]]]
    before = {"rows": rows, "versions": [1]}

    def operation(expression):
        return {"type": "transform_data", "table": table,
                "transformations": [{"column": "value", "expression": expression}]}

    changed = {"rows": [[key, value + increment] for key, value in rows], "versions": [1, 2]}
    return {"TABLE": table, "KIND": "explicit", "ROWS": rows, "INITIAL": _initial(table),
            "CHANGE": _request(2, [operation(f"value + {increment}")],
                               rollback_operations=[operation(f"value - {increment}")]),
            "BEFORE": before, "CHANGED": changed}, [
                ("omit-explicit", "Rollback removes history but leaves transformed values.", "after-rollback",
                 before, {**before, "rows": changed["rows"]}),
                ("incorrect-explicit", "Rollback applies the wrong expression.", "after-rollback",
                 before, {**before, "rows": [[key, value + increment + 1] for key, value in rows]})]


def propose(task_id, checkpoint, requirements):
    if task_id != "scb-database-migration" or checkpoint < 4:
        return []
    cases = (
        ("l6-restore-index", _INDEX, "Verify that rolling back an index removal restores its enforcement and retains data.",
         _index_example),
        ("l6-restore-check", _CONSTRAINT, "Verify that rolling back a check removal restores its behavior and retains data.",
         _constraint_example),
        ("l6-explicit-rollback", _EXPLICIT, "Apply a transformation, execute its declared inverse, observe data, and reapply.",
         _explicit_example),
    )
    labels = ["before-change", "after-change", "after-rollback", "after-reapply"]
    return [_proposal(name, 4, "L6.state", quote, description, _CLIENT, example, _fixture, labels,
                      ["k5-target-rollback", "j5-migration-rollback"])
            for name, quote, description, example in cases if any(quote in text for text in requirements)]
