"""Pinned SlopCodeBench Python prompts and CLI evaluation for try01."""

import hashlib
import json
import shlex
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import isolation

REVISION = "9cd9ca3a51c3d3e2a99d2488a25baf73a2204451"
_BASE = f"https://raw.githubusercontent.com/gabeorlanski/scb-problems/{REVISION}"
PYTHON_VERSION = "3.12.13"
_PYTEST = f".pytest-{PYTHON_VERSION}/bin/python"
_PACKAGES = [
    "pytest==8.4.2",
    "iniconfig==2.3.1",
    "packaging==26.4",
    "pluggy==1.7.0",
    "pygments==2.21.0",
]
_TASKS = {"A": "code_search", "B": "etl_pipeline"}
_SHA256 = {
    "code_search/checkpoint_1.md": "661df04fb80b918afe6f02a4ee7157f4a64a079ed3ce2989601332d29137bf4b",
    "code_search/checkpoint_2.md": "07f2cd414876c179ae06d0b1e80588e18bea85fdb94446fc7e7cfe62f36530f3",
    "etl_pipeline/checkpoint_1.md": "9a5885bbe6aaf78c2b3c65df5266361ab2a8a5d1319aab0d6d4e868cc30932aa",
    "etl_pipeline/checkpoint_2.md": "8fdfed88d34fcfb156bf5a3d9450173a057bdb27383cd826711ff6885a2d29c1",
    "code_search/tests/code_search_test_helpers.py": "729c3ae55f8fb4c540160f6f591e20e613487a5f960a36f55183692248f8bfda",
    "code_search/tests/conftest.py": "b673abcb3cf38e52c0ccdf6ddc3890d4fd8678193f74c18b9dc3521f5fc009b3",
    "code_search/tests/data/checkpoint_1/proj/A/I.py": "fab96b61f4670c6c72ed04b36c927a818f3bbb9ef26f397de360dc4513d100fc",
    "code_search/tests/data/checkpoint_1/proj/M.py": "7d583d69cba5e6dd86f2ec5c8693b3ad92ebe82f68107c677adb31946b64206b",
    "code_search/tests/data/checkpoint_1/proj/N.py": "b2428a76603c2a66f37cd36c3ace5cbaaa74c926ea26cd11a2908edb560d62e9",
    "code_search/tests/data/checkpoint_2/proj/app.js": "9e55ee5e6fd917670c109b2d99c204d2039157d2998badd92b3c276abd10121e",
    "code_search/tests/data/checkpoint_2/proj/main.py": "fe7bb5c24cf752bd79682728ae453f1e07fa272fa878f7d0f9d125c7c762c47e",
    "code_search/tests/data/checkpoint_2/proj/src/engine.cpp": "71ed5b4f871c94d5b3e20ae38382d2c7e6b3e4241192c9d4b622dd2b5a10769b",
    "code_search/tests/test_checkpoint_1.py": "daf687f68788b3b19f8ede6a56e2ff26c63a38cd4a537d0e14bcda099e2b4625",
    "code_search/tests/test_checkpoint_2.py": "d8f8ee055ca0d69d4b641d50042c1ac726ccf83dd32a39322ff59a1f1d52659f",
    "etl_pipeline/tests/conftest.py": "e3d8d77abd8774ba724ba6aa2ab267bb84773c01678c51391468307615f11d9f",
    "etl_pipeline/tests/test_checkpoint_1.py": "097b313a82f171d485013aaf14e8f74ce50b23efd862a8a5f098586707b70054",
    "etl_pipeline/tests/test_checkpoint_2.py": "3188e2b6a136c2679a2f59b32ebf72067b012325790fcdfde001edc087984cfd",
}

# These checkpoint-2 tests exercise only checkpoint-1 behavior.
_OLD = {
    "A": {"test_python_regex", "test_unsupported_extensions_are_ignored"},
    "B": {"test_default_mode_returns_normalized"},
}


def _verified(name: str, data: bytes) -> bytes:
    if hashlib.sha256(data).hexdigest() != _SHA256[name]:
        raise ValueError(f"Unexpected SCB digest for {name}")
    return data


def prepare(cache: Path) -> None:
    for name, digest in _SHA256.items():
        path = cache / name
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
            continue
        data = subprocess.check_output(
            ["curl", "-fsS", "--retry", "2", f"{_BASE}/{name}"], timeout=60
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_verified(name, data))

    python = cache / _PYTEST
    if not python.exists():
        subprocess.run(
            [
                "uv",
                "venv",
                "--managed-python",
                "--python",
                PYTHON_VERSION,
                python.parent.parent,
            ],
            check=True,
        )
    subprocess.run(["uv", "pip", "install", "--python", python, *_PACKAGES], check=True)


def prompt(cache: Path, task: str, phase: int) -> str:
    name = f"{_TASKS[task]}/checkpoint_{phase}.md"
    text = _verified(name, (cache / name).read_bytes()).decode()
    return text.replace("%%%ENTRYPOINT:entry_file%%%", "main.py").replace(
        "%%%ENTRYPOINT:entry_command%%%", "python3 main.py"
    )


def python_executable() -> Path:
    path = subprocess.check_output(
        [
            "uv",
            "python",
            "find",
            "--offline",
            "--managed-python",
            "--no-project",
            "--system",
            PYTHON_VERSION,
        ],
        text=True,
    )
    return Path(path.strip()).resolve()


def _sandbox(
    solution: Path, inputs: list[Path], *, scratch: Path | None = None
) -> list[str]:
    """Only self-tests can spawn Python and write to a disposable directory."""
    python = python_executable()
    library = python.parent.parent
    allowed = [library, solution.resolve(), *inputs]
    if sys.platform == "linux":
        args = isolation.linux_command(allowed, cwd=solution.resolve(), scratch=scratch)
        command = [*args, str(python), "-B", "-S"]
        subprocess.run(
            [*command, "-I", "-c", "import unittest"], env={}, check=True, timeout=10
        )
        return command
    if sys.platform != "darwin":
        raise RuntimeError("Grade in macOS or Linux with Bubblewrap")
    reads = " ".join(f"(subpath {json.dumps(str(p))})" for p in allowed)
    profile = f"""
        (version 1)
        (deny default)
        (allow sysctl-read file-read-metadata)
        (allow process-exec (literal {json.dumps(str(python))}))
        (allow file-read* (literal "/") (subpath "/System") (subpath "/usr/lib")
            (literal "/dev/null") (literal "/dev/urandom") {reads})
    """
    if scratch is not None:
        profile += f"""
            (allow process-fork)
            (allow file-write-data (literal "/dev/null"))
            (allow file-read* file-write* (subpath {json.dumps(str(scratch))}))
        """
    command = ["/usr/bin/sandbox-exec", "-p", profile, str(python), "-B", "-S"]
    subprocess.run(
        [*command, "-I", "-c", "import unittest"], env={}, check=True, timeout=10
    )
    return command


_RUN_UNITTEST = """
import unittest
suite = unittest.defaultTestLoader.loadTestsFromName("test_main")
result = unittest.TextTestRunner().run(suite)
if result.wasSuccessful() and result.testsRun > len(result.skipped) + len(result.expectedFailures):
    print("TRY01_PASS")
"""


def selftest(solution: Path) -> bool:
    if not (solution / "test_main.py").is_file():
        return False
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder).resolve()
        command = _sandbox(solution, [], scratch=scratch)
        try:
            run = subprocess.run(
                [*command, "-c", _RUN_UNITTEST],
                cwd=solution,
                env={"PATH": str(python_executable().parent), "TMPDIR": str(scratch)},
                capture_output=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            return False
        return run.returncode == 0 and run.stdout.endswith(b"TRY01_PASS\n")


def _copy_tests(cache: Path, task: str, root: Path) -> None:
    prefix = f"{_TASKS[task]}/tests/"
    for name in _SHA256:
        if not name.startswith(prefix):
            continue
        data = _verified(name, (cache / name).read_bytes())
        path = root / name.removeprefix(prefix)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def grade(cache: Path, task: str, phase: int, solution: Path) -> dict[str, bool]:
    """One result per official test function. Infrastructure failures abort the run."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        _copy_tests(cache, task, root)
        fixtures = root / "fixtures"
        fixtures.mkdir()
        report = root / "results.xml"
        command = _sandbox(solution, [root / "data", fixtures])
        entrypoint = shlex.join(
            ["/usr/bin/env", "-i", *command, str(solution.resolve() / "main.py")]
        )
        run = subprocess.run(
            [
                cache.resolve() / _PYTEST,
                "-I",
                "-B",
                "-m",
                "pytest",
                "-q",
                "--tb=no",
                "-p",
                "no:cacheprovider",
                "--confcutdir",
                root,
                "-c",
                "/dev/null",
                "--entrypoint",
                entrypoint,
                "--checkpoint",
                f"checkpoint_{phase}",
                "--basetemp",
                fixtures,
                "--junitxml",
                report,
                f"test_checkpoint_{phase}.py",
            ],
            env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
            cwd=root,
            capture_output=True,
            timeout=180,
        )
        if run.returncode not in (0, 1):
            raise RuntimeError(f"SCB pytest failed: {run.stdout!r} {run.stderr!r}")
        cases = ET.parse(report).findall(".//testcase")
        if not cases or any(
            c.find("error") is not None or c.find("skipped") is not None for c in cases
        ):
            raise RuntimeError(f"SCB incomplete suite: {run.stdout!r}")
        return {
            case.attrib["name"]: case.find("failure") is None
            for case in cases
            if phase == 1 or case.attrib["name"] not in _OLD[task]
        }
