"""Go module build, named test evidence and the compiled CLI."""
from .contracts import decode, observation, test_outcome

TEST_FILES = "*_test.go"
_BINARY = "/binary/out/report"


def command(entry):
    return [_BINARY]


def build(sandbox, entry):
    target = "." if entry == "." else "./" + entry.removeprefix("./")
    commands = [["go", "build", "-o", "/scratch/build/", "./..."], ["go", "build", "-o", _BINARY, target]]
    for invocation in commands:
        result = sandbox.execute(invocation, build=invocation == commands[-1])
        if result.returncode:
            return _failure("build", invocation, result)
    if sandbox.execute(["test", "-x", _BINARY], built=True).returncode:
        return observation("build", "FAIL", {"reason": "missing executable CLI", "command": commands[-1]})
    return observation("build", "PASS", {"commands": commands, "reason": "module and CLI built"})


def tests(sandbox, required):
    invocation = ["go", "test", "-count=1", "-json", "./..."]
    result = sandbox.execute(invocation)
    status, evidence = test_report(result.stdout, required)
    if result.returncode:
        if result.returncode != 1 or status != "FAIL":
            failure = _failure("tests", invocation, result)
            failure["evidence"] = {**evidence, **failure["evidence"]}
            failure["evidence"]["observed_tests"] = evidence.get("observed_tests", evidence.get("discovered", []))
            failure["evidence"]["incomplete_test_run"] = bool(failure["evidence"]["observed_tests"])
            return failure
    elif status == "FAIL":
        return observation("tests", "BLOCKED", {**evidence, "reason": "inconsistent Go test exit"})
    return observation("tests", status, {"command": invocation, **evidence})


def observed_directories(sandbox, names):
    """Use Go's own package mapping. Unknown ownership keeps the conservative default."""
    result = sandbox.execute(["go", "list", "-e", "-f", "{{.ImportPath}}\t{{.Dir}}", "./..."])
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


def test_report(raw, required):
    """Require paired test and package events, including named regressions."""
    packages = set()
    running = set()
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
            if action == "start" and not name and package not in packages:
                packages.add(package)
            elif package not in packages:
                raise ValueError("unexpected package")
            elif action == "run" and name and (package, name) not in running | passed | failed | skipped:
                running.add((package, name))
            elif action in ("pass", "fail", "skip") and name:
                if action == "fail":
                    failed.add((package, name))
                    failed_packages.add(package)
                elif action == "skip":
                    skipped.add((package, name))
                else:
                    passed.add((package, name))
                running.remove((package, name))
            elif action in ("pass", "skip", "fail") and not name:
                if (action == "fail") != (package in failed_packages):
                    raise ValueError("unexpected package result")
                packages.remove(package)
            elif action not in ("output", "pause", "cont"):
                raise ValueError("unexpected event")
    except (KeyError, TypeError, ValueError, RecursionError):
        invalid = True
    if invalid or running or packages or not (passed or failed or skipped):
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


def _events(raw):
    """Retain test starts across interleaved build failures and incomplete packages."""
    events = []
    observed = set()
    failures = set()
    skipped = set()
    invalid = False
    for line in raw.splitlines():
        try:
            event = decode(line)
            if event["Action"] == "build-output":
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
