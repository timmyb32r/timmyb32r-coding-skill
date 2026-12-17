"""Fresh reference runs. Freeze the best variant before comparing to API Design."""

import argparse
import json
import os
import secrets
import sys
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parent))

import trial
import assessment
import disclosure
import evaluate
import experiment
import judging
import pool
import profiles
import scoring

RIVALS = ("vanilla", "api")


def reference_runs(root):
    trial.previous.configure()
    public = root / "references"
    public.mkdir(exist_ok=True)
    cache = public / "cache"
    if not cache.exists():
        cache.symlink_to(root / "cache", target_is_directory=True)
    if cache.resolve() != (root / "cache").resolve():
        raise ValueError("Unexpected shared cache")
    return [
        (folder, [item for item in items if item[1] in RIVALS])
        for folder, items in trial.groups(public)
    ]


def solve(folder, task, key, alias):
    if key == "api":
        disclosure.select(folder, task, key, alias)
        disclosure.first(folder, task, key, alias)
    else:
        experiment.generate(folder, task, key, alias, "first")
    assessment.judge(folder, task, "review", alias)
    if task != "C":
        experiment.generate(folder, task, key, alias, "handoff")


def winner(scores):
    variants = {key for key in trial.LABELS if key != trial.CONTROL}
    if scores.keys() != trial.LABELS.keys():
        raise ValueError("Incomplete series")
    return min(
        variants,
        key=lambda key: (
            -scores[key]["mean"],
            scores[key]["mean_writer_input"] + scores[key]["mean_router_input"],
            key,
        ),
    )


def paired(folder, task, variant, stage):
    ref = evaluate.read(folder / "allocation.json")[task]["api"]
    test = folder.parent.parent / folder.name
    alias = evaluate.read(test / "allocation.json")[task][variant]
    pair = [
        evaluate.submission(test, alias, "first"),
        evaluate.submission(folder, ref, "first"),
    ]
    if evaluate.read(folder / "variant-first.json")[task] != (stage == "direct"):
        pair.reverse()
    prompt = f"{experiment.environment(task)}\n{experiment.requirement(folder / 'cache', task)}"
    judging.compare(folder / stage / f"{task}.json", prompt, *pair)


def compare_votes(folder, task):
    first = evaluate.read(folder / "variant-first.json")[task]
    votes = []
    for phase in ("direct", "flipped"):
        answer = evaluate.read(folder / phase / f"{task}.json")["answer"]
        left = first == (phase == "direct")
        choice = answer["choice"]
        decision = (
            "tie"
            if choice == "tie"
            else ("variant" if left == (choice == "X") else "api")
        )
        votes.append({"variant_first": left, "winner": decision, **answer})
    return {"votes": votes, "verdict": assessment.report.verdict(votes)}


def finish(root, groups, variant):
    runs = []
    pairs = []
    for folder, items in groups:
        for task, key, alias in items:
            grades = evaluate.read(folder / "grade" / f"{alias}.json")
            review = evaluate.read(folder / "review" / f"{alias}.json")["answer"]
            metrics = scoring.score(grades, review)
            runs.append(
                {
                    "round": folder.name,
                    "task": task,
                    "key": key,
                    "blind_id": alias,
                    "grades": grades,
                    "assessment": review,
                    "metrics": metrics,
                }
            )
            if key == "api":
                pairs.append(
                    {"round": folder.name, "task": task, **compare_votes(folder, task)}
                )
    scores = {
        key: mean(r["metrics"]["total"] for r in runs if r["key"] == key)
        for key in RIVALS
    }
    result = {
        "scores": scores,
        "runs": runs,
        "winner_of_eight": variant,
        "comparisons": pairs,
    }
    tmp = root / "comparison.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    tmp.replace(root / "comparison.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("stage", choices=("solve", "grade", "compare"))
    parser.add_argument("--jobs", type=int, default=6, choices=range(1, 13))
    args = parser.parse_args()
    root = args.root.resolve()
    ceiling = os.environ.get("TRY01_MAX_USED", "")
    if not ceiling.isdecimal() or not 1 <= int(ceiling) <= 100:
        parser.error("Specify the weekly usage ceiling")
    if (
        root.is_relative_to(Path(__file__).resolve().parents[2])
        or not (root / "cache").is_dir()
    ):
        parser.error("Use a prepared private run outside the checkout")
    profiles.Book()
    groups = reference_runs(root)
    if args.stage == "solve":
        pool.guarded([(p, *i) for p, items in groups for i in items], solve, args.jobs)
    elif args.stage == "grade":
        for folder, items in groups:
            evaluate.evaluate(folder, items, "grade", args.jobs)
    else:
        variant = winner(evaluate.read(root / "summary.json")["scores"])
        for folder, _ in groups:
            path = folder / "variant-first.json"
            if not path.exists():
                evaluate.store(path, {t: bool(secrets.randbits(1)) for t in "ABC"})
        pool.guarded(
            [
                (p, t, variant, stage)
                for p, _ in groups
                for t in "ABC"
                for stage in ("direct", "flipped")
            ],
            paired,
            args.jobs,
        )
        finish(root, groups, variant)


if __name__ == "__main__":
    main()
