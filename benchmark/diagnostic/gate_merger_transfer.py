"""Transfer order and data-preservation properties to the public CSV merger."""

import json
from dataclasses import dataclass


_STABLE = "Sort must be stable with respect to input appearance for equal keys"
_SCHEMA = "JSON file with exact output schema and column order"
_MIXED = "All rows from all inputs appear exactly once; no deduplication"


@dataclass(frozen=True)
class Input:
    files: dict
    schema: tuple
    key: str
    rows: tuple
    channel: str
    ordered: bool
    descending: bool = False
    null: str = ""

    def public(self):
        return {"files": self.files, "schema": list(self.schema), "key": self.key,
                "descending": self.descending, "channel": self.channel, "null": self.null,
                "ordered": self.ordered}


_CLIENT = '''
import csv
import io
import json
from pathlib import Path
import tempfile


def normalize(records):
    if not records:
        return {"missing": "CSV"}
    columns, *rows = [list(row) for row in records]
    return {"columns": columns, "rows": rows if ORDERED else sorted(rows)}


with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    files = []
    for name, contents in FILES.items():
        path = root / name
        path.write_text(contents, encoding="utf-8")
        files.append(str(path))
    schema = root / "schema.json"
    schema.write_text(json.dumps({"columns": [{"name": name, "type": kind} for name, kind in SCHEMA]}), encoding="utf-8")
    output = root / "result.csv"
    arguments = ["--schema", str(schema), "--key", KEY, "--output", "-" if CHANNEL == "stdout" else str(output),
                 "--csv-null-literal", NULL]
    if DESCENDING:
        arguments.append("--desc")
    result = run_cli(*arguments, *files, expected_returncode=0)
    expected = normalize(ROWS)
    observed = {"missing": "CSV"}
    try:
        if CHANNEL == "stdout":
            observed = normalize(list(csv.reader(io.StringIO(result.stdout, newline=""), strict=True)))
        elif output.is_file():
            with output.open(encoding="utf-8", newline="") as stream:
                observed = normalize(list(csv.reader(stream, strict=True)))
    except (UnicodeError, csv.Error) as error:
        observed = {"invalid CSV": str(error)}
    check(observed == expected, expected, observed, label=LABEL)
'''

# A bounded synthetic merger for these inputs, with an alternate stable sorting
# algorithm and output encoding. Mutations change one result property at a time.
_FIXTURE = '''
import argparse
import csv
import json
from pathlib import Path
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--schema", type=Path, required=True)
parser.add_argument("--key", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--desc", action="store_true")
parser.add_argument("--csv-null-literal", default="")
parser.add_argument("inputs", nargs="+", type=Path)
args = parser.parse_args()


def read(path):
    with path.open(encoding="utf-8", newline="") as stream:
        if path.suffix == ".jsonl":
            return [json.loads(line) for line in stream if line.strip()]
        return list(csv.DictReader(stream, delimiter="\\t" if path.suffix == ".tsv" else ","))


def cast(value, kind):
    if value is None or value == "":
        return None
    return int(value) if kind == "int" else str(value)


schema = json.loads(args.schema.read_text())["columns"]
columns = [column["name"] for column in schema]
records = [{column["name"]: cast(record.get(column["name"]), column["type"]) for column in schema}
           for path in args.inputs for record in read(path)]
keys = args.key.split(",")


def key_value(row, column):
    value = row[column]
    if DEFECT == "lexical-number" and isinstance(value, int):
        return str(value)
    if DEFECT == "numeric-string" and isinstance(value, str):
        return int(value)
    return value


if DEFECT == "reverse-ties":
    records.reverse()
if ALTERNATIVE:
    for column in reversed(keys):
        records.sort(key=lambda row: key_value(row, column), reverse=args.desc)
else:
    records.sort(key=lambda row: tuple(key_value(row, column) for column in keys), reverse=args.desc)
if DEFECT == "sorted-header":
    columns.sort()
null = "" if DEFECT == "empty-missing" else args.csv_null_literal
rows = [tuple(null if record[column] is None else str(record[column]) for column in columns) for record in records]
if DEFECT == "deduplicate":
    rows = list(dict.fromkeys(rows))


def write(stream):
    writer = csv.writer(stream, lineterminator="\\n", quoting=csv.QUOTE_ALL if ALTERNATIVE else csv.QUOTE_MINIMAL)
    writer.writerows([columns, *rows])


if args.output == "-":
    write(sys.stdout)
else:
    with Path(args.output).open("w", encoding="utf-8", newline="") as stream:
        write(stream)
'''


def _fixture(defect="", *, alternative=False):
    return {"main.py": f"DEFECT = {defect!r}\nALTERNATIVE = {alternative!r}\n" + _FIXTURE}


def _witness(name, quote, description, probe):
    settings = {"FILES": probe.files, "SCHEMA": probe.schema, "KEY": probe.key, "ROWS": probe.rows,
                "CHANNEL": probe.channel, "ORDERED": probe.ordered, "DESCENDING": probe.descending,
                "NULL": probe.null, "LABEL": name}
    code = "\n".join(f"{key} = {value!r}" for key, value in settings.items()) + "\n" + _CLIENT
    return {"id": "merger-transfer-" + name, "requirement": quote, "description": description, "code": code}


def _table(probe, records):
    columns, *rows = [list(row) for row in records]
    return {"columns": columns, "rows": rows if probe.ordered else sorted(rows)}


def _case(component, stage, name, quote, description, probe, transfer, mutations):
    witness = _witness(name, quote, description, probe)
    return {"improvement": component, "origin_stage": stage, "witness": witness,
            "required_labels": [name], "public_input": probe.public(),
            "calibration": {"reference": _fixture(), "alternative": _fixture(alternative=True),
                            "mutations": [
                                {"id": defect, "files": _fixture(defect), "explanation": explanation,
                                 "fact": {"phase": "semantic", "label": name, "complete": True,
                                          "expected": _table(probe, probe.rows), "observed": _table(probe, rows)}}
                                for defect, rows, explanation in mutations],
                            "transfer": {"files": _fixture(),
                                         "witness": _witness(name + "-transfer", quote, description, transfer),
                                         "required_labels": [name + "-transfer"],
                                         "explanation": "Separate records test the same publicly guaranteed property."}}}


def _order(channel, descending):
    header = ("tag", "score", "band")
    schema = (("tag", "string"), ("score", "int"), ("band", "string"))
    first = (("oak", "10", "2"), ("ash", "2", "2"), ("elm", "10", "10"), ("fir", "2", "2"))
    second = (("birch", "2", "10"), ("maple", "10", "2"), ("pine", "-3", "2"))
    transfer_first = (("larch", "21", "8"), ("cedar", "4", "8"), ("spruce", "21", "11"))
    transfer_second = (("alder", "4", "11"), ("beech", "4", "8"), ("plum", "21", "8"))

    def sort_key(row):
        return int(row[1]), row[2]

    def make(first, second):
        def contents(rows):
            return ",".join(header) + "\n" + "".join(",".join(row) + "\n" for row in rows)

        files = {"first.csv": contents(first), "second.csv": contents(second)}
        rows = (header, *sorted(first + second, key=sort_key, reverse=descending))
        return Input(files, schema, "score,band", rows, channel, ordered=True, descending=descending)

    probe = make(first, second)
    transfer = make(transfer_first, transfer_second)
    lexical = (header, *sorted(first + second, key=lambda row: (row[1], row[2]), reverse=descending))
    numeric_text = (header, *sorted(first + second, key=lambda row: (int(row[1]), int(row[2])), reverse=descending))
    reversed_ties = (header, *sorted(reversed(first + second), key=sort_key, reverse=descending))
    return _case("I1.sql-order", 1, "typed-stable-" + channel, _STABLE,
                 "Sort composite integer and string keys by their declared types, preserving input order on ties.",
                 probe, transfer, [
                     ("lexical-number", lexical, "String comparison of integer keys changes the relative ranks of 2 and 10."),
                     ("numeric-string", numeric_text, "Numeric comparison of declared strings changes the secondary key order."),
                     ("reverse-ties", reversed_ties, "Reversing the input disrupts the stable order of equal composite keys.")])


def _format(mixed):
    header = ("tag", "score", "note")
    schema = (("tag", "string"), ("score", "int"), ("note", "string"))
    null = "missing"
    if mixed:
        files = {"first.csv": "score,extra,tag\n8,junk,elm\n8,other,elm\n",
                 "second.tsv": "tag\tnote\tscore\nfir\tbright\t2\n",
                 "third.jsonl": '{"tag":"oak","score":5,"note":null}\n'}
        transfer_files = {"first.csv": "tag,score\ncedar,7\ncedar,7\n",
                          "second.tsv": "score\ttag\tnote\n1\tbirch\tdark\n",
                          "third.jsonl": '{"score":3,"tag":"maple","other":"ignored"}\n'}
        rows = (header, ("elm", "8", null), ("elm", "8", null), ("fir", "2", "bright"), ("oak", "5", null))
        transfer_rows = (header, ("cedar", "7", null), ("cedar", "7", null), ("birch", "1", "dark"), ("maple", "3", null))
        channel = "stdout"
    else:
        files = {"first.csv": "score,extra,tag\n9,junk,elm\n9,other,elm\n",
                 "second.csv": 'tag,note,score\nfir,"A, B",3\noak,quiet,6\n'}
        transfer_files = {"first.csv": "tag,score\ncedar,7\ncedar,7\n",
                          "second.csv": 'score,tag,note\n1,birch,"C, D"\n3,maple,warm\n'}
        rows = (header, ("elm", "9", null), ("elm", "9", null), ("fir", "3", "A, B"), ("oak", "6", "quiet"))
        transfer_rows = (header, ("cedar", "7", null), ("cedar", "7", null), ("birch", "1", "C, D"), ("maple", "3", "warm"))
        channel = "file"
    probe = Input(files, schema, "score", rows, channel, ordered=False, null=null)
    transfer = Input(transfer_files, schema, "score", transfer_rows, channel, ordered=False, null=null)
    wrong_header = tuple(sorted(header))
    permuted = (wrong_header, *(tuple(row[header.index(column)] for column in wrong_header) for row in rows[1:]))
    empty_missing = (header, *(tuple("" if value == null else value for value in row) for row in rows[1:]))
    return _case("I3.formats", 2 if mixed else 1, "schema-" + channel, _MIXED if mixed else _SCHEMA,
                 "Read the exact declared schema and all rows, with ignored extras and missing values rendered as requested.",
                 probe, transfer, [
                     ("sorted-header", permuted, "The declared order is replaced with alphabetical column order."),
                     ("deduplicate", (header, *dict.fromkeys(rows[1:])), "Identical output rows from separate input entries are collapsed."),
                     ("empty-missing", empty_missing, "The configured null literal is replaced with an empty string.")])


def propose(checkpoint, requirements):
    """Keep the ordering and schema obligations independently executable."""
    def has(quote):
        return any(quote in spec for spec in requirements)

    proposals = []
    if checkpoint >= 1 and has(_STABLE):
        proposals.extend((_order("file", False), _order("stdout", True)))
    if checkpoint >= 1 and has(_SCHEMA):
        proposals.append(_format(mixed=False))
    if checkpoint >= 2 and has(_MIXED) and has(_SCHEMA):
        proposals.append(_format(mixed=True))
    return proposals
