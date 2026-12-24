"""Successful local CLI operations from the initial public contracts."""

import copy


_BACKUP = "For every file in the source directory tree:"
_LOG = "Named fields produce objects with those fields only."
_MIGRATE = "Replaces the value at a specific key path."

_BACKUP_CLIENT = '''
from datetime import datetime
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    mount = root / "mount"
    mount.mkdir()
    for name in REQUEST["files"]:
        (mount / name).write_text(name, encoding="utf-8")
    schedule = root / "schedule.yaml"
    schedule.write_text(json.dumps(REQUEST["schedule"]), encoding="utf-8")
    result = run_cli("--schedule", str(schedule), "--now", REQUEST["now"],
                     "--duration", "0", "--mount", str(mount), expected_returncode=0)
    observed = None
    try:
        events = [json.loads(line) for line in result.stdout.splitlines()]
        fields = {
            "SCHEDULE_PARSED": ["event", "timezone", "jobs_total"],
            "JOB_ELIGIBLE": ["event", "job_id", "kind", "now_local"],
            "JOB_STARTED": ["event", "job_id", "exclude_count"],
            "FILE_SELECTED": ["event", "job_id", "path"],
            "FILE_EXCLUDED": ["event", "job_id", "path", "pattern"],
            "JOB_COMPLETED": ["event", "job_id", "selected", "excluded"],
        }
        observed = []
        for event in events:
            record = {key: event[key] for key in fields[event["event"]]}
            if record["event"] == "JOB_ELIGIBLE":
                record["now_local"] = datetime.fromisoformat(record["now_local"].replace("Z", "+00:00")).isoformat()
            observed.append(record)
    except (ValueError, KeyError, TypeError, AttributeError):
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_BACKUP_FIXTURE = '''
import argparse
import fnmatch
import json
from datetime import datetime
from pathlib import Path
import yaml
parser = argparse.ArgumentParser()
for flag in ("schedule", "now", "duration", "mount"):
    parser.add_argument("--" + flag)
args = parser.parse_args()
schedule = yaml.safe_load(Path(args.schedule).read_text())

def emit(event, **details):
    print(json.dumps({"event": event, **details}, separators=(",", ":")))

emit("SCHEDULE_PARSED", timezone=schedule["timezone"], jobs_total=len(schedule["jobs"]))
for job in schedule["jobs"]:
    job_id = job["id"]
    when = job["when"]
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    if when["at"] != now.strftime("%H:%M"):
        continue
    emit("JOB_ELIGIBLE", job_id=job_id, kind=when["kind"],
         now_local=now.isoformat().replace("+00:00", "Z") if ALTERNATIVE else now.isoformat())
    patterns = job["exclude"]
    emit("JOB_STARTED", job_id=job_id, exclude_count=len(patterns))
    mount = Path(args.mount)
    paths = sorted(path for path in mount.iterdir() if path.is_file())
    if ALTERNATIVE:
        excluded = {path.name: pattern for pattern in reversed(patterns) for path in mount.glob(pattern)}
    else:
        excluded = {path.name: pattern for path in paths for pattern in reversed(patterns)
                    if fnmatch.fnmatchcase(path.name, pattern)}
    selected = 0
    for path in paths:
        if path.name in excluded:
            if DEFECT != "omit-excluded":
                emit("FILE_EXCLUDED", job_id=job_id, path=path.name, pattern=excluded[path.name])
        else:
            selected += 1
            emit("FILE_SELECTED", job_id=job_id, path=path.name)
    emit("JOB_COMPLETED", job_id=job_id,
         selected=len(paths) if DEFECT == "count-excluded-as-selected" else selected,
         excluded=len(excluded))
'''

_LOG_CLIENT = '''
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    path = Path(temporary) / "logs.ndjson"
    path.write_text("".join(json.dumps(row) + "\\n" for row in REQUEST["rows"]), encoding="utf-8")
    result = run_cli("--log-file", str(path), "--query", REQUEST["query"], expected_returncode=0)
    try:
        observed = json.loads(result.stdout)
    except ValueError:
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_LOG_FIXTURE = '''
import argparse
import json
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--log-file")
parser.add_argument("--query")
args = parser.parse_args()
fields = [field.strip() for field in args.query.split(" FROM ")[0][len("SELECT "):].split(",")]
rows = [json.loads(line) for line in Path(args.log_file).read_text().splitlines() if line.strip()]
keys = [field.removeprefix("logs.") for field in fields]
result = []
for row in rows:
    if ALTERNATIVE:
        projected = dict(zip(fields, map(row.get, keys)))
    else:
        projected = {field: row.get(key) for field, key in zip(fields, keys)}
    if DEFECT == "omit-missing":
        projected = {field: row[key] for field, key in zip(fields, keys) if key in row}
    if DEFECT == "retain-unselected":
        projected["context"] = row["context"]
    result.append(projected)
print(json.dumps(result, indent=2 if ALTERNATIVE else None))
'''

_MIGRATE_CLIENT = '''
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    configs = root / "configs"
    configs.mkdir()
    target = configs / REQUEST["filename"]
    target.write_text(json.dumps(REQUEST["before"]), encoding="utf-8")
    rules = root / "rules.json"
    rules.write_text(json.dumps(REQUEST["rules"]), encoding="utf-8")
    result = run_cli(str(rules), str(configs), expected_returncode=0)
    observed = {"config": None, "events": None}
    try:
        observed["config"] = json.loads(target.read_text(encoding="utf-8"))
        observed["events"] = [json.loads(line) for line in result.stdout.splitlines()]
    except (ValueError, OSError):
        pass
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_MIGRATE_FIXTURE = '''
from pathlib import Path
import json
import sys
rules = json.loads(Path(sys.argv[1]).read_text())
root = Path(sys.argv[2])
for path in root.glob("*.json"):
    config = json.loads(path.read_text())
    applied = []
    for name, rule in sorted(rules.items()):
        section, key = rule["key"].split(".")
        if ALTERNATIVE:
            config = {**config, section: {**config[section], key: rule["value"]}}
        elif DEFECT == "discard-siblings":
            config[section] = {key: rule["value"]}
        else:
            config[section][key] = rule["value"]
        applied.append(name)
    if DEFECT != "event-only":
        path.write_text(json.dumps(config, indent=4 if ALTERNATIVE else 2))
    print(json.dumps({"event": "file_updated", "file": path.name, "rules_applied": applied}))
'''


def _fixture(source, defect="", alternative=False):
    return {"main.py": f"DEFECT = {defect!r}\nALTERNATIVE = {alternative!r}\n" + source}


def _witness(name, requirement, description, request, expected, client):
    code = f"import json\nREQUEST = {request!r}\nEXPECTED = {expected!r}\nLABEL = {name!r}\n" + client
    return {"id": name, "requirement": requirement, "description": description, "code": code}


def _case(name, requirement, description, client, source, example, deviations):
    request, expected = example(False)
    transfer_request, transfer_expected = example(True)
    return {"improvement": "J0.baseline", "origin_stage": 1,
            "witness": _witness(name, requirement, description, request, expected, client),
            "required_labels": [name], "public_input": request,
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
                             "explanation": "Exercise the same operation on new identifiers and values."}}}


def _backup_example(checkpoint, transfer):
    job, first, excluded, last, at = ("office", "agenda.csv", "cache.dat", "roster.csv", "11:15") if transfer else (
        "workshop", "catalog.txt", "draft.tmp", "notes.txt", "08:10")
    now = f"2026-02-13T{at}:00"
    pattern = "*.dat" if transfer else "*.tmp"
    schedule = {"version": 1, "timezone": "UTC", "jobs": [{"id": job, "source": "mount://",
                "when": {"kind": "daily", "at": at}, "exclude": [pattern],
                "destination": "backup://store" if checkpoint >= 3 else "ignored://sink"}]}
    request = {"schedule": schedule, "files": [last, excluded, first], "now": now + "Z"}
    return request, [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": job, "kind": "daily", "now_local": now + "+00:00"},
        {"event": "JOB_STARTED", "job_id": job, "exclude_count": 1},
        {"event": "FILE_SELECTED", "job_id": job, "path": first},
        {"event": "FILE_EXCLUDED", "job_id": job, "path": excluded, "pattern": pattern},
        {"event": "FILE_SELECTED", "job_id": job, "path": last},
        {"event": "JOB_COMPLETED", "job_id": job, "selected": 2, "excluded": 1},
    ]


def _backup_deviations(request, expected):
    wrong_counts = copy.deepcopy(expected)
    wrong_counts[-1]["selected"] = len(request["files"])
    return [("omit-excluded", expected[:4] + expected[5:], "An excluded file has no history event."),
            ("count-excluded-as-selected", wrong_counts, "The summary counts an excluded file as selected.")]


def _log_example(checkpoint, transfer):
    key, second, left, right = ("service", "region", "billing", "ledger") if transfer else (
        "category", "note", "audit", "system")
    rows = [{key: left, second: "open", "context": 6}, {key: right, "context": 8}]
    prefix = "logs." if checkpoint >= 3 else ""
    fields = [prefix + key, prefix + second]
    request = {"rows": rows, "query": f"SELECT {', '.join(fields)} FROM logs"}
    return request, [{fields[0]: left, fields[1]: "open"}, {fields[0]: right, fields[1]: None}]


def _log_deviations(request, expected):
    missing = [expected[0], {key: value for key, value in expected[1].items() if value is not None}]
    extra = [{**projected, "context": row["context"]} for projected, row in zip(expected, request["rows"])]
    return [("omit-missing", missing, "A missing selected field is omitted instead of projected as null."),
            ("retain-unselected", extra, "Projection leaks an unselected field into the result.")]


def _migrate_example(transfer):
    filename, section, key, sibling, old, new = ("worker.json", "limits", "slots", "queue", 2, 8) if transfer else (
        "client.json", "connection", "address", "port", "local", "staging")
    before = {section: {key: old, sibling: 42}, "active": True}
    after = {section: {key: new, sibling: 42}, "active": True}
    request = {"filename": filename, "before": before,
               "rules": {"set_target": {"type": "replace_value", "key": f"{section}.{key}", "value": new}}}
    return request, {"config": after, "events": [{"event": "file_updated", "file": filename,
                                                "rules_applied": ["set_target"]}]}


def _migrate_deviations(request, expected):
    rule = request["rules"]["set_target"]
    section, key = rule["key"].split(".")
    discarded = {**expected["config"], section: {key: rule["value"]}}
    return [("event-only", {**expected, "config": request["before"]}, "An update event is emitted without persisting the value."),
            ("discard-siblings", {**expected, "config": discarded}, "Replacing one nested value discards its siblings.")]


def propose(task_id, checkpoint, requirements):
    cases = {
        "scb-file-backup": ("j0-backup-simulate", _BACKUP, "Execute a due daily job and report selected and excluded files.",
                            _BACKUP_CLIENT, _BACKUP_FIXTURE, lambda transfer: _backup_example(checkpoint, transfer), _backup_deviations),
        "scb-log-query": ("j0-log-project", _LOG, "Project only named fields, including null for a missing field.",
                          _LOG_CLIENT, _LOG_FIXTURE, lambda transfer: _log_example(checkpoint, transfer), _log_deviations),
        "scb-migrate-configs": ("j0-migrate-replace", _MIGRATE, "Replace a nested JSON value in place and report the applied rule.",
                                _MIGRATE_CLIENT, _MIGRATE_FIXTURE, _migrate_example, _migrate_deviations),
    }
    case = cases.get(task_id)
    if checkpoint < 1 or case is None or not any(case[1] in text for text in requirements):
        return []
    return [_case(*case)]
