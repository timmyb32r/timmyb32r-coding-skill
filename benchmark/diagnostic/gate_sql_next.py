"""Distinguishing public file-query cases for the second coverage experiment."""

import base64
import json
from dataclasses import dataclass


_STDOUT = "The output should be printed to STDOUT as a markdown table."
_ORDER = "[ORDER BY order_item [, order_item ...]]"
_JSON = "JSON(`.json`)/JSONL(`.jsonl`)"
_NULLS_LAST = "For ascending ORDER BY, sort null values after non-null values, including for JSON input."
_MEMBERSHIP = "Support IN with an explicit list of values, and allow several supported JOIN clauses in a single SELECT."
_PREDICATE = "Operators: `AND`, `OR`, `NOT`."
_JOIN = "[{INNER|LEFT|RIGHT|FULL} JOIN table_ref [AS alias] ON equality_predicate]"
_ROOTS = "WHERE manager_id IS NULL"
_DECIMAL = "Render calculated decimal numbers in both result formats without redundant trailing fractional zeros or a trailing decimal point, preserving their numerical precision."
_PARQUET = "Parquet(`.parquet`)"


@dataclass(frozen=True)
class Query:
    files: dict
    sql: str
    rows: tuple
    equivalent: str = ""
    ordered: bool = False
    parquet: str = ""
    defined_index: int | None = None
    numeric: tuple = ()

    def public(self):
        return {"files": self.files, "sql": self.sql, "equivalent": self.equivalent,
                "parquet": self.parquet or None, "ordered": self.ordered,
                "defined_index": self.defined_index, "numeric": self.numeric}


_CLIENT = '''
import base64
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import tempfile


def normalize(records):
    if not records:
        return {"missing": "table"}
    columns, *rows = records
    if any(len(row) != len(columns) for row in rows):
        return {"invalid": "row width", "columns": columns, "rows": rows}
    for row in rows:
        for index in NUMERIC:
            if index >= len(row):
                return {"invalid": "numeric column", "columns": columns, "rows": rows}
            if row[index] == "NULL":
                continue
            try:
                value = Decimal(row[index])
                if value.is_finite() and value == value.to_integral_value():
                    row[index] = str(int(value))
            except InvalidOperation:
                pass
    if DEFINED_INDEX is not None:
        if DEFINED_INDEX >= len(columns):
            return {"invalid": "sort column", "columns": columns, "rows": rows}
        defined = [row for row in rows if row[DEFINED_INDEX] != "NULL"]
        return {"columns": columns, "rows": sorted(rows), "defined": defined}
    if not ORDERED:
        rows.sort()
    return {"columns": columns, "rows": rows}


def markdown(stdout):
    def cells(line):
        return [cell.strip() for cell in line.strip().strip("|").split("|")]
    lines = stdout.splitlines()
    for index, line in enumerate(lines[1:], 1):
        if "|" in line and all(re.fullmatch(r":?-+:?", cell) for cell in cells(line)):
            if "|" not in lines[index - 1]:
                continue
            records = [cells(lines[index - 1])]
            for row in lines[index + 1:]:
                if "|" not in row:
                    break
                records.append(cells(row))
            return normalize(records)
    return {"missing": "table"}

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    data = root / "data"
    data.mkdir()
    for filename, contents in FILES.items():
        (data / filename).write_text(contents, encoding="utf-8")
    if PARQUET:
        (data / "lots.parquet").write_bytes(base64.b64decode(PARQUET))
    expected = normalize(ROWS)
    for index, query in enumerate(QUERIES):
        prefix = LABEL if index == 0 else LABEL + "-equivalent"
        output = root / "result.csv"
        output.unlink(missing_ok=True)
        result = run_cli("--data", str(data), "--sql", query, expected_returncode=0)
        observed = markdown(result.stdout)
        check(observed == expected, expected, observed, label=prefix + "-stdout")
        result = run_cli("--data", str(data), "--sql", query, "--out", str(output), expected_returncode=0)
        observed = {"missing": "table"}
        if output.is_file():
            with output.open(encoding="utf-8", newline="") as stream:
                observed = normalize(list(csv.reader(stream, strict=True)))
        check(observed == expected, expected, observed, label=prefix + "-file")
        observed = markdown(result.stdout)
        check(observed == expected, expected, observed, label=prefix + "-stdout-with-file")
'''

_FIXTURE = '''
import argparse
import csv
import json
from pathlib import Path
import sqlite3

parser = argparse.ArgumentParser()
parser.add_argument("--data", type=Path, required=True)
parser.add_argument("--sql", required=True)
parser.add_argument("--out", type=Path)
args = parser.parse_args()
query = Path(args.sql).read_text() if Path(args.sql).is_file() else args.sql
connection = sqlite3.connect(":memory:")


def read(path):
    if path.suffix == ".json":
        value = json.loads(path.read_text())
        if isinstance(value, list):
            columns = list(value[0])
            return columns, [[row.get(key) for key in columns] for row in value]
        return list(value), list(zip(*value.values()))
    if path.suffix == ".parquet":
        import pyarrow.parquet as parquet
        table = parquet.read_table(path)
        return table.column_names, [list(row.values()) for row in table.to_pylist()]
    with path.open(newline="") as stream:
        header, *rows = csv.reader(stream)
    return header, rows


def scalar(value, path):
    if value is None or value == "" or path.suffix == ".csv" and value == "NULL" and NULL_MARKER:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        try:
            return float(value)
        except (ValueError, TypeError):
            return value

for path in sorted(args.data.iterdir()):
    columns, rows = read(path)
    connection.execute('CREATE TABLE "' + path.stem + '" (' + ','.join(columns) + ')')
    connection.executemany('INSERT INTO "' + path.stem + '" VALUES (' + ','.join('?' for _ in columns) + ')',
                           [tuple(scalar(value, path) for value in row) for row in rows])
query = REPLACEMENTS.get(query, query)
cursor = connection.execute(query)
columns = [column[0] for column in cursor.description]
rows = [["NULL" if value is None else str(value) for value in row] for row in cursor]
if args.out is not None:
    with args.out.open("w", newline="") as stream:
        csv.writer(stream, quoting=QUOTING).writerows([columns, *rows])
if MODE == "no-stdout-with-file" and args.out is not None:
    raise SystemExit(0)
if MODE == "no-stdout":
    raise SystemExit(0)
if MODE == "reverse-stdout" and len(rows) > 1:
    rows.reverse()
if MODE == "drop-stdout-row":
    rows = rows[:-1]
for row in [columns, [DIVIDER] * len(columns), *rows]:
    print("| " + " | ".join(row) + " |")
'''


def _fixture(replacements=None, *, alternative=False, mode="", null_marker=True):
    settings = {"REPLACEMENTS": replacements or {}, "MODE": mode,
                "NULL_MARKER": null_marker, "DIVIDER": ":---:" if alternative else "---"}
    return {"main.py": "\n".join(f"{key} = {value!r}" for key, value in settings.items()) + "\n" +
            _FIXTURE.replace("QUOTING", "csv.QUOTE_ALL" if alternative else "csv.QUOTE_MINIMAL")}


def _witness(name, quote, description, probe):
    settings = {"FILES": probe.files, "PARQUET": probe.parquet, "ROWS": [list(row) for row in probe.rows],
                "ORDERED": probe.ordered, "DEFINED_INDEX": probe.defined_index, "NUMERIC": probe.numeric,
                "QUERIES": [probe.sql] + ([probe.equivalent] if probe.equivalent else []),
                "LABEL": name}
    return {"id": "sql-next-" + name, "requirement": quote, "description": description,
            "code": "\n".join(f"{key} = {value!r}" for key, value in settings.items()) + "\n" + _CLIENT}


def _labels(name, probe):
    return [prefix + "-" + channel for prefix in [name] + ([name + "-equivalent"] if probe.equivalent else [])
            for channel in ("stdout", "file", "stdout-with-file")]


def _table(probe, rows):
    columns, *rows = [list(row) for row in rows]
    if probe.defined_index is not None:
        defined = [row for row in rows if row[probe.defined_index] != "NULL"]
        return {"columns": columns, "rows": sorted(rows), "defined": defined}
    return {"columns": columns, "rows": rows if probe.ordered else sorted(rows)}


def _mutation(name, probe, mutation_id, files, rows, why, *, channel="stdout"):
    return {"id": mutation_id, "files": files, "explanation": why,
            "fact": {"phase": "semantic", "label": name + "-" + channel, "complete": True,
                     "expected": _table(probe, probe.rows),
                     "observed": _table(probe, rows) if rows else {"missing": "table"}}}


def _case(component, stage, name, quote, description, probe, transfer, mutations, *, replacements=None,
          transfer_replacements=None):
    return {"improvement": component, "origin_stage": stage,
            "witness": _witness(name, quote, description, probe), "required_labels": _labels(name, probe),
            "public_input": probe.public(),
            "calibration": {"reference": _fixture(replacements), "alternative": _fixture(replacements, alternative=True),
                            "mutations": mutations,
                            "transfer": {"files": _fixture(transfer_replacements),
                                         "witness": _witness(name + "-transfer", quote, description, transfer),
                                         "required_labels": _labels(name + "-transfer", transfer),
                                         "explanation": "Separate records and values verify the same public guarantee."}}}


def _null_order(quote):
    name = "ascending-null"
    sql = "SELECT tag, amount FROM lots ORDER BY amount ASC"
    clean_sql = sql + " NULLS LAST"
    columns = ("tag", "amount")
    rows = (columns, ("elm", "2"), ("oak", "9"), ("ash", "NULL"))
    probe = Query({"lots.json": json.dumps([{"tag": "oak", "amount": 9}, {"tag": "ash", "amount": None},
                                            {"tag": "elm", "amount": 2}])}, sql, rows, ordered=True, numeric=(1,))
    transfer_sql = "SELECT tag, amount FROM lots ORDER BY amount ASC"
    transfer = Query({"lots.json": json.dumps({"tag": ["cedar", "fir", "birch"], "amount": [None, 3, 11]})},
                     transfer_sql, (columns, ("fir", "3"), ("birch", "11"), ("cedar", "NULL")), ordered=True, numeric=(1,))
    return _case("H1.sql-order", 2, name, quote, "Sort unequal numeric values in ascending order, with absent values after them.",
                 probe, transfer, [
                     _mutation(name, probe, "null-first", _fixture(), (columns, rows[3], rows[1], rows[2]),
                               "Native SQLite ascending order places null first."),
                     _mutation(name, probe, "descending", _fixture({sql: clean_sql.replace("ASC", "DESC")}),
                               (columns, rows[2], rows[1], rows[3]), "Defined values sort in descending order.")],
                 replacements={sql: clean_sql}, transfer_replacements={transfer_sql: clean_sql})


def _defined_order():
    name = "ascending-defined"
    sql = "SELECT tag, amount FROM lots ORDER BY amount ASC"
    columns = ("tag", "amount")
    rows = (columns, ("elm", "2"), ("oak", "9"), ("ash", "NULL"))
    probe = Query({"lots.json": json.dumps({"tag": ["oak", "ash", "elm"], "amount": [9, None, 2]})},
                  sql, rows, defined_index=1, numeric=(1,))
    transfer = Query({"lots.json": json.dumps({"tag": ["fir", "cedar", "birch"], "amount": [12, None, 1]})},
                     sql, (columns, ("birch", "1"), ("fir", "12"), ("cedar", "NULL")), defined_index=1, numeric=(1,))
    return _case("H1.sql-order", 2, name, _ORDER,
                 "Preserve all JSON records and sort the non-null numeric keys in ascending order, regardless of null placement.",
                 probe, transfer, [
                     _mutation(name, probe, "descending", _fixture({sql: sql.replace("ASC", "DESC")}),
                               (columns, rows[2], rows[1], rows[3]), "Defined values sort in descending order."),
                     _mutation(name, probe, "drop-null", _fixture({sql: sql.replace("ORDER BY", "WHERE amount IS NOT NULL ORDER BY")}),
                               (columns, rows[1], rows[2]), "A row with an absent value disappears.")])


def _membership(quote):
    name = "membership"
    sql = "SELECT tag FROM lots WHERE code IN (3, 8)"
    equivalent = "SELECT tag FROM lots WHERE code = 3 OR code = 8"
    columns = ("tag",)
    probe = Query({"lots.csv": "tag,code\nfir,3\nash,8\nelm,5\nfir,3\n"}, sql,
                  (columns, ("fir",), ("ash",), ("fir",)), equivalent=equivalent)
    transfer = Query({"lots.csv": "tag,code\ncedar,8\nbirch,7\nmaple,3\n"}, sql,
                     (columns, ("cedar",), ("maple",)), equivalent=equivalent)
    return _case("H2.sql-membership", 1, name, quote, "Membership agrees with a disjunction, preserving duplicate matches.",
                 probe, transfer, [
                     _mutation(name, probe, "first-only", _fixture({sql: "SELECT tag FROM lots WHERE code = 3"}),
                               (columns, ("fir",), ("fir",)), "Only the first member is recognized."),
                     _mutation(name, probe, "range", _fixture({sql: "SELECT tag FROM lots WHERE code >= 3 AND code <= 8"}),
                               (*probe.rows, ("elm",)), "A range is substituted for exact membership.")])


def _join_chain(quote):
    name = "join-chain"
    sql = ("SELECT i.tag, c.region FROM items AS i INNER JOIN orders AS o ON i.id = o.item "
           "INNER JOIN customers AS c ON o.customer = c.id")
    columns = ("tag", "region")
    probe = Query({"items.csv": "id,tag\n1,oak\n2,ash\n3,elm\n", "orders.csv": "item,customer\n1,4\n1,4\n2,7\n3,9\n",
                   "customers.csv": "id,region\n4,north\n7,south\n"}, sql,
                  (columns, ("oak", "north"), ("oak", "north"), ("ash", "south")))
    transfer = Query({"items.csv": "id,tag\n4,birch\n5,fir\n", "orders.csv": "item,customer\n4,8\n5,8\n",
                      "customers.csv": "id,region\n8,east\n"}, sql, (columns, ("birch", "east"), ("fir", "east")))
    return _case("H2.sql-membership", 1, name, quote, "Two joins preserve the multiplicity and correct partner of each result row.",
                 probe, transfer, [
                     _mutation(name, probe, "second-left", _fixture({sql: sql.replace("INNER JOIN customers", "LEFT JOIN customers")}),
                               (*probe.rows, ("elm", "NULL")), "The second join retains an unmatched row."),
                     _mutation(name, probe, "distinct", _fixture({sql: sql.replace("SELECT", "SELECT DISTINCT", 1)}),
                               (columns, ("oak", "north"), ("ash", "south")), "Repeated matching orders collapse.")])


def _clients():
    name = "clients"
    sql = "SELECT tag, amount FROM lots ORDER BY amount ASC"
    columns = ("tag", "amount")
    probe = Query({"lots.csv": "tag,amount\noak,9\nash,2\nelm,5\n"}, sql,
                  (columns, ("ash", "2"), ("elm", "5"), ("oak", "9")), ordered=True, numeric=(1,))
    transfer = Query({"lots.csv": "tag,amount\nfir,12\nbirch,4\n"}, sql,
                     (columns, ("birch", "4"), ("fir", "12")), ordered=True, numeric=(1,))
    return _case("H3.sql-client", 1, name, _STDOUT, "Both output routes expose the same ordered records, even with no output path.",
                 probe, transfer, [
                     _mutation(name, probe, "missing-stdout-with-file", _fixture(mode="no-stdout-with-file"), (),
                               "The program omits stdout when writing a CSV.", channel="stdout-with-file"),
                     _mutation(name, probe, "reverse-stdout", _fixture(mode="reverse-stdout"),
                               (columns, *reversed(probe.rows[1:])), "Only stdout reverses the ordered records.")])


def _csv_root():
    name = "csv-roots"
    sql = "SELECT tag FROM tree WHERE manager_id IS NULL"
    columns = ("tag",)
    probe = Query({"tree.csv": "id,tag,manager_id\n1,oak,NULL\n2,elm,1\n3,ash,NULL\n"}, sql,
                  (columns, ("oak",), ("ash",)))
    transfer = Query({"tree.csv": "id,tag,manager_id\n3,fir,4\n4,birch,NULL\n"}, sql, (columns, ("birch",)))
    return _case("H4.sql-other", 5, name, _ROOTS, "The public CSV hierarchy's NULL marker identifies roots before traversal.",
                 probe, transfer, [
                     _mutation(name, probe, "text-null", _fixture(null_marker=False), (columns,),
                               "Delimited root markers remain ordinary strings, selecting no roots."),
                     _mutation(name, probe, "one-root", _fixture({sql: sql + " LIMIT 1"}), (columns, ("oak",)),
                               "Only the first root is retained.")])


def _decimal():
    name = "decimal"
    sql = "SELECT SUM(amount) AS total FROM lots"
    columns = ("total",)
    probe = Query({"lots.csv": "amount\n0.1\n0.2\n"}, sql, (columns, ("0.3",)))
    transfer = Query({"lots.csv": "amount\n1.2\n1.5\n"}, sql, (columns, ("2.7",)))
    return _case("H4.sql-other", 2, name, _DECIMAL, "Calculated decimal values preserve precision and omit redundant trailing fractional zeros.",
                 probe, transfer, [
                     _mutation(name, probe, "binary-sum", _fixture(), (columns, ("0.30000000000000004",)),
                               "Native binary floating-point artifacts leak into the displayed sum."),
                     _mutation(name, probe, "scale", _fixture({sql: "SELECT printf('%.3f', SUM(amount)) AS total FROM lots"}),
                               (columns, ("0.300",)), "Redundant trailing zeros remain in the result.")],
                 replacements={sql: "SELECT round(SUM(amount), 8) AS total FROM lots"},
                 transfer_replacements={sql: "SELECT round(SUM(amount), 8) AS total FROM lots"})


def _parquet():
    import pyarrow as pa
    import pyarrow.parquet as pq

    def make(tags, amounts, total):
        writer = pa.BufferOutputStream()
        pq.write_table(pa.table({"tag": tags, "amount": amounts}), writer, compression=None)
        content = base64.b64encode(writer.getvalue().to_pybytes()).decode("ascii")
        return Query({}, "SELECT SUM(amount) AS total FROM lots", (("total",), (str(total),)), parquet=content, numeric=(0,))

    name = "parquet"
    probe = make(["fir", "ash", "oak"], [3, 8, 3], 14)
    transfer = make(["elm", "birch"], [5, 6], 11)
    return _case("H4.sql-other", 2, name, _PARQUET, "Read a real independently generated Parquet file and sum every numeric row.",
                 probe, transfer, [
                     _mutation(name, probe, "distinct", _fixture({probe.sql: "SELECT SUM(DISTINCT amount) AS total FROM lots"}),
                               (("total",), ("11",)), "Repeated values are summed only once."),
                     _mutation(name, probe, "maximum", _fixture({probe.sql: "SELECT MAX(amount) AS total FROM lots"}),
                               (("total",), ("8",)), "The maximum replaces the total.")])


def propose(checkpoint, requirements):
    def has(quote):
        return any(quote in spec for spec in requirements)

    def applicable(proposal, strict):
        if strict:
            return proposal
        return {**proposal, "status": "hypothesis", "reason": "This comparison requires the explicit public clarification."}

    scenarios = []
    if has(_STDOUT):
        scenarios.append(_clients())
    if checkpoint >= 2 and has(_ORDER) and has(_JSON):
        scenarios.append(_defined_order())
        strict = has(_NULLS_LAST)
        scenarios.append(applicable(_null_order(_NULLS_LAST if strict else _ORDER), strict))
    if has(_PREDICATE):
        strict = has(_MEMBERSHIP)
        scenarios.append(applicable(_membership(_MEMBERSHIP if strict else _PREDICATE), strict))
    if has(_JOIN):
        strict = has(_MEMBERSHIP)
        scenarios.append(applicable(_join_chain(_MEMBERSHIP if strict else _JOIN), strict))
    if checkpoint >= 5 and has(_ROOTS):
        scenarios.append(_csv_root())
    if checkpoint >= 2 and has(_DECIMAL):
        scenarios.append(_decimal())
    if checkpoint >= 2 and has(_PARQUET):
        try:
            scenarios.append(_parquet())
        except ImportError:
            scenarios.append({"improvement": "H4.sql-other", "check": "sql-next-parquet", "status": "inconclusive",
                              "reason": "Independent Parquet writer is unavailable during public fixture construction."})
    return scenarios
