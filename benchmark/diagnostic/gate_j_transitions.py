"""Local clients check migrations across failure and retry boundaries."""

import copy

_ROLLBACK = "If any operation fails, the entire migration must be rolled back"
_COLLISION = "Check for all destination collisions before moving any files (atomic validation)"

_DATABASE_CLIENT = '''
import json
import sqlite3
from pathlib import Path

def migrate(version, operations):
    Path("migration.json").write_text(json.dumps({"version": version, "description": "local migration", "operations": operations}))
    return run_cli("migrate", "migration.json", "store.db")

def snapshot():
    with sqlite3.connect("store.db") as db:
        fields = [item[1] for item in db.execute(f'PRAGMA table_info("{table}")')]
        rows = [list(row) for row in db.execute(f'SELECT * FROM "{table}" ORDER BY id')]
        versions = [item[0] for item in db.execute("SELECT version FROM _migrations ORDER BY version")]
    return {"fields": fields, "rows": rows, "versions": versions}

created = migrate(1, [{"type": "create_table", "table": table, "columns": [
    {"name": "id", "type": "INTEGER", "primary_key": True}, {"name": "value", "type": "INTEGER"}]}])
check(created.returncode == 0, 0, created.returncode, label="initial-migration", phase="execution")
with sqlite3.connect("store.db") as db:
    db.executemany(f'INSERT INTO "{table}" VALUES(?, ?)', enumerate(values, 1))
initial = {"fields": ["id", "value"], "rows": [[i, value] for i, value in enumerate(values, 1)], "versions": [1]}
before = snapshot()
check(before == initial, initial, before, label="initial-state")
change = {"type": "backfill_data", "table": table, "column": "value", "value": str(replacement)}
add = {"type": "add_column", "table": table, "column": {"name": "added", "type": "TEXT"}}
invalid = {"type": "add_column", "table": table, "column": {"name": "id", "type": "INTEGER"}}
failed = migrate(version, [change, add, invalid])
check(failed.returncode == 1, 1, failed.returncode, label="migration-failure", phase="execution")
observed = {"before": before, "returncode": failed.returncode, "after": snapshot()}
expected = {"before": initial, "returncode": 1, "after": initial}
check(observed == expected, expected, observed, label="rollback-state")
retry = migrate(version, [change, add])
check(retry.returncode == 0, 0, retry.returncode, label="migration-retry", phase="execution")
final = {"fields": ["id", "value", "added"], "rows": [[i, replacement, None] for i, _ in enumerate(values, 1)], "versions": sorted([1, version])}
observed = snapshot()
check(observed == final, final, observed, label="retry-state")
'''

_DATABASE_OPS = '''
import json, sqlite3, sys
from pathlib import Path
_, spec_path, db_path = sys.argv[1:]
spec = json.loads(Path(spec_path).read_text())

def statements(op):
    table = op['table']
    if op['type'] == 'create_table':
        return f'CREATE TABLE {table}(id INTEGER PRIMARY KEY, value INTEGER)'
    if op['type'] == 'add_column':
        column = op['column']
        return f'ALTER TABLE {table} ADD COLUMN {column["name"]} {column["type"]}'
    return f'UPDATE {table} SET {op["column"]}={op["value"]}'

db = sqlite3.connect(db_path)
db.execute('CREATE TABLE IF NOT EXISTS _migrations(version INTEGER PRIMARY KEY)')
db.commit()
queries = [statements(op) for op in spec['operations']]
record = ('INSERT INTO _migrations VALUES(?)', (spec['version'],))
'''
_DATABASE_REFERENCE = '''
try:
    db.execute('BEGIN')
    for query in queries:
        db.execute(query)
        if EARLY_COMMIT:
            db.commit()
            db.execute('BEGIN')
    db.execute(*record)
    db.commit()
except sqlite3.Error as error:
    db.rollback()
    if RECORD_FAILURE:
        db.execute(*record)
        db.commit()
    print(error, file=sys.stderr)
    sys.exit(1)
'''
_DATABASE_ALTERNATIVE = '''
# Preflight the complete sequence against an independent in-memory database.
shadow = sqlite3.connect(':memory:')
db.backup(shadow)
try:
    with shadow:
        for query in queries:
            shadow.execute(query)
        shadow.execute(*record)
except sqlite3.Error as error:
    print(error, file=sys.stderr)
    sys.exit(1)
shadow.backup(db)
'''


def _database_fixture(variant):
    source = _DATABASE_ALTERNATIVE if variant == "alternative" else (
        _DATABASE_REFERENCE.replace("EARLY_COMMIT", repr(variant == "partial-commit"))
        .replace("RECORD_FAILURE", repr(variant == "record-failure")))
    return {"main.py": _DATABASE_OPS + source}


_CONFIG_CLIENT = '''
import json
from pathlib import Path
root = Path("config")
for name, data in initial.items():
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
Path("rules.json").write_text(json.dumps(rules))

def snapshot():
    return {str(path.relative_to(root)): json.loads(path.read_text()) for path in root.rglob("*.json")}

before = snapshot()
failed = run_cli("rules.json", str(root))
check(failed.returncode == 1, 1, failed.returncode, label="collision-failure", phase="execution")
observed = {"before": before, "returncode": failed.returncode, "after": snapshot()}
expected = {"before": initial, "returncode": 1, "after": initial}
check(observed == expected, expected, observed, label="collision-state")
(root / collision).unlink()
retry = run_cli("rules.json", str(root))
check(retry.returncode == 0, 0, retry.returncode, label="collision-retry", phase="execution")
observed = snapshot()
check(observed == final, final, observed, label="relocated-state")
'''
_CONFIG_FIXTURE = '''
import json, sys
from pathlib import Path
rules = json.loads(Path(sys.argv[1]).read_text())
root = Path(sys.argv[2])
plan = []
for rule in rules.values():
    source_pattern = rule['path_pattern']
    before, after = source_pattern.split('$name')
    for source in sorted(root.glob(before + '*' + after)):
        name = str(source.relative_to(root))[len(before):-len(after)]
        target = root / rule['new_path'].replace('${name}', name)
        plan.append((source, target))

def fail():
    print('Error: destination already exists', file=sys.stderr)
    sys.exit(1)

if ALTERNATIVE:
    occupied = {path for path in root.rglob('*') if path.is_file()}
    if occupied.intersection(target for _, target in plan):
        fail()
    # Copy all original contents before publishing the relocation.
    contents = [(source, target, source.read_bytes()) for source, target in plan]
    for source, target, data in contents:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        source.unlink()
else:
    if not PARTIAL:
        for source, target in plan:
            if target.exists():
                if OVERWRITE:
                    target.write_bytes(source.read_bytes())
                fail()
    for source, target in plan:
        if target.exists():
            fail()
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
'''


def _config_fixture(variant):
    return {"main.py": (_CONFIG_FIXTURE.replace("ALTERNATIVE", repr(variant == "alternative"))
                        .replace("PARTIAL", repr(variant == "partial-move"))
                        .replace("OVERWRITE", repr(variant == "overwrite-collision")))}


def _database_example(transfer):
    table, values, version, replacement = ("parcels", [8, 3], 12, 4) if transfer else ("boxes", [2, 9], 7, 5)
    data = dict(table=table, values=values, version=version, replacement=replacement)
    initial = {"fields": ["id", "value"], "rows": [[i, value] for i, value in enumerate(values, 1)], "versions": [1]}
    partial = {"fields": ["id", "value", "added"], "rows": [[i, replacement, None] for i, _ in enumerate(values, 1)], "versions": [1]}
    recorded = {**initial, "versions": [1, version]}
    return data, initial, [("partial-commit", partial, "Earlier operations commit before the final failure."),
                           ("record-failure", recorded, "A failed migration is still recorded as applied.")]


def _config_example(transfer):
    source, destination, first, second = ("groups", "published", "east", "west") if transfer else ("staging", "live", "alpha", "beta")
    old_first, old_second = f"{source}/{first}/settings.json", f"{source}/{second}/settings.json"
    new_first, new_second = f"{destination}/{first}.json", f"{destination}/{second}.json"
    units = (7, 11, 4) if transfer else (2, 5, 8)
    initial = {name: {"units": count} for name, count in zip((old_first, old_second, new_second), units)}
    final = {new_first: initial[old_first], new_second: initial[old_second]}
    rules = {"move": {"type": "path_rename", "scope": "file", "path_pattern": f"{source}/$name/settings.json",
                      "new_path": f"{destination}/${{name}}.json"}}
    data = dict(initial=initial, final=final, collision=new_second, rules=rules)
    partial = copy.deepcopy(initial)
    partial[new_first] = partial.pop(old_first)
    overwritten = {**initial, new_second: initial[old_second]}
    return data, initial, [("partial-move", partial, "An earlier move occurs before collision validation."),
                           ("overwrite-collision", overwritten, "An existing destination is overwritten before failure.")]


def _proposal(kind, requirement, stage, client, example, fixture, labels, failure_label):
    def witness(data, transfer):
        code = "".join(f"{key} = {value!r}\n" for key, value in data.items()) + client
        return {"id": f"j5-{kind}" + ("-transfer" if transfer else ""), "requirement": requirement,
                "description": "Observe local persisted state before failure and after successful retry.", "code": code}

    data, expected, deviations = example(False)
    transfer, _, _ = example(True)
    return {"witness": witness(data, False), "required_labels": labels, "public_input": data,
            "origin_stage": stage, "improvement": "J5.transitions",
            "calibration": {"reference": fixture("clean"), "alternative": fixture("alternative"),
                            "mutations": [{"id": name, "files": fixture(name), "explanation": description,
                                           "fact": {"phase": "semantic", "label": failure_label, "complete": True,
                                                    "expected": {"before": expected, "returncode": 1, "after": expected},
                                                    "observed": {"before": expected, "returncode": 1, "after": observed}}}
                                          for name, observed, description in deviations],
                            "transfer": {"witness": witness(transfer, True), "required_labels": labels,
                                         "files": fixture("alternative"),
                                         "explanation": "Another set of names and persisted values exercises the same failure and retry guarantee."}}}



_TRACKED = "After the command completes (success, failure, or timeout), your service must resolve the globs"
_ENVIRONMENT = "named, reusable filesystem states that survive across executions"

_EXECUTION_CLIENT = '''
import http.client
import json
import shlex
import socket
import subprocess
import sys
import time

with socket.socket() as sock:
    sock.bind(('localhost', 0))
    port = sock.getsockname()[1]
server = subprocess.Popen([sys.executable, 'main.py', '--address', 'localhost', '--port', str(port)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def post(endpoint, payload):
    client = http.client.HTTPConnection('localhost', port, timeout=5)
    try:
        client.request('POST', endpoint, json.dumps(payload), {'Content-Type': 'application/json'})
        response = client.getresponse()
        result = json.loads(response.read())
        check(response.status == 201, 201, response.status, phase='execution')
        return result
    finally:
        client.close()

def execute(command):
    payload = {'command': command, 'track': [filename]}
    if environment_required:
        payload.update(environment=environment, force=True)
    result = post('/v1/execute', payload)
    check(result.get('exit_code') == 0, 0, result.get('exit_code'), phase='execution')
    check(result.get('timed_out') is False, False, result.get('timed_out'), phase='execution')
    return result

try:
    deadline = time.monotonic() + 5
    while True:
        try:
            with socket.create_connection(('localhost', port), timeout=.1):
                break
        except OSError:
            if time.monotonic() >= deadline or server.poll() is not None:
                raise RuntimeError('Local server not ready')
            time.sleep(.025)
    if environment_required:
        post('/v1/environment', {'name': environment, 'concurrency_mode': 'never', 'files': {filename: original}})
    write = 'printf %s ' + shlex.quote(contents) + ' > ' + shlex.quote(filename)
    read = 'cat ' + shlex.quote(filename)
    written = execute(write + ' && ' + read)
    expected = {'stdout': contents, 'files': {filename: contents}}
    observed = {key: written.get(key) for key in expected}
    check(observed == expected, expected, observed, label='written-content')
    if environment_required:
        reread = execute(read)
        reread_content = {key: reread.get(key) for key in expected}
        before = {'written': expected, 'reread': expected}
        after = {'written': observed, 'reread': reread_content}
        check(after == before, before, after, label='persisted-content')
finally:
    server.terminate()
    try:
        server.wait(timeout=2)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait(timeout=2)
'''

# Synthetic server: interpret only the two known forms of the local test's tiny
# file operations. Never execute arbitrary request commands in calibration.
_EXECUTION_FIXTURE = '''
import argparse
import json
import re
import shlex
import tempfile
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

parser = argparse.ArgumentParser()
parser.add_argument('--address')
parser.add_argument('--port', type=int)
args = parser.parse_args()
root = Path(tempfile.mkdtemp(dir='.'))
states = {}

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path == '/v1/environment':
            states[payload['name']] = dict(payload.get('files', {}))
            folder = root / payload['name']
            folder.mkdir()
            for name, value in states[payload['name']].items():
                (folder / name).write_text(value)
            self.reply({'name': payload['name'], 'concurrency_mode': 'never', 'files': {}})
            return
        tokens = shlex.split(payload['command'])
        filename = tokens[-1]
        if not re.fullmatch(r'[a-z]+[.]txt', filename):
            self.send_error(400)
            return
        writing = len(tokens) == 8 and tokens[:2] == ['printf', '%s'] and tokens[3:7] == ['>', filename, '&&', 'cat']
        if not writing and tokens != ['cat', filename]:
            self.send_error(400)
            return
        environment = payload.get('environment')
        if ALTERNATIVE:
            folder = root / environment if environment else root
            path = folder / filename
            if writing:
                path.write_text(tokens[2])
            value = path.read_text() if path.exists() else ''
        else:
            state = states[environment] if environment else {}
            value = tokens[2] if writing else state.get(filename, '')
            if writing and not LOST_STATE:
                state[filename] = value
        files = {filename: value}
        if CORRUPT_TRACK and writing:
            files[filename] = value + '!'
        if OMIT_TRACK and writing:
            files = {}
        self.reply({'exit_code': 0, 'timed_out': False, 'stdout': value, 'files': files})

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(201)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

HTTPServer((args.address, args.port), Handler).serve_forever()
'''


def _execution_fixture(variant):
    return {"main.py": (_EXECUTION_FIXTURE.replace("ALTERNATIVE", repr(variant == "alternative"))
                        .replace("CORRUPT_TRACK", repr(variant == "corrupt-track"))
                        .replace("OMIT_TRACK", repr(variant == "omit-track"))
                        .replace("LOST_STATE", repr(variant == "lost-state")))}


def _execution_proposal(checkpoint):
    persistent = checkpoint >= 6
    requirement = _ENVIRONMENT if persistent else _TRACKED
    labels = ["written-content", "persisted-content"] if persistent else ["written-content"]

    def example(transfer):
        filename, environment, original, contents = (("parcel.txt", "parcel-env", "old parcel", "several units") if transfer
                                                     else ("boxes.txt", "boxes-env", "empty boxes", "two cartons"))
        data = dict(filename=filename, environment=environment, original=original, contents=contents, environment_required=persistent)
        code = "".join(f"{key} = {value!r}\n" for key, value in data.items()) + _EXECUTION_CLIENT
        witness = {"id": "j5-" + ("environment-persistence" if persistent else "tracked-output") + ("-transfer" if transfer else ""),
                   "requirement": requirement, "description": "Write a local text artifact and independently observe command output and tracked content.", "code": code}
        return witness, data

    witness, data = example(False)
    transfer, _ = example(True)
    filename, contents = data["filename"], data["contents"]
    expected = {"stdout": contents, "files": {filename: contents}}
    deviations = [("corrupt-track", "written-content", expected, {**expected, "files": {filename: contents + "!"}},
                   "Tracked contents differ from the actual command output.")]
    if persistent:
        original = data["original"]
        deviations.append(("lost-state", "persisted-content", {"written": expected, "reread": expected},
                           {"written": expected, "reread": {"stdout": original, "files": {filename: original}}},
                           "An exclusive environment reverts to its original state before the next request."))
    else:
        deviations.append(("omit-track", "written-content", expected, {**expected, "files": {}},
                           "An existing matched file is absent from the returned tracking map."))
    return {"check": "j5-execution-state", "witness": witness, "required_labels": labels,
            "public_input": data, "origin_stage": 6 if persistent else 2,
            "improvement": "J5.transitions",
            "calibration": {"reference": _execution_fixture("clean"), "alternative": _execution_fixture("alternative"),
                            "mutations": [{"id": name, "files": _execution_fixture(name), "explanation": description,
                                           "fact": {"phase": "semantic", "label": label, "complete": True,
                                                    "expected": expected, "observed": observed}}
                                          for name, label, expected, observed, description in deviations],
                            "transfer": {"witness": transfer, "required_labels": labels, "files": _execution_fixture("alternative"),
                                         "explanation": "Another filename, environment name and text verify the same local state observations."}}}

def propose(task_id, checkpoint, requirements):
    if task_id == "scb-execution-server" and checkpoint >= 2:
        requirement = _ENVIRONMENT if checkpoint >= 6 else _TRACKED
        return [_execution_proposal(checkpoint)] if any(requirement in text for text in requirements) else []
    cases = (
        ("scb-database-migration", "migration-rollback", _ROLLBACK, 2, _DATABASE_CLIENT, _database_example,
         _database_fixture, ["initial-migration", "initial-state", "migration-failure", "migration-retry", "rollback-state", "retry-state"], "rollback-state"),
        ("scb-migrate-configs", "relocation-collision", _COLLISION, 4, _CONFIG_CLIENT, _config_example,
         _config_fixture, ["collision-failure", "collision-retry", "collision-state", "relocated-state"], "collision-state"),
    )
    return [_proposal(*case[1:]) for case in cases if case[0] == task_id and checkpoint >= case[3]
            and any(case[2] in text for text in requirements)]

