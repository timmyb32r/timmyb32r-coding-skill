"""Execute approved CLI checks against a sealed, disposable project copy."""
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

from . import cases, go_cli, python_cli, snapshot
from .contracts import observation

_MAX_OUTPUT = 1024 * 1024
_MAX_CLI_OUTPUT = 64 * 1024
_TIMEOUT_SECONDS = 45


class Blocked(Exception):
    """The runner lacks evidence for a project verdict."""

    def __init__(self, reason, *, stdout=None, output_limit_exceeded=False):
        super().__init__(reason)
        self.stdout = stdout
        self.evidence = {"reason": reason, "output_limit_exceeded": output_limit_exceeded}


def run(tree: Path, profile: dict, cases: list, *, baseline=None, regressions=()) -> list[dict]:
    """Run a validated plan. The caller owns the sealed tree and case authorization."""
    checks = ["build", "tests", *(case["case"] for case in cases)]
    results = []
    try:
        adapter = _adapter(profile)
        if regressions and (baseline is None or not set(regressions).issubset(profile["required_tests"])):
            raise Blocked("regressions require a baseline and approved test names")
        with tempfile.TemporaryDirectory() as workspace, ExitStack() as cleanup:
            project = Path(workspace) / "project"
            _copy_project(tree, project)
            sandbox = _Sandbox(profile["image"], project, cleanup)
            with ThreadPoolExecutor(max_workers=2) as pool:
                tests = pool.submit(_tests, adapter, sandbox, profile["required_tests"])
                build = _build(adapter, sandbox, profile["entry"])
                results = [build, tests.result()]
            if regressions and results[1]["status"] == "PASS":
                results[1] = _sensitivity(adapter, sandbox, baseline, regressions, results[1])
            for case in cases:
                if build["status"] != "PASS":
                    results.append(observation(case["case"], "BLOCKED", {
                        "blocked_by": "build", "reason": "CLI unavailable",
                    }))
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


def _sensitivity(adapter, sandbox, baseline, regressions, candidate):
    """Run the candidate test files against the original implementation."""
    evidence = candidate["evidence"]
    try:
        combined = sandbox.project.parent / "baseline"
        _copy_project(baseline, combined)
        for path in snapshot.test_paths(combined, adapter.TEST_FILES):
            path.unlink()
        for path in snapshot.test_paths(sandbox.project, adapter.TEST_FILES):
            target = combined / path.relative_to(sandbox.project)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            target.chmod(0o444)
        original = _Sandbox(sandbox.image, combined, sandbox.cleanup)
        result = _tests(adapter, original, regressions)
    except (OSError, Blocked):
        return observation("tests", "BLOCKED", {**evidence, "reason": "baseline replay unavailable"})
    proof = result["evidence"]
    evidence["baseline_regression"] = result
    evidence["limitation"] = "Failure on B proves a difference, not sensitivity to every defect."
    if result["status"] == "FAIL" and _matches_regressions(adapter, proof, set(regressions)):
        return candidate
    return observation("tests", "BLOCKED", {**evidence, "reason": "regression not demonstrated on baseline"})


def _matches_regressions(adapter, proof, regressions):
    if set(proof.get("failed", ())) != regressions:
        return False
    if adapter is go_cli:
        return not proof["unrelated_failures"]
    return proof["failure_count"] == len(regressions)


def _adapter(profile):
    image = profile["image"]
    if not re.fullmatch(r"(?:[a-z0-9][a-z0-9./:_-]*@)?sha256:[a-f0-9]{64}", image):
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
    for path in tree.rglob("*"):
        target = project / path.relative_to(tree)
        mode = path.lstat().st_mode
        if ".git" in path.parts:
            raise Blocked("Git metadata in project tree")
        if stat.S_ISDIR(mode):
            target.mkdir(mode=0o755)
        elif stat.S_ISREG(mode):
            shutil.copyfile(path, target)
            target.chmod(0o555 if mode & 0o111 else 0o444)
        else:
            raise Blocked("unsupported project input")


def _build(adapter, sandbox, entry):
    try:
        return adapter.build(sandbox, entry)
    except OSError:
        return observation("build", "BLOCKED", {"reason": "build process unavailable"})
    except Blocked as error:
        return observation("build", "BLOCKED", error.evidence)


def _tests(adapter, sandbox, required):
    try:
        report = adapter.tests(sandbox, required)
    except OSError:
        return observation("tests", "BLOCKED", {"reason": "test process unavailable"})
    except Blocked as error:
        if error.stdout is None:
            return observation("tests", "BLOCKED", error.evidence)
        _, partial = adapter.test_report(error.stdout, required)
        observed = partial.get("observed_tests", partial.get("discovered", []))
        report = observation("tests", "BLOCKED", {
            **partial, **error.evidence, "observed_tests": observed,
            "incomplete_test_run": bool(observed),
        })
    evidence = report["evidence"]
    if adapter is go_cli and evidence.get("observed_tests"):
        try:
            evidence["observed_dirs"] = go_cli.observed_directories(sandbox, evidence["observed_tests"])
        except (OSError, Blocked):
            evidence["observed_dirs"] = None
    return report


def _case(adapter, sandbox, entry, case):
    command = [*adapter.command(entry), *case["args"]]
    evidence = {"command": command, "expected": case["expect"]}
    try:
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
    return observation(case["case"], "PASS" if passed else "FAIL", evidence)


class _Sandbox:
    def __init__(self, image, project, cleanup):
        self.image = image
        self.cleanup = cleanup
        self.project = project
        self.source = self._create(["/bin/true"], ["--volume=/project"])
        _control("cp", f"{project}/.", f"{self.source}:/project")
        self.builder = None

    def execute(self, command, *, build=False, built=False):
        source = self.builder if built else self.source
        mounts = [f"--volumes-from={source}:ro"]
        if build:
            mounts.append("--volume=/binary")
        name = self._create(command, mounts)
        if build:
            output = self.project.parent / "out"
            output.mkdir()
            output.chmod(0o777)
            _control("cp", str(output), f"{name}:/binary")
            self.builder = name
        result = _capture(["docker", "start", "-a", name])
        try:
            state = _control("inspect", "--format",
                             "{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}} {{.State.Error}}", name)
        except Blocked as error:
            raise Blocked(str(error), stdout=result.stdout) from error
        if state != f"exited {result.returncode} false " or not 0 <= result.returncode < 125:
            raise Blocked("container failed or terminated unexpectedly", stdout=result.stdout)
        return result

    def _create(self, command, mounts):
        name = "timmy-gate-" + uuid.uuid4().hex
        options = [
            "--name", name, "--pull=never", "--network=none", "--read-only",
            "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=128", "--memory=1g", "--memory-swap=1g", "--cpus=2",
            "--log-driver=none", "--tmpfs=/scratch:rw,exec,nosuid,nodev,size=512m",
            "--workdir=/project", "--env=HOME=/scratch", "--env=GOCACHE=/scratch/cache",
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


def _capture(argv):
    deadline = time.monotonic() + _TIMEOUT_SECONDS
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


def _read_output(process, deadline):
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
                    if len(stdout) + len(stderr) > _MAX_OUTPUT:
                        raise Blocked("container output limit exceeded", stdout=bytes(stdout[:_MAX_OUTPUT]),
                                      output_limit_exceeded=True)
            except OSError as error:
                raise Blocked("container output unavailable", stdout=bytes(stdout)) from error
    return bytes(stdout), bytes(stderr)
