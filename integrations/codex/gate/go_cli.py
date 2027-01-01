"""Go package builds, named test evidence and the compiled CLI."""
import re
from pathlib import Path

from . import snapshot
from .contracts import decode, digest, observation, test_outcome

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


def changed_packages(baseline, candidate, entry):
    """Include changed Go sources and tests without importing unrelated packages into the run."""
    builds, tests = set(), set()
    for path in snapshot.changed_paths(baseline, candidate):
        if not path.endswith(".go"):
            continue
        directory = Path(path).parent
        if directory.as_posix() == entry:
            continue
        if path.endswith("_test.go"):
            if (candidate / path).is_file():
                tests.add(directory.as_posix())
        elif any(not file.name.endswith("_test.go") for file in (candidate / directory).glob("*.go")):
            builds.add(directory.as_posix())
    return sorted(builds), sorted(tests)


def build_project(sandbox, entry, *, additional=()):
    invocation = ["go", "build", "-o", "/scratch/package", _target(entry)]
    if additional:
        invocation = ["go", "build", _target(entry), *(_target(package) for package in additional)]
    result = sandbox.execute(invocation)
    if result.returncode:
        failure = _failure("build", invocation, result)
        locations = _project_locations(result.stderr, sandbox.project)
        if locations:
            failure["evidence"]["build_locations"] = locations
        return failure
    return observation("build", "PASS", {"command": invocation, "reason": "packages built"})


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
        if reason := _client_import_problem(sandbox, result):
            return observation("build", "FAIL", {
                "command": invocation, "exit": result.returncode, "client_import_error": True,
                "reason": reason,
            })
        return _failure("build", invocation, result)
    allowed = {str(Path("/project") / path) for path in (entry, *additional)}
    packages, dependencies = _client_packages(result.stdout, allowed)
    if not packages:
        return observation("build", "BLOCKED", {"reason": "client does not import the project package"})
    invocation = ["go", "build", _CLIENT_OVERLAY, "-o", CLIENT_COMMAND[0], _CLIENT_PACKAGE]
    result = sandbox.execute(invocation, build=True, client=client)
    if result.returncode:
        failure = _failure("build", invocation, result)
        failure["evidence"].update(_client_evidence(result.stderr, _imports(source, packages),
                                                    foreign=_imports(source, dependencies), source=source))
        return failure
    return None


def _client_import_problem(sandbox, result):
    """Go reports the overlay target or its backing file. Mixed diagnostics stay inconclusive."""
    if result.returncode != 1:
        return None
    checksum = re.fullmatch(
        rb"(?:\.timmy-client|/client)/main\.go:[1-9]\d*:[1-9]\d*: "
        rb"missing go.sum entry for module providing package (?P<path>[a-zA-Z0-9_./-]{1,256}) "
        rb"\(imported by (?P<client>[a-zA-Z0-9_./-]+/\.timmy-client)\); to add:\n"
        rb"\tgo get (?P=client)\n", result.stderr)
    if checksum:
        path = checksum["path"].decode("ascii")
        return f"Go client import {path} lacks a go.sum entry. Use a package available in the project"
    missing = re.fullmatch(
        rb"(?:\.timmy-client|/client)/main\.go:[1-9]\d*:[1-9]\d*: "
        rb"no required module provides package (?P<path>[^\s;]+); to add it:\n"
        rb"\tgo get (?P=path)\n", result.stderr)
    if not missing:
        return None
    module = sandbox.execute(["go", "list", "-m", "-f", "{{.Path}}"])
    if module.returncode or module.stderr or not re.fullmatch(rb"\S+\n", module.stdout):
        return None
    if missing["path"].startswith(module.stdout.rstrip(b"\n") + b"/"):
        return "Go client imports a missing package in the project module"
    return None


def _client_packages(raw, allowed):
    packages = {}
    dependencies = {}
    for row in raw.decode("utf-8", "replace").splitlines():
        directory, name, path = row.split("\t")
        if directory in allowed:
            packages[path] = name
        else:
            dependencies[path] = name
    return packages, dependencies


def _imports(source, packages, *, external_test=False):
    """Recognize only complete, unambiguous imports in a client or external test header."""
    header = re.match(r"\s*package\s+(\w+)_test\b\s*;?" if external_test else r"\s*package\s+main\b\s*;?", source)
    if not header:
        return {}
    if external_test:
        packages = {path: header[1] for path in packages}
    rest = source[header.end():].lstrip()
    imports = {}
    while rest.startswith("import"):
        block = re.match(r'import\s*(?:\(([^()]*)\)|([^\n;]+))\s*;?', rest)
        if not block:
            return {}
        for spec in re.split(r"[\n;]", block[1] or block[2] or ""):
            if not spec.strip():
                continue
            match = re.fullmatch(r'(?:(\w+|[.])\s+)?"([^"\\]+)"', spec.strip())
            if not match:
                return {}
            alias, path = match.groups()
            if path in packages and alias not in ("_", "."):
                imports[alias or packages[path]] = path
        rest = rest[block.end():].lstrip()
    return imports


def tests(sandbox, required, *, entry=None, replay=False, additional=(), selected=None):
    invocation = test_command(entry)
    if selected:
        pattern = selected[0] if len(selected) == 1 else "(" + "|".join(selected) + ")"
        invocation.insert(2, f"-run=^{pattern}$")
    if replay and entry:
        # A truncated compiler report cannot establish which declarations are missing.
        invocation.insert(2, "-gcflags=-e")
    invocation.extend(_target(package) for package in additional)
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
        if entry and not replay and failure["status"] == "FAIL":
            events, _, _ = _events(result.stdout, include_build=True)
            diagnostics = "".join(e["Output"] for e in events
                                  if e.get("Action") == "build-output" and isinstance(e.get("Output"), str))
            locations = _project_locations(diagnostics.encode(), sandbox.project)
            if locations:
                evidence["build_locations"] = locations
        failure["evidence"] = {**evidence, **failure["evidence"]}
        failure["evidence"]["observed_tests"] = evidence.get("observed_tests", evidence.get("discovered", []))
        failure["evidence"]["incomplete_test_run"] = bool(failure["evidence"]["observed_tests"])
        if failure["evidence"]["incomplete_test_run"] and failure["status"] == "FAIL":
            failure["evidence"]["reason"] = evidence["reason"]
        return failure
    if selected and status == "PASS":
        passed = {name.partition(":")[2] for name in evidence["passed"]}
        missing = sorted(set(selected) - passed)
        if missing:
            return observation("tests", "BLOCKED", {"reason": "selected test did not run",
                                                    "missing_tests": missing, "command": invocation})
    return observation("tests", status, {"command": invocation, **evidence})


def test_command(entry):
    return ["go", "test", "-count=1", "-json", _target(entry) if entry else "./..."]


def package_directories(sandbox, names, *, entry=None, additional=()):
    """Use Go's own package mapping. Unknown ownership keeps the conservative default."""
    result = sandbox.execute(["go", "list", "-e", "-f", "{{.ImportPath}}\t{{.Dir}}",
                              _target(entry) if entry else "./...", *(_target(package) for package in additional)])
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
        return {name: paths[name] for name in sorted(packages)}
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
    r"(?P<file>[^\s:]+\.go):(?P<line>[1-9]\d*):(?:(?P<column>[1-9]\d*):)? "
    r"(?:undefined: (?:(?P<package>\w+)\.)?(?P<symbol>[A-Z]\w*)"
    r"|\w+\.(?P<method>[A-Z]\w*) undefined \(type \*?(?:(?P<receiver_owner>\w+)\.)?(?P<receiver>\w+) "
    r"has no field or method (?P=method)\)"
    r"|multiple-value (?:(?P<multiple_owner>\w+)\.)?(?P<multiple>[A-Z]\w*)\([^()\n]*\) "
    r"\(value of type \(.+\)\) in single-value context"
    r"|assignment mismatch: \d+ variables? but (?:(?P<result_owner>\w+)\.)?(?P<result>[A-Z]\w*) returns \d+ values?"
    r"|cannot use (?P<signature_owner>\w+)\.(?P<signature>[A-Z]\w*) "
    r"\(value of type func\(.+\) as func\(.*\) .*value in variable declaration"
    r'|unknown field (?P<field>[A-Z]\w*) in struct literal of type '
    r'(?P<field_owner>"[a-zA-Z0-9_./-]+"|\w+)\.(?P<field_type>[A-Z]\w*)'
    r"|(?:too many|not enough) arguments in call to (?:(?P<call_owner>\w+)\.)?(?P<call>[A-Z]\w*)"
    r"\n\thave \((?P<have>[^\n]*)\)\n\twant \([^\n]*\))"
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


def _declaration(match, lines):
    """Keep the qualifier until both callers have checked the actual import."""
    name = (match["symbol"] or match["method"] or match["multiple"] or match["result"]
            or match["signature"] or match["call"] or match["field"])
    owner = (match["package"] or match["receiver_owner"] or match["multiple_owner"] or match["result_owner"]
             or match["signature_owner"] or match["call_owner"] or match["field_owner"])
    if not match["call"] and not match["field"]:
        return owner, name
    if not lines or not match["column"] or int(match["line"]) > len(lines):
        return None, None
    row = int(match["line"]) - 1
    column = int(match["column"]) - 1
    text = lines[row].encode()
    before = b"\n".join([*(line.encode() for line in lines[:row]), text[:column]]).rstrip()
    remaining = b"\n".join([text[column:], *(line.encode() for line in lines[row + 1:])])
    if match["field"]:
        # Go prints the declared package name even when the literal uses an alias.
        literal = re.search(rb"(\w+)\." + match["field_type"].encode() + rb"\s*\{$", before)
        if not literal or not remaining.startswith(name.encode()):
            return None, None
        return literal[1].decode(), name
    # The same diagnostic can result from changing either signature.
    if "," in match["have"] and re.match(rb"(?:\w+\.)?\w+\s*\(", remaining):
        return None, None
    return owner, name


def _declaration_key(package, match, name):
    if match["method"]:
        return f"{package}:method:{match['receiver']}.{name}"
    if match["field"]:
        return f"{package}:field:{match['field_type']}.{name}"
    return f"{package}:{name}"


def _client_evidence(raw, packages=None, *, foreign=(), source=None):
    """Signature errors distinguish versions but do not prove a missing public call."""
    packages = packages or {}
    lines = source.splitlines() if source is not None else []
    symbols = []
    keys = []
    absent = []
    duplicate = None
    for line in _diagnostics(raw.decode("utf-8", "replace").splitlines()):
        if line.startswith("# "):
            continue
        conflict = re.fullmatch(
            r"/client/main\.go:[1-9]\d*:[1-9]\d*: (?:(\w+) redeclared|field and method with the same name (\w+))"
            r"\n\t/client/main\.go:[1-9]\d*:[1-9]\d*: other declaration of (\w+)", line)
        if conflict and (conflict[1] or conflict[2]) == conflict[3]:
            duplicate = conflict[3]
            continue
        shadow = re.fullmatch(
            r"/client/(main\.go:[1-9]\d*:[1-9]\d*): cannot use [^\n]+ does not implement [\w.]+ "
            r"\(\*?\w+\.([A-Za-z_]\w{0,127}) is a field, not a method\)", line)
        if shadow:
            return {"client_call_error": True, "reason": (
                f"Go client {shadow[1]}: field {shadow[2]} hides the required method. "
                "Give the embedded type a distinct name and implement the method on the test double."
            )}
        pointer = re.fullmatch(
            r"/client/main\.go:[1-9]\d*:(?:[1-9]\d*:)? cannot call pointer method ([A-Z]\w*) on [\w.]+", line)
        if pointer:
            return {"client_call_error": True, "reason": f"Go client must call {pointer[1]} on an addressable value"}
        helper = re.fullmatch(
            r"/client/(main\.go:[1-9]\d*:[1-9]\d*): (?:too many|not enough) arguments in call to ([a-z]\w*)"
            r"\n\thave \([^\n]*\)\n\twant \([^\n]*\)", line)
        if helper:
            return {"client_call_error": True, "reason": (
                f"Go client {helper[1]}: argument mismatch in {helper[2]}. Check the public call's return values."
            )}
        comparison = re.fullmatch(
            r"/client/(main\.go:[1-9]\d*:[1-9]\d*): invalid operation: [^\n]+ "
            r"\(operator (?:<|>|<=|>=) not defined on interface\)", line)
        if comparison:
            return {"client_call_error": True, "reason": (
                f"Go client {comparison[1]}: cannot order an interface value. "
                "Check the concrete result type before comparing it."
            )}
        number = re.fullmatch(
            r"/client/(main\.go:[1-9]\d*:[1-9]\d*): cannot use \w+ \(variable of type "
            r"(u?int(?:8|16|32|64)?|float(?:32|64))\) as (u?int(?:8|16|32|64)?|float(?:32|64)) "
            r"value in struct literal", line)
        if number:
            return {"client_call_error": True, "reason": (
                f"Go client {number[1]}: struct field requires {number[3]}, got {number[2]}. "
                "Check the field type and convert the value before constructing the input."
            )}
        match = _DECLARATION.fullmatch(line)
        if not match or match["file"] != "/client/main.go":
            return {}
        owner, name = _declaration(match, lines)
        if owner in foreign:
            location = line.partition(": ")[0].removeprefix("/client/")
            member = f"{match['receiver']}." if match["receiver"] else ""
            return {"client_call_error": True, "reason": (
                f"Go client {location}: invalid reference to {owner}.{member}{name} in a dependency."
            )}
        if not name or (owner not in packages and (owner or not match["symbol"])):
            return {}
        symbols.append(name)
        if owner:
            keys.append(_declaration_key(packages[owner], match, name))
        if owner and (match["symbol"] or match["method"]):
            absent.append(name)
    if duplicate:
        return {"client_call_error": True, "reason": f"Duplicate declaration in Go client: {duplicate}"}
    if not symbols:
        return {}
    evidence = {"missing_symbols": symbols}
    if keys:
        evidence["declaration_keys"] = keys
    if absent == symbols:
        evidence["absent_symbols"] = absent
    return evidence


_GO_TEXT = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?\*/|`[^`]*`|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
)


def _go_source_lines(path):
    """Keep compiler line numbers, ignoring apparent declarations inside strings and comments."""
    source = path.read_text()
    # Keep a placeholder on the closing line too. In a raw argument ending in
    # a backtick followed by a comma, that comma is not a top-level statement.
    return _GO_TEXT.sub(lambda match: " " + "\n " * match[0].count("\n"), source).split("\n")


def _disabled_tests(directory):
    """Require one unambiguous declaration whose first statement disables the test."""
    disabled = {}
    seen = set()
    for path in directory.glob(TEST_FILES):
        source = "\n".join(_go_source_lines(path))
        for match in re.finditer(r"\bfunc\s+(Test\w+)\s*\(", source):
            name = match[1]
            if name in seen:
                disabled.pop(name, None)
            elif re.match(r"\s*(\w+)\s+\*testing\.T\s*\)\s*\{\s*\1\.Skip\(\s*\)", source[match.end():]):
                disabled[name] = path.name
            seen.add(name)
    return disabled


def active_tests(report, baseline, project, required):
    """An extra package may ship disabled tests. Keep them visible without credit."""
    proof = report["evidence"]
    if report["status"] != "BLOCKED" or proof.get("reason") != "test skipped" or "discovered" not in proof:
        return report
    inactive = set()
    for directory, control in proof.get("package_baselines", {}).items():
        old = control.get("result", {}).get("evidence", {})
        if (old.get("reason") != "test skipped" or old.get("failures") or "discovered" not in old
                or not set(old["passed"]) <= set(proof["passed"])):
            return report
        original = _disabled_tests(baseline / directory)
        current = _disabled_tests(project / directory)
        for test in old["skipped"]:
            name = test.partition(":")[2]
            path = original.get(name)
            if (not path or current.get(name) != path
                    or (baseline / directory / path).read_bytes() != (project / directory / path).read_bytes()):
                return report
            inactive.add(test)
    if not inactive or inactive != set(proof["skipped"]):
        return report
    status, active = test_outcome(proof["passed"], proof["failures"], [], proof["errors"], required)
    comparison = dict.fromkeys(inactive, "inactive")
    return observation("tests", status, {**proof, **active, "discovered": proof["discovered"],
                                         "inactive": sorted(inactive), "test_comparison": comparison})


def _helper_type_reference(source, column, package, symbol):
    """A repeated type in a test helper does not establish a missing API by itself."""
    if not symbol:
        return False
    text = source.encode()
    prefix = text[:column - 1].decode("utf-8", "replace")
    suffix = text[column - 1:].decode("utf-8", "replace")
    name = f"{package}.{symbol}" if package else symbol
    if not suffix.startswith(name):
        return False
    tail = suffix[len(name):].lstrip()
    return (re.fullmatch(r"func \w+\([^)]*", prefix) is not None
            or (prefix.rstrip().endswith("map[") and tail.startswith("]"))
            or tail.startswith("{"))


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
    # Go can compile the internal and external tests independently. Two failed
    # packages cannot prove sensitivity, but both sets of locations are useful
    # before the candidate's tests become immutable.
    failed_builds = [event for event in events if event["Action"] == "build-fail"]
    if len(failed_builds) > 1:
        locations = []
        for event in events:
            if event["Action"] != "build-output" or not isinstance(event.get("Output"), str):
                continue
            match = re.match(r"(?:[\w.-]+/)*([\w.-]+_test\.go:[1-9]\d*:[1-9]\d*): ", event["Output"])
            if match and (tree / entry / match[1].partition(":")[0]).is_file():
                locations.append(match[1])
        return {"unattributed_build_errors": locations} if locations else {}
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
    keys = {}
    declaration_files = {}
    unattributed = []
    lines = []
    for event in events[:build_end]:
        output = event.get("Output")
        if not isinstance(output, str) or event.get("ImportPath") != import_path:
            return {}
        lines.extend(output.splitlines())
    # Only the required test can establish a dependency. A helper may repeat
    # an already proven type; another test may call the same local function.
    direct_references = set()
    extra_references = []
    for output in _diagnostics(lines):
        if output == "# " + import_path:
            continue
        location = re.match(r"(?P<file>[^\s:]+_test\.go):(?P<line>[1-9]\d*):(?P<column>[1-9]\d*): ", output)
        if not location:
            return {}
        path = Path(location["file"])
        if path.parent not in (Path("."), Path(entry)):
            return {}
        lines = _go_source_lines(tree / entry / path.name)
        line = int(location["line"])
        if line > len(lines):
            return {}
        # A top-level declaration between the test and the diagnostic is not part of the test.
        statement = next((text for text in reversed(lines[:line]) if text and not text[0].isspace()), "")
        test = re.match(r"func (Test\w+)\s*\(", statement)
        match = _DECLARATION.fullmatch(output)
        position = f"{path.name}:{line}:{location['column']}"
        if not match:
            unattributed.append(position)
            continue
        symbol = match["symbol"]
        package = match["package"]
        reference = (path.name if package else "", package, symbol)
        external = import_path == f"{target}_test [{target}.test]"
        imports = {}
        if external:
            source = (tree / entry / path.name).read_text()
            imports = _imports(source, {target}, external_test=True)
            if package in imports:
                reference = ("", target, symbol)
        if not test:
            if _helper_type_reference(lines[line - 1], int(location["column"]), package, symbol):
                extra_references.append((reference, position))
            else:
                unattributed.append(position)
            continue
        name = f"{target}:{test[1]}"
        if name not in required:
            if symbol and not reference[0]:
                extra_references.append((reference, position))
            else:
                unattributed.append(position)
            continue
        if symbol:
            direct_references.add(reference)
        owner, declaration = _declaration(match, lines)
        if not declaration or (owner not in imports and (owner or external)):
            unattributed.append(position)
            continue
        missing.setdefault(name, []).append(declaration)
        keys.setdefault(name, []).append(_declaration_key(target, match, declaration))
        declaration_files.setdefault(name, set()).add((Path(entry) / path.name).as_posix())
    unattributed.extend(position for ref, position in extra_references if ref not in direct_references)
    if unattributed:
        return {"unattributed_build_errors": unattributed}
    if set(missing) != set(required):
        return {}
    proof = dict(failed=sorted(missing), missing_declarations=missing, declaration_keys=keys, unrelated_failures=[],
                 declaration_files={name: sorted(paths) for name, paths in declaration_files.items()})
    if extra_references:
        proof["additional_references"] = [position for _, position in extra_references]
    return proof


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
    locations = _failure_locations(events, failed) if failed else {}
    if invalid or any(running is not None for running in packages.values()) or not (passed or failed or skipped):
        if locations:
            partial["failure_locations"] = locations
        return "BLOCKED", {"reason": "incomplete or invalid Go test report",
                           "incomplete_test_run": True, **partial}

    def names(group):
        return {f"{package}:{name}" for package, name in group}

    failures = names(failed)
    status, evidence = test_outcome(names(passed), failures, names(skipped), [], required)
    if failed or skipped:
        evidence["diagnostics"] = _diagnostics_by_test(events, failed | skipped)
    if locations:
        evidence["failure_locations"] = locations
    if "failed" in evidence:
        matched = set(evidence["failed"])
        subtests = tuple(name + "/" for name in matched)
        evidence["unrelated_failures"] = sorted(name for name in failures - matched if not name.startswith(subtests))
    return status, evidence


def _diagnostics_by_test(events, problems):
    """Keep the exact diagnostic identity without exposing user output or elapsed time."""
    messages = {}
    for event in events:
        test = event["Package"], event.get("Test")
        output = event.get("Output")
        if event["Action"] != "output" or test not in problems or not isinstance(output, str):
            continue
        if event.get("OutputType") != "error":
            continue
        messages.setdefault(":".join(test), []).append(output)
    return {name: digest(lines) for name, lines in messages.items()}


def compare_tests(candidate, original, package):
    """Compare only complete named outcomes. An absent original suite has no verdict."""
    comparison = {}
    for kind in ("failures", "skipped"):
        for name in candidate.get(kind, ()):
            if name.partition(":")[0] != package:
                continue
            if original.get("incomplete_test_run") or "discovered" not in original:
                outcome = "unknown"
            elif name not in original["discovered"]:
                outcome = "new_test"
            elif name in original["passed"]:
                outcome = "regression" if kind == "failures" else "new_skip"
            elif name not in original[kind]:
                outcome = "changed_outcome"
            else:
                cause = candidate.get("diagnostics", {}).get(name)
                previous = original.get("diagnostics", {}).get(name)
                if not cause or not previous:
                    outcome = "unknown"
                elif cause != previous:
                    outcome = "different_failure" if kind == "failures" else "different_skip"
                else:
                    outcome = "same_failure" if kind == "failures" else "same_skip"
            comparison[name] = outcome
    return comparison


def _failure_locations(events, failed):
    """Keep up to ten source locations without publishing arbitrary test output."""
    locations = {}
    seen = set()
    for event in events:
        if event["Action"] != "output" or not isinstance(event.get("Output"), str):
            continue
        test = event.get("Package"), event.get("Test")
        if not all(isinstance(value, str) for value in test) or test not in failed:
            continue
        match = re.match(r"[ \t]*([A-Za-z0-9_-]+_test\.go:[1-9]\d*):", event["Output"])
        if not match or (test, match[1]) in seen:
            continue
        seen.add((test, match[1]))
        locations.setdefault(":".join(test), []).append(match[1])
        if len(seen) == 10:
            break
    return locations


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
