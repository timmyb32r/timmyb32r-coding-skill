"""Public vault state and source-effect checks, with synthetic calibration."""

_CANDIDATES = "Only entries without a corresponding media file in `<vault>/media/` are candidates"
_LIMIT = "Download first `N` candidates in candidate order"
_SKIP = "Skip source fetch and metadata update; run download phase against existing vault state"
_FAILURE = "Permanently unavailable content during download | stderr | `0` | Warning per affected entry; continue"
_PARTIAL = "Stale partial-download artifacts must not block a later successful download"
_BAD_LIMIT = "Malformed numeric category limit | stderr | non-zero | Abort before any sync work"
_DETAIL = "the detail page uses that exact filename in the media static endpoint URL"

# Three disjoint IDs in catalog order. The middle entry is the first missing
# candidate. The last entry establishes the upper bound without relying on
# undocumented traversal or matching behavior.
_FIXTURE = '''
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ids = ["cedar", "birch", "ash"]
asset_bytes = {name: ("local-fixture-" + name).encode() for name in ids}
rows = [dict(id=name, published=f"2024-01-0{3-index}T00:00:00", width=2,
             height=3, title=name, description="source", views=3, likes=None,
             preview="preview-" + name) for index, name in enumerate(ids)]
requests = []
unavailable = set()
interrupted = set()

class Source(BaseHTTPRequestHandler):
    def do_GET(self):
        requests.append(self.path)
        status = 200
        if self.path == "/feed":
            body = json.dumps(dict(episodes=rows, streams=[], clips=[])).encode()
            content_type = "application/json"
        elif self.path.startswith("/feed/media/"):
            name = self.path.rsplit("/", 1)[-1]
            status = 404 if name in unavailable else 200
            body = b"missing" if status == 404 else asset_bytes.get(name, b"unexpected")
            content_type = "video/mp4"
        else:
            body = b"synthetic-image"
            content_type = "image/png"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        truncated = self.path.startswith("/feed/media/") and name in interrupted
        self.send_header("Content-Length", str(len(body)))
        if truncated:
            body = body[:3]
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass

server = ThreadingHTTPServer(("localhost", 0), Source)
thread = Thread(target=server.serve_forever, daemon=True)
thread.start()
root = Path("orchard")
media = root / "media"
media.mkdir(parents=True)
(root / "previews").mkdir()
entry_rows = []
for row in rows:
    entry = {key: row[key] for key in ("id", "published", "width", "height")}
    for key in ("title", "description", "views", "likes", "preview"):
        entry[key] = {"2024-02-01T10:00:00": row[key]}
    entry.update(removed={"2024-02-01T10:00:00": False}, annotations=[])
    entry_rows.append(entry)
catalog = root / "catalog.json"
catalog.write_text(json.dumps(dict(version=3, source=f"http://localhost:{server.server_port}/feed",
                                   episodes=entry_rows, streams=[], clips=[])))
(media / "cedar.mp4").write_bytes(asset_bytes["cedar"])
original = catalog.read_bytes()


def media_requests():
    return [path.rsplit("/", 1)[-1] for path in requests if path.startswith("/feed/media/")]


def contents(name):
    return sorted(path.read_bytes().hex() for path in media.iterdir()
                  if path.is_file() and name in path.name and path.suffix == ".mp4")


def matches(label, expected, observed):
    check(expected == observed, expected, observed, label=label)
'''

_SELECTION = '''
try:
    args = ARGS
    run_cli("sync", str(root), "--episodes=1", *args, expected_returncode=0)
    matches("first-requests", ["birch"], media_requests())
    matches("first-bytes", [[asset_bytes[x].hex()] for x in ids[:2]] + [[]],
            [contents(x) for x in ids])
    requests.clear()
    run_cli("sync", str(root), "--episodes=1", *args, expected_returncode=0)
    matches("next-requests", ["ash"], media_requests())
    matches("next-bytes", [[asset_bytes[x].hex()] for x in ids], [contents(x) for x in ids])
    requests.clear()
    run_cli("sync", str(root), "--episodes=1", *args, expected_returncode=0)
    matches("repeat-requests", [], media_requests())
    matches("repeat-bytes", [[asset_bytes[x].hex()] for x in ids], [contents(x) for x in ids])
finally:
    server.shutdown()
    server.server_close()
'''

_SKIP_SELECTION = _SELECTION.replace(
    'matches("first-requests",',
    'matches("skip-source", False, "/feed" in requests)\n    matches("first-requests",',
).replace(
    'finally:',
    '    matches("skip-catalog", json.loads(original), json.loads(catalog.read_bytes()))\nfinally:',
)

_RECOVERY = '''
try:
    unavailable.add("birch")
    result = run_cli("sync", str(root), "--skip-metadata")
    matches("failure-status", 0, result.returncode)
    matches("warning", True, bool(result.stderr.strip()))
    matches("continue-bytes", [asset_bytes["ash"].hex()], contents("ash"))
    unavailable.clear()
    requests.clear()
    run_cli("sync", str(root), "--skip-metadata", expected_returncode=0)
    matches("recovered-requests", ["birch"], media_requests())
    matches("recovered-bytes", [[asset_bytes[x].hex()] for x in ids], [contents(x) for x in ids])
finally:
    server.shutdown()
    server.server_close()
'''

_INVALID_LIMIT = '''
try:
    result = run_cli("sync", str(root), "--episodes=not-a-number")
    matches("invalid-status", True, result.returncode != 0)
    matches("invalid-stderr", True, bool(result.stderr.strip()))
    matches("invalid-requests", [], requests)
    matches("invalid-catalog", True, original == catalog.read_bytes())
    matches("invalid-bytes", [[asset_bytes["cedar"].hex()], [], []], [contents(x) for x in ids])
finally:
    server.shutdown()
    server.server_close()
'''

# Independent small implementation of the synthetic public operations. It
# contains no expected-result data from the scripts (just the CLI contract).
_PROGRAM = '''
import json
from pathlib import Path
import sys
from http.client import IncompleteRead
from urllib.error import HTTPError
from urllib.request import urlopen

_, command, name, *options = sys.argv
root = Path(name)
media = root / "media"
state = json.loads((root / "catalog.json").read_text())
source = state["source"]
try:
    limit = next((int(item.split("=", 1)[1]) for item in options if item.startswith("--episodes=")), None)
except ValueError:
    INVALID
if "--skip-metadata" not in options:
    with urlopen(source) as response:
        json.load(response)
entries = state["episodes"]
selected = FILTER
for index, entry in enumerate(selected):
    name = entry["id"]
    try:
        with urlopen(source + "/media/" + name) as response:
            content = response.read()
    except (HTTPError, IncompleteRead) as error:
        FAILED
        continue
    (media / (TARGET)).write_bytes(content)
'''


def _files(*, filter_expression=None, target=None, failure=None, invalid=None, fetch_condition=None):
    if filter_expression is None:
        filter_expression = '[entry for entry in entries if not any(entry["id"] in p.name and p.suffix == ".mp4" for p in media.iterdir())][:limit]'
    if target is None:
        target = 'name + ".mp4"'
    if failure is None:
        failure = 'print("download unavailable", file=sys.stderr)'
    if invalid is None:
        invalid = 'sys.exit("invalid category limit")'
    if fetch_condition is None:
        fetch_condition = '"--skip-metadata" not in options'
    program = (_PROGRAM.replace("FILTER", filter_expression).replace("TARGET", target)
               .replace("FAILED", failure).replace("INVALID", invalid)
               .replace('"--skip-metadata" not in options', fetch_condition))
    return {"main.py": program}


def _fact(label, expected, observed):
    return {"phase": "semantic", "label": label, "complete": True,
            "expected": expected, "observed": observed}


def _mutation(identifier, files, explanation, label, expected, observed):
    return {"id": identifier, "files": files, "explanation": explanation,
            "fact": _fact(label, expected, observed)}


def _selection_calibration(*, skip_metadata=False):
    calibration = {
        "reference": _files(),
        "alternative": _files(target='"archived-" + name + ".mp4"'),
        "mutations": [
            _mutation("redownload", _files(filter_expression="entries[:limit]"),
                      "Ready cedar consumes the first request although it already has exactly the source bytes.",
                      "first-requests", ["birch"], ["cedar"]),
            _mutation("limit-before-filter", _files(filter_expression=
                      '[entry for entry in entries[:limit] if not any(entry["id"] in p.name for p in media.iterdir())]'),
                      "Taking the first entry before filtering leaves no candidate under a limit of one.",
                      "first-requests", ["birch"], []),
        ],
    }

    if skip_metadata:
        calibration["mutations"].append(_mutation(
            "fetch-metadata", _files(fetch_condition="True"),
            "A download-only operation must not fetch source metadata.", "skip-source", False, True))
    return calibration


def _interrupted_calibration():
    partial = '(media / (name + ".part")).write_bytes(error.partial); print("interrupted", file=sys.stderr)'
    wrong_filter = '[entry for entry in entries if not any(entry["id"] in p.name for p in media.iterdir())][:limit]'
    return {
        "reference": _files(), "alternative": _files(failure=partial),
        "mutations": [
            _mutation("partial-as-ready", _files(failure=partial, filter_expression=wrong_filter),
                      "The unfinished birch artifact suppresses the necessary later request.",
                      "recovered-requests", ["birch"], []),
            _mutation("repeat-all", _files(filter_expression="entries[:limit]"),
                      "Ready cedar and ash are downloaded on every invocation, even after recovery.",
                      "recovered-requests", ["birch"], ["cedar", "birch", "ash"]),
        ],
    }


def _recovery_calibration():
    return {
        "reference": _files(), "alternative": _files(target='"archive-" + name + ".mp4"'),
        "mutations": [
            _mutation("abort-on-download", _files(failure='sys.exit("download unavailable")'),
                      "A permanent source failure must permit successful completion.", "failure-status", 0, 1),
            _mutation("stop-on-download", _files(failure='print("download unavailable", file=sys.stderr); break'),
                      "A warning alone is insufficient because the remaining ash download is still required.",
                      "continue-bytes", [b"local-fixture-ash".hex()], []),
        ],
    }


def _limit_calibration():
    return {
        "reference": _files(), "alternative": _files(invalid='sys.exit("bad integer")'),
        "mutations": [
            _mutation("accept-invalid", _files(invalid='sys.exit(0)'),
                      "Exit zero incorrectly represents an invalid limit as success.", "invalid-status", True, False),
            _mutation("fetch-before-limit", _files(invalid='urlopen(source).close(); sys.exit("invalid")'),
                      "Parsing failure after fetching metadata violates abort-before-work.", "invalid-requests", [], ["/feed"]),
        ],
    }



_DETAIL_VIEW = '''
import html
import socket
import subprocess
import sys
import time
from urllib.request import urlopen

try:
    # The canonical name unambiguously identifies an already saved file.
    run_cli("sync", str(root), "--skip-metadata", "--episodes=1", expected_returncode=0)
    matches("canonical-ready", ["birch"], media_requests())
    with socket.socket() as sock:
        sock.bind(("localhost", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, "main.py", "serve", str(root),
                                "--host=localhost", f"--port={port}"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://localhost:{port}"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                with urlopen(base + "/", timeout=0.3):
                    break
            except OSError:
                if process.poll() is not None:
                    raise RuntimeError("Viewer stopped before readiness")
                time.sleep(0.05)
        else:
            raise RuntimeError("Viewer never became ready")
        with urlopen(base + "/catalog/orchard/episodes/cedar", timeout=2) as response:
            detail = html.unescape(response.read().decode())
        expected = "/vault/orchard/media/cedar.mp4"
        matches("detail-reference", True, expected in detail)
        with urlopen(base + expected, timeout=2) as response:
            matches("served-saved-bytes", asset_bytes["cedar"].hex(), response.read().hex())
    finally:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)
finally:
    server.shutdown()
    server.server_close()
'''

_VIEWER = '''
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys

if sys.argv[1] == "serve":
    port = next(int(arg.split("=")[1]) for arg in sys.argv if arg.startswith("--port="))
    class Viewer(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/vault/"):
                components = self.path.split("/")
                body = CONTENT
            elif self.path.startswith("/catalog/"):
                _, _, vault, category, entry = self.path.split("/")
                name = next(p.name for p in Path(vault, "media").iterdir() if entry in p.name)
                body = LINK
            else:
                body = b"<html>Viewer</html>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    ThreadingHTTPServer(("localhost", port), Viewer).serve_forever()
'''


def _viewer_files(*, content=None, link=None):
    if content is None:
        content = 'Path(*components[2:]).read_bytes()'
    if link is None:
        link = '''f'<video src="/vault/{vault}/media/{name}"></video>'.encode()'''
    return {"main.py": _VIEWER.replace("CONTENT", content).replace("LINK", link) + _files()["main.py"]}


def _detail_calibration():
    return {
        "reference": _viewer_files(),
        "alternative": _viewer_files(link='''f'<a href="/vault/{vault}/media/{name}">Play</a>'.encode()'''),
        "mutations": [
            _mutation("invent-file", _viewer_files(link='''f'<video src="/vault/{vault}/media/{entry}.avi"></video>'.encode()'''),
                      "The link invents an extension rather than referring to the saved filename.",
                      "detail-reference", True, False),
            _mutation("wrong-content", _viewer_files(content='b"wrong"'),
                      "The viewer link resolves, but the bytes are unrelated to the saved media.",
                      "served-saved-bytes", b"local-fixture-cedar".hex(), b"wrong".hex()),
        ],
    }


def _proposal(identifier, requirement, description, code, labels, calibration, public_input):
    witness = {"id": identifier, "requirement": requirement, "description": description,
               "code": _FIXTURE + code}
    # Transfer to a new catalog, different lexical ordering, and different
    # source content. The alternate implementation may also name its files
    # differently from the primary synthetic implementation.
    transfer_code = witness["code"]
    for first, second in (("orchard", "office"), ("cedar", "memo"), ("birch", "atlas"),
                          ("ash", "ledger"), ("local-fixture-", "office-document-")):
        transfer_code = transfer_code.replace(first, second)
    transfer = {"files": calibration["alternative"],
                "witness": {**witness, "id": identifier + "-transfer", "code": transfer_code},
                "required_labels": labels,
                "explanation": "Transfer to unrelated saved documents and new source contents, preserving catalog order and the public operation."}
    return {"witness": witness, "required_labels": labels,
            "calibration": {**calibration, "transfer": transfer}, "origin_stage": 3,
            "public_input": {"vault": "orchard", "catalog_order": ["cedar", "birch", "ash"],
                             "media": {name: "local-fixture-" + name for name in ("cedar", "birch", "ash")},
                             "source": "local HTTP /feed and /feed/media/<id>",
                             **public_input}}


def _contains(requirements, *quotes):
    return all(any(quote in spec for spec in requirements) for quote in quotes)


def propose(checkpoint, requirements):
    """Return independently justified state proposals from the active public text."""
    if checkpoint < 3 or not _contains(requirements, _CANDIDATES, _LIMIT):
        return "No explicit public vault download candidate-and-limit contract at this checkpoint."
    state_input = {"catalog_order": ["cedar", "birch", "ash"], "ready": ["cedar"], "limit": 1,
                   "runs": 3, "expected_media_requests": [["birch"], ["ash"], []]}
    labels = ["first-requests", "first-bytes", "next-requests", "next-bytes", "repeat-requests", "repeat-bytes"]
    proposals = [_proposal("state-media-limit", _CANDIDATES,
                           "Filter ready media before applying the limit, including on repeated sync.",
                           _SELECTION.replace("ARGS", "[]"), labels, _selection_calibration(),
                           {**state_input, "mode": "normal"})]
    if _contains(requirements, _SKIP):
        proposals.append(_proposal("state-media-skip-metadata", _SKIP,
                                   "Download-only sync uses the saved catalog and filters before applying the limit.",
                                   _SKIP_SELECTION.replace("ARGS", '["--skip-metadata"]'),
                                   [*labels, "skip-source", "skip-catalog"], _selection_calibration(skip_metadata=True),
                                   {**state_input, "mode": "skip-metadata"}))
    if _contains(requirements, _FAILURE, _SKIP):
        proposals.append(_proposal("state-media-recovery", _FAILURE,
                                   "After a permanent failure, continue and retry the missing item on the next sync.",
                                   _RECOVERY, ["failure-status", "warning", "continue-bytes", "recovered-requests", "recovered-bytes"],
                                   _recovery_calibration(), {"ready": ["cedar"], "unavailable_first_run": ["birch"],
                                                             "mode": "skip-metadata", "recovered_second_run": ["birch"]}))
    if _contains(requirements, _BAD_LIMIT):
        proposals.append(_proposal("state-invalid-limit", _BAD_LIMIT,
                                   "An invalid numeric limit aborts before source requests or local changes.", _INVALID_LIMIT,
                                   ["invalid-status", "invalid-stderr", "invalid-requests", "invalid-catalog", "invalid-bytes"],
                                   _limit_calibration(), {"option": "--episodes=not-a-number", "ready": ["cedar"]}))
    if _contains(requirements, _PARTIAL, _SKIP):
        proposals.append(_proposal("state-interrupted-download", _PARTIAL,
                                   "A short HTTP body does not prevent success on a later invocation.",
                                   _RECOVERY.replace("unavailable.", "interrupted.").replace(
                                       'result = run_cli("sync", str(root), "--skip-metadata")',
                                       'result = run_cli("sync", str(root), "--skip-metadata", timeout=16)'),
                                   ["failure-status", "warning", "continue-bytes", "recovered-requests", "recovered-bytes"],
                                   _interrupted_calibration(), {"ready": ["cedar"], "short_body_first_run": ["birch"],
                                                                "recovered_second_run": ["birch"]}))
        proposals.append({"check": "state-stale-partial-name", "status": "hypothesis",
                          "reason": "Partial artifact recovery is required, but the public contract does not identify a filename or marker for a pre-existing unfinished download."})
    if checkpoint >= 5 and _contains(requirements, _DETAIL, _SKIP):
        detail = _proposal("state-canonical-media-view", _DETAIL,
                           "A ready canonical media file is skipped by sync and served by the detail page under the same filename.",
                           _DETAIL_VIEW, ["canonical-ready", "detail-reference", "served-saved-bytes"],
                           _detail_calibration(), {"ready": ["cedar.mp4"], "catalog_order": ["cedar", "birch", "ash"],
                                                   "detail_entry": "cedar"})
        proposals.append({**detail, "origin_stage": 5})
        proposals.append({"check": "state-alternate-filename-agreement", "status": "hypothesis",
                          "reason": "Detail lookup explicitly accepts filenames containing the ID; sync only says corresponding media file. Equivalence of the two rules for ambiguous substring matches is not explicit."})
    return proposals
