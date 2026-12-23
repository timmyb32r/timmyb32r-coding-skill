"""Contrast public modes and observe state after a sequence of public operations."""

from gate_j_state import _mutation, _witness


_ETL_MODE = 'When `false`: behave like checkpoint 1 (return `normalized`)'
_BACKUP_MODE = 'The `strategy` field is optional. If omitted, behavior matches checkpoint 1'
_ROLLBACK = '`--to-version <version>`: Rollback to a specific version (exclusive - that version remains applied)'
_VALIDATION = 'Do not modify any files if validation fails'


def _proposal(name, stage, improvement, quote, description, client, example, fixture, labels, controls):
    parameters, deviations = example(False)
    transfer, _ = example(True)
    return {"improvement": improvement, "origin_stage": stage, "public_input": parameters, "control_checks": controls,
            "witness": _witness(name, quote, description, client, parameters), "required_labels": labels,
            "calibration": {"reference": fixture("clean"), "alternative": fixture("alternative"),
                            "mutations": [_mutation(variant, fixture(variant), explanation, label, expected, observed)
                                          for variant, explanation, label, expected, observed in deviations],
                            "transfer": {"witness": _witness(name + "-transfer", quote, description, client, transfer),
                                         "files": fixture("alternative"), "required_labels": labels,
                                         "explanation": "Different local names and values exercise the same operations."}}}


_ETL_CLIENT = '''
import json

def observe(args, request):
    result = run_cli(*args, input=json.dumps(request))
    try:
        body = json.loads(result.stdout)
    except ValueError:
        body = None
    return {"returncode": result.returncode, "body": body}

observed = {"default-normalize": observe([], REQUEST),
            "execute": observe(["--execute"], REQUEST),
            "normalize-selection": observe([], SELECTION),
            "execute-selection": observe(["--execute"], SELECTION)}
rejection = observe(["--execute"], INVALID)
body = rejection["body"]
reached = {name: isinstance(result["body"], dict)
           and result["body"].get("status") in {"ok", "error"} for name, result in observed.items()}
reached["execute-rejection"] = isinstance(body, dict) and body.get("status") in {"ok", "error"}
check(all(reached.values()), {name: True for name in reached}, reached, phase="execution")
if not isinstance(body, dict):
    body = {}
message = body.get("message")
observed["execute-rejection"] = {"returncode": rejection["returncode"], "status": body.get("status"),
                                 "error_code": body.get("error_code"), "path": body.get("path"),
                                 "message_prefix": isinstance(message, str) and message.startswith("ETL_ERROR:")}
check(observed == EXPECTED, EXPECTED, observed, label="mode-results")
'''

_ETL_FIXTURE = '''
import json
import sys

request = json.load(sys.stdin)
steps = request["pipeline"]["steps"]
rows = request["dataset"]
normalized = [{**step, "op": step["op"].strip().lower()} for step in steps]
execute = "--execute" in sys.argv[1:]
if DEFECT == "default-runs" and not sys.argv[1:]:
    execute = True
if DEFECT == "selection-runs" and not execute and any(step["op"] == "select" for step in normalized):
    execute = True

def fail(code, path):
    print(json.dumps(dict(status="error", error_code=code, path=path, message="ETL_ERROR: invalid request")))
    sys.exit(1)

for index, step in enumerate(normalized):
    if step["op"] not in ("limit", "rename", "select"):
        fail("UNKNOWN_OP", f"pipeline.steps[{index}].op")
if execute:
    output = rows
    for index, step in enumerate(normalized):
        if step["op"] == "limit":
            if ALTERNATIVE:
                output = [row for i, row in enumerate(output) if i < step["n"]]
            else:
                output = output[:step["n"]]
        if step["op"] == "select":
            for i, name in enumerate(step["columns"]):
                if any(name not in row for row in output):
                    fail("MISSING_COLUMN", f"pipeline.steps[{index}].columns[{i}]")
            output = [{name: row[name] for name in step["columns"]} for row in output]
        if step["op"] == "rename":
            output = [dict(row) for row in output]
            for row in output:
                for name, target in step["mapping"].items():
                    row[target] = row.pop(name)
    response = dict(status="ok", data=output, metrics=dict(rows_in=len(rows), rows_out=len(output)))
else:
    response = dict(status="ok", normalized=dict(steps=normalized))
print(json.dumps(response))
'''


def _fixture(source, variant):
    return {"main.py": f"ALTERNATIVE = {variant == 'alternative'!r}\nDEFECT = {variant!r}\n" + source}


def _etl_example(transfer):
    field, values, n = ("weight", [15, 2, 8, 4], 2) if transfer else ("boxes", [8, 2, 9], 1)
    rows = [{field: value} for value in values]
    request = {"pipeline": {"steps": [{"op": " Limit ", "n": n}]}, "dataset": rows}
    select_steps = [{"op": "select", "columns": [field]}]
    selection = {"pipeline": {"steps": select_steps},
                 "dataset": [{**row, "extra": index} for index, row in enumerate(rows)]}
    invalid = {"pipeline": {"steps": [{"op": "select", "columns": [field + "_missing"]}]}, "dataset": rows}
    expected = {
        "default-normalize": {"returncode": 0, "body": {"status": "ok", "normalized": {"steps": [{"op": "limit", "n": n}]}}},
        "execute": {"returncode": 0, "body": {"status": "ok", "data": rows[:n], "metrics": {"rows_in": len(rows), "rows_out": n}}},
        "normalize-selection": {"returncode": 0, "body": {"status": "ok", "normalized": {"steps": select_steps}}},
        "execute-selection": {"returncode": 0, "body": {"status": "ok", "data": rows,
                                                         "metrics": {"rows_in": len(rows), "rows_out": len(rows)}}},
        "execute-rejection": {"returncode": 1, "status": "error", "error_code": "MISSING_COLUMN",
                              "path": "pipeline.steps[0].columns[0]", "message_prefix": True},
    }
    parameters = {"REQUEST": request, "SELECTION": selection, "INVALID": invalid, "EXPECTED": expected}
    default_runs = {**expected, "default-normalize": expected["execute"], "normalize-selection": expected["execute-selection"]}
    selection_runs = {**expected, "normalize-selection": expected["execute-selection"]}
    return parameters, [("default-runs", "Default mode incorrectly executes the pipeline.", "mode-results", expected, default_runs),
                        ("selection-runs", "Default mode executes select instead of returning its normalized step.",
                         "mode-results", expected, selection_runs)]


_BACKUP_CLIENT = '''
import hashlib
import json
from pathlib import Path
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    source = root / "mount"
    source.mkdir()
    (source / NAME).write_bytes(CONTENT.encode())
    schedule = root / "schedule.yaml"
    jobs = []
    for key, strategy in MODES.items():
        job = dict(id=key, source="mount://", destination="backup://store", when=dict(kind="daily", at="05:20"))
        if strategy is not None:
            job["strategy"] = {"kind": strategy}
        jobs.append(job)
    schedule.write_text(json.dumps(dict(version=1, timezone="UTC", jobs=jobs)))
    result = run_cli("--schedule", str(schedule), "--mount", str(source), "--duration", "0",
                     "--now", "2025-03-13T05:20:00Z", expected_returncode=0)
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    observed = {key: [] for key in MODES}
    for event in events:
        kind = event.get("event")
        job = event.get("job_id")
        if job not in observed:
            continue
        if kind == "STRATEGY_SELECTED":
            observed[job].append([kind, event.get("kind")])
        elif kind == "FILE_SELECTED":
            observed[job].append([kind, event.get("path")])
        elif kind in ("FILE_BACKED_UP", "FILE_VERIFIED"):
            observed[job].append([kind, event.get("path"), event.get("size"), event.get("checksum")])
        elif kind in ("FILE_PACKED", "PACK_CREATED"):
            observed[job].append([kind])
    check(observed == EXPECTED, EXPECTED, observed, label="strategy-actions")
'''

_BACKUP_FIXTURE = '''
import argparse
import fnmatch
import hashlib
import json
from pathlib import Path

parser = argparse.ArgumentParser()
for key in ("schedule", "mount", "duration", "now"):
    parser.add_argument("--" + key, required=True)
args = parser.parse_args()
schedule = json.loads(Path(args.schedule).read_text())
jobs = schedule["jobs"]

def emit(event, **fields):
    print(json.dumps(dict(event=event, **fields), separators=(",", ":")))

emit("SCHEDULE_PARSED", timezone=schedule["timezone"], jobs_total=len(jobs))
for job in jobs:
    key = job["id"]
    patterns = job.get("exclude", [])
    emit("JOB_ELIGIBLE", job_id=key, kind=job["when"]["kind"], now_local=args.now)
    emit("JOB_STARTED", job_id=key, exclude_count=len(patterns))
    mode = job.get("strategy", {}).get("kind")
    if mode is not None:
        emit("STRATEGY_SELECTED", job_id=key, kind=mode)
    selected = excluded = 0
    for path in sorted(Path(args.mount).iterdir()):
        pattern = next((pattern for pattern in patterns if fnmatch.fnmatchcase(path.name, pattern)), None)
        if pattern:
            excluded += 1
            emit("FILE_EXCLUDED", job_id=key, path=path.name, pattern=pattern)
            continue
        selected += 1
        data = path.read_bytes()
        emit("FILE_SELECTED", job_id=key, path=path.name)
        if ALTERNATIVE:
            action = {"full": "FILE_BACKED_UP", "verify": "FILE_VERIFIED"}.get(mode)
        elif mode == "full":
            action = "FILE_VERIFIED" if DEFECT == "full-as-verify" else "FILE_BACKED_UP"
        elif mode == "verify":
            action = "FILE_BACKED_UP" if DEFECT == "verify-as-full" else "FILE_VERIFIED"
        else:
            action = None
        if action:
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            emit(action, job_id=key, path=path.name, size=len(data), checksum=digest)
    emit("JOB_COMPLETED", job_id=key, selected=selected, excluded=excluded)
'''


def _backup_example(transfer):
    import hashlib
    name, content = ("seeds.txt", "three") if transfer else ("cartons.txt", "twelve")
    modes = {"inspect": "verify", "inventory": None, "retain": "full"}
    digest = "sha256:" + hashlib.sha256(content.encode()).hexdigest()
    selected = ["FILE_SELECTED", name]
    backed_up = ["FILE_BACKED_UP", name, len(content), digest]
    verified = ["FILE_VERIFIED", name, len(content), digest]
    expected = {"inspect": [["STRATEGY_SELECTED", "verify"], selected, verified],
                "inventory": [selected], "retain": [["STRATEGY_SELECTED", "full"], selected, backed_up]}
    return {"NAME": name, "CONTENT": content, "MODES": modes, "EXPECTED": expected}, [
        ("full-as-verify", "Full strategy reports verification instead of backup.", "strategy-actions", expected,
         {**expected, "retain": [["STRATEGY_SELECTED", "full"], selected, verified]}),
        ("verify-as-full", "Verify reports backup instead of verification.", "strategy-actions", expected,
         {**expected, "inspect": [["STRATEGY_SELECTED", "verify"], selected, backed_up]})]


_DATABASE_CLIENT = '''
import json
from pathlib import Path
import sqlite3
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    db = root / "data.db"
    paths = []
    for version, table in zip(VERSIONS, TABLES):
        migration = root / (str(version) + ".json")
        migration.write_text(json.dumps(dict(version=version, description="Create " + table,
            operations=[dict(type="create_table", table=table, columns=[dict(name="id", type="INTEGER", primary_key=True)])])))
        paths.append(str(migration))

    def state():
        with sqlite3.connect(db) as connection:
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'") if row[0] in TABLES]
            versions = [row[0] for row in connection.execute("SELECT version FROM _migrations ORDER BY version")]
            return {"tables": sorted(tables), "versions": versions}

    def compare(label, expected):
        observed = state()
        check(observed == expected, expected, observed, label=label)

    for path in paths:
        run_cli("migrate", path, str(db), expected_returncode=0)
    compare("initial-migrations", FULL)
    run_cli("rollback", str(db), "--to-version", str(VERSIONS[0]), expected_returncode=0)
    compare("target-version", TARGET)
    for path in paths[1:]:
        run_cli("migrate", path, str(db), expected_returncode=0)
    compare("reapplied-migrations", FULL)
'''

_DATABASE_FIXTURE = '''
import json
import sqlite3
import sys
from pathlib import Path

command = sys.argv[1]
filename = sys.argv[3] if command == "migrate" else sys.argv[2]
with sqlite3.connect(filename) as connection:
    connection.execute("CREATE TABLE IF NOT EXISTS _migrations (version INTEGER PRIMARY KEY, description TEXT, operations TEXT)")
    connection.commit()
    connection.execute("BEGIN")
    if command == "migrate":
        migration = json.loads(Path(sys.argv[2]).read_text())
        for operation in migration["operations"]:
            table = operation["table"]
            if operation["type"] == "create_table":
                columns = [column["name"] + " " + column["type"] + (" PRIMARY KEY" if column.get("primary_key") else "")
                           for column in operation["columns"]]
                connection.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
            elif operation["type"] == "add_column":
                column = operation["column"]
                connection.execute(f'ALTER TABLE {table} ADD COLUMN {column["name"]} {column["type"]}')
            elif operation["type"] == "backfill_data":
                connection.execute(f'UPDATE {table} SET {operation["column"]}=?', (operation["value"],))
        connection.execute("INSERT INTO _migrations VALUES (?, ?, ?)",
            (migration["version"], migration["description"], json.dumps(migration["operations"])))
    else:
        version = int(sys.argv[4])
        if ALTERNATIVE:
            rows = connection.execute("SELECT version, operations FROM _migrations ORDER BY version DESC").fetchall()
            selected = [row for row in rows if row[0] > version]
        else:
            predicate = ">=" if DEFECT == "inclusive-target" else ">"
            selected = connection.execute("SELECT version, operations FROM _migrations WHERE version " + predicate + " ? ORDER BY version DESC", (version,)).fetchall()
        for item, operations in selected:
            for operation in reversed(json.loads(operations)):
                connection.execute('DROP TABLE "' + operation["table"] + '"')
            if DEFECT != "stale-history":
                connection.execute("DELETE FROM _migrations WHERE version=?", (item,))
'''


def _database_example(transfer):
    versions, tables = ([2, 5, 6], ["seeds", "flowers", "plots"]) if transfer else ([1, 3, 7], ["shelves", "crates", "labels"])
    full = {"versions": versions, "tables": sorted(tables)}
    target = {"versions": versions[:1], "tables": tables[:1]}
    return {"VERSIONS": versions, "TABLES": tables, "FULL": full, "TARGET": target}, [
        ("inclusive-target", "Rollback removes the target itself.", "target-version", target, {"versions": [], "tables": []}),
        ("stale-history", "Removed schema still has applied migration records.", "target-version", target,
         {"versions": versions, "tables": tables[:1]})]


_CONFIG_CLIENT = '''
import json
from pathlib import Path
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    config = root / "config"
    config.mkdir()
    raw = {name: json.dumps(body, indent=2) + "\\n" for name, body in INITIAL.items()}
    for name, content in raw.items():
        (config / name).write_text(content)
    rules = root / "rules.json"
    rules.write_text(json.dumps(RULES))

    def snapshot():
        return {name: (config / name).read_text() if (config / name).exists() else None for name in INITIAL}

    rejected = run_cli(str(rules), str(config))
    observed = {"returncode": rejected.returncode, "files": snapshot()}
    expected = {"returncode": 1, "files": raw}
    check(observed == expected, expected, observed, label="failed-validation-state")
    for name, content in REPAIRED.items():
        (config / name).write_text(json.dumps(content))
    run_cli(str(rules), str(config), expected_returncode=0)
    observed = {name: json.loads((config / name).read_text()) for name in INITIAL}
    check(observed == FINAL, FINAL, observed, label="repaired-validation-state")
'''

_CONFIG_FIXTURE = '''
import json
from pathlib import Path
import sys

rules = json.loads(Path(sys.argv[1]).read_text())
files = sorted(Path(sys.argv[2]).glob("*.json"))
configs = {path: json.loads(path.read_text()) for path in files}
validation = [(name, rule) for name, rule in rules.items() if rule.get("scope") == "validation"]
transforms = [(name, rule) for name, rule in rules.items() if rule["type"] == "replace_value"]

def check_rule(body, rule):
    if rule["type"] == "require_keys":
        return ["missing required key: " + key for key in rule["keys"] if key not in body]
    key = rule["key"]
    if rule["type"] == "validate_type" and key in body and isinstance(body[key], str):
        return [f"expected type number at key '{key}', got string"]
    return []

if ALTERNATIVE:
    failures = [(path, name, reason) for name, rule in validation for path, body in configs.items()
                for reason in check_rule(body, rule)]
else:
    failures = [(path, name, reason) for path, body in configs.items() for name, rule in validation
                for reason in check_rule(body, rule)]

if failures:
    for path, name, reason in failures:
        print(json.dumps(dict(event="validation_failed", file=path.name, rule=name, error=reason)))
    sys.exit(1)
for i, (path, body) in enumerate(configs.items()):
    if validation and (DEFECT == "skip-after-validation" or (DEFECT == "only-first" and i > 0)):
        continue
    applied = []
    for name, rule in transforms:
        target = body
        *parents, key = rule["key"].split(".")
        for parent in parents:
            target = target.get(parent, {})
        if key in target:
            target[key] = rule["value"]
            applied.append(name)
    if applied:
        path.write_text(json.dumps(body))
        print(json.dumps(dict(event="file_updated", file=path.name, rules_applied=applied)))
'''


def _config_example(transfer):
    names, required, key, old, new, fill = (("east.json", "west.json"), "port", "tier", "testing", "release", 52) if transfer else (("a.json", "b.json"), "limit", "status", "draft", "active", 17)
    initial = {names[0]: {required: fill, key: old}, names[1]: {key: old}}
    repaired = {name: {**body, required: fill} for name, body in initial.items()}
    final = {name: {**body, key: new} for name, body in repaired.items()}
    rules = {"require": {"scope": "validation", "type": "require_keys", "keys": [required]},
             "update": {"type": "replace_value", "key": key, "value": new}}
    return {"INITIAL": initial, "REPAIRED": repaired, "FINAL": final, "RULES": rules}, [
        ("skip-after-validation", "Successful validation terminates without transforming repaired files.", "repaired-validation-state",
         final, repaired),
        ("only-first", "Successful validation transforms only the first repaired file.", "repaired-validation-state",
         final, {names[0]: final[names[0]], names[1]: repaired[names[1]]})]


def propose(task_id, checkpoint, requirements):
    cases = (
        ("scb-etl-pipeline", "k5-etl-modes", 2, "K5a.modes", _ETL_MODE,
         "Contrast normalization and execution for two valid inputs and require rejection of an absent selected column during execution.",
         _ETL_CLIENT, _etl_example, _ETL_FIXTURE, ["mode-results"], ["j3-etl-rename", "j4-etl-unknown-op", "j4-etl-missing-column"]),
        ("scb-file-backup", "k5-backup-modes", 2, "K5a.modes", _BACKUP_MODE,
         "Compare omitted, full and verify strategies over the same source file.",
         _BACKUP_CLIENT, _backup_example, _BACKUP_FIXTURE, ["strategy-actions"], ["j0-backup-simulate"]),
        ("scb-database-migration", "k5-target-rollback", 4, "K5b.transitions", _ROLLBACK,
         "Apply three migrations, roll back to the first, then reapply and observe tables and migration records.",
         _DATABASE_CLIENT, _database_example, _DATABASE_FIXTURE, ["initial-migrations", "target-version", "reapplied-migrations"], ["j5-migration-rollback"]),
        ("scb-migrate-configs", "k5-validation-repair", 5, "K5b.transitions", _VALIDATION,
         "Verify that validation failure leaves every file byte-for-byte unchanged and that repair permits transformation.",
         _CONFIG_CLIENT, _config_example, _CONFIG_FIXTURE, ["failed-validation-state", "repaired-validation-state"], ["j0-migrate-replace", "j4-migrate-collect-errors"]),
    )
    return [_proposal(name, stage, improvement, quote, description, client, example,
                      lambda variant: _fixture(source, variant), labels, controls)
            for task, name, stage, improvement, quote, description, client, example, source, labels, controls in cases
            if task == task_id and checkpoint >= stage and any(quote in text for text in requirements)]
