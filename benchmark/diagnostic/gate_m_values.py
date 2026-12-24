"""Compare resolved CSV schemas and transfer row multiplicity to LogQL joins."""

import json

from gate_k_data import _case


_SCHEMA = "`--schema-strategy=authoritative` (default): prefer typed sources in precedence order"
_UNION = "`--schema-strategy=union`: choose simplest common type that can hold all observed values"
_EXPLICIT = "If `--schema` provided, it defines exact output columns, types, and order"
_FAIL = "`fail`: write error to stderr and exit non-zero"
_ATOMIC = "otherwise write atomically"
_JOIN = "Each CONFLATE produces a cross product of matching rows, filtered by the UPON predicate."

_MERGER_CLIENT = '''
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import tempfile


def read_table(output):
    try:
        with output.open(encoding="utf-8", newline="") as stream:
            header, *rows = list(csv.reader(stream, strict=True))
        for row in rows:
            if len(row) != len(header):
                continue
            for index, name in enumerate(header):
                if row[index] == "MISSING":
                    continue
                if name == "rank":
                    row[index] = format(Decimal(row[index]).normalize(), "f")
                elif name == "flag":
                    row[index] = {"true": "true", "false": "false", "1": "true", "0": "false"}.get(
                        row[index].casefold(), row[index])
        return [header, *rows]
    except (OSError, ValueError, csv.Error, InvalidOperation):
        return None


with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    files = []
    for name, contents in REQUEST["files"].items():
        path = root / name
        path.write_text(contents, encoding="utf-8")
        files.append(str(path))
    schema = root / "schema.json"
    schema.write_text(json.dumps({"columns": REQUEST["schema"]}), encoding="utf-8")
    mode = REQUEST["mode"]
    flags = {"default": [], "union": ["--schema-strategy", "union"],
             "explicit": ["--schema", str(schema)]}[mode]
    output = root / "merged.csv"
    run_cli("--key", "rank", "--output", str(output), "--csv-null-literal", "MISSING",
            *flags, *files, expected_returncode=0)
    observed = read_table(output)
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

# Synthetic scalar merger for the public inputs. The inferred type and column
# set are decided separately so each can be mutated without the other.
_MERGER_FIXTURE = '''
import argparse
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        if path.suffix == ".jsonl":
            return [json.loads(line) for line in stream if line.strip()]
        return list(csv.DictReader(stream, delimiter="\\t" if path.suffix == ".tsv" else ","))


def classify(values):
    present = [value for value in values if value is not None and value != ""]
    if not present:
        return None
    if all(type(value) is bool or str(value).lower() in ("true", "false") for value in present):
        return "bool"
    try:
        numbers = [Decimal(str(value)) for value in present]
        return "int" if all(number == number.to_integral_value() for number in numbers) else "float"
    except InvalidOperation:
        return "string"


def resolve(name, groups, paths, strategy):
    types = [classify([row.get(name) for row in group]) for group in groups]
    present = {kind for kind in types if kind is not None}
    typed = [kind for path, kind in zip(paths, types) if path.suffix == ".jsonl" and kind is not None]
    if strategy == "authoritative" and typed and DEFECT != "ignore-typed-default":
        return typed[0]
    if DEFECT == "union-uses-typed" and strategy == "union" and typed:
        return typed[0]
    if (strategy == "union" or DEFECT == "ignore-typed-default" and typed) and present <= {"int", "float"}:
        return "float" if "float" in present else "int"
    return next(iter(present)) if len(present) == 1 else "string"


def cast(raw, kind):
    if raw is None or raw == "":
        return None
    try:
        if kind == "int":
            return int(str(raw))
        if kind == "float":
            return Decimal(str(raw))
        if kind == "bool":
            return str(raw).lower() in ("true", "1")
        return str(raw)
    except (ValueError, InvalidOperation):
        if args.on_type_error == "fail":
            raise
        return None


def render(value, null):
    if value is None:
        return null
    if type(value) is bool:
        return str(value).lower()
    return str(value)


parser = argparse.ArgumentParser()
parser.add_argument("--key")
parser.add_argument("--output")
parser.add_argument("--schema", type=Path)
parser.add_argument("--schema-strategy", default="authoritative")
parser.add_argument("--on-type-error", default="coerce-null")
parser.add_argument("--csv-null-literal", default="")
parser.add_argument("inputs", nargs="+", type=Path)
args = parser.parse_args()
groups = [read(path) for path in args.inputs]
if args.schema:
    schema = json.loads(args.schema.read_text())["columns"]
    if DEFECT == "explicit-order":
        schema.sort(key=lambda column: column["name"])
else:
    fields = {name for group in groups for row in group for name in row}
    if DEFECT == "late-column-absent":
        typed_rows = [row for path, group in zip(args.inputs, groups) if path.suffix == ".jsonl" for row in group]
        if typed_rows:
            fields = {name for row in typed_rows for name in row}
    schema = [{"name": name, "type": resolve(name, groups, args.inputs, args.schema_strategy)} for name in sorted(fields)]
header = [column["name"] for column in schema]
try:
    rows = [[cast(row.get(column["name"]), column["type"]) for column in schema]
            for group in groups for row in group]
except (ValueError, InvalidOperation):
    if DEFECT == "publish-header-on-fail":
        with open(args.output, "w", encoding="utf-8", newline="") as stream:
            csv.writer(stream, lineterminator="\\n").writerow(header)
    if DEFECT == "truncate-on-fail":
        Path(args.output).write_text("")
    print("invalid cast" if ALTERNATIVE else "cannot cast input cell", file=sys.stderr)
    sys.exit(4)
key_index = header.index(args.key)
rows.sort(key=lambda row: (row[key_index] is not None, row[key_index]))
if DEFECT == "late-false-missing":
    rows = [[None if value is False else value for value in row] for row in rows]


def write(stream):
    writer = csv.writer(stream, lineterminator="\\n", quoting=csv.QUOTE_ALL if ALTERNATIVE else csv.QUOTE_MINIMAL)
    writer.writerows([header, *[[render(value, args.csv_null_literal) for value in row] for row in rows]])


if args.output == "-":
    write(sys.stdout)
else:
    with open(args.output, "w", encoding="utf-8", newline="") as stream:
        write(stream)
'''


def _merger_example(transfer, mode, reverse):
    a, b, c = ("garden", "patio", "shed") if transfer else ("north", "east", "west")
    high, low, middle = (18, 4, "7.25") if transfer else (21, 2, "8.5")
    first = "".join(json.dumps(row) + "\n" for row in [{"tag": a, "rank": high}, {"tag": b, "rank": low}])
    if transfer:
        files = {"typed.jsonl": first, "later.tsv": f"tag\trank\tflag\n{c}\t{middle}\tfalse\n"}
    else:
        files = {"typed.jsonl": first, "later.csv": f"tag,rank,flag\n{c},{middle},false\n"}
    schema = [{"name": name, "type": kind} for name, kind in (("tag", "string"), ("rank", "float"), ("flag", "bool"))]
    union = [["flag", "rank", "tag"], ["MISSING", str(low), b], ["false", middle, c], ["MISSING", str(high), a]]
    default = [union[0], ["false", "MISSING", c], union[1], union[3]]
    explicit = [["tag", "rank", "flag"], [b, str(low), "MISSING"], [c, middle, "false"], [a, str(high), "MISSING"]]
    if reverse:
        files = dict(reversed(list(files.items())))
    return {"files": files, "schema": schema, "mode": mode}, {"default": default, "union": union, "explicit": explicit}[mode]


def _merger_deviations(request, expected):
    mode = request["mode"]
    flag = expected[0].index("flag")
    false_missing = [expected[0], *[["MISSING" if index == flag and cell == "false" else cell
                                    for index, cell in enumerate(row)] for row in expected[1:]]]
    violations = [("late-false-missing", false_missing, "A present boolean false becomes an absent value.")]
    if mode == "explicit":
        indices = [expected[0].index(name) for name in sorted(expected[0])]
        wrong_order = [[row[index] for index in indices] for row in expected]
        return [*violations, ("explicit-order", wrong_order, "Declared output column order is replaced with inferred order.")]
    absent = [[cell for index, cell in enumerate(row) if index != flag] for row in expected]
    violations.append(("late-column-absent", absent, "Inferred schema omits a column present only in the textual source."))
    if mode == "default":
        _, union = _merger_example(False, "union", False)
        violations.append(("ignore-typed-default", union, "Default resolution uses union instead of the authoritative typed source."))
    else:
        _, default = _merger_example(False, "default", False)
        violations.append(("union-uses-typed", default, "Union resolution improperly applies the authoritative typed source."))
    return violations


_STRICT_CLIENT = '''
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    files = []
    for name, contents in REQUEST["files"].items():
        path = root / name
        path.write_text(contents, encoding="utf-8")
        files.append(str(path))
    output = root / "merged.csv"
    output.write_text(REQUEST["previous"], encoding="utf-8")
    result = run_cli("--key", "rank", "--output", str(output), "--csv-null-literal", "MISSING",
                     "--on-type-error", "fail", *files)
    rejected = {"nonzero": result.returncode != 0, "diagnostic": bool(result.stderr.strip())}
    check(rejected == {"nonzero": True, "diagnostic": True}, {"nonzero": True, "diagnostic": True}, rejected,
          phase="execution")
    observed = output.read_text(encoding="utf-8") if output.is_file() else None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''


def _strict_example(transfer):
    request, _ = _merger_example(transfer, "default", False)
    previous = "flag,rank,tag\ntrue,12,previous\n" if transfer else "flag,rank,tag\nfalse,5,old\n"
    return {"files": request["files"], "previous": previous}, previous


def _strict_deviations(request, expected):
    return [("publish-header-on-fail", "flag,rank,tag\n", "A failed cast replaces the previous table with a partial header."),
            ("truncate-on-fail", "", "An unsuccessful merge destroys the previous output.")]


_JOIN_CLIENT = '''
import json
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    args = []
    for alias, rows in REQUEST["sources"].items():
        path = Path(temporary) / (alias + ".ndjson")
        path.write_text("".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8")
        args.extend(["--source", alias + "=" + str(path)])
    result = run_cli(*args, "--query", REQUEST["query"], expected_returncode=0)
    try:
        observed = json.loads(result.stdout)
    except ValueError:
        observed = None
    if isinstance(observed, list):
        observed.sort(key=lambda row: json.dumps(row, sort_keys=True))
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_JOIN_FIXTURE = '''
import argparse
import json
from pathlib import Path


def read(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


parser = argparse.ArgumentParser()
parser.add_argument("--log-file")
parser.add_argument("--source", action="append", default=[])
parser.add_argument("--query")
args = parser.parse_args()
sources = dict(item.split("=", 1) for item in args.source)
if args.log_file:
    sources["logs"] = args.log_file
fields_text, from_text = args.query.removeprefix("SELECT ").split(" FROM ", 1)
fields = [field.strip() for field in fields_text.split(",")]
if " CONFLATE " not in from_text:
    result = [{field: row.get(field.removeprefix("logs.")) for field in fields} for row in read(sources[from_text])]
else:
    left_alias, joined = from_text.split(" CONFLATE INTERSECTING ")
    right_alias, predicate = joined.split(" UPON ")
    left_ref, right_ref = predicate.split(" = ")
    left_key = left_ref.split(".", 1)[1]
    right_key = right_ref.split(".", 1)[1]
    left_rows, right_rows = read(sources[left_alias]), read(sources[right_alias])
    if DEFECT == "one-match-per-anchor":
        pairs = [(left, next(right for right in right_rows if right.get(right_key) == left.get(left_key)))
                 for left in left_rows if any(right.get(right_key) == left.get(left_key) for right in right_rows)]
    elif ALTERNATIVE:
        groups = {}
        for right in right_rows:
            groups.setdefault(right.get(right_key), []).append(right)
        pairs = [(left, right) for left in left_rows for right in groups.get(left.get(left_key), [])]
    else:
        pairs = [(left, right) for left in left_rows for right in right_rows if left.get(left_key) == right.get(right_key)]
    result = []
    for left, right in pairs:
        bound = {left_alias: left, right_alias: right}
        projected = {field: bound[field.split(".", 1)[0]].get(field.split(".", 1)[1]) for field in fields}
        if DEFECT != "deduplicate-pairs" or projected not in result:
            result.append(projected)
    if ALTERNATIVE:
        result.reverse()
print(json.dumps(result, indent=2 if ALTERNATIVE else None))
'''


def _join_example(transfer):
    common, alternate, excluded = ("maple", "birch", "ash") if transfer else ("red", "blue", "green")
    first, second, third = ("x9", "x2", "x8") if transfer else ("p7", "p3", "p5")
    sources = {"a": [{"key": common, "name": first}, {"key": alternate, "name": second}, {"key": common, "name": third}],
               "b": [{"key": common, "mark": "one"}, {"key": common, "mark": "one"},
                     {"key": common, "mark": "two"}, {"key": alternate, "mark": "three"}, {"key": excluded, "mark": "four"}]}
    expected = [{"a.name": name, "b.mark": mark} for name, mark in
                [(first, "one"), (first, "one"), (first, "two"), (second, "three"),
                 (third, "one"), (third, "one"), (third, "two")]]
    expected.sort(key=lambda row: json.dumps(row, sort_keys=True))
    return {"sources": sources, "query": "SELECT a.name, b.mark FROM a CONFLATE INTERSECTING b UPON a.key = b.key"}, expected


def _join_deviations(request, expected):
    first_matches = {}
    distinct = []
    for row in expected:
        first_matches.setdefault(row["a.name"], row)
        if row not in distinct:
            distinct.append(row)
    return [("one-match-per-anchor", list(first_matches.values()), "Only the first match for an anchor row is retained."),
            ("deduplicate-pairs", distinct, "Identical row occurrences collapse during projection.")]


def _merger_cases(requirements):
    cases = []
    for name, mode, reverse, quote in (
        ("default", "default", False, _SCHEMA),
        ("union", "union", False, _UNION),
        ("union-reversed", "union", True, _UNION),
        ("explicit", "explicit", False, _EXPLICIT),
    ):
        if any(quote in text for text in requirements):
            description = "Read the resolved schema and ordered values for " + name + " on the same mixed-format input."
            cases.append(_case("M6.values", "m6-merger-" + name, 2, quote, description,
                               _MERGER_CLIENT, _MERGER_FIXTURE,
                               lambda transfer: _merger_example(transfer, mode, reverse),
                               _merger_deviations, ["j3-merger-inference"]))
    if all(any(quote in text for text in requirements) for quote in (_SCHEMA, _FAIL, _ATOMIC)):
        cases.append(_case("M6.values", "m6-merger-strict-refusal", 2, _FAIL,
                           "Reject the same conflicting cast and preserve the previously written table under the atomic output contract.",
                           _STRICT_CLIENT, _MERGER_FIXTURE, _strict_example, _strict_deviations, ["j3-merger-inference"]))
    return cases


def propose(task_id, checkpoint, requirements):
    if task_id == "scb-file-merger" and checkpoint >= 2:
        return _merger_cases(requirements)
    scenarios = {
        "scb-log-query": ("M7.transfer", "m7-log-cross-product", 3, _JOIN,
                          "Preserve all matching pairs in encounter order, including identical source occurrences and distinct matches.",
                          _JOIN_CLIENT, _JOIN_FIXTURE, _join_example, _join_deviations, ["j0-log-project"]),
    }
    scenario = scenarios.get(task_id)
    if scenario is None or checkpoint < scenario[2] or not any(scenario[3] in text for text in requirements):
        return []
    return [_case(*scenario)]
