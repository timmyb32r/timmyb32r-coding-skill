"""Independent order and equivalent SQL interfaces for the third experiment."""

import json

from gate_sql_next import Query, _fixture, _table


_ORDER = "[ORDER BY order_item [, order_item ...]]"
_STDOUT = "The output should be printed to STDOUT as a markdown table."
_JSON = "JSON(`.json`)/JSONL(`.jsonl`)"
_NULLS_LAST = "For ascending ORDER BY, sort null values after non-null values, including for JSON input."
_MEMBERSHIP = "Support IN with an explicit list of values, and allow several supported JOIN clauses in a single SELECT."
_PREDICATE = "Operators: `AND`, `OR`, `NOT`."
_JOIN = "[{INNER|LEFT|RIGHT|FULL} JOIN table_ref [AS alias] ON equality_predicate]"


_CLIENT = '''
import csv
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import tempfile


def normalize(records):
    if not records:
        return {"missing": "table"}
    columns, *rows = [list(row) for row in records]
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
    return {"columns": columns, "rows": rows if ORDERED else sorted(rows)}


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
            return records
    return []


with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    data = root / "data"
    data.mkdir()
    for filename, contents in FILES.items():
        (data / filename).write_text(contents, encoding="utf-8")
    arguments = ["--data", str(data), "--sql", QUERY]
    if CHANNEL == "file":
        output = root / "result.csv"
        arguments.extend(["--out", str(output)])
    result = run_cli(*arguments, expected_returncode=0)
    expected = normalize(ROWS)
    if CHANNEL == "stdout":
        observed = normalize(markdown(result.stdout))
    elif not output.is_file():
        observed = {"missing": "table"}
    else:
        try:
            with output.open(encoding="utf-8", newline="") as stream:
                observed = normalize(list(csv.reader(stream, strict=True)))
        except (UnicodeError, csv.Error) as error:
            observed = {"invalid CSV": str(error)}
    check(observed == expected, expected, observed, label=LABEL)
'''


def _witness(name, quote, description, probe, channel):
    settings = {"FILES": probe.files, "QUERY": probe.sql, "ROWS": probe.rows,
                "NUMERIC": probe.numeric, "ORDERED": probe.ordered, "DEFINED_INDEX": probe.defined_index,
                "CHANNEL": channel, "LABEL": name}
    code = "\n".join(f"{key} = {value!r}" for key, value in settings.items()) + "\n" + _CLIENT
    return {"id": "sql-third-" + name, "requirement": quote, "description": description, "code": code}


def _case(component, stage, name, quote, description, probe, transfer, channel, mutations, *,
          clean_sql=None, alternate_sql=None, transfer_sql=None):
    name += "-" + channel
    clean = {probe.sql: clean_sql} if clean_sql else {}
    alternate = {probe.sql: alternate_sql} if alternate_sql else clean
    transfer_replacements = {transfer.sql: transfer_sql} if transfer_sql else {}
    return {
        "improvement": component, "origin_stage": stage,
        "witness": _witness(name, quote, description, probe, channel),
        "required_labels": [name], "public_input": {**probe.public(), "channel": channel},
        "calibration": {
            "reference": _fixture(clean), "alternative": _fixture(alternate, alternative=True),
            "mutations": [
                {"id": mutation_id, "files": _fixture({probe.sql: sql}), "explanation": explanation,
                 "fact": {"phase": "semantic", "label": name, "complete": True,
                          "expected": _table(probe, probe.rows), "observed": _table(probe, rows)}}
                for mutation_id, sql, rows, explanation in mutations
            ],
            "transfer": {"files": _fixture(transfer_replacements),
                         "witness": _witness(name + "-transfer", quote, description, transfer, channel),
                         "required_labels": [name + "-transfer"],
                         "explanation": "Separate records and values preserve the same stated property."},
        },
    }


def _ordinary_order(channel, numeric, descending):
    key_kind = "number" if numeric else "text"
    direction = "DESC" if descending else "ASC"
    opposite = "ASC" if descending else "DESC"
    name = f"order-{key_kind}-{direction.lower()}"
    columns = ("tag", "sortkey")
    keys = (10, 2, 19, -3) if numeric else ("pear", "apple", "zebra", "lime")
    transfer_keys = (28, 4, -7, 13) if numeric else ("maple", "birch", "willow", "elm")
    records = list(zip(("fir", "ash", "oak", "elm"), keys))
    transfer_records = list(zip(("cedar", "birch", "maple", "pine"), transfer_keys))
    query = f"SELECT tag, sortkey FROM lots ORDER BY sortkey {direction}"

    def make(records):
        csv_rows = "tag,sortkey\n" + "".join(f"{tag},{key}\n" for tag, key in records)
        rows = (columns, *((tag, str(key)) for tag, key in sorted(
            records, key=lambda row: row[1], reverse=descending)))
        return Query({"lots.csv": csv_rows}, query, rows, ordered=True, numeric=(1,) if numeric else ())

    probe = make(records)
    transfer = make(transfer_records)
    unsorted = (columns, *((tag, str(key)) for tag, key in records))
    wrong_direction = (columns, *reversed(probe.rows[1:]))
    if numeric:
        by_text = (columns, *((tag, str(key)) for tag, key in sorted(
            records, key=lambda row: str(row[1]), reverse=descending)))
        second = ("lexicographic", query.replace("BY sortkey", "BY CAST(sortkey AS TEXT)"), by_text,
                  "Sort numeric keys as strings; 10 and 2 have different relative positions.")
    else:
        second = ("unsorted", "SELECT tag, sortkey FROM lots", unsorted,
                  "Return the original row sequence without applying the requested ordering.")
    return _case("I1.sql-order", 1, name, _ORDER,
                 f"Sort distinct {key_kind} keys in {direction} order in the {channel} result.",
                 probe, transfer, channel, [
                     ("opposite-direction", query.replace(direction, opposite), wrong_direction,
                      "Sort in the direction opposite to the requested one."), second])


def _json_order(channel, strict):
    name = "order-null-last" if strict else "order-defined"
    quote = _NULLS_LAST if strict else _ORDER
    query = "SELECT tag, amount FROM lots ORDER BY amount ASC"
    columns = ("tag", "amount")
    rows = (columns, ("elm", "2"), ("oak", "10"), ("ash", "NULL"), ("fir", "NULL"))
    # Use one missing row for strict placement: its position is promised, but
    # the relative order of equal keys is not.
    if strict:
        rows = rows[:-1]
    input_rows = [rows[2], rows[3], rows[1], *rows[4:]]
    records = [{"tag": tag, "amount": None if amount == "NULL" else int(amount)} for tag, amount in input_rows]
    defined_index = None if strict else 1
    probe = Query({"lots.json": json.dumps(records)}, query, rows, ordered=True,
                  defined_index=defined_index, numeric=(1,))
    transfer_rows = (columns, ("birch", "4"), ("maple", "21"), ("cedar", "NULL"))
    transfer = Query({"lots.json": json.dumps({"tag": ["cedar", "maple", "birch"], "amount": [None, 21, 4]})},
                     query, transfer_rows, ordered=True, defined_index=defined_index, numeric=(1,))
    desc = ("wrong-defined-direction", query.replace("ASC", "DESC") + " NULLS LAST",
            (columns, rows[2], rows[1], *rows[3:]), "The order of the present numeric values is reversed.")
    if strict:
        return _case("I1.sql-order", 2, name, quote, "Put the missing key after the present ascending keys.",
                     probe, transfer, channel, [
                         ("null-first", query, (columns, rows[3], rows[1], rows[2]),
                          "The absent numeric value precedes the present values."), desc],
                     clean_sql=query + " NULLS LAST", transfer_sql=query + " NULLS LAST")
    return _case("I1.sql-order", 2, name, quote,
                 "Preserve all rows and sort the present numeric keys independently of null placement.",
                 probe, transfer, channel, [
                     desc, ("drop-null", query.replace("ORDER BY", "WHERE amount IS NOT NULL ORDER BY"),
                            rows[:3], "Absent numeric keys cause their records to disappear.")],
                 alternate_sql=query + " NULLS LAST")


def _membership(use_in):
    name = "membership-in" if use_in else "membership-or"
    columns = ("label",)
    records = (("ash", 2), ("oak", 7), ("elm", 13), ("ash", 2), ("pear", 14))
    transfer_records = (("cedar", 3), ("maple", 9), ("birch", 21), ("fir", 4), ("fir", 4))

    def make(records, members):
        first, second = members
        in_query = f"SELECT label FROM goods WHERE code IN ({first}, {second})"
        or_query = f"SELECT label FROM goods WHERE code = {first} OR code = {second}"
        query, peer = (in_query, or_query) if use_in else (or_query, in_query)
        data = "label,code\n" + "".join(f"{label},{code}\n" for label, code in records)
        expected = (columns, *((label,) for label, code in records if code in members))
        return Query({"goods.csv": data}, query, expected, equivalent=peer)

    probe = make(records, (2, 13))
    transfer = make(transfer_records, (4, 21))
    form = "IN" if use_in else "OR"
    return _case("I5.interfaces", 1, name, _MEMBERSHIP,
                 f"Compare the {form} predicate against the multiset promised by both equivalent predicates.",
                 probe, transfer, "file", [
                     ("first-value", "SELECT label FROM goods WHERE code = 2",
                      (columns, ("ash",), ("ash",)), "Only the first allowed value is accepted."),
                     ("range", "SELECT label FROM goods WHERE code >= 2 AND code <= 13",
                      (*probe.rows, ("oak",)), "An interior non-member is selected by a range.")])


def _join_chain(reversed_chain):
    forward = ("SELECT p.label, c.region FROM products AS p INNER JOIN sales AS s ON p.id = s.product "
               "INNER JOIN clients AS c ON s.client = c.id")
    backward = ("SELECT p.label, c.region FROM clients AS c INNER JOIN sales AS s ON c.id = s.client "
                "INNER JOIN products AS p ON s.product = p.id")
    query, peer = (backward, forward) if reversed_chain else (forward, backward)
    name = "chain-clients-first" if reversed_chain else "chain-products-first"
    columns = ("label", "region")

    def make(products, sales, clients):
        def csv_content(header, records):
            return header + "\n" + "".join(f"{first},{second}\n" for first, second in records)

        files = {"products.csv": csv_content("id,label", products), "sales.csv": csv_content("product,client", sales),
                 "clients.csv": csv_content("id,region", clients)}
        rows = (columns, *((label, region) for product_id, label in products for sale_product, sale_client in sales
                           for client_id, region in clients if product_id == sale_product and sale_client == client_id))
        return Query(files, query, rows, equivalent=peer)

    probe = make(((3, "oak"), (7, "ash"), (9, "elm")), ((3, 5), (3, 5), (7, 8), (9, 6), (11, 8)),
                 ((5, "east"), (8, "west")))
    transfer = make(((4, "fir"), (5, "maple")), ((4, 17), (5, 17), (5, 17), (4, 18)), ((17, "south"),))
    last_table = "products" if reversed_chain else "clients"
    unmatched = ("NULL", "west") if reversed_chain else ("elm", "NULL")
    return _case("I5.interfaces", 1, name, _MEMBERSHIP,
                 f"The chain starting at {'clients' if reversed_chain else 'products'} preserves the expected partners and multiplicity.",
                 probe, transfer, "file", [
                     ("keep-unmatched", query.replace("INNER JOIN " + last_table, "LEFT JOIN " + last_table),
                      (*probe.rows, unmatched), "The last join retains an unmatched row."),
                     ("distinct", query.replace("SELECT", "SELECT DISTINCT", 1),
                      (columns, ("oak", "east"), ("ash", "west")), "Repeated matching sales are collapsed.")])


def propose(checkpoint, requirements):
    """Generate independent comparison obligations from the active public contract."""
    def has(quote):
        return any(quote in spec for spec in requirements)

    if checkpoint < 1:
        return []
    proposals = []
    if has(_ORDER):
        channels = ("file", "stdout") if has(_STDOUT) else ("file",)
        for channel in channels:
            for numeric in (False, True):
                for descending in (False, True):
                    proposals.append(_ordinary_order(channel, numeric, descending))
            if checkpoint >= 2 and has(_JSON):
                proposals.append(_json_order(channel, strict=False))
                if has(_NULLS_LAST):
                    proposals.append(_json_order(channel, strict=True))
    if has(_MEMBERSHIP):
        if has(_PREDICATE):
            proposals.extend(_membership(use_in) for use_in in (True, False))
        if has(_JOIN):
            proposals.extend(_join_chain(reversed_chain) for reversed_chain in (False, True))
    return proposals
