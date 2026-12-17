"""One vote per task after averaging independent attempts. Never discard a loss."""

from concurrent.futures import ThreadPoolExecutor
import csv
import json
from collections import Counter
from itertools import product
from statistics import mean

import evaluate
import report
import scoring


def grade_all(items, jobs, exercise, python):
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(lambda i: grade(exercise, python, *i), items))


def grade(exercise, python, folder, task, key, alias):
    import go_grade
    import python_grade

    answer = evaluate.submission(folder, alias, "first")
    grader = python_grade if task in python else go_grade
    result = grader.grade(exercise(folder / "cache", task), answer)
    result["answer_id"] = answer_id(answer)
    path = folder / "grade" / f"{alias}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result))


def answer_id(answer):
    import hashlib

    return hashlib.sha256(json.dumps(answer, sort_keys=True).encode()).hexdigest()


def ballot(folder, alias):
    votes = [
        {"winner": evaluate.outcome(folder, alias, phase)}
        for phase in ("pairs", "reverse")
    ]
    return report.verdict(votes)


def row(folder, task, key, alias):
    filename = f"{alias}.json"
    grades = evaluate.read(folder / "grade" / filename)
    if grades["answer_id"] != answer_id(evaluate.submission(folder, alias, "first")):
        raise ValueError("Solution changed after grading")
    review = evaluate.read(folder / "review" / filename)["answer"]
    scores = scoring.score(grades, review)
    del scores["evolution"]
    return {
        "round": folder.name,
        "task": task,
        "profile": "index" if key == "timmy" else key,
        "compiled": grades["compiled"],
        "passed": sum(grades["first"].values()),
        "cases": len(grades["first"]),
        "selftest": grades["selftest"],
        "verdict": ballot(folder, alias) if key != "timmy" else "",
        **scores,
        **{
            name: scoring.score(grades, review, weights)["total"]
            for name, weights in scoring.ALTERNATIVES.items()
            if name != "default"
        },
    }


def compare(deltas):
    # Flip the sign for a whole task, keeping all its attempts together.
    observed = abs(sum(deltas))
    extreme = sum(
        abs(sum(x * s for x, s in zip(deltas, signs))) >= observed - 1e-10
        for signs in product((-1, 1), repeat=len(deltas))
    )
    omitted = [(sum(deltas) - x) / (len(deltas) - 1) for x in deltas]
    return {
        "index_minus_other": mean(deltas),
        "index_wins": sum(x > 1e-10 for x in deltas),
        "index_losses": sum(x < -1e-10 for x in deltas),
        "leave_one_out": [min(omitted), max(omitted)],
        "two_sided_sign_flip": extreme / (2 ** len(deltas)),
    }


def summarize(rows, tasks):
    metrics = (
        "total",
        "architecture",
        "readability",
        "reliability",
        "tests",
        "correctness",
        "design",
        "behavior",
    )
    scores = {}
    for key in ("index", "short", "api", "vanilla"):
        entries = [r for r in rows if r["profile"] == key]
        by_task = {}
        for task in tasks:
            attempts = [r for r in entries if r["task"] == task]
            if sorted(r["round"] for r in attempts) != ["r1", "r2", "r3"]:
                raise ValueError(f"Incomplete group: {task}/{key}")
            by_task[task] = mean(r["total"] for r in attempts)
        scores[key] = {
            **{metric: mean(r[metric] for r in entries) for metric in metrics},
            "full_pass": sum(r["passed"] == r["cases"] for r in entries),
            "selftest": sum(r["selftest"] for r in entries),
            "by_task": by_task,
        }
        if key != "index":
            baseline = scores["index"]["by_task"]
            scores[key]["contrast"] = compare([baseline[t] - by_task[t] for t in tasks])
            scores[key]["pairs"] = Counter(r["verdict"] for r in entries)
    return scores


def export(root, items, tasks):
    rows = [row(*item) for item in items]
    scores = summarize(rows, tasks)
    with (root / "scores.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    (root / "summary.json").write_text(json.dumps(scores, indent=2))
    print(json.dumps(scores, indent=2))
