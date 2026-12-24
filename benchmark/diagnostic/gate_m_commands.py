"""Bind versioned public command obligations to clients for normal calibration."""

import copy

import gate_j_baseline as baseline
import gate_l_commands
import gate_portfolio


_INFER = "infer schema from union of all input headers"
_SCHEMA = "JSON file with exact output schema and column order"
_GZIP = "`--compression=none` forces no decompression; `--compression=gzip` forces gzip"
_PARTITION = "Rows for each unique combination of partition column values go into separate directory"
_JSON = "For `json` type: accept any JSON value without casting; normalize only"
_INVOCATION_LABEL = "m0-bound-invocation"
_INVOCATION_CHECK = r'''
import re

def verify_invocation():
    expected = %r
    label = %r
    observed = []
    matched = False

    def tracked_cli(*argv, **options):
        nonlocal matched
        outcome = run_cli(*argv, **options)
        invocation = list(argv)
        if (root := options.get("fixture_root")) is not None:
            path = re.compile(r"(?<![\w./-])" + re.escape(str(root)) + r"(?![\w.-])")
            invocation = [path.sub("${workdir}", argument) for argument in invocation]
        actual = {"argv": invocation, "returncode": outcome.returncode}
        observed.append(actual)
        if not matched and actual == expected:
            matched = True
            check(True, expected, actual, label=label, phase="execution")
        return outcome

    exec(compile(%r, "<registered-command-client>", "exec"),
         {"__name__": "__main__", "run_cli": tracked_cli, "check": check})
    if not matched:
        check(False, expected, observed, label=label, phase="execution")

verify_invocation()
'''

_INFER_ARGS = ["--output", "merged.csv", "--key", "id", "data/*.csv"]
_SCHEMA_ARGS = ["--output", "-", "--key", "ts,id", "--desc", "--schema", "schema.json", "--on-type-error", "coerce-null",
                "--memory-limit-mb", "128", "inputs/*.csv"]
_GZIP_ARGS = ["--output", "-", "--key", "created_at,id", "--desc", "--schema", "schema.json", "--input-format", "tsv",
              "--compression", "gzip", "data/*.tsv.gz"]
_PARTITION_ARGS = ["--output", "out/", "--key", "ts,id", "--partition-by", "country,dt", "--max-bytes-per-file", "52428800",
                   "inputs/*.csv"]
_PARTITION_GZIP_ARGS = ["--output", "out/", "--key", "created_at,id", "--desc", "--partition-by", "account_id", "inputs/*.tsv.gz"]
_JSON_ARGS = ["--output", "merged.csv", "--key", "id", "--schema", "schema_with_json.json", "data/*.tsv"]

_CLIENT = '''
import csv
import gzip
import io
import json
from pathlib import Path
import tempfile


def parse(stream):
    return list(csv.reader(stream, strict=True))


with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary).resolve()
    for name, contents in REQUEST["files"].items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".gz"):
            with gzip.open(path, "wt", encoding="utf-8", newline="") as stream:
                stream.write(contents)
        else:
            path.write_text(contents, encoding="utf-8")
    if REQUEST.get("schema"):
        (root / REQUEST["schema_name"]).write_text(json.dumps({"columns": REQUEST["schema"]}), encoding="utf-8")
    argv = [arg.replace("${workdir}", str(root)) for arg in REQUEST["argv"]]
    result = run_cli(*argv, expected_returncode=0, report_invocation=True, fixture_root=root)
    observed = None
    try:
        output = REQUEST["output"]
        if output == "-":
            observed = parse(io.StringIO(result.stdout, newline=""))
        elif output == "out/":
            directory = root / output
            observed = {}
            for path in sorted(directory.rglob("*.csv")):
                with path.open(encoding="utf-8", newline="") as stream:
                    observed[path.relative_to(directory).as_posix()] = parse(stream)
        else:
            with (root / output).open(encoding="utf-8", newline="") as stream:
                observed = parse(stream)
            if REQUEST.get("json_cell") and observed and observed[0] == ["id", "payload"]:
                for row in observed[1:]:
                    if len(row) == 2:
                        row[1] = json.loads(row[1]) if row[1] else None
    except (OSError, ValueError, UnicodeError, csv.Error):
        observed = None
    check(json.dumps(observed, sort_keys=True) == json.dumps(EXPECTED, sort_keys=True),
          EXPECTED, observed, label=LABEL)
'''

_FIXTURE = '''
import argparse
import csv
import gzip
import json
from pathlib import Path
import sys
from urllib.parse import quote


def read(path):
    compressed = path.suffix == ".gz"
    suffix = Path(path.stem).suffix if compressed else path.suffix
    opener = gzip.open if compressed else open
    with opener(path, "rt", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\\t" if suffix == ".tsv" else ",",
                                   quoting=csv.QUOTE_NONE if suffix == ".tsv" else csv.QUOTE_MINIMAL))


def cast(raw, kind):
    if raw in (None, ""):
        return None
    try:
        if kind == "int":
            return int(raw)
        if kind == "json":
            return json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":"))
        return raw
    except ValueError:
        return None


parser = argparse.ArgumentParser()
parser.add_argument("--key", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--schema", type=Path)
parser.add_argument("--desc", action="store_true")
parser.add_argument("--on-type-error")
parser.add_argument("--memory-limit-mb")
parser.add_argument("--input-format")
parser.add_argument("--compression")
parser.add_argument("--partition-by")
parser.add_argument("--max-bytes-per-file")
parser.add_argument("inputs", nargs="+", type=Path)
args = parser.parse_args()
inputs = args.inputs[:1] if DEFECT == "first-file-only" else args.inputs
records = [row for path in inputs for row in read(path)]
if args.schema:
    columns = json.loads(args.schema.read_text())["columns"]
else:
    columns = []
    for name in sorted({key for row in records for key in row}):
        observed = [row.get(name) for row in records if row.get(name) not in (None, "")]
        kind = "int" if observed and all(value.isdigit() for value in observed) else "string"
        columns.append({"name": name, "type": kind})
header = [column["name"] for column in columns]
rows = [{column["name"]: cast(row.get(column["name"]), column["type"]) for column in columns} for row in records]
keys = args.key.split(",")

def key(row, name):
    return row[name] is not None, row[name]

reverse = not args.desc if DEFECT == "opposite-sort" else args.desc
if ALTERNATIVE:
    for name in reversed(keys):
        rows.sort(key=lambda row: key(row, name), reverse=reverse)
else:
    rows.sort(key=lambda row: tuple(key(row, name) for name in keys), reverse=reverse)

def write(stream, table):
    writer = csv.writer(stream, lineterminator="\\n", quoting=csv.QUOTE_ALL if ALTERNATIVE else csv.QUOTE_MINIMAL)
    writer.writerow(header)
    writer.writerows([[row[name] for name in header] for row in table])

if args.partition_by:
    groups = {}
    fields = args.partition_by.split(",")
    for row in rows:
        partition = "/".join(name + "=" + (quote(str(row[name]), safe="") if row[name] is not None else "_null") for name in fields)
        groups.setdefault(partition, []).append(row)
    for partition, table in groups.items():
        directory = Path(args.output) / partition
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "part-00000.csv").open("w", encoding="utf-8", newline="") as stream:
            write(stream, table)
elif args.output == "-":
    write(sys.stdout, rows)
else:
    with open(args.output, "w", encoding="utf-8", newline="") as stream:
        write(stream, rows)
'''


def _replacement_argv(argv, names):
    replaced = []
    for index, arg in enumerate(argv):
        if "*" in arg:
            replaced.extend("${workdir}/" + name for name in names)
        elif index > 0 and argv[index - 1] in ("--schema", "--output") and arg != "-":
            replaced.append("${workdir}/" + arg)
        else:
            replaced.append(arg)
    return replaced


def _example(argv, variant, transfer):
    labels = ("cedar", "birch", "larch") if transfer else ("north", "east", "west")
    a, b, c = labels
    names = ("data/a.csv", "data/b.csv")
    schema = None
    if variant == "infer":
        files = {names[0]: f"id,tag\n17,{a}\n3,{b}\n", names[1]: f"tag,id\n{c},9\n"}
        expected = [["id", "tag"], ["3", b], ["9", c], ["17", a]]
    elif variant == "schema":
        names = ("inputs/a.csv", "inputs/b.csv")
        files = {names[0]: f"id,ts,tag,amount\n8,9,{a},bad\n3,9,{b},16\n", names[1]: f"id,ts,tag,amount\n5,12,{c},7\n"}
        schema = [("tag", "string"), ("ts", "int"), ("id", "int"), ("amount", "int")]
        expected = [["tag", "ts", "id", "amount"], [c, "12", "5", "7"], [a, "9", "8", ""], [b, "9", "3", "16"]]
    elif variant == "gzip":
        names = ("data/a.tsv.gz", "data/b.tsv.gz")
        files = {names[0]: f"id\tcreated_at\ttag\n8\t2026-02-01\t{a}\n3\t2026-02-01\t{b}\n",
                 names[1]: f"id\tcreated_at\ttag\n5\t2026-03-01\t{c}\n"}
        schema = [("tag", "string"), ("created_at", "date"), ("id", "int")]
        expected = [["tag", "created_at", "id"], [c, "2026-03-01", "5"], [a, "2026-02-01", "8"], [b, "2026-02-01", "3"]]
    elif variant == "partition":
        names = ("inputs/a.csv", "inputs/b.csv")
        files = {names[0]: f"country,dt,ts,id,tag\nCA,2026-02-01,14,9,{a}\nSE,2026-03-01,7,5,{c}\n",
                 names[1]: f"country,dt,ts,id,tag\nCA,2026-02-01,3,8,{b}\n"}
        header = ["country", "dt", "id", "tag", "ts"]
        expected = {"country=CA/dt=2026-02-01/part-00000.csv": [header, ["CA", "2026-02-01", "8", b, "3"], ["CA", "2026-02-01", "9", a, "14"]],
                    "country=SE/dt=2026-03-01/part-00000.csv": [header, ["SE", "2026-03-01", "5", c, "7"]]}
    elif variant == "partition-gzip":
        names = ("inputs/a.tsv.gz", "inputs/b.tsv.gz")
        files = {names[0]: f"account_id\tcreated_at\tid\ttag\nwest\t2026-01-01\t9\t{a}\neast\t2026-03-01\t5\t{c}\n",
                 names[1]: f"account_id\tcreated_at\tid\ttag\nwest\t2026-02-01\t8\t{b}\n"}
        header = ["account_id", "created_at", "id", "tag"]
        expected = {"account_id=west/part-00000.csv": [header, ["west", "2026-02-01", "8", b], ["west", "2026-01-01", "9", a]],
                    "account_id=east/part-00000.csv": [header, ["east", "2026-03-01", "5", c]]}
    else:
        names = ("data/a.tsv", "data/b.tsv")
        files = {names[0]: f'id\tpayload\n17\t{{"tag":"{a}","enabled":false}}\n3\t["{b}",0]\n',
                 names[1]: f'id\tpayload\n9\t"{c}"\n'}
        schema = [("id", "int"), ("payload", "json")]
        expected = [["id", "payload"], ["3", [b, 0]], ["9", c], ["17", {"tag": a, "enabled": False}]]
    request = {"files": files, "argv": _replacement_argv(argv, names), "output": argv[1], "json_cell": variant == "json"}
    if schema:
        schema_name = argv[argv.index("--schema") + 1]
        request.update(schema_name=schema_name, schema=[{"name": name, "type": kind} for name, kind in schema])
    return request, expected


def _deviations(variant, request, expected):
    if isinstance(expected, dict):
        opposite = {path: [table[0], *reversed(table[1:])] for path, table in expected.items()}
        missing = copy.deepcopy(expected)
        path = next(path for path, table in missing.items() if len(table) == 3)
        del missing[path][1]
    else:
        opposite = [expected[0], *reversed(expected[1:])]
        missing_index = 2 if variant in ("infer", "json") else 1
        missing = [row for index, row in enumerate(expected) if index != missing_index]
    return [("first-file-only", missing, "The later glob match is omitted from the merged output."),
            ("opposite-sort", opposite, "The documented key order is reversed.")]


def _replacement(command, requirements):
    for variant, argv, quote in (("infer", _INFER_ARGS, _INFER), ("schema", _SCHEMA_ARGS, _SCHEMA),
                                 ("gzip", _GZIP_ARGS, _GZIP), ("partition", _PARTITION_ARGS, _PARTITION),
                                 ("partition-gzip", _PARTITION_GZIP_ARGS, _PARTITION), ("json", _JSON_ARGS, _JSON)):
        if command["argv"] != argv or not any(quote in text for text in requirements):
            continue
        proposal = baseline._case("m0-merger-" + variant, quote, "Execute the documented merger invocation and inspect every output row.",
                                  _CLIENT, _FIXTURE, lambda transfer: _example(argv, variant, transfer),
                                  lambda request, expected: _deviations(variant, request, expected))
        return proposal, proposal["public_input"]["argv"]
    return None


def _obligation(command):
    return tuple(command["argv"]), command["expect"], command["origin_stage"]


def _command_key(command):
    return command["origin"], *_obligation(command)


def _is_argv(value):
    return isinstance(value, list) and all(isinstance(part, str) for part in value)


def _registered_clients(registrations, unresolved):
    fields = {"argv", "origin", "expect", "origin_stage", "replacement_argv", "expected_returncode", "equivalence"}
    proposal_fields = {"improvement", "command_binding", "witness", "required_labels", "calibration",
                       "public_input", "check"}
    clients = {}
    for entry in registrations:
        if (not isinstance(entry, dict) or set(entry) - proposal_fields or entry.get("improvement") != "M0.commands"
                or not isinstance(entry.get("witness"), dict) or not entry["witness"].get("id")
                or not entry.get("required_labels") or not isinstance(entry.get("calibration"), dict)
                or not entry["calibration"]):
            raise ValueError("Invalid registered command client")
        binding = entry.get("command_binding")
        if (not isinstance(binding, dict) or set(binding) != fields
                or not _is_argv(binding["argv"]) or not _is_argv(binding["replacement_argv"])
                or binding["origin"] not in ("prior", "current")
                or type(binding["origin_stage"]) is not int or binding["origin_stage"] < 1
                or type(binding["expected_returncode"]) is not int
                or binding["expect"] is not None and (type(binding["expect"]) is not int
                    or binding["expected_returncode"] != binding["expect"])
                or not isinstance(binding["equivalence"], str) or not binding["equivalence"].strip()):
            raise ValueError("Invalid registered command binding")
        identity = _command_key(binding)
        if identity not in unresolved:
            raise ValueError("Command client does not match an unresolved registered obligation")
        if identity in clients:
            raise ValueError("Duplicate registered command client")
        public_input = entry.get("public_input", {"argv": binding["replacement_argv"]})
        if not isinstance(public_input, dict) or public_input.get("argv") != binding["replacement_argv"]:
            raise ValueError("Command client's public input differs from its replacement argv")
        clients[identity] = {**entry, "public_input": public_input, "pinned_command": True}
    return clients


def prepare(task_id, checkpoint, requirements, *, stages=None, registered=(), carried=()):
    preceding = gate_l_commands.prepare(task_id, checkpoint, requirements, stages=stages)
    pinned = _registered_clients(registered, {_command_key(row) for row in preceding["commands"]
                                             if row["status"] == "unresolved"})
    retained = {_obligation(entry["command_binding"]): entry for entry in carried if entry.get("pinned_command")}
    commands, proposals = [], []
    for command in preceding["commands"]:
        if command["status"] != "unresolved":
            continue
        proposal = pinned.get(_command_key(command))
        if proposal is None and command["origin"] == "prior":
            proposal = retained.get(_obligation(command))
        if proposal is not None:
            binding = proposal["command_binding"]
            command = {**command, "replacement_argv": binding["replacement_argv"],
                       "expected_returncode": binding["expected_returncode"], "equivalence": binding["equivalence"]}
        elif (task_id == "scb-file-merger" and command["expect"] in (None, 0)
              and (replacement := _replacement(command, requirements)) is not None):
            proposal, argv = replacement
            command = {**command, "replacement_argv": argv, "expected_returncode": 0,
                       "equivalence": "Preserve all documented flags and input formats; replace paths with local fixtures and expand the matching input glob in path order."}
        if proposal is not None:
            command.update(status="prepared", witness_id=proposal["witness"]["id"])
            del command["reason"]
            proposals.append({**proposal, "improvement": "M0.commands", "origin_stage": command["origin_stage"], "command_binding": command})
        commands.append(command)
    return {"commands": commands, "proposals": proposals}


def proposal_rows(preparation, requirements):
    rows = gate_portfolio.proposal_list(
        preparation["proposals"] or "No additional common command for this stage", "M0.commands", requirements)
    for entry in rows:
        if entry.get("pinned_command"):
            binding = entry["command_binding"]
            material = [_obligation(binding), binding["replacement_argv"], binding["expected_returncode"],
                        binding["equivalence"]]
            if _INVOCATION_LABEL in entry["required_labels"]:
                raise ValueError("Pinned command client uses a reserved comparison label")
            expected = {"argv": binding["replacement_argv"], "returncode": binding["expected_returncode"]}
            entry["witness"] = {**entry["witness"], "code": _INVOCATION_CHECK % (
                expected, _INVOCATION_LABEL, entry["witness"]["code"])}
            entry["required_labels"] = sorted([*entry["required_labels"], _INVOCATION_LABEL])
            entry["fingerprint"] = gate_portfolio.fingerprint([entry["fingerprint"], material])
    return rows


def propose(task_id, checkpoint, requirements):
    return prepare(task_id, checkpoint, requirements)["proposals"]
