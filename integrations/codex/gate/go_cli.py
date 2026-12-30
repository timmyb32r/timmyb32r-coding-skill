"""Go package builds, named test evidence and the compiled CLI."""
import re
from pathlib import Path

from .contracts import decode, observation, test_outcome

TEST_FILES = "*_test.go"
_BINARY = "/binary/out/report"
CLIENT_COMMAND = ["/binary/out/client"]
_CLIENT_PACKAGE = "./.timmy-client"
_CLIENT_OVERLAY = "-overlay=/client/overlay.json"


def command(entry):
    return [_BINARY]


def _target(entry):
    return "." if entry == "." else "./" + entry.removeprefix("./")


def build(sandbox, entry):
    commands = [["go", "build", "-o", "/scratch/build/", "./..."], ["go", "build", "-o", _BINARY, _target(entry)]]
    for invocation in commands:
        result = sandbox.execute(invocation, build=invocation == commands[-1])
        if result.returncode:
            return _failure("build", invocation, result)
    if sandbox.execute(["test", "-x", _BINARY], built=True).returncode:
        return observation("build", "FAIL", {"reason": "missing executable CLI", "command": commands[-1]})
    return observation("build", "PASS", {"commands": commands, "reason": "module and CLI built"})


def build_project(sandbox, entry):
    invocation = ["go", "build", "-o", "/scratch/package", _target(entry)]
    result = sandbox.execute(invocation)
    if result.returncode:
        failure = _failure("build", invocation, result)
        if failure["status"] == "FAIL":
            locations = _project_locations(result.stderr, sandbox.project)
            if locations:
                failure["evidence"]["build_locations"] = locations
        return failure
    return observation("build", "PASS", {"command": invocation, "reason": "package built"})


def _project_locations(raw, root):
    """Expose the location of project compiler errors without echoing compiler output."""
    locations = []
    for line in raw.decode("utf-8", "replace").splitlines():
        match = re.match(r"(?P<file>[\w./-]+\.go):(?P<line>[1-9]\d*):(?P<column>[1-9]\d*): ", line)
        if not match:
            continue
        path = Path(match["file"].removeprefix("/project/"))
        if path.is_absolute() or ".." in path.parts or not (root / path).is_file():
            continue
        locations.append(f"{path}:{match['line']}:{match['column']}")
        if len(locations) == 10:
            break
    return locations


def prepare_client(sandbox, entry, source, *, additional=()):
    """Compile the tester's program separately so a compiler exit cannot satisfy an expectation."""
    # Go restricts internal imports to clients inside the parent module.
    client = sandbox.stage_client("main.go", source, package=_CLIENT_PACKAGE)
    listing = "{{.Dir}}\t{{.Name}}\t{{.ImportPath}}"
    invocation = ["go", "list", _CLIENT_OVERLAY, "-deps", "-f", listing, _CLIENT_PACKAGE]
    result = sandbox.execute(invocation, client=client)
    if result.returncode:
        if _missing_client_import(sandbox, result):
            return observation("build", "FAIL", {
                "command": invocation, "exit": result.returncode, "client_import_error": True,
                "reason": "Go client imports a missing package in the project module",
            })
        return _failure("build", invocation, result)
    allowed = {str(Path("/project") / path) for path in (entry, *additional)}
    packages = _client_packages(result.stdout, allowed)
    if not packages:
        return observation("build", "BLOCKED", {"reason": "client does not import the project package"})
    invocation = ["go", "build", _CLIENT_OVERLAY, "-o", CLIENT_COMMAND[0], _CLIENT_PACKAGE]
    result = sandbox.execute(invocation, build=True, client=client)
    if result.returncode:
        failure = _failure("build", invocation, result)
        failure["evidence"].update(_client_evidence(result.stderr, _import_names(source, packages)))
        return failure
    return None


def _missing_client_import(sandbox, result):
    """Go reports the overlay target or its backing file. Mixed diagnostics stay inconclusive."""
    if result.returncode != 1:
        return False
    missing = re.fullmatch(
        rb"(?:\.timmy-client|/client)/main\.go:[1-9]\d*:[1-9]\d*: "
        rb"no required module provides package (?P<path>[^\s;]+); to add it:\n"
        rb"\tgo get (?P=path)\n", result.stderr)
    if not missing:
        return False
    module = sandbox.execute(["go", "list", "-m", "-f", "{{.Path}}"])
    if module.returncode or module.stderr or not re.fullmatch(rb"\S+\n", module.stdout):
        return False
    return missing["path"].startswith(module.stdout.rstrip(b"\n") + b"/")


def _client_packages(raw, allowed):
    packages = {}
    for row in raw.decode("utf-8", "replace").splitlines():
        directory, name, path = row.split("\t")
        if directory in allowed:
            packages[path] = name
    return packages


def _import_names(source, packages):
    """Recognize only complete, unambiguous import declarations in the client header."""
    header = re.match(r"\s*package\s+main\s*;?", source)
    if not header:
        return set()
    rest = source[header.end():].lstrip()
    names = set()
    while rest.startswith("import"):
        block = re.match(r'import\s*(?:\(([^()]*)\)|([^\n;]+))\s*;?', rest)
        if not block:
            return set()
        for spec in re.split(r"[\n;]", block[1] or block[2] or ""):
            if not spec.strip():
                continue
            match = re.fullmatch(r'(?:(\w+|[.])\s+)?"([^"\\]+)"', spec.strip())
            if not match:
                return set()
            alias, path = match.groups()
            if path in packages and alias not in ("_", "."):
                names.add(alias or packages[path])
        rest = rest[block.end():].lstrip()
    return names


def tests(sandbox, required, *, entry=None, replay=False):
    invocation = ["go", "test", "-count=1", "-json", _target(entry) if entry else "./..."]
    result = sandbox.execute(invocation)
    status, evidence = test_report(result.stdout, required)
    if "discovered" in evidence and result.returncode != int(bool(evidence["failures"])):
        return observation("tests", "BLOCKED", {
            "reason": "inconsistent Go test exit", "command": invocation, "exit": result.returncode,
            "observed_tests": evidence["discovered"], "failures": evidence["failures"],
            "skipped": evidence["skipped"], "incomplete_test_run": True,
        })
    if result.returncode and status != "FAIL":
        failure = _failure("tests", invocation, result)
        if replay and entry and result.returncode == 1 and not result.stderr:
            evidence.update(_replay_build_evidence(result.stdout, sandbox.project, entry, required))
        failure["evidence"] = {**evidence, **failure["evidence"]}
        failure["evidence"]["observed_tests"] = evidence.get("observed_tests", evidence.get("discovered", []))
        failure["evidence"]["incomplete_test_run"] = bool(failure["evidence"]["observed_tests"])
        return failure
    return observation("tests", status, {"command": invocation, **evidence})


def observed_directories(sandbox, names, *, entry=None):
    """Use Go's own package mapping. Unknown ownership keeps the conservative default."""
    result = sandbox.execute(["go", "list", "-e", "-f", "{{.ImportPath}}\t{{.Dir}}",
                              _target(entry) if entry else "./..."])
    if result.returncode:
        return None
    packages = {name.partition(":")[0] for name in names}
    paths = {}
    for line in result.stdout.splitlines():
        package, _, directory = line.decode("utf-8", "replace").partition("\t")
        if directory == "/project":
            paths[package] = "."
        elif directory.startswith("/project/"):
            paths[package] = directory.removeprefix("/project/")
    if packages <= paths.keys():
        return sorted({paths[name] for name in packages})
    return None


def _failure(check, invocation, result):
    diagnostic = result.stderr + result.stdout
    if any(marker in diagnostic for marker in (
        b"module lookup disabled", b"no required module provides", b"missing go.sum",
        b"no space left", b"requires go >=", b"resource temporarily unavailable",
    )):
        status, reason = "BLOCKED", "Go dependency or resource unavailable"
    else:
        status, reason = "FAIL", "Go compilation or test failed"
    return observation(check, status, {"command": invocation, "exit": result.returncode, "reason": reason})


_DECLARATION = re.compile(
    r"(?P<file>[^\s:]+\.go):(?P<line>[1-9]\d*):(?:[1-9]\d*:)? "
    r"(?:undefined: (?:(?P<package>\w+)\.)?(?P<symbol>[A-Z]\w*)"
    r"|\w+\.(?P<method>[A-Z]\w*) undefined \(type (?P<receiver>.+) has no field or method (?P=method)\)"
    r"|assignment mismatch: \d+ variables? but (?:\w+\.)?(?P<result>[A-Z]\w*) returns \d+ values?"
    r"|cannot use \w+\.(?P<signature>[A-Z]\w*) \(value of type func\(.+\) as func\(.*\) .*value in variable declaration"
    r"|(?:too many|not enough) arguments in call to (?:\w+\.)?(?P<call>[A-Z]\w*)"
    r"\n\thave \([^\n]*\)\n\twant \([^\n]*\))"
)


def _diagnostics(lines):
    """Keep the compiler's have/want lines with the diagnostic they qualify."""
    messages = []
    for line in lines:
        if messages and line.startswith("\t"):
            messages[-1] += "\n" + line
        else:
            messages.append(line)
    return messages


def _declaration_name(match):
    return match["symbol"] or match["method"] or match["result"] or match["signature"] or match["call"]


def _client_evidence(raw, packages=()):
    """Signature errors distinguish versions but do not prove a missing public call."""
    symbols = []
    absent = []
    for line in _diagnostics(raw.decode("utf-8", "replace").splitlines()):
        if line.startswith("# "):
            continue
        match = _DECLARATION.fullmatch(line)
        if not match or match["file"] != "/client/main.go":
            return {}
        name = _declaration_name(match)
        symbols.append(name)
        receiver = match["receiver"] or ""
        owner = match["package"] or receiver.lstrip("*").partition(".")[0]
        if owner in packages and (match["package"] or "." in receiver):
            absent.append(name)
    if not symbols:
        return {}
    evidence = {"missing_symbols": symbols}
    if absent == symbols:
        evidence["absent_symbols"] = absent
    return evidence


def _replay_build_evidence(raw, tree, entry, required):
    """Only direct references from the required tests can explain a failed baseline build."""
    events, _, invalid = _events(raw, include_build=True)
    if invalid or not required:
        return {}
    packages = {name.partition(":")[0] for name in required}
    if len(packages) != 1:
        return {}
    target, = packages
    if any("Test" in event or event.get("Package", target) != target for event in events):
        return {}
    build_end = next((index for index, event in enumerate(events) if event["Action"] != "build-output"), len(events))
    if len(events) < build_end + 3:
        return {}
    build, start, *outputs, fail = events[build_end:]
    import_path = build.get("ImportPath")
    if (import_path not in (f"{target} [{target}.test]", f"{target}_test [{target}.test]")
            or build["Action"] != "build-fail" or start["Action"] != "start" or fail["Action"] != "fail"
            or fail.get("FailedBuild") != import_path or any(event["Action"] != "output" for event in outputs)
            or any("Package" not in event for event in events[build_end + 1:])):
        return {}
    missing = {}
    declaration_files = {}
    unattributed = []
    lines = []
    for event in events[:build_end]:
        output = event.get("Output")
        if not isinstance(output, str) or event.get("ImportPath") != import_path:
            return {}
        lines.extend(output.splitlines())
    for output in _diagnostics(lines):
        if output == "# " + import_path:
            continue
        location = re.match(r"(?P<file>[^\s:]+_test\.go):(?P<line>[1-9]\d*):(?P<column>[1-9]\d*): ", output)
        if not location:
            return {}
        path = Path(location["file"])
        if path.parent not in (Path("."), Path(entry)):
            return {}
        lines = (tree / entry / path.name).read_text().splitlines()
        line = int(location["line"])
        if line > len(lines):
            return {}
        # A top-level declaration between the test and the diagnostic is not part of the test.
        statement = next((text for text in reversed(lines[:line]) if text and not text[0].isspace()), "")
        test = re.match(r"func (Test\w+)\s*\(", statement)
        match = _DECLARATION.fullmatch(output)
        if not match or not test or f"{target}:{test[1]}" not in required:
            unattributed.append(f"{path.name}:{line}:{location['column']}")
            continue
        name = f"{target}:{test[1]}"
        missing.setdefault(name, []).append(_declaration_name(match))
        declaration_files.setdefault(name, set()).add((Path(entry) / path.name).as_posix())
    if unattributed:
        return {"unattributed_build_errors": unattributed}
    if set(missing) != set(required):
        return {}
    return dict(failed=sorted(missing), missing_declarations=missing, unrelated_failures=[],
                declaration_files={name: sorted(paths) for name, paths in declaration_files.items()})


def test_report(raw, required):
    """Require paired test and package events, including named regressions."""
    packages = {}
    tested_packages = set()
    passed = set()
    failed = set()
    skipped = set()
    failed_packages = set()
    events, partial, invalid = _events(raw)
    try:
        for event in events:
            action = event["Action"]
            package = event["Package"]
            name = event.get("Test")
            if "FailedBuild" in event:
                raise ValueError("unexpected build failure")
            if not isinstance(package, str) or not package:
                raise ValueError("invalid package name")
            if "Test" in event and (not isinstance(name, str) or not name):
                raise ValueError("invalid test name")
            if action == "start" and name is None and package not in packages:
                packages[package] = set()
                continue
            running = packages.get(package)
            if running is None:
                raise ValueError("unexpected package")
            test = (package, name)
            if action == "run" and name:
                if name in running or any(test in outcomes for outcomes in (passed, failed, skipped)):
                    raise ValueError("unexpected test run")
                running.add(name)
                tested_packages.add(package)
            elif action in ("pass", "fail", "skip") and name:
                running.remove(name)
                if action == "fail":
                    failed.add(test)
                    failed_packages.add(package)
                elif action == "skip":
                    skipped.add(test)
                else:
                    passed.add(test)
            elif action in ("pass", "skip", "fail"):
                if running or (action == "skip" and package in tested_packages):
                    raise ValueError("unexpected package result")
                if (action == "fail") != (package in failed_packages):
                    raise ValueError("unexpected package result")
                packages[package] = None
            elif action not in ("output", "pause", "cont"):
                raise ValueError("unexpected event")
    except (KeyError, TypeError, ValueError, RecursionError):
        invalid = True
    if invalid or any(running is not None for running in packages.values()) or not (passed or failed or skipped):
        return "BLOCKED", {"reason": "incomplete or invalid Go test report",
                           "incomplete_test_run": True, **partial}

    def names(group):
        return {f"{package}:{name}" for package, name in group}

    failures = names(failed)
    status, evidence = test_outcome(names(passed), failures, names(skipped), [], required)
    if "failed" in evidence:
        matched = set(evidence["failed"])
        subtests = tuple(name + "/" for name in matched)
        evidence["unrelated_failures"] = sorted(name for name in failures - matched if not name.startswith(subtests))
    return status, evidence


def _events(raw, *, include_build=False):
    """Retain test starts across interleaved build failures and incomplete packages."""
    events = []
    observed = set()
    failures = set()
    skipped = set()
    invalid = False
    for line in raw.splitlines():
        try:
            event = decode(line)
            if event["Action"] == "build-output" and not include_build:
                continue
            if event["Action"] in ("run", "fail", "skip") and event.get("Test"):
                package, name = event["Package"], event["Test"]
                if not all(isinstance(value, str) and value for value in (package, name)):
                    raise ValueError("invalid test name")
                observed.add(f"{package}:{name}")
                if event["Action"] == "fail":
                    failures.add(f"{package}:{name}")
                elif event["Action"] == "skip":
                    skipped.add(f"{package}:{name}")
            events.append(event)
        except (KeyError, TypeError, ValueError, RecursionError):
            invalid = True
    return events, {"observed_tests": sorted(observed), "failures": sorted(failures),
                    "skipped": sorted(skipped)}, invalid
