"""Try 04. Compare eight ways to read one rulebook against the Try 02 profile."""

import argparse
import os
import sys
from pathlib import Path

# Isolated Python (-I) does not include the script directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try01"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try03"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import assessment
import evaluate
import experiment
import pool
import profiles
import quota
import run as previous
import sources

ROUNDS = (1, 2, 3)
CONTROL = "timmy"
LABELS = {
    CONTROL: "Short profile",
    "index": "Index only",
    "lookup": "On demand",
    "example": "Worked example",
    "english": "English guide",
    "compact": "One sentence",
    "change": "Next change",
    "failure": "Failure first",
    "tradeoff": "Design trade-off",
}


def configure():
    previous.configure()
    _, *pin = sources.ENTRANTS[CONTROL]
    sources.ENTRANTS = {key: [label, *pin] for key, label in LABELS.items()}


def groups(root):
    rounds = list(previous.rounds(root))
    if [folder.name for folder, _ in rounds] != [f"r{i}" for i in ROUNDS]:
        raise ValueError("Unexpected repetitions")
    return rounds


def control(folder, task, key, alias):
    experiment.generate(folder, task, key, alias, "first")
    if task != "C":
        experiment.generate(folder, task, key, alias, "handoff")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument(
        "stage",
        choices=(
            "prepare",
            "control",
            "route",
            "first",
            "handoff",
            "grade",
            "judge",
            "summary",
        ),
    )
    parser.add_argument("--jobs", type=int, default=9, choices=range(1, 19))
    args = parser.parse_args()
    root = args.root.resolve()
    if root.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("Use a private working directory outside the checkout")
    ceiling = os.environ.get("TRY01_MAX_USED", "")
    if not ceiling.isdecimal() or not 1 <= int(ceiling) <= 100:
        parser.error("Set the weekly usage ceiling in TRY01_MAX_USED")
    book = profiles.Book()
    if args.stage == "prepare":
        if quota.weekly_usage() >= int(ceiling):
            raise RuntimeError("Quota guard reached")
        previous.configure()
        previous.prepare(root)
        return
    configure()
    rounds = groups(root)
    all_items = [(p, *item) for p, items in rounds for item in items]
    if args.stage == "control":
        pool.guarded([i for i in all_items if i[2] == CONTROL], control, args.jobs)
    elif args.stage in ("route", "first", "handoff"):
        variants = [i for i in all_items if i[2] != CONTROL]
        if args.stage == "route":
            items = [i for i in variants if i[2] in profiles.MODES]
            pool.guarded(items, lambda *i: profiles.route(book, *i), args.jobs)
        elif args.stage == "first":
            pool.guarded(variants, lambda *i: profiles.write(book, *i), args.jobs)
        else:
            items = [i for i in variants if i[1] != "C"]
            pool.guarded(
                items, lambda *i: experiment.generate(*i, "handoff"), args.jobs
            )
    elif args.stage == "judge":
        for folder, items in rounds:
            assessment.freeze_order(folder, items)
        jobs = [
            (p, t, phase, alias)
            for p, t, key, alias in all_items
            for phase in ("review", "pairs", "reverse")
            if key != CONTROL or phase == "review"
        ]
        pool.guarded(jobs, assessment.judge, args.jobs)
    elif args.stage == "grade":
        for folder, items in rounds:
            evaluate.evaluate(folder, items, "grade", args.jobs)
    elif args.stage == "summary":
        assessment.summarize(root, rounds, LABELS)


if __name__ == "__main__":
    main()
