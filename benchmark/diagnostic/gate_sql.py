"""Independent, version-bound checks for read-only file queries.

The probes use invented file contents and list-derived expected rows. SQLite is
used only in the calibration fixtures, with explicit handling of the public
null-order and shard-order contracts.
"""

from dataclasses import dataclass


_SELECT = "Always use the same column order as the `SELECT` list."
_PREDICATE = "Operators: `AND`, `OR`, `NOT`."
_JOIN = "[{INNER|LEFT|RIGHT|FULL} JOIN table_ref [AS alias] ON equality_predicate]"
_AGGREGATE = "Allowed aggregates: `COUNT(*)`, `COUNT(column_ref)`, `SUM(column_ref)`, `MIN(column_ref)`, `MAX(column_ref)`."
_ORDER = "[ORDER BY order_item [, order_item ...]]"
_JSON = "JSON(`.json`)/JSONL(`.jsonl`)"
_SHARDS = "Matched files are concatenated in lexicographic order by path."
_WINDOW = "Within `ORDER BY`, NULL values sort after all non-NULL values regardless of sort direction."
_CTE = "**CTEs** are temporary named result sets that can be referenced in the main query."
_FILTER = "Aggregate functions accept an optional `FILTER (WHERE condition)` clause"
_EXISTS = "**EXISTS/NOT EXISTS subqueries**: Boolean conditions in WHERE clauses"
_ROOTS = "WHERE manager_id IS NULL"
_RECURSIVE = "**Recursive CTEs** use `WITH RECURSIVE` and can reference themselves"
_NULL_TEXT = "a JSON string containing the text NULL remains a string, distinct from JSON null."


@dataclass(frozen=True)
class Input:
    files: dict
    sql: str
    columns: tuple
    rows: tuple
    numeric: tuple = ()
    ordered: tuple = ()
    query_file: bool = False
    sharded: tuple = ()
    equivalent: str = ""

    def public(self):
        return {"files": self.files, "sql": self.sql, "query_file": self.query_file,
                "sharded": list(self.sharded), "equivalent_sql": self.equivalent or None}


# Normalize numbers independently of display precision for these integer-valued
# observations. Preserve duplicate rows and preserve order between distinct
# guaranteed keys; only permutations within a tie are ignored.
_COMPARE = '''
import csv
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
import tempfile

def normalize(columns, rows):
    result = []
    for row in rows:
        row = list(row)
        if len(row) != len(columns):
            return {"invalid row": row}
        try:
            for index in NUMERIC:
                if row[index] == "NULL":
                    continue
                value = Decimal(row[index])
                if not value.is_finite() or value != value.to_integral_value():
                    return {"non-integer result": row}
                row[index] = int(value)
        except (InvalidOperation, ValueError, OverflowError):
            return {"invalid number": row}
        result.append(row)
    if ORDERED:
        result = [row for _, group in groupby(result, key=lambda row: tuple(row[i] for i in ORDERED))
                  for row in sorted(group, key=repr)]
    else:
        result.sort(key=repr)
    return {"columns": columns, "rows": result}

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    data = root / "data"
    data.mkdir()
    for name, contents in FILES.items():
        path = data / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    expected = normalize(COLUMNS, ROWS)
    for index, query in enumerate(QUERIES):
        output = root / "result.csv"
        output.unlink(missing_ok=True)
        sql = query
        if QUERY_FILE:
            query_file = root / "query.sql"
            query_file.write_text(query, encoding="utf-8")
            sql = str(query_file)
        arguments = []
        for mapping in SHARDED:
            table, pattern = mapping.split("=", 1)
            arguments.extend(["--sharded", table + "=" + str(data / pattern)])
        run_cli("--data", str(data), "--sql", sql, "--out", str(output), *arguments,
                expected_returncode=0)
        observed = {"missing": "result.csv"}
        if output.is_file():
            try:
                with output.open(encoding="utf-8", newline="") as stream:
                    records = list(csv.reader(stream, strict=True))
                observed = normalize(records[0], records[1:]) if records else {"empty": True}
            except (UnicodeError, csv.Error) as error:
                observed = {"invalid CSV": str(error)}
        label = LABEL if index == 0 else LABEL + "-equivalent"
        check(observed == expected, expected, observed, label=label)
'''


def _witness(name, quote, description, probe):
    constants = {"FILES": probe.files, "COLUMNS": list(probe.columns),
                 "ROWS": [list(row) for row in probe.rows], "NUMERIC": probe.numeric,
                 "ORDERED": probe.ordered, "QUERY_FILE": probe.query_file,
                 "SHARDED": probe.sharded, "QUERIES": [probe.sql] + ([probe.equivalent] if probe.equivalent else []),
                 "LABEL": name}
    code = "\n".join(f"{key} = {value!r}" for key, value in constants.items()) + "\n" + _COMPARE
    return {"id": "sql-" + name, "requirement": quote, "description": description, "code": code}


_FIXTURE = '''
import argparse
import csv
import glob
import json
from pathlib import Path
import sqlite3

parser = argparse.ArgumentParser()
parser.add_argument("--data", type=Path, required=True)
parser.add_argument("--sql", required=True)
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--sharded", action="append", default=[])
args = parser.parse_args()
query = Path(args.sql).read_text() if Path(args.sql).is_file() else args.sql
connection = sqlite3.connect(":memory:")

def read(path):
    if path.suffix == ".json":
        columns = json.loads(path.read_text())
        return list(columns), list(zip(*columns.values()))
    with path.open(newline="") as stream:
        header, *rows = csv.reader(stream, delimiter="\\t" if path.suffix == ".tsv" else ",")
    return header, rows

def scalar(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return value

def load(name, paths):
    if not paths:
        return
    columns, rows = read(paths[0])
    for path in paths[1:]:
        other, extra = read(path)
        assert other == columns
        rows.extend(extra)
    connection.execute('CREATE TABLE "' + name + '" (' + ','.join(columns) + ')')
    connection.executemany('INSERT INTO "' + name + '" VALUES (' + ','.join('?' for _ in columns) + ')',
                           [tuple(scalar(value) for value in row) for row in rows])

for path in sorted(args.data.iterdir()):
    if path.is_file():
        load(path.stem, [path])
for mapping in args.sharded:
    name, pattern = mapping.split("=", 1)
    load(name, sorted(Path(path) for path in glob.glob(pattern)))
query = REPLACEMENTS.get(query, query)
cursor = connection.execute(query)
columns = [column[0] for column in cursor.description]
rows = [["NULL" if value is None else value for value in row] for row in cursor]
with args.out.open("w", newline="") as stream:
    csv.writer(stream, quoting=QUOTING).writerows([columns, *rows])
'''


def _fixture(replacements, alternative=False):
    return {"main.py": _FIXTURE.replace("REPLACEMENTS", repr(replacements))
            .replace("QUOTING", "csv.QUOTE_ALL" if alternative else "csv.QUOTE_MINIMAL")}


def _fact(probe, columns, rows, label):
    return {"phase": "semantic", "label": label, "complete": True,
            "expected": _normalized(probe, probe.columns, probe.rows),
            "observed": _normalized(probe, columns, rows)}


def _normalized(probe, columns, rows):
    from itertools import groupby

    rows = [list(row) for row in rows]
    for row in rows:
        for index in probe.numeric:
            if row[index] != "NULL":
                row[index] = int(row[index])
    if probe.ordered:
        rows = [row for _, group in groupby(rows, key=lambda row: tuple(row[i] for i in probe.ordered))
                for row in sorted(group, key=repr)]
    else:
        rows.sort(key=repr)
    return {"columns": list(columns), "rows": rows}


def _labels(name, probe):
    return [name, name + "-equivalent"] if probe.equivalent else [name]


def _case(stage, name, quote, description, probe, mutations, transfer, *, sql=None, alternative=None,
          transfer_sql=None):
    replacements = {probe.sql: sql} if sql else {}
    alternatives = {**replacements, probe.sql: alternative} if alternative else replacements
    return {"origin_stage": stage, "witness": _witness(name, quote, description, probe),
            "required_labels": _labels(name, probe), "public_input": probe.public(),
            "calibration": {"reference": _fixture(replacements), "alternative": _fixture(alternatives, True),
                            "mutations": [{"id": mid, "files": _fixture({probe.sql: query}),
                                           "fact": _fact(probe, columns, rows, name), "explanation": why}
                                          for mid, query, columns, rows, why in mutations],
                            "transfer": {"files": _fixture({transfer.sql: transfer_sql} if transfer_sql else {}),
                                         "witness": _witness(name + "-transfer", quote, description, transfer),
                                         "required_labels": _labels(name + "-transfer", transfer),
                                         "explanation": "Separate input values exercise the same contractual operation."}}}


def _projection():
    files = {"parts.csv": "id,amount\n1,12\n2,3\n1,12\n"}
    probe = Input(files, "SELECT amount, id FROM parts", ("amount", "id"),
                  ((12, 1), (3, 2), (12, 1)), (0, 1))
    return _case(1, "projection", _SELECT, "Projection preserves column order and duplicate result rows.", probe, [
        ("distinct", "SELECT DISTINCT amount, id FROM parts", probe.columns,
         ((12, 1), (3, 2)), "A duplicate row is silently discarded."),
        ("column-order", "SELECT id, amount FROM parts", ("id", "amount"),
         ((1, 12), (2, 3), (1, 12)), "The projected columns are in source order instead of SELECT order.")],
        Input({"parts.csv": "id,amount\n3,9\n3,9\n"}, probe.sql, probe.columns, ((9, 3), (9, 3)), (0, 1)))


def _predicate():
    files = {"lots.csv": "id,kind,amount\n1,oak,12\n2,ash,7\n3,oak,2\n4,elm,12\n"}
    sql = "SELECT id FROM lots WHERE (kind = 'oak' OR kind = 'ash') AND NOT amount < 5"
    probe = Input(files, sql, ("id",), ((1,), (2,)), (0,), query_file=True,
                  equivalent="SELECT id FROM lots WHERE NOT amount < 5 AND (kind = 'ash' OR kind = 'oak')")
    return _case(1, "predicate", _PREDICATE, "Both equivalent parenthesized predicates select the same rows.", probe, [
        ("and-as-or", "SELECT id FROM lots WHERE (kind = 'oak' OR kind = 'ash') OR NOT amount < 5",
         probe.columns, ((1,), (2,), (3,), (4,)), "Replacing AND admits rows satisfying only one condition."),
        ("ignore-not", "SELECT id FROM lots WHERE (kind = 'oak' OR kind = 'ash') AND amount < 5",
         probe.columns, ((3,),), "Dropping NOT inverts the amount comparison.")],
        Input({"lots.csv": "id,kind,amount\n7,ash,5\n8,ash,4\n9,elm,6\n"}, sql,
              probe.columns, ((7,),), (0,), equivalent=probe.equivalent))


def _join():
    files = {"items.csv": "id,tag\n1,oak\n2,ash\n3,elm\n", "orders.csv": "id,code\n1,A\n1,A\n3,B\n4,C\n"}
    sql = "SELECT i.tag, o.code FROM items AS i LEFT JOIN orders AS o ON i.id = o.id"
    probe = Input(files, sql, ("tag", "code"), (("oak", "A"), ("oak", "A"), ("ash", "NULL"), ("elm", "B")))
    return _case(1, "join", _JOIN, "LEFT JOIN retains unmatched left rows and all matching pairs.", probe, [
        ("inner", sql.replace("LEFT JOIN", "INNER JOIN"), probe.columns,
         (("oak", "A"), ("oak", "A"), ("elm", "B")), "Inner join drops the unmatched left row."),
        ("deduplicate", sql.replace("SELECT", "SELECT DISTINCT", 1), probe.columns,
         (("oak", "A"), ("ash", "NULL"), ("elm", "B")), "The two matches for one item collapse into one.")],
        Input({"items.csv": "id,tag\n4,elm\n5,ash\n", "orders.csv": "id,code\n4,Z\n4,Y\n"}, sql,
              probe.columns, (("elm", "Z"), ("elm", "Y"), ("ash", "NULL"))))


def _aggregate():
    files = {"lots.csv": "kind,amount\noak,12\noak,12\nash,9\nash,1\nelm,50\n"}
    sql = "SELECT kind, SUM(amount) AS total FROM lots GROUP BY kind HAVING COUNT(*) > 1"
    probe = Input(files, sql, ("kind", "total"), (("oak", 24), ("ash", 10)), (1,))
    return _case(1, "aggregate", _AGGREGATE, "Group sums retain multiplicity and HAVING acts on groups.", probe, [
        ("distinct-sum", sql.replace("SUM(amount)", "SUM(DISTINCT amount)"), probe.columns,
         (("oak", 12), ("ash", 10)), "Repeated amounts still contribute to SUM."),
        ("no-having", sql.split(" HAVING")[0], probe.columns,
         (("oak", 24), ("ash", 10), ("elm", 50)), "A group below the HAVING threshold leaks into the result.")],
        Input({"lots.csv": "kind,amount\nash,17\nash,3\nelm,99\n"}, sql, probe.columns, (("ash", 20),), (1,)))


def _join_aggregate():
    files = {"items.csv": "id,tag\n1,oak\n2,ash\n", "orders.csv": "id,amount\n1,3\n1,3\n2,8\n"}
    sql = "SELECT i.tag, SUM(o.amount) AS total FROM items AS i INNER JOIN orders AS o ON i.id = o.id GROUP BY i.tag ORDER BY total DESC"
    probe = Input(files, sql, ("tag", "total"), (("ash", 8), ("oak", 6)), (1,), (1,))
    return _case(1, "join-aggregate", _JOIN, "Aggregating a joined table counts every joined match before sorting the totals.", probe, [
        ("distinct-sum", sql.replace("SUM(o.amount)", "SUM(DISTINCT o.amount)"), probe.columns,
         (("ash", 8), ("oak", 3)), "Two matching payments of equal value are counted once."),
        ("ascending", sql.replace("DESC", "ASC"), probe.columns, (("oak", 6), ("ash", 8)),
         "Grouped results are sorted in the wrong direction.")],
        Input({"items.csv": "id,tag\n4,fir\n5,elm\n", "orders.csv": "id,amount\n4,2\n4,2\n5,3\n"}, sql,
              probe.columns, (("fir", 4), ("elm", 3)), (1,), (1,)))


def _order():
    files = {"lots.csv": "id,amount\n1,9\n2,20\n3,2\n4,9\n5,30\n"}
    sql = "SELECT id, amount FROM lots ORDER BY amount DESC LIMIT 3 OFFSET 1"
    probe = Input(files, sql, ("id", "amount"), ((2, 20), (1, 9), (4, 9)), (0, 1), (1,))
    return _case(1, "order", _ORDER, "Sort precedes offset and limit; equal sort keys may be returned in either order.", probe, [
        ("ascending", sql.replace("DESC", "ASC"), probe.columns, ((1, 9), (4, 9), (2, 20)), "The direction is reversed."),
        ("no-offset", sql.replace(" OFFSET 1", ""), probe.columns, ((5, 30), (2, 20), (1, 9)), "Offset is dropped.")],
        Input({"lots.csv": "id,amount\n9,40\n8,2\n7,15\n6,15\n5,30\n"}, sql, probe.columns,
              ((5, 30), (7, 15), (6, 15)), (0, 1), (1,)),
        alternative=sql.replace("amount DESC", "amount DESC, id DESC"))


def _json():
    files = {"pieces.json": '{"name":["oak","ash","elm"],"amount":[12,null,2]}'}
    sql = "SELECT name, amount FROM pieces"
    probe = Input(files, sql, ("name", "amount"), (("oak", 12), ("ash", "NULL"), ("elm", 2)), (1,))
    return _case(2, "json", _JSON, "Column-oriented JSON aligns fields by position and preserves null cells.", probe, [
        ("drop-null", sql + " WHERE amount IS NOT NULL", probe.columns, (("oak", "12"), ("elm", "2")), "A whole row is removed due to a single null."),
        ("fill-null", "SELECT name, COALESCE(amount, 0) AS amount FROM pieces", probe.columns,
         (("oak", "12"), ("ash", "0"), ("elm", "2")), "A missing value is replaced by a present zero.")],
        Input({"pieces.json": '{"name":["fir","elm"],"amount":[null,7]}'}, sql,
              probe.columns, (("fir", "NULL"), ("elm", 7)), (1,)))


def _null_text():
    files = {"pieces.json": '{"tag":["oak","ash","elm"],"value":["NULL",null,"word"]}'}
    sql = "SELECT tag FROM pieces WHERE value = 'NULL'"
    probe = Input(files, sql, ("tag",), (("oak",),))
    return _case(2, "null-text", _NULL_TEXT, "A present NULL string can be selected by equality without selecting an absent value.", probe, [
        ("null-as-text", "SELECT tag FROM pieces WHERE value = 'NULL' OR value IS NULL", probe.columns,
         (("oak",), ("ash",)), "Absent JSON null becomes equal to a present string."),
        ("text-as-null", "SELECT tag FROM pieces WHERE value IS NULL AND value = 'NULL'", probe.columns,
         (), "The present string is treated as absent and cannot match equality.")],
        Input({"pieces.json": '{"tag":["fir","elm","oak"],"value":[null,"NULL","text"]}'}, sql,
              probe.columns, (("elm",),)))


def _shards():
    files = {"parts/b.csv": "tag\nbirch\n", "parts/a.tsv": "tag\noak\nash\n", "parts/c.csv": "tag\nelm\n"}
    sql = "SELECT tag FROM lots LIMIT 2"
    probe = Input(files, sql, ("tag",), (("oak",), ("ash",)), ordered=(0,), sharded=("lots=parts/*",))
    return _case(3, "shards", _SHARDS, "Shard concatenation follows lexicographic paths across mixed formats.", probe, [
        ("reversed-paths", sql.replace("LIMIT", "ORDER BY rowid DESC LIMIT"), probe.columns,
         (("elm",), ("birch",)), "Last shard is placed before the first."),
        ("skip-first", sql + " OFFSET 1", probe.columns, (("ash",), ("birch",)), "The first row of the earliest shard disappears.")],
        Input({"bits/2.csv": "tag\nash\n", "bits/1.csv": "tag\nfir\nelm\n"}, sql, probe.columns,
              (("fir",), ("elm",)), ordered=(0,), sharded=("lots=bits/*",)))


def _window():
    files = {"lots.json": '{"tag":["oak","elm","ash","fir"],"amount":[null,12,12,3]}'}
    sql = "SELECT tag, RANK() OVER (ORDER BY amount DESC) AS position FROM lots ORDER BY position"
    sqlite_sql = sql.replace("amount DESC", "amount DESC NULLS LAST")
    probe = Input(files, sql, ("tag", "position"), (("elm", 1), ("ash", 1), ("fir", 3), ("oak", 4)), (1,), (1,))
    transfer_sql = sql.replace("DESC", "ASC")
    return _case(4, "window-null-order", _WINDOW, "Window ranking sorts nulls last and assigns tied values a shared rank.", probe, [
        ("null-first", sqlite_sql.replace("NULLS LAST", "NULLS FIRST"), probe.columns,
         (("oak", 1), ("elm", 2), ("ash", 2), ("fir", 4)), "Null sorts before numeric values."),
        ("dense-rank", sqlite_sql.replace("RANK()", "DENSE_RANK()"), probe.columns,
         (("elm", 1), ("ash", 1), ("fir", 2), ("oak", 3)), "The ties no longer cause a gap in RANK.")],
        Input({"lots.tsv": "tag\tamount\nfir\t5\nash\t\noak\t1\nelm\t5\n"}, transfer_sql,
              probe.columns, (("oak", 1), ("fir", 2), ("elm", 2), ("ash", 4)), (1,), (1,)),
        sql=sqlite_sql, alternative=sqlite_sql.replace("ORDER BY position", "ORDER BY position, tag ASC"),
        transfer_sql=transfer_sql.replace("amount ASC", "amount ASC NULLS LAST"))


def _cte():
    files = {"lots.csv": "kind,amount\noak,12\noak,1\nash,3\n"}
    sql = "WITH totals AS (SELECT kind, SUM(amount) AS total FROM lots GROUP BY kind) SELECT kind, total FROM totals WHERE total > 5"
    probe = Input(files, sql, ("kind", "total"), (("oak", 13),), (1,))
    return _case(5, "cte", _CTE, "A named aggregate result is available to the outer query.", probe, [
        ("early-filter", sql.replace("FROM lots GROUP", "FROM lots WHERE amount > 5 GROUP"), probe.columns,
         (("oak", 12),), "Filtering before aggregation changes the total."),
        ("outer-filter-ignored", sql.split(" WHERE")[0], probe.columns, (("oak", 13), ("ash", 3)), "Outer selection is omitted.")],
        Input({"lots.csv": "kind,amount\nfir,4\nfir,5\nash,2\n"}, sql, probe.columns, (("fir", 9),), (1,)))


def _filter():
    files = {"lots.csv": "tag,amount\noak,12\noak,2\nash,7\n"}
    sql = "SELECT SUM(amount) FILTER (WHERE tag = 'oak') AS total FROM lots"
    probe = Input(files, sql, ("total",), ((14,),), (0,))
    return _case(5, "filtered-aggregate", _FILTER, "FILTER selects exactly the input rows of the aggregate.", probe, [
        ("all", "SELECT SUM(amount) AS total FROM lots", probe.columns, ((21,),), "Nonmatching rows contribute to SUM."),
        ("max-only", sql.replace("SUM(amount)", "MAX(amount)"), probe.columns, ((12,),), "Only the maximum of the two present matching amounts contributes.")],
        Input({"lots.csv": "tag,amount\noak,3\nash,90\noak,4\n"}, sql, probe.columns, ((7,),), (0,)))


def _exists():
    files = {"items.csv": "id,tag\n1,oak\n2,ash\n3,elm\n", "orders.csv": "id,code\n1,A\n1,B\n3,C\n"}
    sql = "SELECT i.tag FROM items AS i WHERE EXISTS (SELECT 1 FROM orders AS o WHERE o.id = i.id)"
    probe = Input(files, sql, ("tag",), (("oak",), ("elm",)))
    return _case(5, "correlated-exists", _EXISTS, "Correlated EXISTS depends on the outer row and does not multiply it by match count.", probe, [
        ("uncorrelated", sql.replace(" WHERE o.id = i.id", ""), probe.columns, (("oak",), ("ash",), ("elm",)), "Any order makes EXISTS true for every outer row."),
        ("multiply", "SELECT i.tag FROM items AS i INNER JOIN orders AS o ON i.id = o.id", probe.columns,
         (("oak",), ("oak",), ("elm",)), "Using a join multiplies a row with two matches.")],
        Input({"items.csv": "id,tag\n5,elm\n6,ash\n", "orders.csv": "id,code\n5,A\n5,B\n"}, sql,
              probe.columns, (("elm",),)))


def _roots():
    files = {"tree.json": '{"id":[1,2,3,4,5],"parent":[null,1,2,null,4]}'}
    sql = "SELECT id FROM tree WHERE parent IS NULL"
    probe = Input(files, sql, ("id",), ((1,), (4,)), (0,))
    return _case(5, "tree-roots", _ROOTS, "The anchor predicate identifies both roots before traversal.", probe, [
        ("one-root", sql + " LIMIT 1", probe.columns, ((1,),), "The second root is omitted."),
        ("all-nodes", "SELECT id FROM tree", probe.columns, ((1,), (2,), (3,), (4,), (5,)),
         "Nodes with parents are incorrectly selected as roots.")],
        Input({"tree.json": '{"id":[7,8,9],"parent":[null,7,null]}'}, sql,
              probe.columns, ((7,), (9,)), (0,)))


def _recursive():
    files = {"tree.json": '{"id":[1,2,3,4,5],"parent":[null,1,2,null,4]}'}
    sql = ("WITH RECURSIVE branch AS (SELECT id, 0 AS depth FROM tree WHERE parent IS NULL "
           "UNION ALL SELECT t.id, b.depth + 1 FROM tree AS t INNER JOIN branch AS b ON t.parent = b.id) "
           "SELECT id, depth FROM branch ORDER BY id")
    probe = Input(files, sql, ("id", "depth"), ((1, 0), (2, 1), (3, 2), (4, 0), (5, 1)), (0, 1), (0,))
    return _case(5, "recursive-tree", _RECURSIVE, "Recursive traversal includes both roots and their descendants at the correct depths.", probe, [
        ("one-root", sql.replace("parent IS NULL", "parent IS NULL AND id = 1"), probe.columns,
         ((1, 0), (2, 1), (3, 2)), "Only one of the two roots is visited."),
        ("one-level", sql.replace("ON t.parent = b.id", "ON t.parent = b.id WHERE b.depth < 1"), probe.columns,
         ((1, 0), (2, 1), (4, 0), (5, 1)), "Recursion stops before grandchildren.")],
        Input({"tree.json": '{"id":[7,8,9],"parent":[null,7,8]}'}, sql, probe.columns,
              ((7, 0), (8, 1), (9, 2)), (0, 1), (0,)))


def propose(checkpoint, requirements):
    """Use only explicitly published requirements applicable to this checkpoint."""
    result = []
    for build in (_projection, _predicate, _join, _aggregate, _join_aggregate, _order, _json, _null_text,
                  _shards, _window, _cte, _filter, _exists, _roots, _recursive):
        proposal = build()
        witness = proposal["witness"]
        if proposal["origin_stage"] <= checkpoint and any(witness["requirement"] in spec for spec in requirements):
            result.append(proposal)
        elif build is _null_text and checkpoint >= 2:
            result.append({"check": witness["id"], "status": "hypothesis",
                           "reason": "The public history does not explicitly distinguish the JSON null value from the text NULL."})
    return result or "No applicable published SQL operations in this checkpoint."


def propose_next(checkpoint, requirements):
    """Register additional checks independently of the original G6 portfolio."""
    import gate_sql_next

    return gate_sql_next.propose(checkpoint, requirements)
