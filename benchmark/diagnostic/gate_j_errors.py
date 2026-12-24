"""Public error-envelope probes, including paths inside nested operations."""

from gate_j_data import _fixture, _witness


_UNKNOWN_OP = 'Error codes: `SCHEMA_VALIDATION_FAILED`, `UNKNOWN_OP`, `MISSING_COLUMN`, `BAD_EXPR`'
_MISSING_COLUMN = 'Array element: `pipeline.steps[0].columns[2]`'
_BRANCH_PATH = "Errors within branches use path notation with branch indices:"
_UNKNOWN_DEF = "`UNKNOWN_DEF` - definition name not found"
_UNKNOWN_NAMESPACE = "`UNKNOWN_NAMESPACE` - namespace not found in library"
_NESTED_KEY = 'Otherwise: `ERR 3 key column'
_STRICT = '`GLOSS STRICT`: error if multiple candidates have **non-null, unequal** values'
_VALIDATION = "Collect ALL validation errors across all files"

_ETL_CLIENT = '''
result = run_cli(*REQUEST["args"], input=json.dumps(REQUEST["body"]), expected_returncode=1)
observed = {"returncode": result.returncode}
try:
    body = json.loads(result.stdout)
    if not isinstance(body, dict):
        body = {}
except ValueError:
    body = {}
message = body.get("message")
observed.update(status=body.get("status"), error_code=body.get("error_code"),
                path=body.get("path"), message_prefix=isinstance(message, str) and message.startswith("ETL_ERROR:"))
check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_ETL_FIXTURE = '''
import json
import sys
body = json.load(sys.stdin)

def validate(steps, prefix):
    for index, step in enumerate(steps):
        path = f"{prefix}[{index}]"
        op = step["op"]
        if op not in ("select", "limit", "branch", "call"):
            return "UNKNOWN_OP", path + ".op"
        if op == "select":
            for column_index, name in enumerate(step["columns"]):
                if any(name not in row for row in body["dataset"]):
                    return "MISSING_COLUMN", f"{path}.columns[{column_index}]"
        if op == "branch":
            for branch_index, branch in enumerate(step["branches"]):
                issue = validate(branch["steps"], f"{path}.branches[{branch_index}].steps")
                if issue:
                    return issue
        if op == "call" and step["name"] not in body["defs"]:
            return "UNKNOWN_DEF", path + ".name"
    return None

def validate_alternative(steps, prefix):
    for index, step in enumerate(steps):
        path = f"{prefix}[{index}]"
        op = step["op"]
        match = None
        if op == "branch":
            issues = [validate_alternative(branch["steps"], f"{path}.branches[{i}].steps")
                      for i, branch in enumerate(step["branches"])]
            match = next((issue for issue in issues if issue), None)
        elif op == "select":
            available = set.intersection(*(set(row) for row in body["dataset"]))
            missing = next((i for i, field in enumerate(step["columns"]) if field not in available), None)
            if missing is not None:
                match = "MISSING_COLUMN", f"{path}.columns[{missing}]"
        elif op == "call":
            if step["name"] not in body["defs"]:
                match = "UNKNOWN_DEF", path + ".name"
        elif op != "limit":
            match = "UNKNOWN_OP", path + ".op"
        if match:
            return match
    return None

if "compose" in body:
    if ALTERNATIVE:
        index = next(i for i, part in enumerate(body["compose"])
                     if "ref" in part and part["ref"].partition(":")[0] not in body["library"])
    else:
        for index, part in enumerate(body["compose"]):
            if "ref" in part and part["ref"].split(":")[0] not in body["library"]:
                break
    code, path = "UNKNOWN_NAMESPACE", f"compose[{index}].ref"
else:
    code, path = (validate_alternative if ALTERNATIVE else validate)(body["pipeline"]["steps"], "pipeline.steps")

response = {"status": "error", "error_code": code, "path": path, "message": "ETL_ERROR: invalid operation"}
if DEFECT == "generic-code":
    response["error_code"] = "SCHEMA_VALIDATION_FAILED"
if DEFECT == "lose-path":
    response["path"] = path.split(".", 1)[0]
print(json.dumps(response))
sys.exit(1)
'''

_MERGER_CLIENT = '''
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    data = root / "input.jsonl"
    data.write_text(json.dumps(REQUEST["row"]) + "\\n", encoding="utf-8")
    schema = root / "schema.json"
    schema.write_text(json.dumps({"columns": REQUEST["columns"]}), encoding="utf-8")
    result = run_cli("--output", "-", "--key", REQUEST["key"], "--schema", str(schema), str(data), expected_returncode=3)
    observed = {"returncode": result.returncode, "message": result.stderr.strip()}
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_MERGER_FIXTURE = '''
import argparse
import json
import sys
p = argparse.ArgumentParser()
p.add_argument("--output")
p.add_argument("--key")
p.add_argument("--schema")
p.add_argument("input")
args = p.parse_args()
with open(args.schema) as stream:
    fields = json.load(stream)["columns"]
if ALTERNATIVE:
    kind = {column["name"]: column["type"] for column in fields}[args.key]
else:
    kind = next(column["type"] for column in fields if column["name"] == args.key)
assert isinstance(kind, dict)
code = 6 if DEFECT == "generic-code" else 3
key = "unknown" if DEFECT == "lose-path" else args.key
print(f'ERR {code} key column "{key}" does not resolve to a primitive', file=sys.stderr)
sys.exit(3)
'''

_LOG_CLIENT = '''
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    data = Path(temporary) / "rows.ndjson"
    data.write_text("".join(json.dumps(row) + "\\n" for row in REQUEST["rows"]), encoding="utf-8")
    result = run_cli("--source", "a=" + str(data), "--query", REQUEST["query"])
    observed = {"error_exit": result.returncode != 0, "empty_stdout": result.stdout == ""}
    try:
        diagnostic = json.loads(result.stderr)
        if not isinstance(diagnostic, dict):
            diagnostic = {}
    except ValueError:
        diagnostic = {}
    message = diagnostic.get("error")
    observed["code"] = diagnostic.get("code")
    observed["message_prefix"] = isinstance(message, str) and message.startswith("LOGQL_ERROR:")
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_LOG_FIXTURE = '''
import argparse
import json
import re
import sys
p = argparse.ArgumentParser()
p.add_argument("--source")
p.add_argument("--query")
args = p.parse_args()
with open(args.source.split("=", 1)[1]) as stream:
    rows = [json.loads(line) for line in stream]
label, left, right = re.search(r"GLOSS STRICT \\{ (\\w+) := a\\.(\\w+) \\| a\\.(\\w+) \\}", args.query).groups()
if ALTERNATIVE:
    conflicts = [row for row in rows
                 if row.get(left) is not None and row.get(right) is not None and row[left] != row[right]]
else:
    conflicts = []
    for row in rows:
        values = [row[key] for key in (left, right) if row.get(key) is not None]
        if len(set(values)) > 1:
            conflicts.append(row)
assert conflicts
if DEFECT == "partial-output":
    print("[]")
print(json.dumps({"error": "LOGQL_ERROR: conflict in CANON." + label,
                  "code": "E_PARSE" if DEFECT == "generic-code" else "E_RUNTIME"}), file=sys.stderr)
sys.exit(1)
'''


def _case(name, stage, quote, description, example, client, source, deviations):
    request, expected = example(False)
    transfer_request, transfer_expected = example(True)
    return {"improvement": "J4.errors", "origin_stage": stage,
            "witness": _witness(name, quote, description, request, expected, client),
            "required_labels": [name], "public_input": request,
            "calibration": {
                "reference": _fixture(source), "alternative": _fixture(source, alternative=True),
                "mutations": [{"id": defect, "files": _fixture(source, defect), "explanation": explanation,
                               "fact": {"phase": "semantic", "label": name, "complete": True,
                                        "expected": expected, "observed": observed}}
                              for defect, observed, explanation in deviations(expected)],
                "transfer": {"witness": _witness(name + "-transfer", quote, description,
                                                transfer_request, transfer_expected, client),
                             "required_labels": [name + "-transfer"], "files": _fixture(source, alternative=True),
                             "explanation": "Vary the failing location and input data while retaining the public error contract."}}}


def _etl_error(body, code, path, execute=False):
    return {"body": body, "args": ["--execute"] if execute else []}, {
        "returncode": 1, "status": "error", "error_code": code, "path": path, "message_prefix": True}


def _unknown_example(transfer):
    steps = [{"op": "limit", "n": 2}] if transfer else [{"op": "limit", "n": 1}, {"op": "limit", "n": 1}]
    index = len(steps)
    steps.append({"op": "pivot" if transfer else "explode"})
    return _etl_error({"pipeline": {"steps": steps}, "dataset": []}, "UNKNOWN_OP", f"pipeline.steps[{index}].op")


def _missing_example(transfer):
    present, missing = ("qty", "price") if transfer else ("count", "rate")
    columns = [missing, present] if transfer else [present, missing]
    steps = [{"op": "limit", "n": 5}, {"op": "select", "columns": columns}]
    return _etl_error({"pipeline": {"steps": steps}, "dataset": [{present: 8}]},
                      "MISSING_COLUMN", f"pipeline.steps[1].columns[{columns.index(missing)}]", execute=True)


def _branch_example(transfer):
    present, missing = ("weight", "cost") if transfer else ("stock", "rank")
    steps = [{"op": "limit", "n": 5}, {"op": "select", "columns": [present, missing]}] if transfer else [
        {"op": "select", "columns": [missing, present]}]
    branches = [{"when": "otherwise", "steps": steps}]
    return _etl_error({"pipeline": {"steps": [{"op": "limit", "n": 5}, {"op": "branch", "branches": branches}]},
                       "dataset": [{present: 8}]}, "MISSING_COLUMN",
                      f"pipeline.steps[1].branches[0].steps[{len(steps)-1}].columns[{1 if transfer else 0}]", execute=True)


def _def_example(transfer):
    steps = [] if transfer else [{"op": "limit", "n": 2}]
    index = len(steps)
    steps.append({"op": "call", "name": "unknown" if transfer else "Unknown"})
    return _etl_error({"defs": {"Known": {"steps": []}}, "pipeline": {"steps": steps}, "dataset": [{"x": 4}]},
                      "UNKNOWN_DEF", f"pipeline.steps[{index}].name", execute=True)


def _namespace_example(transfer):
    fragments = [] if transfer else [{"steps": [{"op": "limit", "n": 2}]}]
    index = len(fragments)
    fragments.append({"ref": "Other:Apply" if transfer else "foreign:Apply"})
    return _etl_error({"library": {"known": {"defs": {"Apply": {"steps": []}}}}, "compose": fragments,
                       "dataset": [{"x": 4}]}, "UNKNOWN_NAMESPACE", f"compose[{index}].ref", execute=True)


def _etl_deviations(expected):
    return [("generic-code", {**expected, "error_code": "SCHEMA_VALIDATION_FAILED"},
             "A specific machine-readable failure is replaced by a generic schema error."),
            ("lose-path", {**expected, "path": expected["path"].split(".", 1)[0]},
             "The diagnostic loses the specific location of the invalid input.")]


def _merger_example(transfer):
    name = "user" if transfer else "record"
    columns = [{"name": "id", "type": "int"}, {"name": name, "type": {"struct": {
        "fields": [{"name": "tag", "type": "string"}]}}}]
    return {"row": {"id": 7, name: {"tag": "oak"}}, "columns": columns, "key": name}, {
        "returncode": 3, "message": f'ERR 3 key column "{name}" does not resolve to a primitive'}


def _merger_deviations(expected):
    return [("generic-code", {**expected, "message": expected["message"].replace("ERR 3", "ERR 6")}, "The diagnostic code falsely claims an unsupported structure."),
            ("lose-path", {**expected, "message": 'ERR 3 key column "unknown" does not resolve to a primitive'},
             "The message reports the wrong key.")]


def _log_example(transfer):
    left, right, label = ("route", "path", "endpoint") if transfer else ("zone", "district", "area")
    rows = [{left: "north"}, {left: "central", right: "central"}, {left: "west", right: "east"}]
    query = f"SELECT CANON.{label} FROM a GLOSS STRICT {{ {label} := a.{left} | a.{right} }}"
    return {"rows": rows, "query": query}, {"error_exit": True, "empty_stdout": True,
                                             "code": "E_RUNTIME", "message_prefix": True}


def _log_deviations(expected):
    return [("generic-code", {**expected, "code": "E_PARSE"}, "A data reconciliation conflict is reported as a parse error."),
            ("partial-output", {**expected, "empty_stdout": False}, "The failed query also publishes a success result.")]


_MIGRATE_CLIENT = """
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    config = root / "configs"
    config.mkdir()
    raw = {}
    for filename, body in REQUEST["files"].items():
        raw[filename] = json.dumps(body, indent=2) + "\\n"
        (config / filename).write_text(raw[filename], encoding="utf-8")
    rules = root / "rules.json"
    rules.write_text(json.dumps(REQUEST["rules"]), encoding="utf-8")
    result = run_cli(str(rules), str(config), expected_returncode=1)
    try:
        events = [json.loads(line) for line in result.stdout.splitlines()]
        events = [{key: event.get(key) for key in ("event", "file", "rule", "error")} for event in events]
        events = sorted(events, key=lambda event: (str(event["file"]), str(event["rule"])))
    except (ValueError, AttributeError):
        events = None
    files_after = {str(path.relative_to(config)): path.read_text(encoding="utf-8")
                   for path in config.rglob("*") if path.is_file()}
    observed = {"events": events, "files_unchanged": files_after == raw}
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
"""

_MIGRATE_FIXTURE = """
import json
from pathlib import Path
import sys
rules = json.loads(Path(sys.argv[1]).read_text())
root = Path(sys.argv[2])
files = [(path, json.loads(path.read_text())) for path in sorted(root.glob("*.json"))]
validation = [(name, rule) for name, rule in rules.items() if rule.get("scope") == "validation"]

def check_rule(path, body, name, rule):
    if rule["type"] == "require_keys":
        reason = next(("missing required key: " + key for key in rule["keys"] if key not in body), None)
    else:
        key = rule["key"]
        reason = (f"expected type number at key '{key}', got string"
                  if key in body and isinstance(body[key], str) else None)
    if reason:
        return {"event": "validation_failed", "file": path.name, "rule": name, "error": reason}
    return None

events = []
if ALTERNATIVE:
    for name, rule in validation:
        events.extend(event for path, body in files if (event := check_rule(path, body, name, rule)))
else:
    for path, body in files:
        events.extend(event for name, rule in validation if (event := check_rule(path, body, name, rule)))
if DEFECT == "first-error":
    events = events[:1]
if DEFECT == "missing-rule":
    for event in events:
        del event["rule"]
if DEFECT == "premature-write":
    path, body = files[0]
    change = next(rule for rule in rules.values() if rule["type"] == "replace_value")
    body[change["key"]] = change["value"]
    path.write_text(json.dumps(body))
for event in events:
    print(json.dumps(event))
sys.exit(1)
"""


def _migrate_example(transfer):
    required, numeric = ("owner", "size") if transfer else ("region", "limit")
    files = {"first.json": {numeric: 2, "tag": "original"}, "second.json": {required: "east", numeric: "bad"}}
    rules = {
        "need_key": {"type": "require_keys", "scope": "validation", "keys": [required]},
        "numeric_check": {"type": "validate_type", "scope": "validation", "key": numeric, "expected_type": "number"},
        "set_tag": {"type": "replace_value", "key": "tag", "value": "changed"},
    }
    events = [{"event": "validation_failed", "file": "first.json", "rule": "need_key",
               "error": f"missing required key: {required}"},
              {"event": "validation_failed", "file": "second.json", "rule": "numeric_check",
               "error": f"expected type number at key '{numeric}', got string"}]
    return {"files": files, "rules": rules}, {"events": events, "files_unchanged": True}


def _migrate_deviations(expected):
    return [("first-error", {**expected, "events": expected["events"][:1]},
             "Validation terminates prematurely, dropping the second file's diagnostic."),
            ("missing-rule", {**expected, "events": [{**event, "rule": None}
                                                     for event in expected["events"]]},
             "Structured error events lose the identifier of the failing rule."),
            ("premature-write", {**expected, "files_unchanged": False},
             "A transformation is published despite failed validation.")]


def propose(task_id, checkpoint, requirements):
    cases = {
        "scb-migrate-configs": (
            ("j4-migrate-collect-errors", 5, _VALIDATION, "Collect all structured validation failures without modifying inputs.",
             _migrate_example, _MIGRATE_CLIENT, _MIGRATE_FIXTURE, _migrate_deviations),),
        "scb-etl-pipeline": (
            ("j4-etl-unknown-op", 1, _UNKNOWN_OP, "Return the specific invalid-operation code and exact step path.", _unknown_example),
            ("j4-etl-missing-column", 2, _MISSING_COLUMN, "Retain the specific missing column index and enclosing step.", _missing_example),
            ("j4-etl-branch-path", 3, _BRANCH_PATH, "Report the full path of a nested execution error.", _branch_example),
            ("j4-etl-unknown-def", 4, _UNKNOWN_DEF, "Report a missing named definition and the calling step.", _def_example),
            ("j4-etl-unknown-namespace", 5, _UNKNOWN_NAMESPACE, "Report a missing namespace at the offending composition fragment.", _namespace_example)),
        "scb-file-merger": (
            ("j4-merger-nested-key", 4, _NESTED_KEY, "Reject a non-primitive sort key with its specified diagnostic.",
             _merger_example, _MERGER_CLIENT, _MERGER_FIXTURE, _merger_deviations),),
        "scb-log-query": (
            ("j4-log-strict-conflict", 4, _STRICT, "Report unequal canonical candidates as a runtime error without success output.",
             _log_example, _LOG_CLIENT, _LOG_FIXTURE, _log_deviations),),
    }
    proposals = []
    for case in cases.get(task_id, ()):
        if checkpoint >= case[1] and any(case[2] in text for text in requirements):
            args = (*case, _ETL_CLIENT, _ETL_FIXTURE, _etl_deviations) if task_id == "scb-etl-pipeline" else case
            proposals.append(_case(*args))
    return proposals
