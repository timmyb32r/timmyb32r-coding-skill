"""Observe typed and textual source values in the merged CSV consumer."""

import json

from gate_k_data import _case


_UNION = "`--schema-strategy=union`: choose simplest common type that can hold all observed values"
_NULL = "If JSONL/Parquet value is `null` or CSV/TSV cell is empty, treat as missing"

_CLIENT = '''
import csv
from decimal import Decimal, InvalidOperation
import json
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
    args = ["--output", str(output), "--key", "tag", "--csv-null-literal", "MISSING"]
    if "schema" in REQUEST:
        schema = root / "schema.json"
        schema.write_text(json.dumps({"columns": REQUEST["schema"]}), encoding="utf-8")
        args.extend(["--schema", str(schema)])
    else:
        args.extend(["--infer", "loose", "--schema-strategy", "union"])
    run_cli(*args, *files, expected_returncode=0)
    try:
        with output.open(encoding="utf-8", newline="") as stream:
            header, *rows = list(csv.reader(stream, strict=True))
        observed = [header]
        for row in rows:
            if len(row) != len(header):
                observed.append(row)
                continue
            for i, name in enumerate(header):
                if row[i] == "MISSING":
                    continue
                if name == "amount":
                    row[i] = format(Decimal(row[i]).normalize(), "f")
                elif name == "enabled":
                    row[i] = {"true": "true", "false": "false", "1": "true", "0": "false"}.get(
                        row[i].casefold(), row[i])
            observed.append(row)
    except (OSError, ValueError, csv.Error, InvalidOperation):
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

# Generic flat-table fixture, also accepts the prior CSV/schema/order clients.
# Mutations act on independent properties after the selected resolution mode.
_FIXTURE = '''
import argparse
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sys


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        if path.suffix in (".jsonl", ".ndjson"):
            return [json.loads(line) for line in stream if line.strip()]
        return list(csv.DictReader(stream, delimiter="\\t" if path.suffix == ".tsv" else ","))


def classify(values):
    present = [value for value in values if value is not None and value != ""]
    if not present:
        return None
    if all(type(value) is bool or str(value).casefold() in ("true", "false") for value in present):
        return "bool"
    try:
        decimals = [Decimal(str(value)) for value in present]
        if all(value == value.to_integral_value() for value in decimals):
            return "int"
        return "float"
    except InvalidOperation:
        return "string"


def resolved_type(name, inputs, args):
    kinds = [classify([row.get(name) for row in records]) for records in inputs]
    present = {kind for kind in kinds if kind is not None}
    if args.schema_strategy == "union" and DEFECT == "union-first-input":
        return kinds[0] or "string"
    if args.schema_strategy == "union" and present <= {"int", "float"}:
        return "float" if "float" in present else "int"
    if len(present) <= 1:
        return next(iter(present), "string")
    if args.infer == "loose" and present <= {"int", "float"}:
        return "float"
    return "string"


def cast(raw, kind, args):
    if raw is None or raw == "":
        return None
    if DEFECT == "false-as-null" and args.schema and kind == "bool" and str(raw).lower() in ("false", "0"):
        return None
    if DEFECT == "zero-as-null" and args.schema and kind in ("int", "float") and str(raw) == "0":
        return None
    try:
        if kind == "int":
            return int(str(raw))
        if kind == "float":
            return Decimal(str(raw))
        if kind == "bool":
            value = str(raw).lower()
            if value not in ("true", "false", "1", "0"):
                raise ValueError(value)
            return value in ("true", "1")
        return str(raw)
    except (ValueError, InvalidOperation):
        if args.on_type_error == "keep-string":
            return str(raw)
        if args.on_type_error == "fail":
            raise
        return None


def printable(value, null_literal):
    if value is None:
        return null_literal
    if type(value) is bool:
        return str(value).lower()
    return str(value)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--schema", type=Path)
    parser.add_argument("--key", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--desc", action="store_true")
    parser.add_argument("--csv-null-literal", default="")
    parser.add_argument("--infer", default="strict")
    parser.add_argument("--schema-strategy", default="authoritative")
    parser.add_argument("--on-type-error", default="coerce-null")
    parser.add_argument("inputs", nargs="+", type=Path)
    args = parser.parse_args()
    inputs = [read(path) for path in args.inputs]
    if args.schema:
        columns = json.loads(args.schema.read_text())["columns"]
    else:
        names = sorted({key for records in inputs for record in records for key in record})
        columns = [{"name": name, "type": resolved_type(name, inputs, args)} for name in names]
    headers = [column["name"] for column in columns]
    rows = []
    for records in inputs:
        for record in records:
            if DEFECT == "discard-union-null" and args.schema_strategy == "union" and record.get("amount") in (None, ""):
                continue
            rows.append([cast(record.get(column["name"]), column["type"], args) for column in columns])
    indices = [headers.index(name) for name in args.key.split(",")]
    def key(row):
        return tuple((row[i] is not None, row[i]) for i in indices)
    if ALTERNATIVE:
        groups = {}
        for row in rows:
            groups.setdefault(key(row), []).append(row)
        rows = [row for value in sorted(groups, reverse=args.desc) for row in groups[value]]
    else:
        rows.sort(key=key, reverse=args.desc)
    def write(stream):
        writer = csv.writer(stream, lineterminator="\\n", quoting=csv.QUOTE_ALL if ALTERNATIVE else csv.QUOTE_MINIMAL)
        writer.writerows([headers, *[[printable(value, args.csv_null_literal) for value in row] for row in rows]])
    if args.output == "-":
        write(sys.stdout)
    else:
        with open(args.output, "w", encoding="utf-8", newline="") as stream:
            write(stream)


if __name__ == "__main__":
    main()
'''


def _jsonl(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


def _union_example(transfer):
    a, b, c, d, e = ("beech", "fir", "pine", "spruce", "willow") if transfer else (
        "bronze", "copper", "iron", "pewter", "silver")
    whole, positive, negative = (17, "2.5", "-8.75") if transfer else (23, "3.25", "-4.5")
    files = {"first.jsonl": _jsonl([{"tag": b, "amount": whole}, {"tag": d, "amount": None}])}
    if transfer:
        files["later.tsv"] = f"tag\tamount\n{a}\t{positive}\n{c}\t{negative}\n{e}\t\n"
    else:
        files["later.csv"] = f"tag,amount\n{a},{positive}\n{c},{negative}\n{e},\n"
    return {"files": files}, [["amount", "tag"], [positive, a], [str(whole), b], [negative, c],
                              ["MISSING", d], ["MISSING", e]]


def _union_deviations(request, expected):
    first_type = [expected[0], ["MISSING", expected[1][1]], expected[2], ["MISSING", expected[3][1]], *expected[4:]]
    dropped = expected[:4]
    return [("union-first-input", first_type, "The typed integer source suppresses fractional values from the later source."),
            ("discard-union-null", dropped, "Rows containing a null or empty amount disappear from the combined table.")]


def _explicit_example(transfer):
    a, b, c, d, e = ("cloud", "fog", "rain", "snow", "wind") if transfer else (
        "apple", "berry", "cherry", "date", "grape")
    fraction = "2.5" if transfer else "8.75"
    whole = 17 if transfer else 42
    typed = [{"tag": a, "amount": 0, "enabled": False}, {"tag": c, "amount": None, "enabled": True},
             {"tag": d, "enabled": False}]
    files = {"first.jsonl": _jsonl(typed)}
    if transfer:
        files["later.tsv"] = f"tag\tamount\tenabled\n{b}\t{fraction}\t0\n{e}\t{whole}\t\n"
    else:
        files["later.csv"] = f"tag,amount,enabled\n{b},{fraction},0\n{e},{whole},\n"
    schema = [{"name": "tag", "type": "string"}, {"name": "amount", "type": "float"},
              {"name": "enabled", "type": "bool"}]
    return {"files": files, "schema": schema}, [["tag", "amount", "enabled"], [a, "0", "false"],
                [b, fraction, "false"], [c, "MISSING", "true"], [d, "MISSING", "false"],
                [e, str(whole), "MISSING"]]


def _explicit_deviations(request, expected):
    false_missing = [expected[0], *[[tag, amount, "MISSING" if flag == "false" else flag]
                                   for tag, amount, flag in expected[1:]]]
    zero_missing = [expected[0], *[[tag, "MISSING" if amount == "0" else amount, flag]
                                  for tag, amount, flag in expected[1:]]]
    return [("false-as-null", false_missing, "A present false is treated as an absent boolean."),
            ("zero-as-null", zero_missing, "A present numeric zero is treated as an absent amount.")]


def propose(task_id, checkpoint, requirements):
    if task_id != "scb-file-merger" or checkpoint < 2:
        return []
    controls = ["merger-transfer-typed-stable-file", "merger-transfer-typed-stable-stdout",
                "merger-transfer-schema-file", "merger-transfer-schema-stdout", "j3-merger-inference",
                "k4a-merger-ties", "k4b-merger-loose-numeric"]
    scenarios = [
        ("l7-union-mixed-values", _UNION, "Use the union strategy to preserve fractional values across typed and textual inputs and retain null-bearing records.",
         _union_example, _union_deviations),
        ("l7-explicit-mixed-null", _NULL, "Read a resolved explicit-schema table and distinguish numeric zero, false, null and absent values across source formats.",
         _explicit_example, _explicit_deviations),
    ]
    return [_case("L7.values", name, 2, requirement, description, _CLIENT, _FIXTURE, example, deviations, controls)
            for name, requirement, description, example, deviations in scenarios
            if any(requirement in text for text in requirements)]
