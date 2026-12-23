"""Equivalent local fixtures for additional concrete documented invocations."""

import gate_j_baseline as baseline
import gate_k_commands


_SHARDED = "Matched files are concatenated in lexicographic order by path."
_GENERATE = "The package **must** be importable as:"
_MIGRATE = "After successfully applying a migration, insert a record into `_migrations`."
_QUERY = ("SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
          "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc")
_QUERY_ARGS = ["--data", "data", "--sharded", "users=data/shards/shard-*.csv", "--sql", _QUERY]
_GENERATE_ARGS = ["dyna", "--output", "gen", "--sample", "sample1", "--python"]


_SHARD_CLIENT = '''
from decimal import Decimal
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary).resolve()
    data = root / "data"
    for name, content in REQUEST["files"].items():
        target = data / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    result = run_cli("--data", str(data), "--sharded", "users=" + str(data / "shards/shard-*.csv"),
                     "--sql", REQUEST["query"], expected_returncode=0, report_invocation=True,
                     fixture_root=root)
    observed = None
    try:
        table = [[cell.strip() for cell in line.strip().strip("|").split("|")]
                 for line in result.stdout.splitlines() if line.strip().startswith("|")]
        if len(table) >= 2:
            columns = table[0]
            rows = []
            for key, amount, name in table[2:]:
                decimal = Decimal(amount)
                if not decimal.is_finite() or decimal != decimal.to_integral_value():
                    raise ValueError("Non-integer result")
                rows.append([int(key), int(decimal), name])
            observed = {"columns": columns, "rows": rows}
    except (ValueError, ArithmeticError):
        pass
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_SHARD_FIXTURE = '''
import argparse
import csv
import glob
from pathlib import Path
import sqlite3

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data")
    parser.add_argument("--sharded")
    parser.add_argument("--sql")
    args = parser.parse_args()
    _, pattern = args.sharded.split("=", 1)
    paths = sorted(glob.glob(pattern))
    if DEFECT == "ignore-later":
        paths = paths[:1]
    if DEFECT == "include-unmatched":
        paths.extend(str(path) for path in Path(pattern).parent.glob("other.csv"))

    def read(path):
        with open(path, newline="") as stream:
            return list(csv.DictReader(stream))

    users = [row for path in paths for row in read(path)]
    purchases = read(Path(args.data) / "pampas.csv")
    if ALTERNATIVE:
        names = {int(row["id"]): row["first_name"] for row in users}
        totals = {key: sum(int(row["price"]) for row in purchases if int(row["id"]) == key)
                  for key in names if any(int(row["id"]) == key for row in purchases)}
        rows = sorted([(key, amount, names[key]) for key, amount in totals.items()],
                      key=lambda record: -record[1])
    else:
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE users(id INTEGER, first_name TEXT)")
            db.execute("CREATE TABLE pampas(id INTEGER, price INTEGER)")
            db.executemany("INSERT INTO users VALUES (?, ?)", [(r["id"], r["first_name"]) for r in users])
            db.executemany("INSERT INTO pampas VALUES (?, ?)", [(r["id"], r["price"]) for r in purchases])
            rows = db.execute(args.sql).fetchall()
    print("| id | spent | first_name |")
    print("| --- | --- | --- |")
    for record in rows:
        print("| " + " | ".join(map(str, record)) + " |")

if __name__ == "__main__":
    main()
'''


def _shard_example(transfer):
    first, second, unmatched = ("ivy", "ember", "moss") if transfer else ("reed", "oak", "fern")
    bigger, smaller = (19, 8) if transfer else (11, 6)
    return {"query": _QUERY,
            "files": {"pampas.csv": f"id,price\n4,{smaller}\n8,{bigger - 2}\n8,2\n9,1\n",
                      "shards/shard-a.csv": f"id,first_name\n4,{first}\n",
                      "shards/shard-b.csv": f"id,first_name\n8,{second}\n",
                      "shards/other.csv": f"id,first_name\n9,{unmatched}\n"}}, {
                "columns": ["id", "spent", "first_name"], "rows": [[8, bigger, second], [4, smaller, first]]}


def _shard_deviations(request, expected):
    return [("ignore-later", {**expected, "rows": expected["rows"][1:]},
             "The second matching shard is absent from the join."),
            ("include-unmatched", {**expected, "rows": [*expected["rows"], [9, 1, "fern"]]},
             "An unselected file participates in the sharded table.")]


_GENERATE_CLIENT = '''
import sys
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary).resolve()
    sample = root / "sample1"
    sample.mkdir()
    (sample / "input.csv").write_text(REQUEST["input"])
    (sample / "output.csv").write_text(REQUEST["output"])
    output = root / "gen"
    run_cli("dyna", "--output", str(output), "--sample", str(sample), "--python",
            expected_returncode=0, report_invocation=True, fixture_root=root)
    sys.path.insert(0, str(output))
    from dyna import DynamicPreprocessor
    proc = DynamicPreprocessor(buffer=2)
    observed = [{key: str(value) for key, value in row.items()} for row in proc(str(sample / "input.csv"))]
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_GENERATE_FIXTURE = """
import argparse
from pathlib import Path

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("module")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--python", action="store_true")
    args = parser.parse_args()
    target = args.output / args.module
    target.mkdir(parents=True)
    condition = "row['active'] == 'true'" if not ALTERNATIVE else "row['active'] != 'false'"
    if DEFECT == "drop-all":
        condition = "False"
    projected = "row" if DEFECT == "keep-fields" else "{key: row[key] for key in ('id', 'name')}"
    code = '''
import csv
class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
    def __call__(self, path):
        with open(path, newline="") as stream:
            for row in csv.DictReader(stream):
                if CONDITION:
                    yield PROJECTED
'''.replace("CONDITION", condition).replace("PROJECTED", projected)
    (target / "__init__.py").write_text(code)

if __name__ == "__main__":
    main()
"""


def _generate_example(transfer):
    names = ("opal", "jade", "amber") if transfer else ("elm", "pine", "ash")
    rows = [{"id": str(index), "name": name, "age": str(age), "active": active}
            for index, name, age, active in zip((6, 8, 3), names, (40, 18, 30), ("true", "false", "true"))]
    expected = [{key: row[key] for key in ("id", "name")} for row in rows if row["active"] == "true"]
    input_text = "id,name,age,active\n" + "".join(",".join(row.values()) + "\n" for row in rows)
    output_text = "id,name\n" + "".join(",".join(row.values()) + "\n" for row in expected)
    return {"input": input_text, "output": output_text, "rows": rows}, expected


def _generate_deviations(request, expected):
    return [("drop-all", [], "The generated consumer loses the retained rows."),
            ("keep-fields", [request["rows"][0], request["rows"][2]], "The generated consumer retains removed fields.")]


_MIGRATE_CLIENT = '''
from pathlib import Path
import sqlite3
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary).resolve()
    migration = root / "migration.json"
    migration.write_text(json.dumps(REQUEST["migration"]))
    db = root / REQUEST["database"]
    run_cli("migrate", str(migration), str(db), expected_returncode=0,
            report_invocation=True, fixture_root=root)
    observed = None
    if db.is_file():
        with sqlite3.connect(db) as connection:
            table = REQUEST["migration"]["operations"][0]["table"]
            names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            columns = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
            versions = ([row[0] for row in connection.execute("SELECT version FROM _migrations ORDER BY version")]
                        if "_migrations" in names else [])
            observed = {"columns": columns, "versions": versions}
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_MIGRATE_FIXTURE = '''
import json
from pathlib import Path
import sqlite3
import sys

def main():
    command, path, database = sys.argv[1:]
    migration = json.loads(Path(path).read_text())
    operation, = migration["operations"]
    columns = operation["columns"]
    if DEFECT == "omit-column":
        columns = columns[:-1]
    statement = "CREATE TABLE " + operation["table"] + "(" + ",".join(
        column["name"] + " " + column["type"] + (" PRIMARY KEY" if column.get("primary_key") else "")
        for column in columns) + ")"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE _migrations(version INTEGER PRIMARY KEY, description TEXT)")
        db.execute(statement)
        if DEFECT != "omit-history":
            version, description = migration["version"], migration["description"]
            if ALTERNATIVE:
                db.executemany("INSERT INTO _migrations VALUES (?, ?)", [(version, description)])
            else:
                db.execute("INSERT INTO _migrations VALUES (?, ?)", (version, description))

if __name__ == "__main__":
    main()
'''


def _migration_case(database):
    def example(transfer):
        version, table, column = (5, "crates", "mass") if transfer else (1, "plants", "height")
        return {"database": database, "migration": {"version": version, "description": "Create " + table,
                "operations": [{"type": "create_table", "table": table,
                                "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                                            {"name": column, "type": "INTEGER"}]}]}}, {
                    "columns": ["id", column], "versions": [version]}

    def deviations(request, expected):
        return [("omit-column", {**expected, "columns": ["id"]}, "The table has lost a declared column."),
                ("omit-history", {**expected, "versions": []}, "The migration completed without recording its version.")]

    name = "l1-migrate-" + database.removesuffix(".db")
    return baseline._case(name, _MIGRATE, "Run the documented migration on a fresh database and inspect schema and history.",
                          _MIGRATE_CLIENT, _MIGRATE_FIXTURE, example, deviations)


def _replacement(task_id, command, requirements):
    argv = command["argv"]
    if task_id == "scb-file-query-tool" and argv == _QUERY_ARGS and any(_SHARDED in spec for spec in requirements):
        proposal = baseline._case("l1-sharded-example", _SHARDED,
                                  "Execute the documented sharded join on local records and inspect the ordered aggregates.",
                                  _SHARD_CLIENT, _SHARD_FIXTURE, _shard_example, _shard_deviations)
        return proposal, ["--data", "${workdir}/data", "--sharded", "users=${workdir}/data/shards/shard-*.csv",
                          "--sql", _QUERY], "Replace only the data root; preserve the sharded table and query."
    if task_id == "scb-dynamic-buffer" and argv == _GENERATE_ARGS and any(_GENERATE in spec for spec in requirements):
        proposal = baseline._case("l1-generate-example", _GENERATE,
                                  "Generate the specified Python module using fresh local input/output examples and read its output.",
                                  _GENERATE_CLIENT, _GENERATE_FIXTURE, _generate_example, _generate_deviations)
        return proposal, ["dyna", "--output", "${workdir}/gen", "--sample", "${workdir}/sample1", "--python"], (
            "Replace only the output and sample directories; preserve the Python generation and consume the same sample.")
    if (task_id == "scb-database-migration" and argv in (["migrate", "migration.json", "app.db"],
                                                        ["migrate", "migration.json", "database.db"])
            and any(_MIGRATE in spec for spec in requirements)):
        return _migration_case(argv[-1]), ["migrate", "${workdir}/migration.json", "${workdir}/" + argv[-1]], (
            "Replace only the local migration and database paths; execute the documented create operation.")
    return None


def prepare(task_id, checkpoint, requirements, *, stages=None):
    """Classify additional concrete commands using the same stage-bound identities as K2."""
    preceding = gate_k_commands.prepare(task_id, checkpoint, requirements, stages=stages)
    commands, proposals = [], []
    for command in preceding["commands"]:
        if command["status"] != "unresolved":
            continue
        replacement = _replacement(task_id, command, requirements) if command["expect"] in (None, 0) else None
        if replacement is not None:
            proposal, argv, equivalent = replacement
            command = {**command, "status": "prepared", "witness_id": proposal["witness"]["id"],
                       "replacement_argv": argv, "expected_returncode": 0, "equivalence": equivalent}
            del command["reason"]
            proposals.append({**proposal, "improvement": "L1.commands",
                              "origin_stage": command["origin_stage"], "command_binding": command})
        commands.append(command)
    return {"commands": commands, "proposals": proposals}


def propose(task_id, checkpoint, requirements):
    return prepare(task_id, checkpoint, requirements)["proposals"]
