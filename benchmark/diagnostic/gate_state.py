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


def _proposal(identifier, requirement, description, code, labels, calibration, public_input, *, fixture=_FIXTURE):
    witness = {"id": identifier, "requirement": requirement, "description": description,
               "code": fixture + code}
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


_IDENTITY = "Use the same media-file identity rule when choosing download candidates and displaying downloaded status: an existing complete media filename containing the full entry ID counts as already downloaded, even if it includes other name components."
_METADATA_ERROR = "Include the literal label Source metadata fetch failure in stderr for malformed or unavailable source metadata, with further details if useful."

_RENAME_READY = '''
(media / "cedar.mp4").rename(media / "clip-cedar-ready.mp4")
'''
_EXACT_STEM = '[entry for entry in entries if not any(entry["id"] == p.stem and p.suffix == ".mp4" for p in media.iterdir())][:limit]'


def _named_media_selection(quote):
    calibration = _selection_calibration()
    calibration["mutations"][0] = _mutation(
        "exact-stem", _files(filter_expression=_EXACT_STEM),
        "Comparing only the stem accepts the canonical fixture but downloads the saved prefixed file again.",
        "first-requests", ["birch"], ["cedar"])
    labels = ["first-requests", "first-bytes", "next-requests", "next-bytes",
              "repeat-requests", "repeat-bytes"]
    code = _RENAME_READY + _SELECTION.replace("ARGS", '["--skip-metadata"]')
    return _proposal("next-state-named-media-selection", quote,
                     "Use a completed media file whose name includes an ID and other components. Verify limit consumption, requests and bytes on repeated sync.",
                     code, labels, calibration,
                     {"ready": ["clip-cedar-ready.mp4"], "limit": 1, "runs": 3,
                      "mode": "skip-metadata", "expected_media_requests": [["birch"], ["ash"], []]})


def _named_media_detail():
    return _media_detail("next-state-named-media-detail", "clip-cedar-ready.mp4")


def _metadata_error():
    code = '''
try:
    # The source returns a successful HTTP response with non-JSON content.
    data = json.loads(catalog.read_bytes())
    data["source"] = data["source"] + "/invalid"
    catalog.write_text(json.dumps(data))
    result = run_cli("sync", str(root))
    matches("metadata-status", True, result.returncode != 0)
    matches("metadata-label", True, "Source metadata fetch failure" in result.stderr)
    matches("metadata-no-downloads", [], media_requests())
finally:
    server.shutdown()
    server.server_close()
'''
    program = '''
import sys, json
from pathlib import Path
from urllib.request import urlopen
state = json.loads(Path(sys.argv[2], "catalog.json").read_text())
try:
    with urlopen(state["source"]) as response:
        json.load(response)
except ValueError:
    print(MESSAGE, file=sys.stderr)
    sys.exit(STATUS)
'''

    def files(message, status):
        return {"main.py": program.replace("MESSAGE", repr(message)).replace("STATUS", str(status))}

    calibration = {
        "reference": files("Source metadata fetch failure", 1),
        "alternative": files("Source metadata fetch failure: invalid JSON", 2),
        "mutations": [
            _mutation("wrong-label", files("Invalid source document", 1),
                      "Nonzero status alone lacks the specified diagnostic label.", "metadata-label", True, False),
            _mutation("successful-error", files("Source metadata fetch failure", 0),
                      "An unusable source is incorrectly considered a successful sync.", "metadata-status", True, False),
        ],
    }
    proposal = _proposal("next-state-metadata-error", _METADATA_ERROR,
                         "Check the clarified error label and failure status on a malformed metadata source.",
                         code, ["metadata-status", "metadata-label", "metadata-no-downloads"], calibration,
                         {"source_response": "synthetic-image", "mode": "sync"})
    return {**proposal, "origin_stage": 1}


def propose_next(checkpoint, requirements):
    """Propose extra checks without altering the G0–G9 control bank."""
    proposals = []
    if checkpoint >= 3 and _contains(requirements, _CANDIDATES, _LIMIT, _SKIP):
        strict = _contains(requirements, _IDENTITY)
        selection = _named_media_selection(_IDENTITY if strict else _CANDIDATES)
        if not strict:
            selection.update(status="hypothesis",
                             reason="The original sync rule says corresponding media. The clarified version explicitly includes noncanonical filenames.")
        proposals.append({**selection, "improvement": "H5.media-identity"})
    if _contains(requirements, _METADATA_ERROR):
        proposals.append({**_metadata_error(), "improvement": "H6.state-other"})
    if checkpoint >= 4 and _contains(requirements, _LIST_ITEM):
        proposals.append({**_named_media_listing(), "improvement": "H5.media-identity"})
    if checkpoint >= 5 and _contains(requirements, _DETAIL):
        proposals.append({**_named_media_detail(), "improvement": "H5.media-identity"})
    return proposals


_LIST_ITEM = "The list item must make downloaded status and, for v3, removed status distinguishable independently of the entry title"
_LIST_PROGRAM = '''
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys

port = next(int(arg.split("=")[1]) for arg in sys.argv if arg.startswith("--port="))

class Viewer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/catalog/"):
            _, _, vault, category = self.path.split("/")
            root = Path(vault)
            state = json.loads((root / "catalog.json").read_text())
            items = []
            for entry in state[category]:
                name = entry["id"]
                ready = READY
                link = "/catalog/" + vault + "/" + category + "/" + name
                if DROP:
                    continue
                items.append(ITEM)
            result = ("<ul>" + "".join(items) + "</ul>").encode()
        else:
            result = b"<html>Landing</html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)

HTTPServer(("localhost", port), Viewer).serve_forever()
'''


def _list_files(*, readiness=None, drop="False", alternative=False, href=None):
    if readiness is None:
        readiness = 'any(name in path.name for path in (root / "media").iterdir())'
    if alternative:
        if href is None:
            href = 'category + "/" + name'
        item = """f'<li><a href="{LINK}">{name}</a><span>{"Saved" if ready else "Missing"}</span></li>'"""
    else:
        item = """f'<li class="{int(ready)}"><a href="{LINK}">{name}</a></li>'"""
    item = item.replace("LINK", href or "link")
    return {"main.py": (_LIST_PROGRAM.replace("READY", readiness).replace("DROP", drop).replace("ITEM", item))}


def _named_media_listing():
    # Preserve the H5 scenario identity while limiting the mandatory check to
    # navigation and the clarified list structure. Visual status is a hypothesis.
    return _third_media_listing(_LIST_ITEM, strict_list=True, identifier="next-state-named-media-listing",
                                ready_name="clip-cedar-ready.mp4")


_PARTIAL_IDENTITY = "Temporary partial-download artifacts do not count as complete media."
_LIST_IDENTITY = "Entry counts as downloaded when a media filename in `<vault>/media/` contains entry `id`"
_LIST_VISUAL = "Downloaded and undownloaded states must be distinguishable"
_LIST_NAVIGATION = "Each listed entry includes a link to `/catalog/<name>/<category>/<id>`"


def _third_media_selection(kind, mode, quote):
    ready_name = "clip-cedar-ready.mp4" if kind == "named" else "cedar.mp4"
    seed = f'''
ready_name = {ready_name!r}
(media / "cedar.mp4").write_bytes(b"locally-saved-cedar")
if ready_name != "cedar.mp4":
    (media / "cedar.mp4").rename(media / ready_name)
'''
    if kind == "partial":
        seed += '(media / "birch.mp4.part").write_bytes(b"unfinished")\n'
    script = seed + _SELECTION.replace("ARGS", repr(mode)).replace(
        'asset_bytes[x].hex()', '(b"locally-saved-cedar" if x == "cedar" else asset_bytes[x]).hex()')
    # Keep one requested download per invocation. Detect an incorrect write
    # separately from treating a ready or unfinished artifact as a candidate.
    original = _files()
    wrong_bytes = {"main.py": original["main.py"].replace("write_bytes(content)", "write_bytes(b'')")}
    wrong_selection = _EXACT_STEM if kind == "named" else "entries[:limit]"
    observed_request = ["cedar"]
    if kind == "partial":
        wrong_selection = '[entry for entry in entries if not any(entry["id"] in p.name for p in media.iterdir())][:limit]'
        observed_request = ["ash"]
    calibration = {
        "reference": original,
        "alternative": _files(filter_expression=
                              '[entry for entry in entries if not any(path.is_file() for path in media.glob("*" + entry["id"] + "*.mp4"))][:limit]'),
        "mutations": [
            _mutation("wrong-selection", _files(filter_expression=wrong_selection),
                      "The first remote request violates the candidate predicate or catalog order.",
                      "first-requests", ["birch"], observed_request),
            _mutation("empty-content", wrong_bytes,
                      "A selected entry received a request, but the complete source bytes were lost.",
                      "first-bytes", [[b"locally-saved-cedar".hex()], [b"local-fixture-birch".hex()], []],
                      [[b"locally-saved-cedar".hex()], [""], []]),
            _mutation("limit-before-filter", _files(filter_expression=
                      '[entry for entry in entries[:limit] if not any(entry["id"] in p.name and p.suffix == ".mp4" for p in media.iterdir())]'),
                      "The limit was consumed by an already saved entry.",
                      "first-requests", ["birch"], []),
        ],
    }
    labels = ["first-requests", "first-bytes", "next-requests", "next-bytes", "repeat-requests", "repeat-bytes"]
    proposal = _proposal("third-state-media-" + kind, quote,
                         "Verify first candidate, limit, saved bytes and repeated requests with " + kind + " media.",
                         script, labels, calibration,
                         {"ready": [ready_name], "unfinished": ["birch.mp4.part"] if kind == "partial" else [],
                          "ready_bytes": "locally-saved-cedar", "limit": 1, "mode": mode,
                          "expected_media_requests": [["birch"], ["ash"], []]})
    return proposal


def _media_detail(identifier, ready_name):
    # Require an actual public link or embedded-media URL. Merely printing
    # the expected URL as text does not fulfill the detail-page contract.
    check_link = '''        from html.parser import HTMLParser
        from urllib.parse import urljoin, urlsplit

        class MediaLinks(HTMLParser):
            def __init__(self):
                super().__init__()
                self.urls = []
                self.base_href = None
                self.dynamic_playback = False
                self.template_depth = 0

            def handle_starttag(self, tag, attrs):
                if tag == "template":
                    self.template_depth += 1
                if self.template_depth:
                    return
                values = dict(attrs)
                script_type = (values.get("type") or "").lower()
                if (tag == "script" and script_type not in {"application/json", "application/ld+json", "importmap", "speculationrules"}
                        or any(key.startswith("on") for key in values)
                        or (values.get("href") or "").lower().startswith("javascript:")):
                    self.dynamic_playback = True
                if tag == "base":
                    if self.base_href is None:
                        self.base_href = values.get("href")
                elif tag in ("a", "video", "audio", "source", "iframe", "embed", "object"):
                    key = {"a": "href", "object": "data"}.get(tag, "src")
                    value = values.get(key)
                    if value:
                        self.urls.append(value)

            def handle_endtag(self, tag):
                if tag == "template" and self.template_depth:
                    self.template_depth -= 1

        links = MediaLinks()
        links.feed(detail)
        link_base = urljoin(document_url, links.base_href or "")
        origin = urlsplit(base)
        matched_url = None
        for link in links.urls:
            target = urlsplit(urljoin(link_base, link))
            if (target.scheme, target.hostname, target.port, target.path) == (
                origin.scheme, origin.hostname, origin.port, expected
            ):
                matched_url = target.geturl()
                break
        unresolved = matched_url is None and links.dynamic_playback
        if not unresolved:
            matches("detail-reference", True, matched_url is not None)'''
    # Isolate the viewer from the earlier ambiguous sync candidate rule.
    code = _RENAME_READY + _DETAIL_VIEW.replace(
        '    # The canonical name unambiguously identifies an already saved file.\n'
        '    run_cli("sync", str(root), "--skip-metadata", "--episodes=1", expected_returncode=0)\n'
        '    matches("canonical-ready", ["birch"], media_requests())\n', ""
    ).replace("/vault/orchard/media/cedar.mp4", "/vault/orchard/media/clip-cedar-ready.mp4")
    code = code.replace("clip-cedar-ready.mp4", ready_name).replace(
        '        matches("detail-reference", True, expected in detail)', check_link
    ).replace('detail = html.unescape(response.read().decode())',
              'document_url = response.geturl()\n            detail = response.read().decode()').replace(
        'urlopen(base + expected, timeout=2)', 'urlopen(matched_url or base + expected, timeout=2)'
    ).replace('matches("served-saved-bytes", asset_bytes["cedar"].hex(), response.read().hex())',
              'matches("served-saved-bytes", asset_bytes["cedar"].hex(), response.read().hex())\n'
              '        if unresolved:\n'
              '            raise RuntimeError("Playback URL may be generated by browser JavaScript")')
    calibration = _detail_calibration()
    calibration["mutations"][0] = _mutation(
        "canonical-path", _viewer_files(link='''f'<video src="/vault/{vault}/media/{entry}.mp4"></video>'.encode()'''),
        "The viewer emits a canonical filename instead of the actual completed file.", "detail-reference", True, False)
    calibration["alternative"] = _viewer_files(link='''f'<base href="/vault/{vault}/media/"><object data="{name}"></object>'.encode()''')
    proposal = _proposal(identifier, _DETAIL,
                         "Resolve an actual public media link to the saved noncanonical file and compare its bytes.",
                         code, ["detail-reference", "served-saved-bytes"], calibration,
                         {"ready": [ready_name], "detail_entry": "cedar"})
    return {**proposal, "origin_stage": 5}


def _third_media_detail():
    return _media_detail("third-state-named-media-detail", "saved-cedar-archive.mp4")


def _third_list_files(*, readiness=None, alternate=False, strict_list=False):
    files = _list_files(readiness=readiness, alternative=True, href="link" if alternate else None)
    program = files["main.py"].replace('"Saved" if ready else "Missing"', '"Downloaded" if ready else "Not downloaded"')
    if alternate:
        # A rendering may carry unrelated per-request identifiers and times.
        program = "import os\n" + program.replace(
            "<li>", '<li data-render-id="{os.urandom(8).hex()}"><input type="hidden" name="csrf" value="{os.urandom(8).hex()}">'
                     '<time>{os.urandom(8).hex()}</time>')
        if not strict_list:
            program = program.replace("<ul>", "<table>").replace("</ul>", "</table>").replace(
                "<li ", "<tr ").replace("><input", "><td><input").replace("</li>", "</td></tr>")
    return {"main.py": program}


_LIST_FIXTURE = '''
import json
from pathlib import Path

root = Path("orchard")
media = root / "media"
media.mkdir(parents=True)
(root / "previews").mkdir()
entries = []
for index, name in enumerate(("cedar", "birch", "ash")):
    entry = dict(id=name, published=f"2024-01-0{3-index}T00:00:00", width=2, height=3, annotations=[])
    for key, value in dict(title=name, description="source", views=3, likes=None, preview="preview-" + name, removed=False).items():
        entry[key] = {"2024-02-01T10:00:00": value}
    entries.append(entry)
(root / "catalog.json").write_text(json.dumps(dict(version=3, source="http://localhost:1/feed",
                                                episodes=entries, streams=[], clips=[])))
(media / "cedar.mp4").write_bytes(b"local-fixture-cedar")


def matches(label, expected, observed):
    check(expected == observed, expected, observed, label=label)
'''


def _third_media_listing(quote, *, strict_list, status_hypothesis=False,
                         identifier="third-state-named-media-listing", ready_name="local-recording-cedar-ready.mp4"):
    # Separate server lifetimes allow a viewer to read its local catalog at
    # startup. The saved file is the only change between the two views.
    code = '''
from html.parser import HTMLParser
import re
import socket
import subprocess
import sys
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen


class Entries(HTMLParser):
    void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    ignored_tags = {"script", "style", "footer", "time", "template"}

    def __init__(self):
        super().__init__()
        self.stack = []
        self.links = []
        self.base_href = None
        self.dynamic_navigation = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        script_type = (values.get("type") or "").lower()
        if (tag == "script" and script_type not in {"application/json", "application/ld+json", "importmap", "speculationrules"}
                or any(key.startswith("on") for key in values)
                or (values.get("href") or "").lower().startswith("javascript:")):
            self.dynamic_navigation = True
        if tag == "base" and self.base_href is None:
            self.base_href = values.get("href")
        if tag == "li":
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index][0] in {"ul", "ol"}:
                    break
                if self.stack[index][0] == "li":
                    del self.stack[index:]
                    break
        style = re.sub(r"\\s+", "", values.get("style") or "").lower()
        hidden = (tag in self.ignored_tags or "hidden" in values or values.get("aria-hidden") == "true"
                  or "display:none" in style or "visibility:hidden" in style
                  or any(parent[2] for parent in self.stack))
        if tag not in self.void_tags:
            self.stack.append((tag, [], hidden))
        if tag == "a" and values.get("href") and not any(parent[0] in {"script", "style", "template"} for parent in self.stack):
            self.links.append((values["href"], list(self.stack)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if data.strip() and not any(parent[2] for parent in self.stack):
            for _, texts, _ in self.stack:
                texts.append(data.strip())


def status(texts):
    # Only an unambiguous explicit downloaded-state label is conclusive.
    # Generic DOM variations and CSS-only indicators have unknown semantics.
    words = " ".join(texts).casefold()
    labels = re.findall(r"\\b(?:not\\s+downloaded|undownloaded|downloaded)\\b", words)
    states = {label == "downloaded" for label in labels}
    return states.pop() if len(states) == 1 else None


def entry_item(base, name):
    with urlopen(base + "/catalog/orchard/episodes", timeout=2) as response:
        document = response.read().decode()
        document_url = response.geturl()
    entries = Entries()
    entries.feed(document)
    link_base = urljoin(document_url, entries.base_href or "")
    origin = urlsplit(base)
    prefix = "/catalog/orchard/episodes/"
    target = prefix + name
    entry_links = []
    for link, ancestors in entries.links:
        resolved = urlsplit(urljoin(link_base, link))
        if (resolved.scheme, resolved.hostname, resolved.port) == (origin.scheme, origin.hostname, origin.port) and resolved.path.startswith(prefix):
            entry_links.append((resolved.path, ancestors))
    for link, ancestors in entry_links:
        if link != target:
            continue
        if not inspect_status:
            if not strict_list or any(tag == "li" for tag, _, _ in ancestors):
                return (None,)
            continue
        # Prefer an entry's semantic container; a standalone anchor or a
        # generic block containing only this entry can also show its state.
        local = [(tag, texts) for tag, texts, _ in ancestors
                 if not any(other != target and any(parent[1] is texts for parent in stack)
                            for other, stack in entry_links)]
        for tag, texts in reversed(local):
            if tag in ({"li"} if strict_list else {"li", "tr", "article"}):
                return (status(texts),)
        if not strict_list:
            for tag, texts in local:
                if tag in {"div", "p", "section", "dd", "dt", "span", "a"}:
                    return (status(texts),)
            return (None,)
    if entries.dynamic_navigation:
        raise RuntimeError("Navigation link may be generated by browser JavaScript")
    return None


def snapshot():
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
                with urlopen(base + "/", timeout=.3):
                    break
            except OSError:
                if process.poll() is not None:
                    raise RuntimeError("Viewer stopped")
                time.sleep(.05)
        else:
            raise RuntimeError("Viewer never became ready")
        return entry_item(base, "cedar")
    finally:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=2)

ready_file = media / "local-recording-cedar-ready.mp4"
(media / "cedar.mp4").rename(ready_file)
before = snapshot()
matches("entry-link-ready", True, before is not None)
repeat_ready = snapshot()
ready_file.rename(root / ready_file.name)
after = snapshot()
matches("entry-link-missing", True, after is not None)
repeat_missing = snapshot()
(root / ready_file.name).rename(ready_file)
restored = snapshot()
if any(item is None or item[0] is None for item in (before, repeat_ready, after, repeat_missing, restored)):
    raise RuntimeError("No unambiguous explicit visible downloaded-state label")
if repeat_ready != before or repeat_missing != after:
    raise RuntimeError("Downloaded-state labels are unstable within the same local state")
matches("state-distinction", True, before != after)
matches("ready-state", True, before[0])
matches("missing-state", False, after[0])
matches("ready-restored", True, restored[0])
'''
    code = f"strict_list = {strict_list!r}\ninspect_status = {status_hypothesis!r}\n" + code.replace("local-recording-cedar-ready.mp4", ready_name)
    state_input = {"ready": [ready_name], "entry": "cedar", "source": "local catalog only"}
    hide_ready = _mutation("hide-ready", _list_files(drop="ready"),
                           "Completed entries still require their navigation link.", "entry-link-ready", True, False)
    if status_hypothesis:
        constant_status = _third_list_files(readiness="False")["main.py"].replace(
            'self.send_response(200)', 'result += f"<footer>{port}</footer>".encode()\n        self.send_response(200)')
        calibration = {
            "reference": _third_list_files(),
            "alternative": _third_list_files(alternate=True, strict_list=strict_list),
            "mutations": [hide_ready, _mutation(
                "constant-status-noisy-page", {"main.py": constant_status},
                "Only an unrelated page footer changes, while an explicit downloaded-state label stays constant.",
                "state-distinction", True, False)],
        }
        proposal = _proposal("third-state-named-media-status", quote,
                             "Compare explicit visible downloaded-state labels only where their meaning is unambiguous.",
                             code, ["entry-link-ready", "entry-link-missing", "state-distinction", "ready-state",
                                    "missing-state", "ready-restored"], calibration, state_input, fixture=_LIST_FIXTURE)
        return {**proposal, "origin_stage": 4, "status": "hypothesis",
                "reason": "A standard-library HTML parser cannot establish CSS or JavaScript visual state; only explicit downloaded-state labels can be compared."}

    code = code[:code.index("repeat_missing = snapshot()")].replace("repeat_ready = snapshot()\n", "")
    alternative = _list_files()["main.py"]
    if not strict_list:
        alternative = alternative.replace("<ul>", "<table>").replace("</ul>", "</table>").replace(
            "<li ", "<tr ").replace("><a", "><td><a").replace("</li>", "</td></tr>")
    alternative = alternative.replace("<a href=", "<footer><a href=").replace("</a>", "</a></footer>")
    calibration = {
        "reference": _third_list_files(),
        "alternative": {"main.py": alternative},
        "mutations": [hide_ready, _mutation("hide-missing", _list_files(drop="not ready"),
                                           "An undownloaded entry is hidden from navigation.",
                                           "entry-link-missing", True, False)],
    }
    proposal = _proposal(identifier, quote,
                         "Verify the entry's promised navigation link in both local media states.",
                         code, ["entry-link-ready", "entry-link-missing"], calibration, state_input, fixture=_LIST_FIXTURE)
    return {**proposal, "origin_stage": 4}


def propose_third(checkpoint, requirements):
    """Keep direct viewer promises independent of the clarified sync identity."""
    proposals = []
    if checkpoint >= 3 and _contains(requirements, _CANDIDATES, _LIMIT):
        mode = ["--skip-metadata"] if _contains(requirements, _SKIP) else []
        proposals.append(_third_media_selection("canonical", mode, _CANDIDATES))
        if _contains(requirements, _IDENTITY):
            proposals.append(_third_media_selection("named", mode, _IDENTITY))
            if _contains(requirements, _PARTIAL_IDENTITY):
                proposals.append(_third_media_selection("partial", mode, _PARTIAL_IDENTITY))
    if checkpoint >= 4:
        strict_list = _contains(requirements, _LIST_ITEM)
        if _contains(requirements, _LIST_IDENTITY, _LIST_VISUAL, _LIST_NAVIGATION):
            proposals.append(_third_media_listing(_LIST_ITEM if strict_list else _LIST_NAVIGATION, strict_list=strict_list))
            proposals.append(_third_media_listing(_LIST_IDENTITY, strict_list=strict_list, status_hypothesis=True))
        elif strict_list:
            proposals.append(_third_media_listing(_LIST_ITEM, strict_list=True))
    if checkpoint >= 5 and _contains(requirements, _DETAIL):
        proposals.append(_third_media_detail())
    return [{**proposal, "improvement": "I2.media"} for proposal in proposals]
