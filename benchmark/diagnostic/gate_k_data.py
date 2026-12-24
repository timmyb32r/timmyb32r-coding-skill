"""Boundary, multiplicity and value-preservation witnesses from public contracts."""

import csv
import io


_WINDOW = "This bound is INCLUSIVE. If an event should trigger at exactly `now`+`duration`, it will trigger."
_DUPLICATES = "All rows from all inputs appear exactly once; no deduplication"
_KEEP_STRING = "`keep-string`: emit original text as string"
_LOOSE_NUMERIC = "`loose`: prefer numeric/temporal types if all non-null observed values parse"
_GROUP_TYPES = "Each JSON type is distinct: the number `1` and boolean `true` are separate group keys"

_BACKUP_CLIENT = '''
import json
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    mount = root / "mount"
    mount.mkdir()
    (mount / "document.txt").write_text("hello", encoding="utf-8")
    schedule = root / "schedule.yaml"
    schedule.write_text(json.dumps(REQUEST["schedule"]), encoding="utf-8")
    result = run_cli("--mount", str(mount), "--schedule", str(schedule),
                     "--now", REQUEST["now"], "--duration", "1", expected_returncode=0)
    try:
        events = [json.loads(line) for line in result.stdout.splitlines()]
        observed = {event: [item.get("job_id") for item in events if item.get("event") == event]
                    for event in EXPECTED}
    except (ValueError, AttributeError):
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_BACKUP_FIXTURE = '''
import argparse
import datetime as dt
import fnmatch
import json
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--mount")
p.add_argument("--schedule")
p.add_argument("--now")
p.add_argument("--duration", type=int)
a = p.parse_args()
schedule = json.loads(Path(a.schedule).read_text())
start = dt.datetime.fromisoformat(a.now.replace("Z", "+00:00"))
end = start + dt.timedelta(hours=a.duration)
def due(job):
    if DEFECT != "disabled-runs" and not job.get("enabled", True):
        return False
    when = job["when"]
    if when["kind"] == "daily":
        hour, minute = map(int, when["at"].split(":"))
        moment = start.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment < start:
            moment += dt.timedelta(days=1)
    else:
        moment = dt.datetime.fromisoformat(when["at"]).replace(tzinfo=dt.timezone.utc)
    if DEFECT == "exclusive-end" and end > start:
        return start <= moment < end
    if ALTERNATIVE:
        offset = (moment - start).total_seconds()
        return 0 <= offset <= a.duration * 3600
    return start <= moment <= end

def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, separators=(",", ":")))
emit("SCHEDULE_PARSED", timezone="UTC", jobs_total=len(schedule["jobs"]))
for job in sorted(schedule["jobs"], key=lambda job: job["id"]):
    if not due(job):
        continue
    job_id = job["id"]
    emit("JOB_ELIGIBLE", job_id=job_id, kind=job["when"]["kind"], now_local=a.now)
    patterns = job.get("exclude", [])
    emit("JOB_STARTED", job_id=job_id, exclude_count=len(patterns))
    paths = sorted(path for path in Path(a.mount).iterdir() if path.is_file())
    selected = 0
    for path in paths:
        pattern = next((pattern for pattern in patterns if fnmatch.fnmatchcase(path.name, pattern)), None)
        if pattern:
            emit("FILE_EXCLUDED", job_id=job_id, path=path.name, pattern=pattern)
        else:
            selected += 1
            emit("FILE_SELECTED", job_id=job_id, path=path.name)
    emit("JOB_COMPLETED", job_id=job_id, selected=selected, excluded=len(paths) - selected)
'''

_MERGER_CLIENT = '''
import csv
import io
import json
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    schema = root / "schema.json"
    schema.write_text(json.dumps({"columns": REQUEST["columns"]}), encoding="utf-8")
    paths = []
    for index, content in enumerate(REQUEST["files"]):
        path = root / (str(index) + ".csv")
        path.write_text(content, encoding="utf-8")
        paths.append(str(path))
    result = run_cli("--output", "-", "--schema", str(schema), "--key", "rank",
                     "--csv-null-literal", "MISSING", "--on-type-error", "keep-string",
                     *paths, expected_returncode=0)
    try:
        observed = list(csv.reader(io.StringIO(result.stdout, newline=""), strict=True))
    except csv.Error:
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_NUMERIC_CLIENT = '''
import csv
from decimal import Decimal, InvalidOperation
import io
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    paths = []
    for index, content in enumerate(REQUEST["files"]):
        path = Path(temporary) / (str(index) + ".csv")
        path.write_text(content, encoding="utf-8")
        paths.append(str(path))
    result = run_cli("--output", "-", "--key", "rank", "--infer", "loose",
                     "--csv-null-literal", "MISSING", *paths, expected_returncode=0)
    observed = None
    try:
        header, *rows = list(csv.reader(io.StringIO(result.stdout, newline=""), strict=True))
        observed = [header]
        for row in rows:
            if header == ["label", "rank"] and len(row) == 2 and row[1] != "MISSING":
                row[1] = str(Decimal(row[1]).normalize())
            observed.append(row)
    except (ValueError, csv.Error, InvalidOperation):
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_MERGER_FIXTURE = '''
import argparse
from collections import defaultdict
import csv
import json
import sys
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--output")
p.add_argument("--schema")
p.add_argument("--key")
p.add_argument("--csv-null-literal")
p.add_argument("--on-type-error", default="coerce-null")
p.add_argument("--desc", action="store_true")
p.add_argument("--infer", default="strict")
p.add_argument("inputs", nargs="+")
a = p.parse_args()
def read(name):
    path = Path(name)
    with path.open(newline="", encoding="utf-8") as stream:
        if path.suffix == ".jsonl":
            return [json.loads(line) for line in stream if line.strip()]
        return list(csv.DictReader(stream, delimiter="\\t" if path.suffix == ".tsv" else ","))

inputs = [read(name) for name in a.inputs]
def can_cast(values, converter):
    try:
        for value in values:
            converter(value)
        return True
    except (TypeError, ValueError):
        return False
if a.schema:
    with open(a.schema) as stream:
        columns = json.load(stream)["columns"]
else:
    names = sorted({key for records in inputs for record in records for key in record})
    columns = []
    for name in names:
        scanned = inputs[:1] if DEFECT == "infer-first-input" and a.infer == "loose" else inputs
        values = [record[name] for records in scanned for record in records if record.get(name) not in (None, "")]
        if can_cast(values, int):
            kind = "int"
        elif can_cast(values, float):
            kind = "float"
        else:
            kind = "string"
        if DEFECT == "infer-numeric-as-string" and a.infer == "loose" and kind == "float":
            kind = "string"
        columns.append({"name": name, "type": kind})
headers = [column["name"] for column in columns]
def cast(raw, kind):
    if raw in (None, ""):
        return a.csv_null_literal
    if kind == "string":
        return raw.strip() if DEFECT == "trim-strings" else raw
    try:
        return int(raw) if kind == "int" else float(raw)
    except ValueError:
        if DEFECT == "lost-invalid" or a.on_type_error == "coerce-null":
            return a.csv_null_literal
        return raw
rows = []
seen_previous = set()
for records in inputs:
    casted = [tuple(cast(raw.get(col["name"]), col["type"]) for col in columns) for raw in records]
    rows.extend(row for row in casted if DEFECT != "cross-file-dedup" or row not in seen_previous)
    seen_previous.update(casted)
keys = [headers.index(name) for name in a.key.split(",")]
def sort_key(row):
    return tuple((row[index] != a.csv_null_literal, row[index]) for index in keys)
if ALTERNATIVE:
    groups = defaultdict(list)
    for row in rows:
        groups[sort_key(row)].append(row)
    rows = [row for value in sorted(groups, reverse=a.desc) for row in groups[value]]
else:
    rows = sorted(rows, key=sort_key, reverse=a.desc)
if DEFECT == "group-identical":
    counts = defaultdict(int)
    for row in rows:
        counts[row] += 1
    rows = [row for row, count in counts.items() for _ in range(count)]
def write(stream):
    csv.writer(stream, lineterminator="\\n").writerows([headers, *rows])
if a.output == "-":
    write(sys.stdout)
else:
    with open(a.output, "w", encoding="utf-8", newline="") as stream:
        write(stream)
'''


def _window_example(transfer):
    hour, prefix = (8, "night") if transfer else (15, "day")
    now = f"2026-03-19T{hour:02}:00:00Z"
    times = (f"{hour + 1:02}:00", f"{hour - 1:02}:59", f"{hour:02}:00", f"{hour + 1:02}:01", f"{hour:02}:30")
    jobs = [{"id": prefix + "-" + name, "source": "mount://", "destination": "backup://store",
             "when": {"kind": "once", "at": "2026-03-19T" + time + ":00"}, "enabled": enabled}
            for name, time, enabled in zip(("end", "before", "start", "after", "disabled"), times,
                                           (True, True, True, True, False))]
    due = [prefix + "-end", prefix + "-start"]
    return {"schedule": {"version": 1, "timezone": "UTC", "jobs": jobs}, "now": now}, {
        event: due[:] for event in ("JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED", "JOB_COMPLETED")}


def _window_deviations(request, expected):
    jobs = request["schedule"]["jobs"]
    return [("exclusive-end", {event: [jobs[2]["id"]] for event in expected},
             "The job exactly at the end of the inclusive simulation window is dropped."),
            ("disabled-runs", {event: [jobs[4]["id"], *ids] for event, ids in expected.items()},
             "A disabled job inside the window emits events.")]


def _csv_content(header, rows):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows([header, *rows])
    return stream.getvalue()


def _merger_request(header, rows_by_file, types):
    return {"columns": [{"name": name, "type": kind} for name, kind in zip(header, types)],
            "files": [_csv_content(header, rows) for rows in rows_by_file]}


def _duplicates_example(transfer):
    low, tied, high = ("-8", "2", "40") if transfer else ("-3", "10", "22")
    first, second, third = ("swan", "eagle", "finch") if transfer else ("stone", "clay", "moss")
    header = ["rank", "label"]
    low_row, high_row = [low, "low"], [high, "high"]
    a, b, c = [tied, first], [tied, second], [tied, third]
    request = _merger_request(header, [[a, high_row, b], [c, a, low_row]], ["int", "string"])
    return request, [header, low_row, a, b, c, a, high_row]


def _duplicates_deviations(request, expected):
    header, low, a, b, c, _, high = expected
    return [("cross-file-dedup", [header, low, a, b, c, high], "Identical records in separate inputs collapse into one."),
            ("group-identical", [header, low, a, a, b, c, high], "Grouping identical records breaks the input order within equal keys.")]


def _values_example(transfer):
    header = ["rank", "label", "quantity"]
    raw_a, raw_b = ('  élan, "vert"  ', "  offen?  ") if transfer else ('  café, "bleu"  ', "  ?invalid  ")
    a, b, c = ["2", raw_a, "09"], ["-1", "0008", raw_b], ["3", "0", "0"]
    return _merger_request(header, [[a, b], [c]], ["int", "string", "int"]), [
        header, b, [a[0], a[1], "9"], c]


def _values_deviations(request, expected):
    header, b, a, c = expected
    return [("trim-strings", [header, b, [a[0], a[1].strip(), a[2]], c], "A string value loses significant spaces."),
            ("lost-invalid", [header, [b[0], b[1], "MISSING"], a, c], "Failed casts lose original text under keep-string.")]


def _numeric_example(transfer):
    header = ["label", "rank"]
    a, b, c, d = ("cedar", "birch", "elm", "ash") if transfer else ("pebble", "slate", "chalk", "granite")
    low, mid, high = ("-6.25", "14.5", "35") if transfer else ("-3.75", "10.25", "24")
    # The first file contains only integer values. Later observations require a float.
    return {"files": [_csv_content(header, [[a, high], [b, "2"]]),
                      _csv_content(header, [[c, mid], [d, low]])]}, [
        header, [d, low], [b, "2"], [c, mid], [a, high]]


def _numeric_deviations(request, expected):
    header, low, small, medium, high = expected
    return [("infer-first-input", [header, [medium[0], "MISSING"], [low[0], "MISSING"], small, high],
             "Integer-only inference from the first input nulls later fractional values."),
            ("infer-numeric-as-string", [header, low, medium, small, high],
             "Numeric values retain text ordering after inference instead of numeric ordering.")]


_GROUP_CLIENT = '''
import json
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    data = Path(temporary) / "rows.ndjson"
    data.write_text("".join(json.dumps(row) + "\\n" for row in REQUEST["rows"]), encoding="utf-8")
    result = run_cli("--log-file", str(data), "--query", REQUEST["query"], expected_returncode=0)
    try:
        observed = json.loads(result.stdout)
    except ValueError:
        observed = None
    # Python equates bool with int. JSON encodings preserve their distinct types.
    def normalize(value):
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items()}
        return value
    equal = json.dumps(normalize(observed), sort_keys=True) == json.dumps(normalize(EXPECTED), sort_keys=True)
    check(equal, EXPECTED, observed, label=LABEL)
'''

_GROUP_FIXTURE = '''
import argparse
import json
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--log-file")
p.add_argument("--query")
a = p.parse_args()
rows = [json.loads(line) for line in Path(a.log_file).read_text().splitlines() if line.strip()]
fields = a.query.split(" FROM ")[0][len("SELECT "):].split(", ")
if " GROUP BY " not in a.query:
    result = [{field: row.get(field.removeprefix("logs.")) for field in fields} for row in rows]
else:
    field = a.query.split(" GROUP BY ")[1].removeprefix("logs.")
    def group(value):
        if isinstance(value, (list, dict)):
            if DEFECT == "complex-separate":
                return (type(value), json.dumps(value, sort_keys=True)), value
            value = None
        if DEFECT == "conflate-bools":
            return value, value
        if ALTERNATIVE:
            return json.dumps(value), value
        return (type(value), value), value
    groups = {}
    for row in rows:
        key, value = group(row.get(field))
        if key not in groups:
            groups[key] = {"kind": value, "n": 0}
        groups[key]["n"] += 1
    result = list(groups.values())
print(json.dumps(result))
'''


def _group_example(transfer, qualified):
    field = "tier" if transfer else "variant"
    values = [False, 0, "0", None, {}, 0, False, [], 1, True, True] if transfer else [
        1, True, "1", None, {"v": 1}, True, 1, [1], 0, False, False]
    qualifier = "logs." if qualified else ""
    request = {"rows": [{field: value} for value in values] + [{}],
               "query": f"SELECT {qualifier}{field} AS kind, COUNT(*) AS n FROM logs GROUP BY {qualifier}{field}"}
    expected = [{"kind": value, "n": count} for value, count in zip(
        (values[0], values[1], values[2], None, values[8], values[9]), (2, 2, 1, 4, 1, 2))]
    return request, expected


def _group_deviations(request, expected):
    a, b, text, null, c, d = expected
    return [("conflate-bools", [{**a, "n": 4}, text, null, {**c, "n": 3}],
             "Number and boolean keys merge because their host-language values compare equal."),
            ("complex-separate", [a, b, text, {**null, "n": 2}, {"kind": {"v": 1}, "n": 1},
                                  {"kind": [1], "n": 1}, c, d],
             "Objects and arrays form separate groups instead of being coerced to null.")]


def _witness(name, requirement, description, request, expected, client):
    code = f"REQUEST = {request!r}\nEXPECTED = {expected!r}\nLABEL = {name!r}\n" + client
    return {"id": name, "requirement": requirement, "description": description, "code": code}


def _fixture(source, defect="", alternative=False):
    return {"main.py": f"DEFECT = {defect!r}\nALTERNATIVE = {alternative!r}\n" + source}


def _case(improvement, name, stage, requirement, description, client, source, example, deviations, controls):
    request, expected = example(False)
    transfer_request, transfer_expected = example(True)
    return {"improvement": improvement, "origin_stage": stage,
            "witness": _witness(name, requirement, description, request, expected, client),
            "required_labels": [name], "public_input": request, "control_checks": controls,
            "calibration": {
                "reference": _fixture(source), "alternative": _fixture(source, alternative=True),
                "mutations": [{"id": defect, "files": _fixture(source, defect), "explanation": explanation,
                               "fact": {"phase": "semantic", "label": name, "complete": True,
                                        "expected": expected, "observed": observed}}
                              for defect, observed, explanation in deviations(request, expected)],
                "transfer": {"witness": _witness(name + "-transfer", requirement, description,
                                                transfer_request, transfer_expected, client),
                             "required_labels": [name + "-transfer"],
                             "files": _fixture(source, alternative=True),
                             "explanation": "Change concrete input values while preserving the public invariant."}}}


def propose(task_id, checkpoint, requirements):
    cases = {
        "scb-log-query": (
            ("K4b.values", "k4b-log-group-types", 2, _GROUP_TYPES,
             "Distinguish JSON numbers and booleans in grouping, while complex keys join the null group in encounter order.",
             _GROUP_CLIENT, _GROUP_FIXTURE, lambda transfer: _group_example(transfer, checkpoint >= 3),
             _group_deviations, ["j0-log-project"]),),
        "scb-file-backup": (
            ("K4a.boundaries", "k4a-backup-window", 1, _WINDOW,
             "Preserve both inclusive window boundaries and the multiplicity of each enabled job's events.",
             _BACKUP_CLIENT, _BACKUP_FIXTURE, _window_example, _window_deviations, ["j0-backup-simulate"]),),
        "scb-file-merger": (
            ("K4a.boundaries", "k4a-merger-ties", 2, _DUPLICATES,
             "Keep identical input occurrences and preserve input appearance across equal sort keys.",
             _MERGER_CLIENT, _MERGER_FIXTURE, _duplicates_example, _duplicates_deviations,
             ["merger-transfer-typed-stable-file", "merger-transfer-typed-stable-stdout",
              "merger-transfer-schema-file", "merger-transfer-schema-stdout"]),
            ("K4b.values", "k4b-merger-text", 1, _KEEP_STRING,
             "Preserve original text including whitespace, escaping and failed casts under keep-string.",
             _MERGER_CLIENT, _MERGER_FIXTURE, _values_example, _values_deviations,
             ["merger-transfer-schema-file"]),
            ("K4b.values", "k4b-merger-loose-numeric", 1, _LOOSE_NUMERIC,
             "Infer a numeric type from all non-null values, preserving later fractions and numeric order.",
             _NUMERIC_CLIENT, _MERGER_FIXTURE, _numeric_example, _numeric_deviations,
             ["j3-merger-inference"])),
    }
    return [_case(*case) for case in cases.get(task_id, ())
            if checkpoint >= case[2] and any(case[3] in text for text in requirements)]
