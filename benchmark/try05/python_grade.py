"""Grade Python Exercism submissions in the Try 01 read-only sandbox."""

import ast
import subprocess
import tempfile
from pathlib import Path

import scb


def grade(exercise: Path, answer: dict) -> dict:
    """Count official methods even if the implementation cannot be imported."""
    module = exercise.name.replace("-", "_")
    official = exercise / f"{module}_test.py"
    source = official.read_bytes()
    methods = _methods(source)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        implementation = root / f"{module}.py"
        implementation.write_text(answer["implementation"], encoding="utf-8")
        command = scb._sandbox(root, [])
        suite = root / official.name
        suite.write_bytes(source)
        outcomes = _run(command, root, implementation.name, suite.stem)
        suite.unlink()
        compiled = "compiled" in outcomes
        own = set()
        if compiled and answer["tests"].strip():
            (root / "test_main.py").write_text(answer["tests"], encoding="utf-8")
            own = _run(command, root, implementation.name, "test_main")
    return {
        "compiled": compiled,
        "first": {name: name in outcomes for name in methods},
        "selftest": "passed" in own,
    }


def _methods(source: bytes) -> list[str]:
    names = [
        method.name
        for cls in ast.parse(source).body
        if isinstance(cls, ast.ClassDef)
        for method in cls.body
        if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")
    ]
    if not names or len(set(names)) != len(names):
        raise ValueError("Expected distinct Exercism test methods")
    return names


_RUN = """
import os
import sys
import unittest

report = os.fdopen(os.dup(1), "w")
os.dup2(2, 1)
sys.path.append(os.getcwd())
filename, module = sys.argv[1:]
with open(filename, "rb") as source:
    compile(source.read(), filename, "exec")
print("compiled", file=report, flush=True)

class Result(unittest.TestResult):
    succeeded = False

    def addSuccess(self, test):
        self.succeeded = True
        print(test.id().split(".")[-1], file=report, flush=True)

suite = unittest.defaultTestLoader.loadTestsFromName(module)
result = suite.run(Result())
if result.wasSuccessful() and result.succeeded:
    print("passed", file=report, flush=True)
"""


def _run(command: list[str], root: Path, filename: str, module: str) -> set[str]:
    try:
        run = subprocess.run(
            [*command, "-I", "-c", _RUN, filename, module],
            cwd=root,
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
    except subprocess.TimeoutExpired as error:
        output = error.stdout or b""
        clean_exit = False
    else:
        output = run.stdout
        clean_exit = run.returncode == 0
    outcomes = set(output.decode(errors="replace").splitlines())
    if not clean_exit:
        outcomes.discard("passed")
    return outcomes
