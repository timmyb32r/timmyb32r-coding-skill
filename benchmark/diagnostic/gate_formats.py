"""Read structured execution-server files through an independent recipient."""

_ROWS = "`.jsonl`, `.ndjson`, `.csv`, `.tsv` (valid formats are dict of columns or list of rows, columns sorted lexographically.)"
_COMPRESSION = "Compression: `.gz`, `.bz2` (can be combined with base extensions, e.g., `file.csv.gz`)"
_ENVIRONMENT = "Augmented to require a persistent environment and respect its concurrency mode."

_CLIENT = '''
import base64
import bz2
import csv
import gzip
import http.client
import io
import json
import shlex
import socket
import subprocess
import sys
import time

with socket.socket() as sock:
    sock.bind(("localhost", 0))
    port = sock.getsockname()[1]
server = subprocess.Popen([sys.executable, "main.py", "--address", "localhost", "--port", str(port)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def post(endpoint, payload):
    client = http.client.HTTPConnection("localhost", port, timeout=5)
    try:
        client.request("POST", endpoint, json.dumps(payload), {"Content-Type": "application/json"})
        response = client.getresponse()
        result = json.loads(response.read())
        check(response.status == 201, 201, response.status, phase="execution")
        return result
    finally:
        client.close()

try:
    deadline = time.monotonic() + 5
    while True:
        try:
            with socket.create_connection(("localhost", port), timeout=.1):
                break
        except OSError:
            if time.monotonic() >= deadline or server.poll() is not None:
                raise RuntimeError("Server not ready")
            time.sleep(.025)
    payload = {"files": {filename: value}}
    if environment_required:
        post("/v1/environment", {"name": "format-recipient"})
        payload["environment"] = "format-recipient"
    # Return the exact file bytes as printable ASCII, without relying on track's text conversion.
    reader = "import base64;from pathlib import Path;print(base64.b64encode(Path(" + repr(filename) + ").read_bytes()).decode('ascii'))"
    payload["command"] = shlex.quote(sys.executable) + " -c " + shlex.quote(reader)
    result = post("/v1/execute", payload)
    check(result.get("exit_code") == 0, 0, result.get("exit_code"), phase="execution")
    raw = base64.b64decode(result["stdout"].strip(), validate=True)
    if filename.endswith(".gz"):
        raw = gzip.decompress(raw)
    elif filename.endswith(".bz2"):
        raw = bz2.decompress(raw)
    text = raw.decode("utf-8")
    if delimiter is None:
        observed = [json.loads(line) for line in text.splitlines()]
    else:
        observed = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
    # JSON comparison preserves the distinction between Python's equal values False and 0.
    check(json.dumps(observed, sort_keys=True) == json.dumps(expected, sort_keys=True),
          expected, observed, label="records")
finally:
    server.terminate()
    try:
        server.wait(timeout=2)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait(timeout=2)
'''

# Small manufactured serializers, using actual files. The alternate implementation uses
# DictWriter and builds columns with zip; the reference uses positional CSV rows and indexing.
_SERVER = '''
import argparse
import bz2
import csv
import gzip
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import shlex
import subprocess
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--address", required=True)
args = parser.parse_args()


def serialize(filename, value):
    if isinstance(value, dict):
        if alternate:
            rows = [dict(zip(value, fields)) for fields in zip(*value.values())]
        else:
            rows = [{key: value[key][index] for key in value}
                    for index in range(len(next(iter(value.values()))))]
    else:
        rows = value
    base = filename.removesuffix(".gz").removesuffix(".bz2")
    if base.endswith((".csv", ".tsv")):
        delimiter = "\\t" if base.endswith(".tsv") else ","
        header = sorted({key for row in rows for key in row})
        if defect == "reverse-columns":
            header.reverse()
        stream = io.StringIO(newline="")
        rest = "replacement" if defect == "fill-missing" else ""
        if alternate:
            writer = csv.DictWriter(stream, fieldnames=header, restval=rest,
                                    delimiter=delimiter, quoting=csv.QUOTE_ALL)
            writer.writeheader()
            writer.writerows(rows)
        else:
            writer = csv.writer(stream, delimiter=delimiter, lineterminator="\\n")
            writer.writerow(header)
            writer.writerows([[row.get(key, rest) for key in header] for row in rows])
        data = stream.getvalue().encode("utf-8")
    else:
        if defect == "fill-missing":
            keys = {key for row in rows for key in row}
            rows = [{key: row.get(key) for key in keys} for row in rows]
        if defect == "false-as-zero":
            rows = [{key: (0 if val is False else val) for key, val in row.items()} for row in rows]
        if defect == "drop-record":
            rows = rows[:-1]
        if alternate:
            data = "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\\n"
                           for row in rows).encode("utf-8")
        else:
            data = "".join(json.dumps(row) + "\\n" for row in rows).encode("utf-8")
    if filename.endswith(".gz"):
        return gzip.compress(data)
    if filename.endswith(".bz2"):
        return bz2.compress(data)
    return data


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/environment":
            result = {"name": body["name"]}
        else:
            with tempfile.TemporaryDirectory() as directory:
                for name, value in body["files"].items():
                    Path(directory, name).write_bytes(serialize(name, value))
                command = shlex.split(body["command"])
                process = subprocess.run(command, cwd=directory, text=True, capture_output=True, timeout=3)
                result = {"exit_code": process.returncode, "stdout": process.stdout}
        response = json.dumps(result).encode("utf-8")
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


HTTPServer((args.address, args.port), Handler).serve_forever()
'''


def _server_files(*, alternate=False, defect=None):
    return {"main.py": f"alternate = {alternate!r}\ndefect = {defect!r}\n" + _SERVER}


def _witness(identifier, quote, filename, value, expected, delimiter, environment_required):
    assignments = {"filename": filename, "value": value, "expected": expected,
                   "delimiter": delimiter, "environment_required": environment_required}
    code = "\n".join(f"{key} = {item!r}" for key, item in assignments.items()) + "\n" + _CLIENT
    return {"id": identifier, "requirement": quote,
            "description": f"Decode actual {filename} bytes and compare every record with its independent expectation.",
            "code": code}


def _mutation(identifier, defect, expected, observed, explanation):
    return {"id": identifier, "files": _server_files(defect=defect), "explanation": explanation,
            "fact": {"phase": "semantic", "label": "records", "complete": True,
                     "expected": expected, "observed": observed}}


def _scenario(identifier, quote, filename, value, expected, delimiter, required, mutations, transfer):
    witness = _witness(identifier, quote, filename, value, expected, delimiter, required)
    transfer_name, transfer_value, transfer_expected, transfer_delimiter = transfer
    transfer_witness = _witness(identifier + "-transfer", quote, transfer_name, transfer_value,
                                transfer_expected, transfer_delimiter, required)
    return {
        "witness": witness, "required_labels": ["records"], "origin_stage": 3,
        "public_input": {"filename": filename, "value": value},
        "reason": "Read exact file bytes, unpack if requested and compare the decoded records.",
        "calibration": {"reference": _server_files(), "alternative": _server_files(alternate=True),
                        "mutations": mutations,
                        "transfer": {"files": _server_files(alternate=True), "witness": transfer_witness,
                                     "required_labels": ["records"],
                                     "explanation": "Exchange the format and field order using a second independent input."}},
    }


def _json_lines_scenarios(required):
    rows = [{"z": "zero", "a": 0}, {"z": "nil", "a": None}, {"z": "false", "a": False},
            {"z": "blank", "a": ""}, {"z": "omitted"}]
    complete_rows = rows[:-1]
    columns = {"z": ["zero", "nil", "false", "blank"], "a": [0, None, False, ""]}
    transfer_rows = [{"b": False, "m": "new"}, {"m": "absent"}, {"m": "empty", "b": ""}]
    scenarios = []
    for suffix in ("jsonl", "ndjson", "jsonl.gz", "jsonl.bz2"):
        quote = _COMPRESSION if "." in suffix else _ROWS
        mutations = [
            _mutation("fill-omitted", "fill-missing", rows, [*rows[:-1], {"z": "omitted", "a": None}],
                      "A missing key has been synthesized with a null value."),
            _mutation("lose-record", "drop-record", rows, rows[:-1],
                      "A whole record is discarded before writing the file bytes."),
        ]
        transfer_suffix = "ndjson" if suffix.startswith("jsonl") else "jsonl"
        if "." in suffix:
            transfer_suffix += "." + suffix.split(".")[-1]
        scenarios.append(_scenario("formats-" + suffix.replace(".", "-") + "-rows", quote,
                                   "events." + suffix, rows, rows, None, required, mutations,
                                   ("other." + transfer_suffix, transfer_rows, transfer_rows, None)))
    mutations = [
        _mutation("false-as-zero", "false-as-zero", complete_rows,
                  [*complete_rows[:2], {"z": "false", "a": 0}, complete_rows[-1]],
                  "A boolean is replaced with an integer during column reconstruction."),
        _mutation("lose-record", "drop-record", complete_rows, complete_rows[:-1],
                  "The last aligned row was dropped."),
    ]
    scenarios.append(_scenario("formats-jsonl-columns", _ROWS, "events.jsonl", columns,
                               complete_rows, None, required, mutations,
                               ("other.ndjson", {"m": ["x", "y"], "b": [None, False]},
                                [{"m": "x", "b": None}, {"m": "y", "b": False}], None)))
    return scenarios


def _table_scenarios(required):
    rows = [{"z": "c,d", "a": "present"}, {"a": "", "z": "tab\tinside"}, {"z": "spare"}]
    expected = [["a", "z"], ["present", "c,d"], ["", "tab\tinside"], ["", "spare"]]
    mutations = [
        _mutation("fill-omitted", "fill-missing", expected,
                  [*expected[:-1], ["replacement", "spare"]],
                  "The missing table cell is filled with invented text."),
        _mutation("reverse-columns", "reverse-columns", expected, [row[::-1] for row in expected],
                  "Header and cells are emitted in reverse lexicographical order."),
    ]
    transfer_rows = {"z": ["bar", "one\ttwo"], "a": ["x,y", ""]}
    transfer_expected = [["a", "z"], ["x,y", "bar"], ["", "one\ttwo"]]
    return [_scenario("formats-" + suffix + "-rows", _ROWS, "table." + suffix, rows, expected,
                      delimiter, required, mutations,
                      ("other." + other, transfer_rows, transfer_expected, other_delimiter))
            for suffix, delimiter, other, other_delimiter in (("csv", ",", "tsv", "\t"),
                                                             ("tsv", "\t", "csv", ","))]


def propose(checkpoint, requirements):
    """Use only introduced, publicly specified formats and required API arguments."""
    if checkpoint < 3 or not any(_ROWS in spec for spec in requirements):
        return [{"check": "formats-structured", "status": "not_applicable",
                 "reason": "No active structured row/column file serialization requirement."}]
    required = any(_ENVIRONMENT in spec for spec in requirements)
    scenarios = _json_lines_scenarios(required) + _table_scenarios(required)
    if not any(_COMPRESSION in spec for spec in requirements):
        scenarios = [scenario for scenario in scenarios if scenario["witness"]["requirement"] != _COMPRESSION]
        scenarios.append({"check": "formats-compression", "status": "not_applicable",
                          "reason": "No explicit compression requirement."})
    return scenarios + [
        {"check": "formats-cell-typing", "status": "hypothesis",
         "reason": "Delimited text examples specify empty missing cells but no representation of null or boolean cells."},
        {"check": "formats-yaml-structured", "status": "hypothesis",
         "reason": "No independent YAML decoder is provided by the witness standard-library environment."},
    ]
