"""Score only frozen answers. Never include the allocation in a judge packet."""

import ast
import difflib
import json
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path

import fx
import judging
import scb
import scoring


def read(path):
    return json.loads(path.read_text())


def store(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def diagnostics(code, task):
    lines = code.splitlines()
    result = {"lines": len(lines)}
    if task == "C":
        result["branch_keywords"] = len(re.findall(r"\b(?:if|for|case)\b", code))
    else:
        try:
            tree = ast.parse(code, feature_version=(3, 12))
            result["branches"] = sum(
                isinstance(
                    node,
                    (
                        ast.If,
                        ast.For,
                        ast.While,
                        ast.IfExp,
                        ast.ExceptHandler,
                        ast.match_case,
                    ),
                )
                for node in ast.walk(tree)
            )
        except SyntaxError:
            pass
    return result


def submission(run, alias, stage):
    return read(run / stage / (alias + ".json"))["answer"]


def write_code(folder, answer, task):
    names = (
        ("implementation.go", "implementation_test.go")
        if task == "C"
        else ("main.py", "test_main.py")
    )
    for field, name in zip(("implementation", "tests"), names):
        (folder / name).write_text(answer[field])


def compiles(code):
    check = "import sys; compile(sys.stdin.buffer.read(), 'main.py', 'exec')"
    return (
        subprocess.run(
            [scb.python_executable(), "-I", "-B", "-S", "-c", check],
            input=code.encode(),
            capture_output=True,
            timeout=10,
        ).returncode
        == 0
    )


def measure(run, task, alias):
    path = run / "grade" / (alias + ".json")
    if path.exists():
        return
    initial = submission(run, alias, "first")
    cache = run / "cache"
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        write_code(folder, initial, task)
        code = initial["implementation"]
        metrics = diagnostics(code, task)
        if task == "C":
            groups = fx.grade(folder)
            grades = {
                "compiled": groups.pop("compiled"),
                "selftest": groups.pop("selftest"),
                "first": groups,
            }
        else:
            grades = {
                "compiled": compiles(code),
                "first": scb.grade(cache, task, 1, folder),
                "selftest": scb.selftest(folder),
            }
            later = submission(run, alias, "handoff")
            write_code(folder, later, task)
            grades["retained"] = scb.grade(cache, task, 1, folder)
            grades["new"] = scb.grade(cache, task, 2, folder)
            metrics["changed_lines"] = sum(
                line[:1] in "+-"
                for line in difflib.ndiff(
                    code.splitlines(), later["implementation"].splitlines()
                )
            )
            metrics["after"] = diagnostics(later["implementation"], task)
        grades["diagnostics"] = metrics
        store(path, grades)
    print("Graded", alias, flush=True)


def results(run, alias):
    filename = alias + ".json"
    return scoring.score(
        read(run / "grade" / filename), read(run / "review" / filename)["answer"]
    )


def reverse_needed(run, alias, control):
    return (
        outcome(run, alias, "pairs") == "challenger"
        or abs(results(run, alias)["total"] - results(run, control)["total"]) <= 3
    )


def outcome(run, alias, stage):
    choice = read(run / stage / (alias + ".json"))["answer"]["choice"]
    if choice == "tie":
        return choice
    first = read(run / "order.json")[alias] == (stage == "pairs")
    return "challenger" if (choice == "X") == first else "timmy"


def evaluate(run, items, stage, jobs):
    from experiment import environment, parallel, requirement

    if stage == "report":
        import report

        report.build(run, items)
        return
    if stage == "grade":
        os.environ.update(
            GOMODCACHE=str(run / "cache/go"), GOCACHE=str(run / "cache/gobuild")
        )
        parallel(items, lambda task, key, alias: measure(run, task, alias), jobs)
        return
    if not (run / "order.json").exists():
        store(
            run / "order.json",
            {alias: bool(secrets.randbits(1)) for _, _, alias in items},
        )
    order = read(run / "order.json")
    controls = {task: alias for task, k, alias in items if k == "timmy"}

    def assess(task, key, alias):
        path = run / stage / (alias + ".json")
        answer = submission(run, alias, "first")
        description = f"{environment(task)}\n{requirement(run / 'cache', task)}"
        if stage == "review":
            judging.review(path, description, answer)
        else:
            if key == "timmy":
                return
            control = controls[task]
            if stage == "reverse" and not reverse_needed(run, alias, control):
                return
            reference = submission(run, control, "first")
            pair = [answer, reference]
            if order[alias] != (stage == "pairs"):
                pair.reverse()
            judging.compare(path, description, *pair)
        print(stage, alias, flush=True)

    parallel(items, assess, jobs)
