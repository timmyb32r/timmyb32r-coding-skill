"""Execute approved checks against a sealed, disposable project copy."""
import os
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path

from . import cases, go_cli, project, python_cli, snapshot
from .contracts import canonical, digest, environment_hash, observation

_MAX_OUTPUT = 1024 * 1024
_MAX_CLI_OUTPUT = 64 * 1024
_TIMEOUT_SECONDS = 45
_LARGE_GO_TIMEOUT_SECONDS = 180
_LARGE_GO_TEST_TIMEOUT_SECONDS = 300


class Blocked(Exception):
    """The runner lacks evidence for a project verdict."""

    def __init__(self, reason, *, stdout=None, output_limit_exceeded=False):
        super().__init__(reason)
        self.stdout = stdout
        self.evidence = {"reason": reason, "output_limit_exceeded": output_limit_exceeded}


def run(tree: Path, profile: dict, cases: list, *, baseline=None, regressions=(), replay_paths=None,
        baseline_history=None) -> list[dict]:
    """Run a validated plan. The caller owns the sealed tree and case authorization."""
    checks = ["build", "tests", *(case["case"] for case in cases)]
    results = []
    try:
        _authorize_clients(profile, cases)
        adapter = _adapter(profile)
        entry = profile["entry"] if project.enabled(profile) else None
        if regressions and (baseline is None or not set(regressions).issubset(profile["required_tests"])):
            raise Blocked("regressions require a baseline and approved test names")
        with tempfile.TemporaryDirectory() as workspace, ExitStack() as cleanup:
            worktree = Path(workspace) / "project"
            large = _copy_project(tree, worktree)
            sandbox = _Sandbox(profile["image"], worktree, cleanup,
                               large_go=large and entry is not None and adapter is go_cli)
            if entry and adapter is go_cli and (large or cases):
                sandbox.prepare_go_cache()
            results = _project_checks(sandbox, adapter, profile, entry, baseline, regressions, replay_paths,
                                      baseline_history)
            build = results[0]
            for case in cases:
                if build["status"] != "PASS":
                    results.append(observation(case["case"], "BLOCKED", {
                        "blocked_by": "build", "reason": "project unavailable" if entry else "CLI unavailable",
                    }))
                elif entry:
                    # Limit disk usage to one compiled client, even when replaying a long history.
                    with ExitStack() as client_cleanup:
                        client = sandbox.for_client(client_cleanup)
                        results.append(_case(adapter, client, entry, case, additional=profile.get("client_entries", ())))
                else:
                    results.append(_case(adapter, sandbox, profile["entry"], case))
            return results
    except (OSError, Blocked) as error:
        reason = str(error) if isinstance(error, Blocked) else "workspace unavailable"
        if results:
            for row in results:
                row["cleanup_error"] = reason
                row["candidate_status"] = row["status"]
                row["status"] = "BLOCKED"
            seen = {row["id"] for row in results}
            results.extend(observation(name, "BLOCKED", {"reason": reason}) for name in checks if name not in seen)
            return results
        return [observation(check, "BLOCKED", {"reason": reason}) for check in checks]


def _authorize_clients(profile, checks):
    try:
        project.validate_profile(profile)
        for case in checks:
            if project.enabled(profile) or case.get("adapter") == "project":
                cases.authorize(case, profile)
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise Blocked("invalid project profile or client") from error


def preview_go_test(tree, profile, baseline, selector):
    """Run named tests from one package without changing the review record."""
    if not project.enabled(profile) or profile["language"] != "go" or not isinstance(selector, str):
        raise ValueError("expected a Go project and package:TestName")
    project.validate_profile(profile)
    package, _, names = selector.partition(":")
    selected = names.split(",")
    if (len(selected) > 16 or len(set(selected)) != len(selected)
            or any(not re.fullmatch(r"Test[A-Za-z0-9_]+", name) for name in selected)):
        raise ValueError("expected package:TestName with up to 16 distinct test names")
    entry = profile["entry"]
    builds, tests = go_cli.changed_packages(baseline, tree, entry)
    if package not in (entry, *builds, *tests):
        raise ValueError("select the entry package or a changed Go package")
    try:
        _adapter(profile)
        with tempfile.TemporaryDirectory() as work, ExitStack() as cleanup:
            copy = Path(work) / "project"
            large = _copy_project(tree, copy)
            sandbox = _Sandbox(profile["image"], copy, cleanup, large_go=large)
            return go_cli.tests(sandbox, [], entry=package, selected=selected)
    except Blocked as error:
        return observation("tests", "BLOCKED", error.evidence)


def _project_checks(sandbox, adapter, profile, entry, baseline, regressions, replay_paths=None,
                    baseline_history=None):
    builds, tests_in = (), ()
    if entry and adapter is go_cli and baseline is not None:
        builds, tests_in = go_cli.changed_packages(baseline, sandbox.project, entry)
    with ThreadPoolExecutor(max_workers=2) as pool:
        build = pool.submit(_build, adapter, sandbox, profile["entry"], library=entry is not None, additional=builds)
        replay = None
        if regressions and entry and adapter is go_cli:
            # Resolve baseline failures outside the required regressions before pinning new tests.
            replay = _sensitivity(adapter, sandbox, baseline, regressions, entry=entry, replay_paths=replay_paths)
            original = replay["evidence"].get("baseline_regression", {}).get("evidence", {})
            if original.get("unattributed_build_errors") or original.get("unrelated_failures"):
                return [build.result(), replay]
        tests = _tests(adapter, sandbox, profile["required_tests"], entry=entry, additional=tests_in)
        compiled = build.result()
    if tests_in and tests["status"] != "PASS":
        _compare_extra_packages(sandbox, profile, baseline, tests_in, tests["evidence"], baseline_history or {})
        tests = go_cli.active_tests(tests, baseline, sandbox.project, profile["required_tests"])
    if regressions and tests["status"] == "PASS":
        if replay is None:
            replay = _sensitivity(adapter, sandbox, baseline, regressions, entry=entry)
        tests["evidence"].update(replay["evidence"])
        tests["status"] = replay["status"]
    return [compiled, tests]


def _compare_extra_packages(sandbox, profile, baseline, additional, evidence, history):
    """Run only affected original packages. Never copy candidate tests into this control."""
    problems = evidence.get("failures", []) + evidence.get("skipped", [])
    packages = evidence.get("package_dirs", {})
    if not problems:
        return
    comparisons = evidence.setdefault("test_comparison", {})
    for name in problems:
        if name.partition(":")[0] not in packages:
            comparisons[name] = "unknown"
    affected = {name.partition(":")[0] for name in problems}
    extra = {name: packages[name] for name in sorted(affected) if packages.get(name) in additional}
    if not extra:
        return
    scope = [snapshot.copy_digest(baseline), environment_hash(profile), sandbox.large_go]
    controls = evidence["package_baselines"] = {}
    for package, directory in extra.items():
        files = list((baseline / directory).glob("*.go"))
        if not files or not any(path.match(go_cli.TEST_FILES) for path in files):
            controls[directory] = {"absence": "no_tests" if files else "no_package"}
            comparisons.update({name: "new_test" for name in problems if name.partition(":")[0] == package})
            continue
        key = digest([scope, go_cli.test_command(directory)])
        original = history.get(key, {}).get("tests")
        if original is None:
            original = _original_package(sandbox, baseline, directory)
        controls[directory] = {"key": key, "result": original}
        comparisons.update(go_cli.compare_tests(evidence, original["evidence"], package))


def _original_package(sandbox, baseline, directory):
    try:
        with tempfile.TemporaryDirectory() as work, ExitStack() as cleanup:
            source = Path(work) / "project"
            _copy_project(baseline, source)
            original = _Sandbox(sandbox.image, source, cleanup, large_go=sandbox.large_go)
            return _tests(go_cli, original, [], entry=directory)
    except (OSError, Blocked):
        return observation("tests", "BLOCKED", {"reason": "original package unavailable"})


def _sensitivity(adapter, sandbox, baseline, regressions, *, entry=None, replay_paths=None):
    """Replay the proven suite on B. The candidate always runs the entire current suite."""
    try:
        combined = sandbox.project.parent / "baseline"
        large = _copy_project(baseline, combined)
        for path in snapshot.test_paths(combined, adapter.TEST_FILES):
            path.unlink()
        for path in snapshot.test_paths(sandbox.project, adapter.TEST_FILES):
            relative = path.relative_to(sandbox.project)
            if replay_paths is not None and relative.as_posix() not in replay_paths:
                continue
            target = combined / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            shutil.copymode(path, target)
        original = _Sandbox(sandbox.image, combined, sandbox.cleanup,
                            large_go=(large or sandbox.large_go) and entry is not None and adapter is go_cli)
        result = _tests(adapter, original, regressions, entry=entry, replay=True)
    except (OSError, Blocked):
        return observation("tests", "BLOCKED", {"reason": "baseline replay unavailable"})
    proof = result["evidence"]
    evidence = {"baseline_regression": result, "limitation": "Failure on B proves a difference, not sensitivity to every defect."}
    if result["status"] == "FAIL" and _matches_regressions(adapter, proof, set(regressions)):
        return observation("tests", "PASS", evidence)
    return observation("tests", "BLOCKED", {**evidence, "reason": "regression not demonstrated on baseline"})


def _matches_regressions(adapter, proof, regressions):
    if set(proof.get("failed", ())) != regressions:
        return False
    if adapter is go_cli:
        return not proof["unrelated_failures"]
    return proof["failure_count"] == len(regressions)


def _adapter(profile):
    image = profile["image"]
    if not project.pinned_image(image):
        raise Blocked("image must be pinned by digest")
    entry = profile["entry"]
    if not entry or Path(entry).is_absolute() or ".." in Path(entry).parts or entry.startswith("-"):
        raise Blocked("invalid relative entry")
    if profile["language"] == "go":
        if any(not re.fullmatch(r"[^:\s]+:Test[^:\s]+", name) for name in profile["required_tests"]):
            raise Blocked("Go test names require package:TestName")
        return go_cli
    if profile["language"] == "python" and entry.endswith(".py"):
        if any(len(name.split(".")) < 3 or not all(part.isidentifier() for part in name.split("."))
               for name in profile["required_tests"]):
            raise Blocked("Python test names require module.Class.method")
        return python_cli
    raise Blocked("unsupported language")


def _copy_project(tree, project):
    if tree.is_symlink() or not tree.is_dir():
        raise Blocked("invalid project tree")
    project.mkdir(mode=0o755)
    files = 0
    size_bytes = 0
    for path in tree.rglob("*"):
        target = project / path.relative_to(tree)
        info = path.lstat()
        mode = info.st_mode
        if ".git" in path.parts:
            raise Blocked("Git metadata in project tree")
        if stat.S_ISDIR(mode):
            target.mkdir(mode=0o755)
        elif stat.S_ISREG(mode):
            files += 1
            size_bytes += info.st_size
            shutil.copyfile(path, target)
            target.chmod(0o555 if mode & stat.S_IXUSR else 0o444)
        else:
            raise Blocked("unsupported project input")
    return snapshot.exceeds_default_size(files, size_bytes)


def _build(adapter, sandbox, entry, *, library=False, additional=()):
    try:
        if library and adapter is go_cli:
            return go_cli.build_project(sandbox, entry, additional=additional)
        if library:
            return adapter.build_project(sandbox, entry)
        return adapter.build(sandbox, entry)
    except OSError:
        return observation("build", "BLOCKED", {"reason": "build process unavailable"})
    except Blocked as error:
        return observation("build", "BLOCKED", error.evidence)


def _tests(adapter, sandbox, required, *, entry=None, replay=False, additional=()):
    try:
        if additional:
            report = go_cli.tests(sandbox, required, entry=entry, additional=additional)
        elif entry is not None:
            report = adapter.tests(sandbox, required, entry=entry, replay=replay)
        else:
            report = adapter.tests(sandbox, required)
    except OSError:
        return observation("tests", "BLOCKED", {"reason": "test process unavailable"})
    except Blocked as error:
        if error.stdout is None:
            return observation("tests", "BLOCKED", error.evidence)
        _, partial = adapter.test_report(error.stdout, required)
        observed = partial.get("observed_tests", partial.get("discovered", []))
        for field in ("passed", "discovered", "count", "failed", "failure_count", "unrelated_failures",
                      "required", "missing_declarations", "declaration_keys"):
            partial.pop(field, None)
        report = observation("tests", "BLOCKED", {
            **partial, **error.evidence, "observed_tests": observed,
            "incomplete_test_run": bool(observed),
        })
    evidence = report["evidence"]
    observed = evidence.get("discovered") or evidence.get("observed_tests")
    if adapter is go_cli and observed:
        try:
            directories = go_cli.package_directories(sandbox, observed, entry=entry, additional=additional)
            if directories is not None:
                evidence["package_dirs"] = directories
            evidence["observed_dirs"] = sorted(set(directories.values())) if directories is not None else None
        except (OSError, Blocked):
            evidence["observed_dirs"] = None
    return report


def _exact_mismatch(expected, actual):
    """Report the first differing byte without copying untrusted output into the review."""
    for offset, (left, right) in enumerate(zip(expected, actual)):
        if left != right:
            break
    else:
        offset = min(len(expected), len(actual))
    prefix = expected[:offset]
    return {"line": prefix.count(b"\n") + 1, "byte": offset - prefix.rfind(b"\n")}


def _case(adapter, sandbox, entry, case, *, additional=()):
    client = case.get("adapter") == "project"
    command = adapter.CLIENT_COMMAND if client else [*adapter.command(entry), *case["args"]]
    evidence = {"command": command, "expected": case["expect"]}
    try:
        if client:
            source = case["args"][0]
            evidence["client_sha256"] = sha256(source.encode()).hexdigest()
            if adapter is go_cli:
                failure = go_cli.prepare_client(sandbox, entry, source, additional=additional)
                if failure:
                    return observation(case["case"], failure["status"], {**evidence, **failure["evidence"]})
                result = sandbox.execute(command, built=True)
            else:
                volume = sandbox.stage_client("main.py", source)
                result = sandbox.execute(command, client=volume)
        else:
            result = sandbox.execute(command, built=adapter is go_cli)
        evidence["observed"] = {
            "exit": result.returncode,
            "stdout_bytes": len(result.stdout),
            "stdout_sha256": sha256(result.stdout).hexdigest(),
            "stderr_bytes": len(result.stderr),
        }
        if len(result.stdout) > _MAX_CLI_OUTPUT:
            evidence.update(reason="CLI output limit exceeded", output_limit_exceeded=True)
            return observation(case["case"], "BLOCKED", evidence)
        if adapter is python_cli and result.returncode == 1:
            if client:
                evidence.update(python_cli.client_evidence(result.stderr, entry, source))
            errors = re.findall(rb"(?m)^(NameError|ImportError|ModuleNotFoundError):", result.stderr)
            if b"ModuleNotFoundError" in errors:
                evidence["observed"]["error"] = "ModuleNotFoundError"
                evidence["reason"] = "Python dependency unavailable"
                return observation(case["case"], "BLOCKED", evidence)
            if errors:
                evidence["observed"]["error"] = errors[-1].decode("ascii")
            if errors or b"Traceback (most recent call last):" in result.stderr:
                evidence["reason"] = "Python process raised an exception"
                return observation(case["case"], "FAIL", evidence)
        passed = cases.compare(case["expect"], result.returncode, result.stdout)
    except Blocked as error:
        evidence.update(error.evidence)
        if error.stdout is not None:
            evidence["stdout_bytes_received"] = len(error.stdout)
            if len(error.stdout) > _MAX_CLI_OUTPUT:
                evidence["output_limit_exceeded"] = True
        return observation(case["case"], "BLOCKED", evidence)
    evidence["reason"] = "matched" if passed else "exit or stdout mismatch"
    if not passed and result.returncode == case["expect"]["exit"]:
        rule = case["expect"]["stdout"]
        if rule["op"] == "exact":
            evidence["stdout_mismatch"] = _exact_mismatch(rule["value"].encode(), result.stdout)
        elif rule["op"] == "json":
            # A matching last line explains the failure but never replaces the full comparison.
            lines = result.stdout.rstrip().splitlines()
            if len(lines) > 1 and cases.compare(case["expect"], result.returncode, lines[-1]):
                evidence.update(extra_stdout_lines=len(lines) - 1,
                                reason="Unexpected lines before the expected JSON. Keep stdout for the result.")
            elif (path := cases.json_mismatch_path(rule, result.stdout)) is not None:
                evidence["json_mismatch_path"] = path
    return observation(case["case"], "PASS" if passed else "FAIL", evidence)


class _Sandbox:
    def __init__(self, image, project, cleanup, *, large_go=False, source=None, go_cache=None):
        self.image = image
        self.cleanup = cleanup
        self.project = project
        self.large_go = large_go
        self.binary = None
        self.go_cache = go_cache
        self.source = source
        if source is None:
            # MCP and CLI use umask 077. Only the disposable copy crosses into
            # Docker, where the unprivileged user must traverse every directory.
            for directory, _, _ in os.walk(project):
                os.chmod(directory, 0o755)
            self.source = self._create(["/bin/true"], ["--volume=/project"])
            _control("cp", f"{project}/.", f"{self.source}:/project")

    def for_client(self, cleanup):
        return _Sandbox(self.image, self.project, cleanup, source=self.source, large_go=self.large_go,
                        go_cache=self.go_cache)

    def prepare_go_cache(self):
        # Only the compiler sees this volume. The parent owns it until the last client finishes.
        self.go_cache = self._output_volume("/go-cache")

    def _output_volume(self, mount):
        name = self._create(["/bin/true"], [f"--volume={mount}"])
        output = self.project.parent / "out"
        output.mkdir(exist_ok=True)
        output.chmod(0o777)
        _control("cp", str(output), f"{name}:{mount}")
        return name

    def stage_client(self, filename, source, *, package=None):
        """Only Docker receives the source as an executable input, on its own read-only volume."""
        if package and (self.project / package).exists():
            raise Blocked("client package overlaps a project file")
        name = self._create(["/bin/true"], ["--volume=/client"])
        with tempfile.TemporaryDirectory(dir=self.project.parent) as directory:
            path = Path(directory) / filename
            path.write_bytes(source.encode())
            path.chmod(0o444)
            _control("cp", str(path), f"{name}:/client/{filename}")
            if package:
                overlay = Path(directory) / "overlay.json"
                target = str(Path("/project") / package / filename)
                overlay.write_bytes(canonical({"Replace": {target: f"/client/{filename}"}}))
                overlay.chmod(0o444)
                _control("cp", str(overlay), f"{name}:/client/overlay.json")
        return name

    def execute(self, command, *, build=False, built=False, client=None):
        mounts = [f"--volumes-from={self.source}:ro"]
        if client:
            mounts.append(f"--volumes-from={client}:ro")
        # Inheriting the compiler's volumes at execution would also expose its cache.
        if build:
            self.binary = self._output_volume("/binary")
            mounts.append(f"--volumes-from={self.binary}:rw")
        if built:
            mounts.append(f"--volumes-from={self.binary}:ro")
        cache = "/scratch/cache"
        timeout = _LARGE_GO_TIMEOUT_SECONDS if self.large_go else _TIMEOUT_SECONDS
        if self.go_cache and command[:2] == ["go", "build"]:
            mounts.append(f"--volumes-from={self.go_cache}:rw")
            cache = "/go-cache/out"
        elif self.large_go and command[:2] == ["go", "test"]:
            # The same command pays for both a cold build and the integration tests.
            timeout = _LARGE_GO_TEST_TIMEOUT_SECONDS
            # Test code can write to GOCACHE. Never share that cache with another check or a client.
            test_cache = self._output_volume("/go-test-cache")
            mounts.append(f"--volumes-from={test_cache}:rw")
            cache = "/go-test-cache/out"
        name = self._create(command, mounts, cache=cache)
        result = _capture(["docker", "start", "-a", name], timeout_seconds=timeout)
        try:
            state = _control("inspect", "--format",
                             "{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.State.Error}}", name)
        except Blocked as error:
            raise Blocked(str(error), stdout=result.stdout) from error
        if state != f"exited {result.returncode} false " or not 0 <= result.returncode < 125:
            raise Blocked("container failed or terminated unexpectedly", stdout=result.stdout)
        return result

    def _create(self, command, mounts, *, cache="/scratch/cache"):
        name = "timmy-gate-" + uuid.uuid4().hex
        # A cold build of a large Go module can exceed the default cache and time budget.
        memory, scratch = ("3g", "2g") if self.large_go else ("1g", "512m")
        options = [
            "--name", name, "--pull=never", "--network=none", "--read-only",
            "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=128", f"--memory={memory}", f"--memory-swap={memory}", "--cpus=2",
            "--log-driver=none", f"--tmpfs=/scratch:rw,exec,nosuid,nodev,size={scratch}",
            "--workdir=/project", "--env=HOME=/scratch", f"--env=GOCACHE={cache}",
            "--env=TMPDIR=/scratch",
            "--env=GOPROXY=off", "--env=GOTOOLCHAIN=local", "--env=CGO_ENABLED=0",
        ]
        _control("create", *options, *mounts, "--entrypoint", command[0], self.image, *command[1:])
        self.cleanup.callback(_control, "rm", "-fv", name)
        return name


def _control(*args):
    try:
        result = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Blocked("Docker unavailable") from error
    if result.returncode:
        raise Blocked(f"Docker {args[0]} failed")
    return result.stdout.decode("ascii", "replace").rstrip("\n")


def _capture(argv, *, timeout_seconds=None):
    deadline = time.monotonic() + (_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds)
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        try:
            stdout, stderr = _read_output(process, deadline)
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
            return subprocess.CompletedProcess(argv, code, stdout, stderr)
        except subprocess.TimeoutExpired as error:
            raise Blocked("container timeout", stdout=stdout) from error
        finally:
            if process.poll() is None:
                process.kill()


def _read_output(process, deadline, *, limit=None):
    if limit is None:
        limit = _MAX_OUTPUT
    stdout = bytearray()
    stderr = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ, stdout)
        selector.register(process.stderr, selectors.EVENT_READ, stderr)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Blocked("container timeout", stdout=bytes(stdout))
            try:
                for key, _ in selector.select(remaining):
                    data = os.read(key.fd, 65536)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    key.data.extend(data)
                    if len(stdout) + len(stderr) > limit:
                        raise Blocked("container output limit exceeded", stdout=bytes(stdout[:limit]),
                                      output_limit_exceeded=True)
            except OSError as error:
                raise Blocked("container output unavailable", stdout=bytes(stdout)) from error
    return bytes(stdout), bytes(stderr)
