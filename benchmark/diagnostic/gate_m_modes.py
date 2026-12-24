"""Transfer mode-specific data and error observations to ETL rename pipelines."""

from gate_k_state import _proposal


_RENAME_ORDER = 'If multiple sources map to the same target, later mappings overwrite earlier ones'
_BAD_RENAME = '`rename`**: Source column must exist; missing source → `MISSING_COLUMN` error'

_CLIENT = '''
import json


def observe(args):
    result = run_cli(*args, input=json.dumps(REQUEST))
    body = json.loads(result.stdout)
    observed = {"returncode": result.returncode, "body": body}
    if body.get("status") == "error":
        # The public error wording after the prefix is unspecified.
        message = body.get("message")
        observed["body"] = {**body, "message": isinstance(message, str) and message.startswith("ETL_ERROR:")}
    return observed


normalized = observe([])
check(normalized == NORMALIZED, NORMALIZED, normalized, label="normalized-rename")
executed = observe(["--execute"])
check(executed == EXECUTED, EXECUTED, executed, label=EXECUTION_LABEL)
'''

# Synthetic implementation of the rename operations exercised in this witness.
# Both implementations accept the same request and evaluate mappings in input
# iteration order, unless a deliberate mutation changes that rule.
_FIXTURE = '''
import json
import sys


request = json.load(sys.stdin)
normalized = []
for step in request["pipeline"]["steps"]:
    if "mapping" in step:
        mapping = step["mapping"]
    else:
        mapping = {step["from"].strip(): step["to"].strip()}
    normalized.append({"op": step["op"].strip().lower(), "mapping": mapping})

if "--execute" not in sys.argv:
    print(json.dumps({"status": "ok", "normalized": {"steps": normalized}}))
    raise SystemExit(0)


def missing(index, source):
    path = f"pipeline.steps[{index}].mapping.{source}"
    if DEFECT == "wrong-error-path":
        path = f"pipeline.steps[{index}].mapping"
    print(json.dumps({"status": "error", "error_code": "MISSING_COLUMN",
                      "message": "ETL_ERROR: column missing", "path": path}))
    raise SystemExit(1)


def rename(row, mapping, index):
    pairs = list(mapping.items())
    if DEFECT == "sort-mappings":
        pairs.sort()
    for source, target in pairs:
        if source not in row:
            if DEFECT == "ignore-missing":
                continue
            missing(index, source)
        if DEFECT == "retain-source":
            value = row[source]
        else:
            value = row.pop(source)
        row[target] = value
    return row


rows = request["dataset"]
for index, step in enumerate(normalized):
    if ALTERNATIVE:
        rows = [rename(dict(row), step["mapping"], index) for row in rows]
    else:
        for row in rows:
            rename(row, step["mapping"], index)
print(json.dumps({"status": "ok", "data": rows,
                  "metrics": {"rows_in": len(request["dataset"]), "rows_out": len(rows)}}))
'''


def _fixture(variant):
    return {"main.py": f"ALTERNATIVE = {variant == 'alternative'!r}\nDEFECT = {variant!r}\n" + _FIXTURE}


def _success(rows):
    return {"returncode": 0, "body": {"status": "ok", "data": rows,
                                      "metrics": {"rows_in": len(rows), "rows_out": len(rows)}}}


def _request(transfer, rejected):
    field, renamed, first, last, target, missing, values = ("batch", "lot", " zeta ", " alpha ", "combined",
                                                           "absent", [11, 6, 8, 24]) if transfer else (
        "item", "code", " z ", " a ", "amount", "missing", [2, 9, 7, 3])
    rows = [{field: 1, first: values[0], last: values[1]}, {field: 2, first: values[2], last: values[3]}]
    mapping = {first: target, (missing if rejected else last): target}
    rename = {"op": " ReNaMe ", "from": f" {field} ", "to": f" {renamed} "}
    steps = [rename, {"op": "rename", "mapping": mapping}]
    normalized = {"returncode": 0, "body": {"status": "ok", "normalized": {"steps": [
        {"op": "rename", "mapping": {field: renamed}}, {"op": "rename", "mapping": mapping}]}}}
    if rejected:
        label = "rejected-rename"
        error = {"status": "error", "error_code": "MISSING_COLUMN", "message": True,
                 "path": f"pipeline.steps[1].mapping.{missing}"}
        executed = {"returncode": 1, "body": error}
        deviations = [
            ("wrong-error-path", "The rejected mapping does not identify its missing source key.", label, executed,
             {"returncode": 1, "body": {**error, "path": "pipeline.steps[1].mapping"}}),
            ("ignore-missing", "A missing source is ignored and partial rows are returned as success.", label, executed,
             _success([{renamed: row[field], target: row[first], last: row[last]} for row in rows]))]
    else:
        label = "executed-rename"
        executed = _success([{renamed: row[field], target: row[last]} for row in rows])
        deviations = [
            ("sort-mappings", "Sorting mapping keys reverses the intended collision winner.", label, executed,
             _success([{renamed: row[field], target: row[first]} for row in rows])),
            ("retain-source", "Rename copies into targets while wrongly retaining the source keys.", label, executed,
             _success([{**row, renamed: row[field], target: row[last]} for row in rows]))]
    return {"REQUEST": {"pipeline": {"steps": steps}, "dataset": rows}, "NORMALIZED": normalized,
            "EXECUTED": executed, "EXECUTION_LABEL": label}, deviations


def propose(task_id, checkpoint, requirements):
    if task_id != "scb-etl-pipeline" or checkpoint < 2:
        return []
    cases = (
        ("m7-etl-rename-order", _RENAME_ORDER, "Compare normalized mappings and executed last-wins collision values.",
         False, "executed-rename"),
        ("m7-etl-rename-error", _BAD_RENAME, "Normalize an admissible mapping and reject a missing source at execution.",
         True, "rejected-rename"),
    )
    proposals = []
    for name, quote, description, rejected, label in cases:
        if any(quote in text for text in requirements):
            proposal = _proposal(name, 2, "M7.transfer", quote, description, _CLIENT,
                                 lambda transfer: _request(transfer, rejected), _fixture,
                                 ["normalized-rename", label], ["k5-etl-modes", "j3-etl-rename"])
            proposals.append({**proposal, "precondition_labels": ["normalized-rename"], "answer_labels": [label]})
    return proposals
