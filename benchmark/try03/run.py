"""Run three isolated rounds using the frozen Try 01 engine."""

import argparse
import os
import sys
from pathlib import Path

# Isolated Python (-I) does not import the script directory automatically.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try01"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import disclosure
import evaluate
import experiment
import fx
import preflight
import quota
import scb
import sources


HERE = Path(__file__).resolve().parent
STAGES = (
    "prepare",
    "control",
    "select",
    "first",
    "handoff-control",
    "handoff",
    "grade",
    "review",
    "pairs",
    "reverse",
    "report",
)


def configure():
    sources.ENTRANTS = evaluate.read(HERE / "entrants.json")
    sources.DIGESTS = evaluate.read(HERE / "instructions.lock.json")


def rounds(root):
    if not (root / "cache").is_dir():
        raise ValueError("Run prepare before starting a trial")
    for number in range(1, 4):
        folder = root / f"r{number}"
        folder.mkdir(exist_ok=True)
        cache = folder / "cache"
        if not cache.exists():
            cache.symlink_to(root / "cache", target_is_directory=True)
        if cache.resolve() != (root / "cache").resolve():
            raise ValueError("Unexpected cache location")
        allocation = experiment.setup(folder, "ABC")
        experiment.freeze_tasks(folder, "first", "ABC")
        if set(allocation) != set("ABC") or any(
            allocation[task].keys() != set(experiment.roster(task)) for task in "ABC"
        ):
            raise ValueError("Unexpected roster")
        items = [
            (task, key, allocation[task][key])
            for task in "ABC"
            for key in experiment.roster(task)
        ]
        yield folder, items


def prepare(root):
    cache = root / "cache"
    disclosure.prepare(cache)
    scb.prepare(cache)
    fx.prepare(cache / "go")
    preflight.verify()


def control(folder, task, key, alias):
    profile = "timmy" if key == "short" else key
    experiment.generate(folder, task, profile, alias, "first")


def handoff(folder, task, key, alias):
    experiment.generate(folder, task, key, alias, "handoff")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("--jobs", type=int, default=9, choices=range(1, 13))
    args = parser.parse_args()
    root = args.root.resolve()
    if root.is_relative_to(HERE.parents[1]):
        parser.error("Use a private working directory outside the repository")
    ceiling = os.environ.get("TRY01_MAX_USED", "")
    if not ceiling.isdecimal() or not 1 <= int(ceiling) <= 100:
        parser.error("Specify the weekly usage ceiling in TRY01_MAX_USED")
    configure()
    if args.stage == "prepare":
        if quota.weekly_usage() >= int(ceiling):
            raise RuntimeError("Quota guard reached")
        prepare(root)
        return
    groups = list(rounds(root))
    all_items = [(folder, *item) for folder, items in groups for item in items]
    controls = {"short", "vanilla", "ciembor"}
    if args.stage == "control":
        experiment.parallel(
            [i for i in all_items if i[2] in controls], control, args.jobs
        )
    elif args.stage in ("select", "first"):
        worker = disclosure.select if args.stage == "select" else disclosure.first
        experiment.parallel(
            [i for i in all_items if i[2] not in controls], worker, args.jobs
        )
    elif args.stage in ("handoff-control", "handoff"):
        pending = [
            i
            for i in all_items
            if i[1] != "C" and (args.stage == "handoff" or i[2] in controls)
        ]
        # Cached answers still need prompt verification, but no model slots.
        missing = []
        for item in pending:
            folder, _, _, alias = item
            if (folder / "handoff" / f"{alias}.json").exists():
                handoff(*item)
            else:
                missing.append(item)
        experiment.parallel(missing, handoff, args.jobs)
    else:
        for folder, items in groups:
            evaluate.evaluate(folder, items, args.stage, args.jobs)


if __name__ == "__main__":
    main()
