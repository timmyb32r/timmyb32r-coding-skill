"""State created through public commands and reused by later invocations."""

_VAULT_CHANGE = "Existing entry, changed tracked value | Append new history entry at sync timestamp"
_VAULT_REPEAT = "Existing entry, unchanged tracked value | No new history entry for that field"
_VAULT_REMOVAL = "Removal handling | Never delete entry from `catalog.json`"
_VAULT_RESTORE = "Previously removed entry reappears | Append `removed: false` at sync timestamp"
_VAULT_NULL = "between `null` and a numeric value is a change; identical values produce no new"
_VAULT_SKIP = "Skip download phase; fetch and persist metadata only"
_BACKUP = "Files are compared using SHA-256 hashes - if a file's content hasn't changed, it's skipped."
_FORMAT_REMOTE = "<source>/media/<entry_id>.<format>"
_FORMAT_EXT = "Extension = format string"
_FORMAT_CANDIDATE = "Only entries without a corresponding media file in `<vault>/media/` are candidates"
_FORMAT_OVERRIDE = "Use override string as extension"


def _contains(requirements, *quotes):
    return all(any(quote in specification for specification in requirements) for quote in quotes)


def _witness(name, quote, description, script, parameters):
    settings = "\n".join(f"{key} = {value!r}" for key, value in parameters.items())
    return {"id": name, "requirement": quote, "description": description, "code": settings + "\n" + script}


def _mutation(identifier, files, explanation, label, expected, observed):
    return {"id": identifier, "files": files, "explanation": explanation,
            "fact": {"phase": "semantic", "label": label, "complete": True,
                     "expected": expected, "observed": observed}}


def _proposal(name, stage, quote, description, script, parameters, transfer_parameters, labels, files, mutations):
    witness = _witness(name, quote, description, script, parameters)
    transfer = _witness(name + "-transfer", quote, description, script, transfer_parameters)
    return {"improvement": "J2.state", "origin_stage": stage, "witness": witness,
            "public_input": parameters, "required_labels": labels,
            "calibration": {"reference": files("clean"), "alternative": files("alternative"),
                            "mutations": mutations,
                            "transfer": {"witness": transfer, "files": files("alternative"),
                                         "required_labels": labels,
                                         "explanation": "Separate names and values exercise the same persisted-state contract."}}}


_VAULT_CLIENT = '''
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

entry = dict(id=ENTRY, title=TITLE, published="2024-01-02T00:00:00", width=12,
             height=13, description="local description", likes=None, views=2, preview="local-preview")
rows = [entry]

class Source(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/feed":
            self.send_error(404)
            return
        payload = json.dumps(dict(episodes=rows, streams=[], clips=[])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        pass


def compare(label, expected, observed):
    check(expected == observed, expected, observed, label=label)


def sync():
    run_cli("sync", VAULT, *OPTIONS, expected_returncode=0)
    catalog = json.loads((Path(VAULT) / "catalog.json").read_text())
    entries = catalog["episodes"]
    compare("retained-entry", [ENTRY], [item["id"] for item in entries])
    return entries[0]


def values(item, field):
    return [value for _, value in sorted(item[field].items())]


server = ThreadingHTTPServer(("localhost", 0), Source)
thread = Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    run_cli("init", VAULT, f"http://localhost:{server.server_port}/feed", expected_returncode=0)
    initial = sync()
    compare("initial-likes", [None], values(initial, "likes"))
    compare("initial-removed", [False], values(initial, "removed"))
    entry["likes"] = LIKES
    changed = sync()
    compare("changed-likes", [None, LIKES], values(changed, "likes"))
    compare("first-observation-kept", True, all(changed["likes"].get(key, LIKES) is None for key in initial["likes"]))
    repeated = sync()
    fields = ("title", "description", "views", "likes", "preview", "removed")
    compare("unchanged-history", True, all(repeated[field] == changed[field] for field in fields))
    rows.clear()
    removed = sync()
    compare("removed-history", [False, True], values(removed, "removed"))
    rows.append(entry)
    entry["likes"] = None
    restored = sync()
    compare("restored-history", [False, True, False], values(restored, "removed"))
    compare("restored-likes", [None, LIKES, None], values(restored, "likes"))
    repeated_restoration = sync()
    compare("repeat-restoration", True, all(repeated_restoration[field] == restored[field] for field in fields))
finally:
    server.shutdown()
    server.server_close()
'''

_VAULT_FIXTURE = '''
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import sys
from urllib.request import urlopen

_, command, name, *options = sys.argv
root = Path(name)
path = root / "catalog.json"
if command == "init":
    root.mkdir()
    path.write_text(json.dumps(dict(version=3, source=options[0], episodes=[], streams=[], clips=[])))
    sys.exit(0)
state = json.loads(path.read_text())
with urlopen(state["source"]) as response:
    incoming = json.load(response)["episodes"]
fields = ("title", "description", "views", "likes", "preview", "removed")
old = {item["id"]: item for item in state["episodes"]}
keys = [datetime.fromisoformat(key) for item in old.values() for field in fields for key in item[field]]
now = datetime.now().replace(microsecond=0)
if keys:
    now = max(now, max(keys) + timedelta(seconds=1))
stamp = now.isoformat()
updates = {row["id"]: {**row, "removed": False} for row in incoming}
for identifier in old.keys() - updates.keys():
    updates[identifier] = {"removed": True}
for identifier, row in updates.items():
    if identifier not in old:
        item = {key: row[key] for key in ("id", "published", "width", "height")}
        item["annotations"] = []
        item.update({field: {stamp: row[field]} for field in fields})
        old[identifier] = item
        continue
    for field in fields:
        if field not in row:
            continue
        history = old[identifier][field]
        if history[max(history)] != row[field] or MODE == "append-unchanged":
            if MODE == "replace-history":
                history.clear()
            history[stamp] = row[field]
state["episodes"] = list(old.values())
shutil.copyfile(path, root / "catalog.bak")
path.write_text(json.dumps(state))
'''


def _vault_files(mode):
    program = _VAULT_FIXTURE
    if mode == "alternative":
        program = program.replace('            history[stamp] = row[field]',
                                  '            old[identifier][field] = dict(history, **{stamp: row[field]})')
        program = program.replace('json.dumps(state))', 'json.dumps(state, sort_keys=True, indent=2))')
    return {"main.py": f"MODE = {mode!r}\n" + program}


def _vault(checkpoint):
    parameters = {"VAULT": "collection", "ENTRY": "cedar", "TITLE": "Local recital", "LIKES": 14,
                  "OPTIONS": ["--skip-download"] if checkpoint >= 3 else []}
    transfer = {**parameters, "VAULT": "archive", "ENTRY": "opal", "TITLE": "Studio notes", "LIKES": 0}
    mutations = [
        _mutation("replace-history", _vault_files("replace-history"), "Updating a saved value discards its previous observation.",
                  "changed-likes", [None, 14], [14]),
        _mutation("append-unchanged", _vault_files("append-unchanged"), "An identical source observation creates another history point.",
                  "unchanged-history", True, False),
    ]
    labels = ["retained-entry", "initial-likes", "initial-removed", "changed-likes", "first-observation-kept",
              "unchanged-history", "removed-history", "restored-history", "restored-likes", "repeat-restoration"]
    return _proposal("j2-vault-history", 1, _VAULT_CHANGE,
                     "Create a vault and sync changing, repeated, absent and restored source entries; inspect saved history after each successful sync.",
                     _VAULT_CLIENT, parameters, transfer, labels, _vault_files, mutations)


_BACKUP_CLIENT = '''
import json
from pathlib import Path
import tempfile


def compare(label, expected, observed):
    check(expected == observed, expected, observed, label=label)


def snapshot(destination, paths):
    return {name: (destination / name).read_bytes().hex() if (destination / name).is_file() else None
            for name in paths}


def run(root, expected, suffix):
    result = run_cli("--schedule", str(root / "schedule.yaml"), "--mount", str(root / "source"),
                     "--backup", str(root / "backup"), "--now", "2025-02-13T04:30:00Z", "--duration", "0",
                     expected_returncode=0)
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    actual = sorted([event["event"], event["path"]] for event in events
                    if event.get("event") in {"FILE_BACKED_UP", "FILE_SKIPPED_UNCHANGED"})
    compare("actions-" + suffix, sorted(expected), actual)


with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    files = root / "source"
    files.mkdir()
    for name, value in CONTENTS.items():
        path = files / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode())
    schedule = dict(version=1, timezone="UTC", jobs=[dict(id=JOB, source="mount://", destination="backup://store",
                    when=dict(kind="daily", at="04:30"), strategy=dict(kind="full"))])
    (root / "schedule.yaml").write_text(json.dumps(schedule))
    destination = root / "backup" / "store" / JOB
    changed = next(iter(CONTENTS))
    run(root, [["FILE_BACKED_UP", name] for name in CONTENTS], "initial")
    compare("bytes-initial", {name: data.encode().hex() for name, data in CONTENTS.items()}, snapshot(destination, CONTENTS))
    (files / changed).write_bytes(REPLACEMENT.encode())
    expected = {**CONTENTS, changed: REPLACEMENT}
    run(root, [["FILE_BACKED_UP" if name == changed else "FILE_SKIPPED_UNCHANGED", name] for name in CONTENTS], "changed")
    compare("bytes-changed", {name: data.encode().hex() for name, data in expected.items()}, snapshot(destination, expected))
    run(root, [["FILE_SKIPPED_UNCHANGED", name] for name in CONTENTS], "repeat")
    compare("bytes-repeat", {name: data.encode().hex() for name, data in expected.items()}, snapshot(destination, expected))
'''

_BACKUP_FIXTURE = '''
import argparse
import hashlib
import json
from pathlib import Path

parser = argparse.ArgumentParser()
for key in ("schedule", "mount", "backup", "now", "duration"):
    parser.add_argument("--" + key, required=True)
args = parser.parse_args()
job, = json.loads(Path(args.schedule).read_text())["jobs"]
source = Path(args.mount)
destination = Path(args.backup) / job["destination"].split("://", 1)[1] / job["id"]
for path in sorted(source.rglob("*")):
    if not path.is_file():
        continue
    name = path.relative_to(source)
    target = destination / name
    data = path.read_bytes()
    same = target.is_file() and (COMPARISON)
    if same:
        event = dict(event="FILE_SKIPPED_UNCHANGED", path=name.as_posix(), job_id=job["id"],
                     hash="sha256:" + hashlib.sha256(data).hexdigest())
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        event = dict(event="FILE_BACKED_UP", path=name.as_posix(), job_id=job["id"], size=len(data),
                     checksum="sha256:" + hashlib.sha256(data).hexdigest())
    print(json.dumps(event))
'''


def _backup_files(mode):
    comparison = {"clean": "hashlib.sha256(target.read_bytes()).digest() == hashlib.sha256(data).digest()",
                  "alternative": "target.read_bytes() == data", "size-only": "target.stat().st_size == len(data)",
                  "always-copy": "False"}[mode]
    return {"main.py": _BACKUP_FIXTURE.replace("COMPARISON", comparison)}


def _backup():
    parameters = {"JOB": "office", "CONTENTS": {"notes.txt": "March", "draft/paper.txt": "review"}, "REPLACEMENT": "April"}
    transfer = {"JOB": "records", "CONTENTS": {"prices.csv": "100", "old/report.txt": "history"}, "REPLACEMENT": "200"}
    expected = [["FILE_BACKED_UP", "notes.txt"], ["FILE_SKIPPED_UNCHANGED", "draft/paper.txt"]]
    mutations = [
        _mutation("size-only", _backup_files("size-only"), "Same-size modified content is falsely skipped.",
                  "actions-changed", expected, [["FILE_SKIPPED_UNCHANGED", "draft/paper.txt"], ["FILE_SKIPPED_UNCHANGED", "notes.txt"]]),
        _mutation("always-copy", _backup_files("always-copy"), "An unchanged saved file is backed up again.",
                  "actions-changed", expected, [["FILE_BACKED_UP", "draft/paper.txt"], ["FILE_BACKED_UP", "notes.txt"]]),
    ]
    labels = ["actions-initial", "bytes-initial", "actions-changed", "bytes-changed", "actions-repeat", "bytes-repeat"]
    return _proposal("j2-backup-incremental", 3, _BACKUP,
                     "Make a full backup, change one same-size file, then repeat; compare backup contents and public action events.",
                     _BACKUP_CLIENT, parameters, transfer, labels, _backup_files, mutations)


def propose(task_id, checkpoint, requirements):
    if task_id == "scb-mvvault" and checkpoint >= 1:
        proposals = []
        if _contains(requirements, _VAULT_CHANGE, _VAULT_REPEAT, _VAULT_REMOVAL, _VAULT_RESTORE, _VAULT_NULL):
            if checkpoint < 3 or _contains(requirements, _VAULT_SKIP):
                proposals.append(_vault(checkpoint))
        if checkpoint >= 3 and _contains(requirements, _FORMAT_REMOTE, _FORMAT_EXT, _FORMAT_CANDIDATE, _FORMAT_OVERRIDE):
            proposals.append(_format())
        return proposals
    if task_id == "scb-file-backup" and checkpoint >= 3 and _contains(requirements, _BACKUP):
        return [_backup()]
    return []


_FORMAT_CLIENT = '''
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

entry = dict(id=ENTRY, title="Local movie", published="2024-01-02T00:00:00", width=12,
             height=13, description="Local asset", likes=None, views=2, preview="local-preview")
requests = []
asset = CONTENT.encode()

class Source(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/feed":
            body = json.dumps(dict(episodes=[entry], streams=[], clips=[])).encode()
            content_type = "application/json"
        elif self.path.startswith("/feed/media/"):
            requests.append(self.path)
            if self.path not in {f"/feed/media/{ENTRY}.{extension}" for extension in FORMATS}:
                self.send_error(404)
                return
            body = asset
            content_type = "video/mp4"
        elif self.path == f"/feed/preview/{ENTRY}":
            body = b"local image"
            content_type = "image/png"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def compare(label, expected, observed):
    check(expected == observed, expected, observed, label=label)


def saved_files(root, extension):
    return sorted(path.read_bytes().hex() for path in (root / "media").glob("*")
                  if path.is_file() and ENTRY in path.name and path.name.endswith("." + extension))


server = ThreadingHTTPServer(("localhost", 0), Source)
thread = Thread(target=server.serve_forever, daemon=True)
thread.start()
try:
    for number, extension in enumerate(FORMATS):
        vault = Path(VAULT + str(number))
        run_cli("init", str(vault), f"http://localhost:{server.server_port}/feed", expected_returncode=0)
        arguments = ("sync", str(vault), "--format=" + extension)
        requests.clear()
        run_cli(*arguments, expected_returncode=0)
        compare("format-source", [f"/feed/media/{ENTRY}.{extension}"], sorted(set(requests)))
        first_saved = saved_files(vault, extension)
        compare("format-saved", [asset.hex()], first_saved)
        requests.clear()
        run_cli(*arguments, expected_returncode=0)
        compare("format-repeat-requests", {"first_saved": [asset.hex()], "repeat_requests": []},
                {"first_saved": first_saved, "repeat_requests": requests})
        compare("format-repeat-bytes", [asset.hex()], saved_files(vault, extension))
finally:
    server.shutdown()
    server.server_close()
'''

# The synthetic downloader handles only the public init, metadata and media
# operations used by this local example. Neither filenames nor content are
# taken from the expected observations.
_FORMAT_FIXTURE = '''
media = root / "media"
media.mkdir(exist_ok=True)
source = state["source"]
format_name = next(option.split("=", 1)[1] for option in options if option.startswith("--format="))
for entry in state["episodes"]:
    identifier = entry["id"]
    if ALREADY_SAVED:
        continue
    with urlopen(source + "/media/" + identifier + "." + format_name) as response:
        payload = response.read()
    (media / (FILENAME)).write_bytes(payload)
'''


def _format_files(mode):
    already_saved = 'any(identifier in file.name for file in media.iterdir())'
    filename = 'identifier + "." + format_name'
    if mode == "alternative":
        already_saved = 'any(file.is_file() and identifier in file.name for file in media.glob("*"))'
        filename = '"archived-" + identifier + "." + format_name'
    elif mode == "default-extension":
        filename = 'identifier + ".mp4"'
    elif mode == "fixed-candidate-extension":
        already_saved = 'any(identifier in file.name and file.suffix == ".mp4" for file in media.iterdir())'
    metadata = _vault_files("alternative" if mode == "alternative" else "clean")["main.py"]
    downloads = _FORMAT_FIXTURE.replace("ALREADY_SAVED", already_saved).replace("FILENAME", filename)
    return {"main.py": metadata + downloads}


def _format():
    parameters = {"ENTRY": "cedar", "VAULT": "collection", "CONTENT": "local-movie-data", "FORMATS": ["archive.bin", "webm"]}
    transfer = {"ENTRY": "larch", "VAULT": "studio", "CONTENT": "another-local-asset", "FORMATS": ["mkv", "media.raw"]}
    labels = ["format-source", "format-saved", "format-repeat-requests", "format-repeat-bytes"]
    mutations = [
        _mutation("default-extension", _format_files("default-extension"),
                  "A successful override download uses the HTTP content type instead of the format extension.",
                  "format-saved", [parameters["CONTENT"].encode().hex()], []),
        _mutation("fixed-candidate-extension", _format_files("fixed-candidate-extension"),
                  "A saved override file is invisible to candidate selection based only on mp4.",
                  "format-repeat-requests", {"first_saved": [parameters["CONTENT"].encode().hex()], "repeat_requests": []},
                  {"first_saved": [parameters["CONTENT"].encode().hex()], "repeat_requests": ["/feed/media/cedar.archive.bin"]}),
    ]
    return _proposal("j2-vault-format-repeat", 3, _FORMAT_CANDIDATE,
                     "Download with both a compound and a simple format override into fresh vaults; verify saved content and no second media GET.",
                     _FORMAT_CLIENT, parameters, transfer, labels, _format_files, mutations)
