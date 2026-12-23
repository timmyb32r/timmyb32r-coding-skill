"""Transfer of persisted-object identity to a different public CLI family."""


_REQUIREMENT = "Before applying a migration, check if its version already exists in `_migrations`. If it does, skip the migration"
_COMPARISON = """
import json
import sqlite3
from pathlib import Path

def migrate(table, description):
    payload = {"version": version, "description": description,
               "operations": [{"type": "create_table", "table": table,
                               "columns": [{"name": "identifier", "type": "INTEGER"}]}]}
    Path("migration.json").write_text(json.dumps(payload))
    return run_cli("migrate", "migration.json", "store.db", expected_returncode=0)

def snapshot():
    with sqlite3.connect("store.db") as db:
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        applied = [list(row) for row in db.execute("SELECT version, description FROM _migrations ORDER BY version")]
    return tables, applied

migrate(first, "first")
before_tables, before_applied = snapshot()
result = migrate(second, "replacement")
tables, applied = snapshot()
expected = {"first_present": True, "replacement_absent": True, "recorded": True,
            "history_unchanged": True}
actual = {"first_present": first in before_tables and first in tables,
          "replacement_absent": second not in before_tables and second not in tables,
          "recorded": [version, "first"] in before_applied,
          "history_unchanged": before_applied == applied}
check(expected == actual, expected, actual, label="unchanged-migration")
events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
skipped = [event for event in events if event.get("event") == "migration_skipped"]
valid_skip = (len(skipped) == 1 and skipped[0].get("version") == version
              and skipped[0].get("reason") == "already_applied")
check(valid_skip, True, valid_skip, label="skip-event")
"""

_FIXTURE = """
import sys, json, sqlite3
from pathlib import Path

command, path, database = sys.argv[1:]
spec = json.loads(Path(path).read_text())
version = spec["version"]
description = spec["description"]
table = spec["operations"][0]["table"]
with sqlite3.connect(database) as db:
    db.execute("CREATE TABLE IF NOT EXISTS _migrations(version INTEGER PRIMARY KEY, description TEXT)")
    EXTRA_TABLE
    if HAS_MIGRATION:
        MUTATION
        print(json.dumps({"event":"migration_skipped","version":version,"reason":"already_applied"}))
    else:
        db.execute(f'CREATE TABLE "{table}"(identifier INTEGER)')
        db.execute("INSERT INTO _migrations VALUES(?, ?)", (version, description))
        print(json.dumps({"event":"operation_applied","type":"create_table","table":table,"version":version}))
        print(json.dumps({"event":"migration_complete","version":version,"operations_count":1}))
"""


def _files(variant):
    exists = ('db.execute("SELECT 1 FROM _migrations WHERE version=?", (version,)).fetchone() is not None'
              if variant != "alternative" else
              'version in {row[0] for row in db.execute("SELECT version FROM _migrations")}')
    mutation = {
        "create-again": 'db.execute(f\'CREATE TABLE "{table}"(identifier INTEGER)\')',
        "rewrite-history": 'db.execute("UPDATE _migrations SET description=? WHERE version=?", (description, version))',
    }.get(variant, "pass")
    extra = ('db.execute("CREATE TABLE IF NOT EXISTS _migration_audit(details TEXT)")'
             if variant == "alternative" else "pass")
    return {"main.py": _FIXTURE.replace("HAS_MIGRATION", exists).replace("MUTATION", mutation)
            .replace("EXTRA_TABLE", extra)}


def _witness(first, second, version):
    code = f"first={first!r}\nsecond={second!r}\nversion={version!r}\n" + _COMPARISON
    witness = {"id": "third-migration-idempotency", "requirement": _REQUIREMENT,
               "description": "Reapply an already recorded version with a different operation and verify the database and skip result.",
               "code": code}
    data = {"first_table": first, "replacement_table": second, "version": version}
    return witness, data


def _proposal():
    first, second, version = "orchards", "fields", 17
    witness, data = _witness(first, second, version)
    transfer, _ = _witness("crates", "parcels", 31)
    expected = {"first_present": True, "replacement_absent": True, "recorded": True,
                "history_unchanged": True}
    deviations = {
        "create-again": {**expected, "replacement_absent": False},
        "rewrite-history": {**expected, "history_unchanged": False},
    }
    labels = ["unchanged-migration", "skip-event"]
    return {"witness": witness, "required_labels": labels, "public_input": data, "origin_stage": 1,
            "improvement": "I2.media",
            "calibration": {
                "reference": _files("clean"), "alternative": _files("alternative"),
                "mutations": [
                    {"id": variant, "files": _files(variant),
                     "explanation": "A skipped version still changes public database state.",
                     "fact": {"phase": "semantic", "label": "unchanged-migration", "complete": True,
                              "expected": expected, "observed": changed}}
                    for variant, changed in deviations.items()],
                "transfer": {"witness": transfer, "files": _files("alternative"),
                             "required_labels": labels,
                             "explanation": "A different migration version and table identities use the same public persistence rule."}}}


def propose(checkpoint, requirements):
    if checkpoint >= 1 and any(_REQUIREMENT in spec for spec in requirements):
        return [_proposal()]
    return []
