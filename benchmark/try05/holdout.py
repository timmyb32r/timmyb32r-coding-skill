"""Fresh Exercism tasks, frozen Try 04 profiles and blind judges."""

import argparse
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "try04"))
import trial
import disclosure
import evaluate
import experiment
import model
import sources

# The Try 04 paired judge calls its anchor "timmy".
ENTRIES = {
    "timmy": "Index",
    "short": "Short",
    "api": "API Design",
    "vanilla": "Vanilla",
}
PYTHON = ("react", "forth", "ledger", "sgf-parsing")
GO = ("bowling", "tree-building", "circular-buffer", "tournament")
TASKS = PYTHON + GO
REVISIONS = {
    "external": "d7173aa802eb07e9632c067df95422edd060bb3c",
    "extgo": "514d499c3d7ea7e9d03fc52fbe6774cbc6a5e0b3",
}
CONTRACTS = {
    "react": "compute_function accepts a list of values. Callbacks take the new value. Removing a missing callback is harmless.",
    "forth": "Input is a list of lines. Return the stack bottom first. Signed numbers, division truncating toward zero. Bind words at definition time. Invalid word name: ValueError('illegal operation').",
    "ledger": "Preserve the supplied behavior. Omit the change log.",
    "sgf-parsing": "Return an SgfTree. Keep the public interface and structural equality.",
    "bowling": "Return errors for invalid rolls, rolls after game completion and scoring an incomplete game.",
    "tree-building": "Implement the stub. Empty input returns nil, nil. Reject invalid records. Order children by ID. The harness provides Node.String for diagnostics.",
    "circular-buffer": "Assume a positive capacity.",
    "tournament": "Ignore blank lines and lines beginning with #. Return errors for malformed records and I/O errors. End each output line with a newline.",
}


def exercise(cache, task):
    repo = "external" if task in PYTHON else "extgo"
    return cache.resolve().parents[1] / repo / "exercises/practice" / task


def environment(task):
    name = task.replace("-", "_")
    if task in PYTHON:
        return f"Python 3.12 standard library only: {name}.py and test_main.py using unittest."
    package = task.replace("-", "")
    return f"Go 1.26 standard library only: {name}.go and {name}_test.go. Start both files with 'package {package}'."


def requirement(cache, task):
    folder = exercise(cache, task)
    docs = folder / ".docs"
    suffix = ".py" if task in PYTHON else ".go"
    stub = folder / (task.replace("-", "_") + suffix)
    files = [docs / "instructions.md", docs / "instructions.append.md"]
    return "\n\n".join(
        [
            *(f.read_text() for f in files if f.exists()),
            "Track contract: " + CONTRACTS[task],
            "Replace the entire starter file, preserving its public API:",
            stub.read_text(),
        ]
    )


def verify_inputs(root):
    for name, revision in REVISIONS.items():
        repo = root.parent / name
        actual = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True
        )
        status = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo)
        if actual.strip() != revision or status:
            raise ValueError(f"Expected clean checkout of {name} at {revision}")


def rounds(root):
    seen = set()
    for number in trial.ROUNDS:
        folder = root / f"r{number}"
        folder.mkdir(exist_ok=True)
        cache = folder / "cache"
        if not cache.exists():
            cache.symlink_to(root / "cache", target_is_directory=True)
        if cache.resolve() != (root / "cache").resolve():
            raise ValueError("Unexpected cache location")
        path = folder / "allocation.json"
        if not path.exists():
            evaluate.store(
                path, {t: {k: secrets.token_hex(6) for k in ENTRIES} for t in TASKS}
            )
        roster = evaluate.read(path)
        if roster.keys() != set(TASKS) or any(
            row.keys() != ENTRIES.keys() for row in roster.values()
        ):
            raise ValueError("Invalid allocation")
        items = [(t, k, roster[t][k]) for t in TASKS for k in ENTRIES]
        for _, _, alias in items:
            if not re.fullmatch("[0-9a-f]{12}", alias) or alias in seen:
                raise ValueError("Invalid or repeated blind ID")
            seen.add(alias)
        trial.assessment.freeze_order(folder, items)
        order = evaluate.read(folder / "order.json")
        if order.keys() != {a for _, _, a in items} or any(
            type(v) is not bool for v in order.values()
        ):
            raise ValueError("Invalid judge order")
        yield folder, items


def write(book, folder, task, key, alias):
    if key == "api":
        disclosure.select(folder, task, key, alias)
        disclosure.first(folder, task, key, alias)
        return
    cache = folder / "cache"
    language = "C" if task in GO else "A"
    guidance = (
        trial.profiles.guidance(book, folder, language, "index", None)
        if key == "timmy"
        else sources.bundle(cache, "timmy" if key == "short" else key, language)
    )
    template = experiment.code_prompt(cache, task, "vanilla")
    marker = "<guidance>\n\n</guidance>"
    if template.count(marker) != 1:
        raise ValueError("Unexpected writer template")
    model.sample(
        folder / "first" / f"{alias}.json",
        template.replace(marker, f"<guidance>\n{guidance}\n</guidance>"),
        model.shape(implementation="string", tests="string"),
    )


def ballots(items):
    return [
        (p, t, phase, alias)
        for p, t, key, alias in items
        for phase in ("review", "pairs", "reverse")
        if key != "timmy" or phase == "review"
    ]


def verify_prompts(book, items):
    # Rebuild all prompts from the locked inputs, never calling a model here.
    def check(path, prompt, schema):
        record = evaluate.read(path)
        if record["prompt_sha256"] != model.digest(prompt):
            raise ValueError(f"Stale model response: {path}")
        return record

    with patch.object(model, "sample", check):
        for item in items:
            write(book, *item)
        for vote in ballots(items):
            trial.assessment.judge(*vote)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "stage", choices=("prepare", "first", "judge", "grade", "summary")
    )
    parser.add_argument("--jobs", type=int, default=8, choices=range(1, 19))
    args = parser.parse_args()
    root = args.root.resolve()
    if root.is_relative_to(HERE.parents[1]):
        parser.error("Use a private working directory outside the checkout")
    trial.previous.configure()
    experiment.environment = environment
    experiment.requirement = requirement
    verify_inputs(root)
    book = trial.profiles.Book()
    if args.stage == "prepare":
        (root / "cache").mkdir(parents=True, exist_ok=True)
        disclosure.prepare(root / "cache")
    groups = list(rounds(root))
    items = [(p, *i) for p, group in groups for i in group]
    if args.stage in ("first", "judge"):
        if not 1 <= int(os.environ.get("TRY01_MAX_USED", "0")) <= 100:
            parser.error("Set the weekly quota ceiling TRY01_MAX_USED")
    if args.stage == "prepare":
        for task in TASKS:
            print(task, model.digest(requirement(root / "cache", task)))
    elif args.stage == "first":
        trial.pool.guarded(items, lambda *i: write(book, *i), args.jobs)
    elif args.stage == "judge":
        trial.pool.guarded(ballots(items), trial.assessment.judge, args.jobs)
    else:
        import results

        if args.stage == "grade":
            results.grade_all(items, args.jobs, exercise, PYTHON)
        else:
            verify_prompts(book, items)
            results.export(root, items, TASKS)


if __name__ == "__main__":
    main()
