"""Run pinned SlopCodeBench test modules in disposable, offline containers."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import base64
import json
import os
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import tarfile
import tempfile
import uuid
import xml.etree.ElementTree as ET


SOURCE = Path(os.environ.get("TIMMY_SCB_SOURCE", Path(os.environ.get("TIMMY_DIAGNOSTIC_SOURCES", Path.home() / ".cache/timmy-diagnostic")) / "scb"))
REVISION = "9cd9ca3a51c3d3e2a99d2488a25baf73a2204451"
UPSTREAM = SOURCE / "upstream"
ARCHIVE_SHA256 = "0dcdcc36e4381cc73a6a52b1c8fea6bb783e91941971c5dc043381fcf0273276"
IMAGE = "timmy-scb-diagnostic:20261217"
DYNAMIC_BUFFER_IMAGE = "timmy-scb-dynamic:20261217"
TRANSLATOR_IMAGE = "timmy-scb-typescript:20261217"
IMAGES = {}
_IMAGE_REQUIREMENTS = {
    "dynamic_buffer": "for tool in uv node g++ cargo rustc; do command -v \"$tool\"; done",
    "test_translator": """
for tool in node npm npx ts-node rustc; do command -v "$tool"; done
node -p 'Number(process.versions.node.split(".")[0]) >= 22' | grep -qx true
rust_version=$(rustc --version)
printf '%s\n' "$rust_version" | awk '{split($2,v,"."); exit !(v[1]>1 || (v[1]==1 && v[2]>=70))}'
python3 -c 'import tree_sitter_python; from tree_sitter import Language; Language(tree_sitter_python.language())'
""",
}


def pin_images(include_all, families=None):
    if os.environ.get("TIMMY_SCB_PILOT_NATIVE"):
        if include_all:
            raise RuntimeError("The native backend only supports the Code Search pilot")
        return {}
    tags = {"default": os.environ.get("TIMMY_SCB_IMAGE", IMAGE)}
    if include_all:
        tags.update(dynamic_buffer=DYNAMIC_BUFFER_IMAGE, test_translator=TRANSLATOR_IMAGE)
    resolved = {}
    for family, tag in tags.items():
        if families is not None and family not in families:
            continue
        resolved[family] = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True,
        ).strip()
        if family in _IMAGE_REQUIREMENTS:
            result = subprocess.run(
                ["docker", "run", "--pull=never", "--rm", "--network=none", "--read-only",
                 resolved[family], "sh", "-ec", _IMAGE_REQUIREMENTS[family]],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if result.returncode:
                raise RuntimeError(f"Image {tag} lacks the {family} toolchain: {result.stderr.strip()}")
    IMAGES.clear()
    IMAGES.update(resolved)
    return resolved


def verify_source():
    archive = SOURCE / "upstream.tgz"
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != ARCHIVE_SHA256:
        raise RuntimeError("Pinned SlopCodeBench archive checksum differs")
    archived = set()
    with tarfile.open(archive, "r|gz") as stream:
        for member in stream:
            path = UPSTREAM.joinpath(*PurePosixPath(member.name).parts[1:])
            if path != UPSTREAM:
                archived.add(path)
            if member.isdir():
                if not path.is_dir() or path.is_symlink():
                    raise RuntimeError(f"SlopCodeBench fixture directory differs: {path}")
                continue
            if (not member.isfile() or not path.is_file() or path.is_symlink()
                    or path.stat().st_size != member.size):
                raise RuntimeError(f"SlopCodeBench fixture does not match the archive: {path}")
            expected = hashlib.sha256(stream.extractfile(member).read()).hexdigest()
            with path.open("rb") as local:
                actual = hashlib.file_digest(local, "sha256").hexdigest()
            if actual != expected:
                raise RuntimeError(f"SlopCodeBench fixture checksum differs: {path}")
    extra = set(UPSTREAM.rglob("*")) - archived
    if extra:
        first = min(extra)
        raise RuntimeError(f"Unexpected file in pinned SlopCodeBench fixture tree: {first}")
    return digest


ENTRY_FILE = "main.py"
_READ_METADATA = """
import json
from pathlib import Path
import sys
import yaml

root = Path(sys.argv[1])
problems = {}
for path in sorted(root.glob('*/config.yaml')):
    problems[path.parent.name] = yaml.safe_load(path.read_text(encoding='utf-8'))
print(json.dumps(problems))
"""


@lru_cache(maxsize=1)
def _metadata() -> dict:
    result = subprocess.run(
        [str(SOURCE / ".venv/bin/python"), "-B", "-c", _READ_METADATA, str(UPSTREAM)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def load_tasks() -> list[dict]:
    tasks = []
    for name, metadata in _metadata().items():
        task = {
            "id": f"scb-{name.replace('_', '-')}",
            "name": name,
            "lang": "python",
            "group": "slop",
            "stages": len(metadata["checkpoints"]),
            "source_revision": REVISION,
        }
        tasks.append(task)
    if len(tasks) != 36 or sum(task["stages"] for task in tasks) != 196:
        raise ValueError("Pinned SlopCodeBench release must contain 36 tasks and 196 checkpoints")
    return tasks


def _asset_mapping(name: str) -> dict[str, str]:
    return {key: asset["path"] for key, asset in _metadata()[name].get("static_assets", {}).items()}


def _assets(name: str) -> list[str]:
    return list(_asset_mapping(name).values())


def stage(task: dict, number: int) -> dict:
    name = task["name"]
    checkpoint = UPSTREAM / name / f"checkpoint_{number}.md"
    specification = (
        checkpoint.read_text(encoding="utf-8")
        .replace("%%%ENTRYPOINT:entry_file%%%", ENTRY_FILE)
        .replace("%%%ENTRYPOINT:entry_command%%%", f"python3 {ENTRY_FILE}")
    )
    if "%%%ENTRYPOINT" in specification:
        raise ValueError(f"Unresolved entry point in {checkpoint}")
    environment = (
        "The evaluation environment is Linux with Python 3.12 and no internet access. "
        "Use main.py as the executable entry point. Organize helpers in additional files "
        "as needed, and return the complete text of all solution files. "
        "Treat the prior submission as the starting point when one is provided."
    )
    assets = _assets(name)
    if assets:
        environment += " The upstream runner provides these local assets: " + ", ".join(assets) + "."
    return {"requirement": f"{environment}\n\n{specification}", "files": {}}


def _write_files(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        path = PurePosixPath(relative)
        if (path.is_absolute() or not path.parts or ".." in path.parts
                or path.as_posix() != relative or "\\" in relative or "\x00" in relative):
            raise InvalidSubmission(f"Invalid submission path {relative!r}")
        destination = root / path
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("x", encoding="utf-8") as stream:
                stream.write(content)
        except (FileExistsError, NotADirectoryError, IsADirectoryError) as error:
            raise InvalidSubmission(f"Conflicting submission path {relative!r}") from error


def _test_modules(name: str, checkpoint: str) -> list[str]:
    checkpoints = _metadata()[name]["checkpoints"]
    current = checkpoints[checkpoint]
    selected = [checkpoint]
    if current.get("include_prior_tests", True):
        selected = [key for key, entry in checkpoints.items() if entry["order"] <= current["order"]]
    return [f"test_{key}.py" for key in selected]


_CANDIDATE_LAUNCHER = r"""
from contextlib import suppress
import os
from pathlib import Path
import sys

uid = 65534
scratch = Path("/tmp")
for root in (scratch / "test-data", scratch / "dag-fixtures"):
    if not root.is_dir():
        continue
    # Pytest creates its working directories as the grader. Give the CLI access
    # to fixture inputs and outputs, leaving the test modules and report private.
    for _, _, files, directory_fd in os.fwalk(root, follow_symlinks=False):
        if os.fstat(directory_fd).st_uid != uid:
            os.fchown(directory_fd, uid, uid)
        for name in files:
            # A prior test process can delete its temporary files while the
            # current test starts. Preserve all other fixture setup failures.
            with suppress(FileNotFoundError):
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if info.st_uid != uid:
                    os.chown(name, uid, uid, dir_fd=directory_fd, follow_symlinks=False)
os.setgroups([])
os.setgid(uid)
os.setuid(uid)
if sys.argv[1] == "--direct":
    os.execv(sys.argv[2], sys.argv[2:])
os.execv(sys.executable, [sys.executable, "-B", *sys.argv[1:]])
"""

_INSTALLER_PYTEST = r"""
from pathlib import Path
import os
import subprocess
import sys
import pytest


class FixtureProcess(subprocess.Popen):
    def __init__(self, args, *positional, **options):
        if isinstance(args, (list, tuple)) and args and not options.get("shell"):
            command = Path(os.fspath(args[0]))
            cwd = Path(options.get("cwd") or Path.cwd())
            resolved = (cwd / command).resolve()
            scratch = Path("/tmp")
            if resolved.is_relative_to(scratch / "test-data") and resolved.is_file():
                args = [sys.executable, "-I", str(scratch / "grading" / "entrypoint"), "--direct", *args]
        super().__init__(args, *positional, **options)


subprocess.Popen = FixtureProcess
raise SystemExit(pytest.main(sys.argv[1:]))
"""


_RUN_TESTS = r"""
set -eu
isolation=$1
launcher=$2
installer_pytest=$3
shift 3
scratch=/tmp
tar --no-same-owner -xf - -C /tmp
mkdir -p "$HOME"
if [ "${TMPDIR:-}" = "$scratch/dag-fixtures" ]; then
    mkdir -m 700 "$scratch/dag-fixtures"
fi
mkdir -m 700 "$scratch/grading"
if [ -f /opt/timmy-cargo/config.toml ]; then
    export CARGO_HOME="$scratch/cargo-home"
    mkdir "$CARGO_HOME"
    cp /opt/timmy-cargo/config.toml "$CARGO_HOME/"
fi
if [ "$isolation" = "separate_uid" ]; then
    printf '%s' "$launcher" > "$scratch/grading/entrypoint"
    chown -R 65534:65534 "$HOME" "$scratch/submission"
    if [ -d "$scratch/cargo-home" ]; then
        chown -R 65534:65534 "$scratch/cargo-home"
    fi
    find "$scratch/tests" -maxdepth 1 -type f -name '*.py' -exec chmod 0600 {} +
fi
cd "$scratch/submission"
if [ -n "$installer_pytest" ]; then
    printf '%s' "$installer_pytest" > "$scratch/grading/installer_pytest"
    set -- "$scratch/grading/installer_pytest" "$@"
else
    set -- -m pytest "$@"
fi
result=0
python3 -I "$@" -q -p no:cacheprovider --tb=short -c /dev/null --confcutdir="$scratch/tests" \
    --basetemp="$scratch/test-data" --junitxml="$scratch/grading/results.xml" || result=$?
if [ -f "$scratch/grading/results.xml" ]; then
    printf '\nTIMMY_SCB_REPORT\n'
    base64 -w 0 "$scratch/grading/results.xml"
    printf '\n'
fi
exit "$result"
"""
_REPORT_MARKER = "\nTIMMY_SCB_REPORT\n"


class InvalidSubmission(ValueError):
    """The candidate cannot be evaluated against the pinned task contract."""


def _prepare_input(name: str, checkpoint: str, root: Path, files: dict[str, str]) -> Path:
    problem = UPSTREAM / name
    submission = root / "submission"
    submission.mkdir()
    _write_files(submission, files)
    payload = root / "input.tar"
    selected_tests = set(_test_modules(name, checkpoint))

    def select_test_files(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
        path = PurePosixPath(member.name)
        if (
            path.parent == PurePosixPath("tests")
            and path.name.startswith("test_checkpoint_")
            and path.suffix == ".py"
            and path.name not in selected_tests
        ):
            return None
        return member

    with tarfile.open(payload, "w", dereference=True) as archive:
        archive.add(submission, "submission")
        archive.add(problem / "tests", "tests", filter=select_test_files)
        for asset_key, asset in _asset_mapping(name).items():
            source = problem / asset
            if not source.exists():
                raise RuntimeError(f"Pinned upstream asset missing: {source}")
            if (submission / asset).exists():
                raise InvalidSubmission(f"Submission replaces the pinned upstream asset: {asset}")
            archive.add(source, f"submission/{asset}")
            archive.add(source, f"tests/assets/{asset_key}")
    return payload


def _test_command(name: str, checkpoint: str, container: str, image: str) -> list[str]:
    # dynamic_buffer tests execute the candidate's generated modules themselves,
    # so a launcher around the entry point cannot isolate every candidate process.
    separate_uid = name != "dynamic_buffer"
    identity = ["--user=65534:65534"]
    scratch = PurePosixPath("/tmp")
    main = str(scratch / "submission" / "main.py")
    entrypoint = ["python3", main]
    if separate_uid:
        identity = ["--user=0:0", "--cap-add=CHOWN", "--cap-add=SETUID",
                    "--cap-add=SETGID", "--cap-add=DAC_OVERRIDE", "--cap-add=FOWNER",
                    "--cap-add=KILL"]
        entrypoint = ["python3", "-I", str(scratch / "grading" / "entrypoint"), main]
    command = [
        "docker", "run", "--pull=never", "--rm", "--interactive", "--name", container,
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=256", "--memory=2g", "--cpus=2", *identity,
        "--tmpfs=/tmp:exec,size=1g,mode=1777", "--env=PYTHONDONTWRITEBYTECODE=1",
        f"--env=HOME={scratch / 'home'}",
    ]
    if name == "dag_execution":
        # Upstream creates its own TemporaryDirectory instead of pytest tmp_path.
        command.append(f"--env=TMPDIR={scratch / 'dag-fixtures'}")
    metadata = _metadata()[name]
    environment = {
        **metadata.get("env", {}),
        **metadata["checkpoints"][checkpoint].get("env", {}),
    }
    for key, value in environment.items():
        command.append(f"--env={key}={value}")
    return [
        *command, image, "sh", "-c", _RUN_TESTS, "sh",
        "separate_uid" if separate_uid else "shared_uid", _CANDIDATE_LAUNCHER,
        _INSTALLER_PYTEST if name == "env_manager" and checkpoint == "checkpoint_5" else "",
        *(str(scratch / "tests" / module) for module in _test_modules(name, checkpoint)),
        "--entrypoint", shlex.join(entrypoint),
        "--checkpoint", checkpoint,
    ]


_CANDIDATE_STARTUP_ERRORS = {
    "datagate": ("service did not become ready:",),
    "dynamic_config_service_api": ("Server exited early with code ", "Server did not start:"),
    "eve_market_tools": ("Server failed to start.",),
    "execution_server": ("Server exited early with code ", "Server did not start:"),
    "mocked_http": ("Process exited before port ", "Timed out waiting for "),
    "mvvault": ("Viewer server failed to start.", "Server at "),
    "textdrop": ("textdrop exited before readiness", "textdrop did not open "),
    "trajectory_api": ("Server exited before readiness", "Server failed to start"),
}


def _candidate_startup_error(problem: str, error: ET.Element) -> bool:
    setup_prefix = 'failed on setup with "RuntimeError: '
    message = error.get("message", "")
    if not message.startswith(setup_prefix):
        return False
    message = message.removeprefix(setup_prefix)
    return message.startswith(_CANDIDATE_STARTUP_ERRORS.get(problem, ()))


def _read_report(problem: str, report: bytes, log: str) -> dict:
    cases = ET.fromstring(report).findall(".//testcase")
    errors = [error for case in cases if (error := case.find("error")) is not None]
    if not cases or any(not _candidate_startup_error(problem, error) for error in errors):
        raise RuntimeError(f"SlopCodeBench test infrastructure error\n{log}")
    skipped = [case for case in cases if case.find("skipped") is not None]
    failed = [case for case in cases if case.find("failure") is not None]
    executed = len(cases) - len(skipped)
    if not executed:
        raise RuntimeError(f"Every SlopCodeBench test was skipped\n{log}")
    return {
        "passed": executed - len(failed) - len(errors),
        "total": executed,
        "skipped": len(skipped),
        "startup_errors": len(errors),
        "log": log,
    }


def _grade_native_pilot(checkpoint: str, files: dict[str, str], runtime: Path) -> dict:
    # code_search passes test inputs to a CLI. The grader and its report stay
    # outside the CLI sandbox, while the CLI can update disposable fixtures.
    python = runtime / "bin/python"
    executable = python.resolve()
    suite = UPSTREAM / "code_search/tests"
    with tempfile.TemporaryDirectory(prefix="timmy-scb-native-") as directory:
        root = Path(directory)
        submission = root / "submission"
        submission.mkdir()
        _write_files(submission, files)
        fixtures = root / "fixtures"
        fixtures.mkdir()
        report = root / "results.xml"
        profile = f"""
(version 1)
(deny default)
(allow sysctl-read file-read-metadata)
(allow process-exec (literal {json.dumps(str(executable))}))
(allow file-read* (literal "/") (subpath "/System") (subpath "/usr/lib")
    (literal "/dev/null") (literal "/dev/urandom")
    (subpath {json.dumps(str(executable.parent.parent))})
    (subpath {json.dumps(str(runtime))})
    (subpath {json.dumps(str(submission))})
    (subpath {json.dumps(str(suite / 'data'))}))
(allow file-read* file-write* (subpath {json.dumps(str(fixtures))}))
(allow file-write-data (literal "/dev/null"))
(deny file-write-create (vnode-type SYMLINK))
"""
        entrypoint = shlex.join([
            "/usr/bin/sandbox-exec", "-p", profile, str(python), "-B",
            str(submission / ENTRY_FILE),
        ])
        result = subprocess.run(
            [str(python), "-I", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "--confcutdir", str(suite), "-c", "/dev/null", "--tb=short",
             *(str(suite / name) for name in _test_modules("code_search", checkpoint)),
             "--entrypoint", entrypoint, "--checkpoint", checkpoint, "--basetemp",
             str(fixtures), "--junitxml", str(report)],
            env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "TMPDIR": str(fixtures)},
            cwd=submission,
            capture_output=True,
            text=True,
            timeout=600,
        )
        log = f"{result.stdout}\n{result.stderr}"
        if result.returncode not in (0, 1) or not report.exists() or "sandbox_apply:" in log:
            raise RuntimeError(f"Native pilot pytest stopped with exit {result.returncode}\n{log}")
        return _read_report("code_search", report.read_bytes(), log)


def grade(task: dict, number: int, files: dict[str, str]) -> dict:
    name = task["name"]
    checkpoint = f"checkpoint_{number}"
    native_pilot = os.environ.get("TIMMY_SCB_PILOT_NATIVE")
    if name == "code_search" and native_pilot:
        result = _grade_native_pilot(checkpoint, files, Path(native_pilot))
        return {**result, "environment": "macOS Seatbelt, CPython 3.12.13"}
    fallback = {"dynamic_buffer": DYNAMIC_BUFFER_IMAGE, "test_translator": TRANSLATOR_IMAGE}
    image = IMAGES.get(name) or IMAGES.get("default")
    if image is None:
        image = os.environ.get("TIMMY_SCB_IMAGE", fallback.get(name, IMAGE))
    container = f"timmy-scb-{uuid.uuid4().hex}"
    with tempfile.TemporaryDirectory(prefix="timmy-scb-") as directory:
        try:
            payload = _prepare_input(name, checkpoint, Path(directory), files)
        except InvalidSubmission as error:
            return {"status": "invalid_submission", "log": str(error)}
        command = _test_command(name, checkpoint, container, image)
        try:
            with payload.open("rb") as stream:
                result = subprocess.run(
                    command, stdin=stream, capture_output=True, text=True, timeout=1800 if name == "test_translator" else 600,
                )
        except subprocess.TimeoutExpired as exc:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=30)
            raise RuntimeError(f"Docker test timeout for {name} {checkpoint}") from exc
        stdout, marker, encoded = result.stdout.rpartition(_REPORT_MARKER)
        if result.returncode not in (0, 1) or not marker:
            raise RuntimeError(
                f"Docker tests stopped with exit {result.returncode}\n{result.stdout}\n{result.stderr}"
            )
        report = base64.b64decode(encoded.strip(), validate=True)
        findings = _read_report(name, report, f"{stdout}\n{result.stderr}")
        return {
            **findings,
            "environment": image,
            "test_isolation": "shared_uid" if name == "dynamic_buffer" else "separate_uid",
        }
