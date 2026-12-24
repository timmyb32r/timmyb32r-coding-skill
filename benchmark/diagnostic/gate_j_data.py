"""Public data-preservation probes for inferred schemas and transformations."""

import json

import model_based as mb


_INFER = "infer schema from union of all input headers"
_BRANCH = "First-match-wins: each row is routed to the first branch whose"
_NESTED = "All struct fields included (even when null) with explicit"
_RENAME = "If multiple sources map to the same target, later mappings overwrite earlier ones"
_DECIMAL_SUM = "Allowed aggregates: `COUNT(*)`, `COUNT(column_ref)`, `SUM(column_ref)`, `MIN(column_ref)`, `MAX(column_ref)`."
_CORRELATION = "**Correlation:** `UPTREE.<alias>...` reads fields from any enclosing query where that alias is bound."
_CANON = "Each CANON label resolves per-row to the **first non-null** candidate (left-to-right), or DEFAULT if all are null."
_COMPOSE = "Support top-level `compose` for building pipelines from library references and inline steps"

_ETL_CLIENT = '''
result = run_cli("--execute", input=json.dumps(REQUEST), expected_returncode=0)
observed = {"returncode": result.returncode}
try:
    observed["body"] = json.loads(result.stdout)
except ValueError:
    observed["body"] = None
check(equivalent(observed, EXPECTED), EXPECTED, observed, label=LABEL)
'''

_MERGER_CLIENT = '''
import csv
import io
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    paths = []
    for name, contents in REQUEST["files"].items():
        path = root / name
        path.write_text(contents, encoding="utf-8")
        paths.append(str(path))
    arguments = ["--output", "-", "--key", REQUEST["key"], "--csv-null-literal", "MISSING"]
    if "schema" in REQUEST:
        path = root / "schema.json"
        path.write_text(json.dumps(REQUEST["schema"]), encoding="utf-8")
        arguments.extend(["--schema", str(path)])
    result = run_cli(*arguments, *paths, expected_returncode=0)
    observed = {"returncode": result.returncode}
    try:
        observed["rows"] = list(csv.reader(io.StringIO(result.stdout, newline=""), strict=True))
    except csv.Error:
        observed["rows"] = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_INFER_FIXTURE = '''
import argparse
import csv
import sys
parser = argparse.ArgumentParser()
parser.add_argument("--output")
parser.add_argument("--key")
parser.add_argument("--csv-null-literal")
parser.add_argument("inputs", nargs="+")
args = parser.parse_args()
records, headers = [], []
for name in args.inputs:
    with open(name, newline="") as stream:
        reader = csv.DictReader(stream)
        headers.append(reader.fieldnames)
        records.extend(reader)
if ALTERNATIVE:
    columns = sorted(set().union(*(set(header) for header in headers)))
else:
    columns = sorted({column for header in headers for column in header})
if DEFECT == "first-header":
    columns = sorted(headers[0])
if DEFECT == "conflict-null":
    for row in records:
        if row.get("note", "").isalpha():
            row["note"] = args.csv_null_literal
records.sort(key=lambda row: row[args.key])
writer = csv.writer(sys.stdout, quoting=csv.QUOTE_ALL if ALTERNATIVE else csv.QUOTE_MINIMAL)
writer.writerows([columns, *[[row.get(column, args.csv_null_literal) for column in columns] for row in records]])
'''

_NESTED_FIXTURE = '''
import argparse
import csv
import json
import sys
parser = argparse.ArgumentParser()
parser.add_argument("--output")
parser.add_argument("--key")
parser.add_argument("--csv-null-literal")
parser.add_argument("--schema")
parser.add_argument("inputs", nargs="+")
args = parser.parse_args()
with open(args.schema) as stream:
    schema = json.load(stream)["columns"]
columns = [column["name"] for column in schema]
fields = schema[1]["type"]["struct"]["fields"]
rows = []
for name in args.inputs:
    with open(name) as stream:
        rows.extend(json.loads(line) for line in stream)
rows.sort(key=lambda row: row[args.key])
writer = csv.writer(sys.stdout)
writer.writerow(columns)
for row in rows:
    raw = row[columns[1]]
    def cast(field):
        value = raw.get(field["name"])
        if value is None:
            return None
        try:
            if field["type"] == "int":
                return int(value)
            if isinstance(field["type"], dict):
                return [int(item) if item != "bad" else None for item in value]
            return value
        except ValueError:
            return None
    if ALTERNATIVE:
        value = dict(zip([field["name"] for field in fields], map(cast, fields)))
    else:
        value = {field["name"]: cast(field) for field in fields}
    if DEFECT == "omit-null":
        value = {key: item for key, item in value.items() if item is not None}
    if DEFECT == "remove-invalid-element":
        value = {key: [part for part in item if part is not None] if isinstance(item, list) else item
                 for key, item in value.items()}
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    writer.writerow([row[columns[0]], encoded])
'''

_ETL_FIXTURE = '''
import json
import sys
req = json.load(sys.stdin)

def transform(rows, steps, params=None):
    for step in steps:
        if step["op"] == "rename":
            for row in rows:
                if ALTERNATIVE:
                    rewritten = dict(row)
                    for old, new in step["mapping"].items():
                        rewritten[new] = rewritten.pop(old)
                    row.clear()
                    row.update(rewritten)
                else:
                    for old, new in step["mapping"].items():
                        row[new] = row.pop(old)
                if DEFECT == "earlier-wins":
                    row[step["mapping"][next(iter(step["mapping"]))]] = original_by_id[row["id"]][next(iter(step["mapping"]))]
                if DEFECT == "retain-source":
                    row.update({name: original_by_id[row["id"]][name] for name in step["mapping"]})
        elif step["op"] == "branch":
            branches = step["branches"]
            groups = [[] for _ in branches]
            def matches(row, branch):
                if branch["when"] == "otherwise":
                    return True
                name, boundary = branch["when"].split(" > ")
                return row[name] > int(boundary)
            if ALTERNATIVE:
                remaining = rows[:]
                for index, branch in enumerate(branches):
                    groups[index] = [row for row in remaining if matches(row, branch)]
                    remaining = [row for row in remaining if not matches(row, branch)]
            else:
                for row in rows:
                    for index, branch in enumerate(branches):
                        if matches(row, branch):
                            groups[index].append(row)
                            if DEFECT != "multiple-matches":
                                break
            rows = [row for group, branch in zip(groups, branches)
                    for row in transform([dict(row) for row in group], branch["steps"])]
            if DEFECT == "encounter-order":
                rows.sort(key=lambda row: row["id"])
        elif step["op"] == "map":
            val = step["expr"]
            value = params.get(val[7:]) if val.startswith("params.") else json.loads(val)
            if ALTERNATIVE:
                rows = [{**row, step["as"]: value} for row in rows]
            else:
                for row in rows:
                    row[step["as"]] = value
        elif step["op"] == "select":
            rows = [{key: row[key] for key in step["columns"]} for row in rows]
    return rows

original_by_id = {row["id"]: dict(row) for row in req["dataset"]}
rows = req["dataset"]
rows_in = len(rows)
if "compose" in req and ALTERNATIVE:
    def expand(fragment):
        if "steps" in fragment:
            return fragment["steps"], {}
        library = {namespace + ":" + name: definition["steps"]
                   for namespace, entry in req["library"].items()
                   for name, definition in entry["defs"].items()}
        return library[fragment["ref"]], fragment.get("params", {})
    sequences = [expand(fragment) for fragment in req["compose"]]
    for steps, params in sequences:
        rows = transform(rows, steps, params)
elif "compose" in req:
    fragments = req["compose"]
    for fragment in fragments:
        if "steps" in fragment:
            if DEFECT != "skip-inline":
                rows = transform(rows, fragment["steps"])
        else:
            namespace, name = fragment["ref"].split(":")
            steps = req["library"][namespace]["defs"][name]["steps"]
            params = {} if DEFECT == "drop-params" else fragment.get("params", {})
            rows = transform(rows, steps, params)
else:
    rows = transform(rows, req["pipeline"]["steps"])
print(json.dumps({"status": "ok", "data": rows, "metrics": {"rows_in": rows_in, "rows_out": len(rows)}}))
'''


def _fixture(source, defect="", alternative=False):
    return {"main.py": f"DEFECT = {defect!r}\nALTERNATIVE = {alternative!r}\n" + source}


def _witness(name, requirement, description, request, expected, client):
    code = "import json\n" + mb._CHECK
    code += f"REQUEST = {request!r}\nEXPECTED = {expected!r}\nLABEL = {name!r}\n" + client
    return {"id": name, "requirement": requirement, "description": description, "code": code}


def _case(name, stage, requirement, description, client, source, example, deviations):
    request, expected = example(False)
    transfer_request, transfer_expected = example(True)
    return {"improvement": "J3.data", "origin_stage": stage,
            "witness": _witness(name, requirement, description, request, expected, client),
            "required_labels": [name], "public_input": request,
            "calibration": {
                "reference": _fixture(source), "alternative": _fixture(source, alternative=True),
                "mutations": [{"id": defect, "files": _fixture(source, defect),
                               "explanation": explanation,
                               "fact": {"phase": "semantic", "label": name, "complete": True,
                                        "expected": expected, "observed": observed}}
                              for defect, observed, explanation in deviations(request, expected)],
                "transfer": {"witness": _witness(name + "-transfer", requirement, description,
                                                transfer_request, transfer_expected, client),
                             "required_labels": [name + "-transfer"],
                             "files": _fixture(source, alternative=True),
                             "explanation": "Change input identifiers and values; preserve the specified data invariant."}}}


def _merge_result(rows):
    return {"returncode": 0, "rows": rows}


def _infer_example(transfer):
    a, b, c = ("dune", "fern", "grove") if transfer else ("ash", "elm", "oak")
    number, word = ("0078", "green") if transfer else ("0042", "blue")
    return {"files": {"first.csv": f"item,note\n{c},{number}\n",
                      "second.csv": f"extra,note,item\nlate,{word},{a}\nseen,{word},{b}\n"},
            "key": "item"}, _merge_result([["extra", "item", "note"], ["late", a, word],
                                           ["seen", b, word], ["MISSING", c, number]])


def _infer_deviations(request, expected):
    rows = expected["rows"]
    return [("first-header", _merge_result([row[1:] for row in rows]), "Columns present only in later inputs are lost."),
            ("conflict-null", _merge_result([rows[0], [*rows[1][:2], "MISSING"], [*rows[2][:2], "MISSING"], rows[3]]),
             "Conflicting string values become null instead of retaining the text.")]


def _nested_example(transfer):
    field, payload = ("record", "stock") if transfer else ("item", "sample")
    quantity = 18 if transfer else 7
    schema = {"columns": [{"name": "id", "type": "int"}, {"name": field, "type": {"struct": {"fields": [
        {"name": "tag", "type": "string"}, {"name": "amounts", "type": {"array": {"element": "int"}}},
        {"name": "score", "type": "int"}]}}}]}
    data = {"id": quantity, field: {"amounts": [str(quantity), "bad", "2"], "tag": payload}}
    nested = json.dumps({"tag": payload, "amounts": [quantity, None, 2], "score": None}, separators=(",", ":"))
    return {"files": {"data.jsonl": json.dumps(data) + "\n"}, "key": "id", "schema": schema}, _merge_result(
        [["id", field], [str(quantity), nested]])


def _nested_deviations(request, expected):
    header, row = expected["rows"]
    value = json.loads(row[1])
    missing = {key: item for key, item in value.items() if item is not None}
    shorter = {**value, "amounts": [item for item in value["amounts"] if item is not None]}
    def result(nested):
        return _merge_result([header, [row[0], json.dumps(nested, separators=(",", ":"))]])
    return [("omit-null", result(missing), "The required null field disappears."),
            ("remove-invalid-element", result(shorter), "A failed element is dropped, moving later array positions.")]


def _etl_result(source, output):
    return {"returncode": 0, "body": {"status": "ok", "data": output,
                                      "metrics": {"rows_in": len(source), "rows_out": len(output)}}}


def _branch_example(transfer):
    field, threshold = ("value", 12) if transfer else ("score", 8)
    rows = [{"id": index, field: value} for index, value in enumerate(
        (threshold, threshold + 3, threshold - 4, threshold + 2), 1)]
    steps = [{"op": "branch", "branches": [
        {"when": f"{field} > {threshold}", "steps": [{"op": "map", "as": "tag", "expr": '"high"'}]},
        {"when": f"{field} > {threshold - 2}", "steps": [{"op": "map", "as": "tag", "expr": '"mid"'}]},
        {"when": "otherwise", "steps": [{"op": "map", "as": "tag", "expr": '"low"'}]}]}]
    expected = [{**rows[index], "tag": tag} for index, tag in ((1, "high"), (3, "high"), (0, "mid"), (2, "low"))]
    return {"pipeline": {"steps": steps}, "dataset": rows}, _etl_result(rows, expected)


def _branch_deviations(request, expected):
    rows = request["dataset"]
    data = expected["body"]["data"]
    duplicates = [*data[:3], {**rows[1], "tag": "mid"}, {**rows[3], "tag": "mid"},
                  *[{**row, "tag": "low"} for row in rows]]
    return [("multiple-matches", _etl_result(rows, duplicates), "Rows matching overlapping conditions are duplicated."),
            ("encounter-order", _etl_result(rows, sorted(data, key=lambda row: row["id"])),
             "Output follows source encounter order instead of concatenating branch groups.")]


def _rename_example(transfer):
    a, b, target = ("old", "new", "result") if transfer else ("x", "y", "total")
    rows = [{"id": 5, a: 12, b: 23, target: 99}, {"id": 6, a: -5, b: None, target: 88}]
    steps = [{"op": "rename", "mapping": {a: target, b: target}}]
    return {"pipeline": {"steps": steps}, "dataset": rows}, _etl_result(rows, [
        {"id": row["id"], target: row[b]} for row in rows])


def _rename_deviations(request, expected):
    rows = request["dataset"]
    mapping = request["pipeline"]["steps"][0]["mapping"]
    a, b = mapping
    target = mapping[a]
    return [("earlier-wins", _etl_result(rows, [{"id": row["id"], target: row[a]} for row in rows]),
             "The earlier source overwrites the later one in violation of mapping order."),
            ("retain-source", _etl_result(rows, [{**row, target: row[b]} for row in rows]),
             "Renamed source fields are retained instead of moving to the target.")]


def _compose_example(transfer):
    ns, name, field, value = ("warehouse", "Assign", "status", "ready") if transfer else ("catalog", "Fill", "tag", "stored")
    rows = [{"id": 3, "x": 8, field: "old"}, {"id": 4, "x": 2, field: None}]
    library = {ns: {"defs": {name: {"steps": [{"op": "map", "as": field, "expr": "params.value"}]}}}}
    fragments = [{"steps": [{"op": "select", "columns": ["id", field]}]},
                 {"ref": ns + ":" + name, "params": {"value": value}}]
    return {"library": library, "compose": fragments, "dataset": rows}, _etl_result(rows, [
        {"id": row["id"], field: value} for row in rows])


def _compose_deviations(request, expected):
    rows = request["dataset"]
    data = expected["body"]["data"]
    field = request["compose"][0]["steps"][0]["columns"][1]
    return [("drop-params", _etl_result(rows, [{**row, field: None} for row in data]), "Reference parameter values are lost."),
            ("skip-inline", _etl_result(rows, [{**row, **new} for row, new in zip(rows, data)]),
             "An inline projection fragment is ignored.")]


_LOG_CLIENT = """
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    data = Path(temporary) / "rows.ndjson"
    data.write_text("".join(json.dumps(row) + "\\n" for row in REQUEST["rows"]), encoding="utf-8")
    result = run_cli("--source", "a=" + str(data), "--query", REQUEST["query"], expected_returncode=0)
    observed = {"returncode": result.returncode}
    try:
        observed["body"] = json.loads(result.stdout)
    except ValueError:
        observed["body"] = None
    check(equivalent(observed, EXPECTED), EXPECTED, observed, label=LABEL)
"""

_LOG_FIXTURE = """
import argparse
import json
import re
p = argparse.ArgumentParser()
p.add_argument("--source")
p.add_argument("--query")
args = p.parse_args()
with open(args.source.split("=", 1)[1]) as stream:
    rows = [json.loads(line) for line in stream]
label, left, right, default = re.search(r'GLOSS \\{ (\\w+) := a\\.(\\w+) \\| a\\.(\\w+) DEFAULT "([^"]+)" \\}', args.query).groups()
def resolve(row):
    values = [row.get(left), row.get(right)]
    if DEFECT == "truthiness":
        return next((value for value in values if value), default)
    if DEFECT == "last-candidate":
        values.reverse()
    if ALTERNATIVE:
        candidates = [value for value in values if value is not None]
        return candidates[0] if candidates else default
    for value in values:
        if value is not None:
            return value
    return default
print(json.dumps([{"a.id": row["id"], "CANON." + label: resolve(row)} for row in rows]))
"""


def _canon_example(transfer):
    left, right, label, default = ("quantity", "reserved", "stock", "unknown") if transfer else (
        "value", "fallback", "reading", "unset")
    rows = [{"id": 1, left: 0, right: 7}, {"id": 2, left: None, right: 8},
            {"id": 3, left: False, right: True}, {"id": 4, left: "", right: "extra"},
            {"id": 5}, {"id": 6, left: 11, right: 12}]
    query = f'SELECT a.id, CANON.{label} FROM a GLOSS {{ {label} := a.{left} | a.{right} DEFAULT "{default}" }}'
    return {"rows": rows, "query": query}, {"returncode": 0, "body": [
        {"a.id": row["id"], "CANON." + label: value}
        for row, value in zip(rows, [0, 8, False, "", default, 11])]}


def _canon_deviations(request, expected):
    label = next(key for key in expected["body"][0] if key.startswith("CANON."))
    def replace(values):
        return {"returncode": 0, "body": [{**row, label: value} for row, value in zip(expected["body"], values)]}
    return [("truthiness", replace([7, 8, True, "extra", "unset", 11]),
             "Non-null but falsy values are skipped during schema reconciliation."),
            ("last-candidate", replace([7, 8, True, "extra", "unset", 12]),
             "Later candidates override present earlier candidates.")]


_POCKET_CLIENT = """
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    arguments = []
    for alias, rows in REQUEST["sources"].items():
        path = Path(temporary) / (alias + ".ndjson")
        path.write_text("".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8")
        arguments.extend(["--source", alias + "=" + str(path)])
    result = run_cli(*arguments, "--query", REQUEST["query"], expected_returncode=0)
    observed = {"returncode": result.returncode}
    try:
        observed["body"] = json.loads(result.stdout)
    except ValueError:
        observed["body"] = None
    check(equivalent(observed, EXPECTED), EXPECTED, observed, label=LABEL)
"""

_POCKET_FIXTURE = """
import argparse
from collections import Counter
import json
import re
p = argparse.ArgumentParser()
p.add_argument("--source", action="append")
p.add_argument("--query")
args = p.parse_args()
sources = {}
for binding in args.source:
    alias, path = binding.split("=", 1)
    with open(path) as stream:
        sources[alias] = [json.loads(line) for line in stream]
inner, inner_field, outer, outer_field = re.search(r"WHERE (\\w+)\\.(\\w+) = UPTREE\\.(\\w+)\\.(\\w+)", args.query).groups()
matches = Counter(row.get(inner_field) for row in sources[inner])
rows = []
for row in sources[outer]:
    key = row.get(outer_field)
    if DEFECT == "uncorrelated":
        count = len(sources[inner])
    elif DEFECT == "distinct-only":
        count = int(matches[key] > 0)
    elif ALTERNATIVE:
        count = matches[key]
    else:
        count = sum(1 for candidate in sources[inner] if candidate.get(inner_field) == key)
    rows.append({outer + ".id": row["id"], "matches": count})
print(json.dumps(rows))
"""


def _pocket_example(transfer):
    outer, inner, key, foreign = ("orders", "units", "order", "parent") if transfer else (
        "a", "b", "request", "ref")
    values = (21, 44, 99) if transfer else ("x", "y", "none")
    first = [{"id": index, key: value} for index, value in enumerate(
        (values[0], values[1], values[0], values[2]), 1)]
    second = [{foreign: value} for value in (values[0], values[1], values[0])]
    query = (f"SELECT {outer}.id, POCKET(SELECT COUNT(*) FROM {inner} WHERE {inner}.{foreign} = "
             f"UPTREE.{outer}.{key}) AS matches FROM {outer}")
    return {"sources": {outer: first, inner: second}, "query": query}, {
        "returncode": 0, "body": [{outer + ".id": row["id"], "matches": count}
                                  for row, count in zip(first, (2, 1, 2, 0))]}


def _pocket_deviations(request, expected):
    def result(counts):
        return {"returncode": 0, "body": [{**row, "matches": count} for row, count in zip(expected["body"], counts)]}
    return [("uncorrelated", result([3, 3, 3, 3]), "The subquery loses its reference to the current source row."),
            ("distinct-only", result([1, 1, 1, 0]), "Multiple matching occurrences collapse to one.")]


_DECIMAL_CLIENT = """
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    data = root / "data"
    data.mkdir()
    (data / "items.csv").write_text(REQUEST["csv"], encoding="utf-8")
    result = run_cli("--data", str(data), "--sql", REQUEST["query"], expected_returncode=0)
    observed = {"returncode": result.returncode, "rows": []}
    try:
        table = [[cell.strip() for cell in line.strip().strip("|").split("|")]
                 for line in result.stdout.splitlines() if "|" in line]
        records = []
        if len(table) >= 2 and all(re.fullmatch(r":?-+:?", cell) for cell in table[1]):
            records = [table[0], *table[2:]]
        if records:
            observed["rows"].append(records[0])
            for row in records[1:]:
                values = [str(Decimal(value).normalize()) for value in row[1:]]
                observed["rows"].append([row[0], *values])
    except (InvalidOperation, IndexError):
        observed["rows"] = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
"""

_DECIMAL_FIXTURE = """
import argparse
import csv
from decimal import Decimal
from pathlib import Path
import sqlite3

p = argparse.ArgumentParser()
p.add_argument("--data")
p.add_argument("--sql")
p.add_argument("--out")
args = p.parse_args()
with (Path(args.data) / "items.csv").open() as stream:
    records = list(csv.reader(stream))
header, *rows = records
if ALTERNATIVE:
    groups = {}
    for category, raw in rows:
        groups.setdefault(category, []).append(Decimal(raw))
    result = [(key, sum(values), min(values), max(values)) for key, values in sorted(groups.items())]
else:
    database = sqlite3.connect(":memory:")
    database.execute("CREATE TABLE items (category TEXT, amount REAL)")
    database.executemany("INSERT INTO items VALUES (?, ?)", rows)
    result = database.execute(args.sql).fetchall()
if DEFECT == "truncate-amounts":
    groups = {}
    for category, raw in rows:
        groups.setdefault(category, []).append(int(Decimal(raw)))
    result = [(key, sum(values), min(values), max(values)) for key, values in sorted(groups.items())]
if DEFECT == "lexical-extrema":
    groups = {}
    for category, raw in rows:
        groups.setdefault(category, []).append(raw)
    result = [(key, sum(map(Decimal, values)), min(values), max(values)) for key, values in sorted(groups.items())]
header = ["category", "total", "low", "high"]
if args.out:
    with open(args.out, "w", newline="") as stream:
        csv.writer(stream).writerows([header, *result])
print("| " + " | ".join(header) + " |")
print("| --- | --- | --- | --- |")
for row in result:
    print("| " + " | ".join(map(str, row)) + " |")
"""


def _decimal_example(transfer):
    inputs = [("north", "3.75"), ("south", "1.25"), ("north", "12.5"), ("north", "3.75"), ("south", "-0.5")] if transfer else [
        ("east", "2.25"), ("west", "0.75"), ("east", "10.5"), ("east", "2.25"), ("west", "-1.5")]
    numeric_rows = [["north", "2E+1", "3.75", "12.5"], ["south", "0.75", "-0.5", "1.25"]] if transfer else [
        ["east", "15", "2.25", "10.5"], ["west", "-0.75", "-1.5", "0.75"]]
    return {"csv": "category,amount\n" + "".join(f"{key},{amount}\n" for key, amount in inputs),
            "query": "SELECT category, SUM(amount) AS total, MIN(amount) AS low, MAX(amount) AS high "
                     "FROM items GROUP BY category ORDER BY category"}, {
        "returncode": 0, "rows": [["category", "total", "low", "high"], *numeric_rows]}


def _decimal_deviations(request, expected):
    return [("truncate-amounts", {"returncode": 0, "rows": [expected["rows"][0], ["east", "14", "2", "1E+1"],
                                                           ["west", "-1", "-1", "0"]]},
             "Fractional amounts are truncated before aggregation."),
            ("lexical-extrema", {"returncode": 0, "rows": [expected["rows"][0], ["east", "15", "10.5", "2.25"],
                                                          expected["rows"][2]]},
             "Numeric extrema are selected using string order.")]


def propose(task_id, checkpoint, requirements):
    cases = {
        "scb-file-query-tool": (
            ("j3-query-decimal", 1, _DECIMAL_SUM, "Preserve exact binary-representable fractional values and typed numeric extrema.",
             _DECIMAL_CLIENT, _DECIMAL_FIXTURE, _decimal_example, _decimal_deviations),),
        "scb-log-query": (
            ("j3-log-canonical", 4, _CANON, "Preserve falsy non-null values and ordered fallback during reconciliation.",
             _LOG_CLIENT, _LOG_FIXTURE, _canon_example, _canon_deviations),
            ("j3-log-correlated-count", 5, _CORRELATION, "Preserve correlated counts, duplicates, and zero matches.",
             _POCKET_CLIENT, _POCKET_FIXTURE, _pocket_example, _pocket_deviations)),
        "scb-file-merger": (
            ("j3-merger-inference", 1, _INFER, "Retain the union of columns and conflicting text without nulling or truncating data.",
             _MERGER_CLIENT, _INFER_FIXTURE, _infer_example, _infer_deviations),
            ("j3-merger-nested", 4, _NESTED, "Keep explicit null fields and array positions after nested casts.",
             _MERGER_CLIENT, _NESTED_FIXTURE, _nested_example, _nested_deviations)),
        "scb-etl-pipeline": (
            ("j3-etl-rename", 2, _RENAME, "Apply ordered renamings including overwrite and explicit null.",
             _ETL_CLIENT, _ETL_FIXTURE, _rename_example, _rename_deviations),
            ("j3-etl-branch", 3, _BRANCH, "Route each row once and concatenate groups in declaration order.",
             _ETL_CLIENT, _ETL_FIXTURE, _branch_example, _branch_deviations),
            ("j3-etl-compose", 5, _COMPOSE, "Apply both inline and parameterized library transformations in sequence.",
             _ETL_CLIENT, _ETL_FIXTURE, _compose_example, _compose_deviations)),
    }
    return [_case(*case) for case in cases.get(task_id, ())
            if checkpoint >= case[1] and any(case[2] in text for text in requirements)]
