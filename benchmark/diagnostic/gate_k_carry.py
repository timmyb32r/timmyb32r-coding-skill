"""Review earlier controls against the changed execution environment contract."""

from gate_j_state import _mutation, _witness
from gate_portfolio import fingerprint
from gate_third_carry import THIRD_CARRY_DISPOSITIONS


COMPONENT = "K7.carry"
_TASK = "scb-execution-server"
_QUOTE = "valid formats are dict of columns or list of rows, columns sorted lexographically."
_ENVIRONMENT = '"environment": "my-env"                    // required'
_RETAINED = "All previous behavior (structured file writes, compression, tracking, timeouts, stats, caching) remains unchanged"
# Exact original stage-3 w1 (including description and requirement). No other
# script with this ID is covered by this compatibility review.
_ORIGINAL = "3eb5966885a08b8908ed585f015139b727c46435f6f47b8aefa0aefc0c034e02"
_ADAPTATION = ("Checkpoint 6 requires a created environment. The adapted client creates an empty "
               "exclusive environment before execution and retains all original comparisons: "
               "successful execution, exact tracked file set, sparse CSV rows, CSV escaping, "
               "column-oriented TSV and lexicographic header ordering.")

_CLIENT = '''
import csv
import http.client
import io
import json
import socket
import subprocess
import sys
import time

with socket.socket() as sock:
    sock.bind(("localhost", 0))
    port = sock.getsockname()[1]
process = subprocess.Popen([sys.executable, "main.py", "--address", "localhost", "--port", str(port)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def request(path, payload):
    connection = http.client.HTTPConnection("localhost", port, timeout=4)
    try:
        connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()

try:
    deadline = time.monotonic() + 5
    while True:
        try:
            with socket.create_connection(("localhost", port), timeout=.2):
                break
        except OSError:
            if process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Server did not start")
            time.sleep(.05)
    created, _ = request("/v1/environment", {"name": ENVIRONMENT, "concurrency_mode": "never"})
    # Environment creation is a prerequisite. Its failure is not a comparison
    # of the preceding structured-file obligation.
    if created != 201:
        raise RuntimeError("Cannot establish empty execution environment")
    status, result = request("/v1/execute", {"command": "true", "environment": ENVIRONMENT,
                                           "files": FILES, "track": ["*.csv", "*.tsv"]})
    files = result.get("files", {})
    observed = {"status": status, "exit_code": result.get("exit_code"), "files": sorted(files)}
    for name in FILES:
        content = files.get(name)
        observed[name] = (list(csv.reader(io.StringIO(content), delimiter="\\t" if name.endswith(".tsv") else ","))
                          if isinstance(content, str) else None)
    check(observed == EXPECTED, EXPECTED, observed, label="public-result")
finally:
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)
'''

_FIXTURE = '''
import argparse
import csv
import io
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

parser = argparse.ArgumentParser()
parser.add_argument("--address", required=True)
parser.add_argument("--port", type=int, required=True)
args = parser.parse_args()


def serialize(data, delimiter):
    if isinstance(data, dict):
        fields = sorted(data) if DEFECT != "unsorted-columns" else list(data)
        records = [dict(zip(fields, values)) for values in zip(*(data[field] for field in fields))]
    else:
        records = data
        fields = sorted({key for row in records for key in row})
        if DEFECT == "first-row-fields":
            fields = sorted(records[0])
    buffer = io.StringIO(newline="")
    if ALTERNATIVE:
        writer = csv.DictWriter(buffer, fieldnames=fields, delimiter=delimiter, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    else:
        writer = csv.writer(buffer, delimiter=delimiter)
        writer.writerow(fields)
        writer.writerows([row.get(field, "") for field in fields] for row in records)
    return buffer.getvalue()


class Service(BaseHTTPRequestHandler):
    environments = set()

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/environment":
            if request["name"] in self.environments:
                self.reply(400, {"error": "Duplicate environment"})
                return
            self.environments.add(request["name"])
            self.reply(201, {"name": request["name"], "concurrency_mode": "never", "files": {}})
        elif self.path == "/v1/execute" and request.get("environment") in self.environments:
            assert request["command"] == "true"
            files = {name: serialize(data, "\\t" if name.endswith(".tsv") else ",")
                     for name, data in request["files"].items()}
            self.reply(201, {"exit_code": 0, "files": files})
        else:
            self.reply(400, {"error": "Invalid request"})

    def reply(self, status, value):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


HTTPServer((args.address, args.port), Service).serve_forever()
'''


def _files(variant):
    return {"main.py": f"ALTERNATIVE = {variant == 'alternative'!r}\nDEFECT = {variant!r}\n" + _FIXTURE}


def _example(transfer):
    if transfer:
        files = {"shipments.csv": [{"zone": "east, west", "date": 4}, {"owner": "Kai"},
                                   {"zone": 'near "north"', "date": 8}],
                 "counts.tsv": {"zone": ["east", "west"], "amount": [12, 14]}}
        expected = {"shipments.csv": [["date", "owner", "zone"], ["4", "", "east, west"],
                                      ["", "Kai", ""], ["8", "", 'near "north"']],
                    "counts.tsv": [["amount", "zone"], ["12", "east"], ["14", "west"]]}
    else:
        files = {"orders.csv": [{"note": "blue, green", "id": 5}, {"name": "Ana"},
                                {"note": 'size "medium"', "id": 2}],
                 "batches.tsv": {"tag": ["oak", "birch"], "count": [3, 7]}}
        expected = {"orders.csv": [["id", "name", "note"], ["5", "", "blue, green"],
                                  ["", "Ana", ""], ["2", "", 'size "medium"']],
                    "batches.tsv": [["count", "tag"], ["3", "oak"], ["7", "birch"]]}
    return {"ENVIRONMENT": "carry-transfer" if transfer else "carry-table", "FILES": files,
            "EXPECTED": {"status": 201, "exit_code": 0, "files": sorted(files), **expected}}


def _witness_for_example(example, name):
    return _witness(name, _QUOTE, "Compare sparse row CSV and column TSV after creating an empty environment.",
                    _CLIENT, example)


def _adapted_scenario(row):
    example = _example(False)
    expected = example["EXPECTED"]
    missing = {**expected, "orders.csv": [["id", "note"], ["5", "blue, green"], ["", ""],
                                         ["2", 'size "medium"']]}
    unsorted = {**expected, "batches.tsv": [["tag", "count"], ["oak", "3"], ["birch", "7"]]}
    transfer = _example(True)
    witness = _witness_for_example(example, "k7-environment-tabular")
    labels = ["public-result"]
    return {**row, "check": witness["id"], "status": "proposed", "kind": "witness", "reason": _ADAPTATION,
            "witness": witness, "required_labels": labels, "fingerprint": fingerprint([witness, labels]),
            "previous_fingerprint": row["fingerprint"],
            "supersedes": ["extra", "G2.carry-control", row["check"]], "public_input": example,
            "calibration": {"reference": _files("clean"), "alternative": _files("alternative"),
                            "mutations": [_mutation("first-row-fields", _files("first-row-fields"),
                                                    "Sparse later rows contribute new CSV column names.",
                                                    "public-result", expected, missing),
                                          _mutation("unsorted-columns", _files("unsorted-columns"),
                                                    "Column-oriented TSV headers are lexicographic.",
                                                    "public-result", expected, unsorted)],
                            "transfer": {"witness": _witness_for_example(transfer, witness["id"] + "-transfer"),
                                         "files": _files("alternative"), "required_labels": labels,
                                         "explanation": "Separate row data, column names, and environment name."}}}


def _reviewed_rows(task_id, stage, control):
    if task_id != _TASK or stage["contract"]["checkpoint"] != 6:
        return []
    requirements = stage["contract"]["requirements"]
    if not all(any(quote in spec for spec in requirements) for quote in (_QUOTE, _ENVIRONMENT, _RETAINED)):
        return []
    earlier = _earlier_adaptations(control)
    return [row for row in control["rows"] if row.get("fingerprint") == _ORIGINAL
            and row.get("origin_stage") == 3 and row.get("required_labels") == ["public-result"]
            and row["status"] == "inconclusive" and ("extra", "G2.carry-control", row["check"]) not in earlier]


def _earlier_adaptations(control):
    return {tuple(row["supersedes"]): row for source in ("additions", "third_additions")
            for row in control.get(source, []) if "supersedes" in row}


def proposals(task_id, stage, control):
    """Return independently screened adaptations without editing the earlier control plan."""
    rows = [_adapted_scenario(row) for row in _reviewed_rows(task_id, stage, control)]
    return rows or [{"check": COMPONENT, "status": "not_applicable",
                     "reason": "No independently reviewed complete adaptation for this public stage"}]


def dispositions(task_id, stage, control):
    """Explain the fate of each earlier control absent from the current stage."""
    adapted = {row["check"] for row in _reviewed_rows(task_id, stage, control)}
    additions = _earlier_adaptations(control)
    checkpoint = stage["contract"]["checkpoint"]
    result = []
    for row in control["rows"]:
        if "fingerprint" not in row:
            continue
        earlier = additions.get(("extra", "G2.carry-control", row["check"]))
        status, reason = "unresolved", row["reason"]
        if row["check"] in adapted:
            status, reason = "adaptation_proposed", _ADAPTATION
        elif earlier is not None:
            status, reason = "earlier_review", earlier["reason"]
        elif row["status"] == "proposed":
            status = "earlier_review"
        elif task_id == _TASK:
            prior_review = THIRD_CARRY_DISPOSITIONS.get(row["check"])
            if prior_review and checkpoint in prior_review[0]:
                status, reason = "contract_changed", prior_review[1]
            elif checkpoint == 6:
                reason = "Checkpoint 6 requires a named environment; no complete adapted comparison has been registered."
        result.append({"check": row["check"], "origin_stage": row["origin_stage"],
                       "fingerprint": row["fingerprint"], "original_status": row["status"],
                       "original_reason": row["reason"], "disposition": status, "reason": reason})
    return result
