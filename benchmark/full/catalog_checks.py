"""Disposable external tests over a copy of the project, without host mounts."""

from contextlib import contextmanager, suppress
import io
from ipaddress import IPv4Address
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile
import time
import uuid

import slop
from integrations.codex.gate import go_cli, python_cli, runner


class Blocked(RuntimeError):
    """The evaluator lacks evidence for a candidate verdict."""


class InvalidCandidate(ValueError):
    """The submitted tree violates the public workspace contract."""


def image_id(name):
    try:
        image = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", name], text=True, timeout=15
        ).strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise Blocked(f"Missing local image: {name}") from error
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise Blocked(f"Expected a single local image: {name}")
    return image


def clickhouse_image():
    return image_id(os.environ.get("TIMMY_FULL_CLICKHOUSE_IMAGE", "clickhouse/clickhouse-server:25.8"))


@contextmanager
def clickhouse(image):
    """Make one private, disposable database visible only on the test process's loopback."""
    name = f"timmy-full-db-{uuid.uuid4().hex}"
    loopback = IPv4Address(0x7F000001)
    args = [
        "docker", "run", "--pull=never", "--detach", "--rm", "--name", name,
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=1024", "--cpus=2", "--memory=2g", "--user=101:101",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=128m",
        "--tmpfs=/var/lib/clickhouse:rw,nosuid,nodev,size=512m,uid=101,gid=101",
        "--tmpfs=/var/log/clickhouse-server:rw,nosuid,nodev,size=128m,uid=101,gid=101",
        "--tmpfs=/var/run/clickhouse-server:rw,nosuid,nodev,size=16m,uid=101,gid=101",
        "--entrypoint=clickhouse-server", image, "--config-file=/etc/clickhouse-server/config.xml",
        "--", f"--listen_host={loopback}",
    ]
    try:
        subprocess.run(args, check=True, capture_output=True, timeout=30)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            ready = subprocess.run(
                ["docker", "exec", name, "clickhouse-client", f"--host={loopback}", "--port=9000",
                 "--query", "SELECT 1"], capture_output=True, timeout=5
            )
            if ready.returncode == 0 and ready.stdout.strip() == b"1":
                break
            if b"No such container" in ready.stderr:
                raise Blocked("Private ClickHouse exited during startup")
            time.sleep(0.5)
        else:
            raise Blocked("Private ClickHouse did not become ready")
        yield name
    except (OSError, subprocess.SubprocessError) as error:
        raise Blocked("Private ClickHouse unavailable") from error
    finally:
        _remove(name)


def _remove(name):
    with suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)


def files(project: Path) -> dict[str, bytes]:
    """Read the whole submission, including ignored files, except root Git metadata."""
    if project.is_symlink() or not project.is_dir():
        raise InvalidCandidate("Expected a project directory")
    result = {}
    size = 0
    for folder, directories, names in os.walk(project, onerror=_raise):
        root = Path(folder)
        if root == project and ".git" in directories:
            if (root / ".git").is_symlink():
                raise InvalidCandidate("Unexpected linked repository")
            directories.remove(".git")
        for name in directories:
            if name == ".git" or (root / name).is_symlink():
                raise InvalidCandidate("Unexpected linked directory or nested repository")
        for name in names:
            path = root / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or name == ".git":
                raise InvalidCandidate("Expected regular project files")
            size += info.st_size
            if len(result) >= 6000 or size > 96 * 1024**2:
                raise InvalidCandidate("Project exceeds the snapshot limits")
            result[path.relative_to(project).as_posix()] = path.read_bytes()
    return result


def _raise(error):
    raise error


def preserve(submission, required):
    changed = sorted(name for name, content in required.items() if submission.get(name) != content)
    if changed:
        raise InvalidCandidate("Protected starter files changed: " + ", ".join(changed[:10]))


def probe_storage(image, server, probe):
    """Check the offline service independently of the participant and the reference."""
    files = {"go.mod": b"module example.org/storage\n\ngo 1.24\n",
             "server_test.go": server.read_bytes(), "probe_test.go": probe.read_bytes()}
    if not go_tests(image, files, ".", {"TestStorage"}, short=False)["passed"]:
        raise Blocked("Offline storage failed the independent round trip")


def go_smoke(package, entry):
    module = "../" * len(Path(entry).parts) + "go.mod"
    return f"""package {package}

import (
    "os"
    "testing"
)

func TestPublicPackage(t *testing.T) {{
    if _, err := os.Stat("{module}"); err != nil {{
        t.Fatal(err)
    }}
}}
""".encode()


def run(image, files, command, *, env=None, timeout=60, database=None, output_limit=runner._MAX_OUTPUT):
    """Stage only project data and the selected checks. The command comes from the evaluator."""
    name = f"timmy-full-{uuid.uuid4().hex}"
    flags = slop.sandbox_flags(name, extra_env=sorted((env or {}).items()))
    if database:
        if not re.fullmatch(r"timmy-full-db-[a-f0-9]{32}", database):
            raise ValueError("Unexpected ClickHouse container")
        flags[flags.index("--network=none")] = "--network=container:" + database
    if command[0] == "go" or (env and "GOCACHE" in env):
        flags[flags.index("--memory=2g")] = "--memory=4g"
        flags[flags.index("--tmpfs=/tmp:exec,size=1g,mode=1777")] = "--tmpfs=/tmp:exec,size=4g,mode=1777"
    args = [*flags, image, "sh", "-ec",
            slop.container_prepare() + 'cd "$scratch/submission" || exit 125; exec "$@"', "sh", *command]
    with tempfile.TemporaryFile() as payload:
        with tarfile.open(fileobj=payload, mode="w") as archive:
            for path, data in sorted(files.items()):
                if Path(path).is_absolute() or ".." in Path(path).parts:
                    raise ValueError(f"Invalid staged path: {path}")
                member = tarfile.TarInfo(f"submission/{path}")
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
        payload.seek(0)
        return _execute(name, args, payload, timeout, output_limit=output_limit)


def _execute(name, args, payload, timeout, *, output_limit=runner._MAX_OUTPUT):
    deadline = time.monotonic() + timeout
    try:
        with subprocess.Popen(args, stdin=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                stdout, stderr = runner._read_output(process, deadline, limit=output_limit)
                code = process.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                if process.poll() is None:
                    process.kill()
        if code in (125, 126, 127) or code < 0:
            raise Blocked(f"Could not run the offline checker (exit {code})")
        return subprocess.CompletedProcess(args, code, stdout, stderr)
    except (runner.Blocked, subprocess.TimeoutExpired) as error:
        _remove(name)
        if isinstance(error, runner.Blocked) and error.evidence["output_limit_exceeded"]:
            raise InvalidCandidate("Test output exceeds the sandbox limit") from error
        raise Blocked("Incomplete checker output or container timeout") from error
    except OSError as error:
        raise Blocked("Docker unavailable") from error


def python_tests(image, files, required):
    result = run(image, files, ["python3", "-I", "-B", "-c", python_cli._TESTS, "--project"])
    status, evidence = python_cli.test_report(result.stdout, required)
    if evidence.get("missing_dependencies"):
        raise Blocked("Python dependency unavailable")
    return status == "PASS" and result.returncode == 0


def go_command(package, required, *, selected, skip=(), timeout, short=True):
    command = ["go", "test", "-json", "-count=1", "-mod=readonly", "-p=2", f"-timeout={timeout}s"]
    if short:
        command.append("-short")
    if selected:
        command.extend(["-run", "^(" + "|".join(sorted(map(re.escape, required))) + ")$"])
    if skip:
        command.extend(["-skip", "^(" + "|".join(sorted(map(re.escape, skip))) + ")$"])
    command.append("./" + package if package != "." else ".")
    return command


def go_environment():
    return {
        "CGO_ENABLED": "0", "GOWORK": "off", "GOPROXY": "off", "GOTOOLCHAIN": "local",
        "GOMODCACHE": "/go/pkg/mod", "GOCACHE": str(slop.SCRATCH / "cache"), "GOENV": "off", "GOFLAGS": "",
    }


def go_tests(image, files, package, required, *, selected=False, skip=(), timeout=90, database=None, short=True,
             evidence=False):
    """Return actual test names and failures, including skipped and incomplete runs."""
    command = go_command(package, required, selected=selected, skip=skip, timeout=timeout, short=short)
    env = go_environment()
    if database:
        env["RECIPE_CLICKHOUSE_NATIVE_PORT"] = "9000"
    result = run(image, files, command, timeout=timeout + 180, env=env, database=database)
    return _go_result(result, required, evidence=evidence)


def _go_result(result, required, *, evidence=False):
    events, _, invalid = go_cli._events(result.stdout, include_build=True)
    if result.returncode and not any(event.get("Test") for event in events) and any(
            marker in result.stdout + result.stderr for marker in (
            b"module lookup disabled", b"missing go.sum", b"no space left", b"requires go >=",
            b"resource temporarily unavailable", b"cannot find GOROOT", b"permission denied")):
        raise Blocked("Go toolchain, dependencies or resources unavailable")
    observed = {}
    for event in events:
        if event.get("Test") and event["Action"] in ("pass", "fail", "skip"):
            observed[event["Test"]] = event["Action"]
    module = next((event["Package"] for event in events if event.get("Test")), "")
    named = [f"{module}:{name}" for name in required]
    status, proof = go_cli.test_report(result.stdout, named)
    if result.returncode == 0 and (invalid or proof.get("incomplete_test_run") or status == "FAIL"):
        raise Blocked("Incomplete Go test evidence")
    if result.returncode and status == "PASS":
        raise Blocked("Inconsistent Go package status")
    report = {
        "passed": status == "PASS" and result.returncode == 0,
        "exit_code": result.returncode,
        "build_failed": any(event["Action"] == "build-fail" or event.get("FailedBuild")
                            or event.get("Output", "").rstrip().endswith("[setup failed]") for event in events),
        "cases": {name: observed.get(name) == "pass" for name in required},
        "observed": observed,
        "skipped": sorted(name for name, action in observed.items() if action == "skip"),
    }
    if evidence:
        report["evidence"] = proof
    return report


def leaf_cases(report):
    observed = report["observed"]
    parents = {name.rsplit("/", 1)[0] for name in observed if "/" in name}
    return {name: action == "pass" for name, action in observed.items() if name not in parents}
