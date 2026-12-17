"""Recompute Try 03 from three complete rounds. Only final verdicts count as pairs."""

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from try01 import scoring

FROZEN = Path(__file__).resolve().parents[1] / "try01/evidence.json"
DIAGNOSTICS = ("short", "fx")
PHASES = ("first", "retained", "new")
FLAGS = ("compiled", "selftest")


def suites(grades):
    return {phase: grades[phase].keys() for phase in PHASES if phase in grades}


def read_round(path, expected, seen):
    runs = json.loads(path.read_text())["runs"]
    if runs.keys() != expected.keys():
        raise ValueError(f"{path}: unexpected roster")
    for key, tasks in expected.items():
        if runs[key].keys() != tasks.keys():
            raise ValueError(f"{path}: unexpected tasks for {key}")
        for task, reference in tasks.items():
            label = f"{path}: {key}/{task}"
            entry = runs[key][task]
            alias = entry["blind_id"]
            if not alias or alias in seen:
                raise ValueError(f"{label}: missing or repeated blind_id")
            seen.add(alias)
            grades = entry["grades"]
            if any(type(grades.get(flag)) is not bool for flag in FLAGS):
                raise ValueError(f"{label}: invalid grade flags")
            if suites(grades) != suites(reference["grades"]):
                raise ValueError(f"{label}: unexpected functional checks")
            if key != "timmy" and entry.get("verdict") not in (
                "timmy",
                "challenger",
                "tie",
                "inconclusive",
            ):
                raise ValueError(f"{label}: invalid verdict")
    return runs


def failures(grades):
    for flag in FLAGS:
        if not grades[flag]:
            yield flag
    for phase in PHASES:
        for name, passed in grades.get(phase, {}).items():
            if not passed:
                yield f"{phase}.{name}"


def spread(values):
    return {"repeats": values, "min": min(values), "max": max(values)}


def summarize(key, rounds):
    tasks = {}
    totals = []
    axes = []
    pairs = Counter()
    for task in rounds[0][key]:
        entries = [runs[key][task] for runs in rounds]
        scores = [scoring.score(e["grades"], e["assessment"]) for e in entries]
        axes.extend(scores)
        values = [score["total"] for score in scores]
        totals.extend(values)
        tasks[task] = {
            "mean": mean(values),
            **spread(values),
            "failures": Counter(f for e in entries for f in failures(e["grades"])),
        }
        if key != "timmy":
            pairs.update(e["verdict"] for e in entries)
    repeats = [mean(row) for row in zip(*(t["repeats"] for t in tasks.values()))]
    return {
        "mean": mean(totals),
        **spread(repeats),
        "tasks": tasks,
        "metrics": {
            name: mean(score[name] for score in axes if score[name] is not None)
            for name in scoring.WEIGHTS
            if any(score[name] is not None for score in axes)
        },
        "pairs_vs_timmy": pairs,
    }


def rank(rows):
    scores = {key: row["mean"] for key, row in rows.items() if key not in DIAGNOSTICS}
    return {
        key: {
            "mean": score,
            "rank": 1 + sum(other > score for other in scores.values()),
        }
        for key, score in sorted(scores.items(), key=lambda item: -item[1])
    }


def aggregate(root):
    frozen = json.loads(FROZEN.read_text())["runs"]
    previous = {}
    for trial in ("try01", "try02"):
        evidence = root / "previous" / f"{trial}.json"
        if not evidence.exists() and trial == "try02":
            previous[trial] = json.loads(
                Path(__file__).with_name("try02.json").read_text()
            )
            continue
        runs = read_round(evidence if evidence.exists() else FROZEN, frozen, set())
        previous[trial] = rank({key: summarize(key, [runs]) for key in frozen})

    expected = {**frozen, "short": frozen["timmy"]}
    seen = set()
    rounds = [
        read_round(root / name / "report/evidence.json", expected, seen)
        for name in ("r1", "r2", "r3")
    ]
    rows = {key: summarize(key, rounds) for key in expected}
    ranking = [
        {
            "id": key,
            "rank": position["rank"],
            **rows[key],
            "previous": {trial: scores[key] for trial, scores in previous.items()},
        }
        for key, position in rank(rows).items()
    ]
    summary = {
        "ranking": ranking,
        "by_repeat": [
            rank({key: {"mean": row["repeats"][i]} for key, row in rows.items()})
            for i in range(len(rounds))
        ],
        "pairs_vs_timmy": sum((r["pairs_vs_timmy"] for r in ranking), Counter()),
        "diagnostics": {key: rows[key] for key in DIAGNOSTICS},
    }
    with tempfile.TemporaryDirectory(dir=root) as folder:
        path = Path(folder) / "summary.json"
        path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
        path.replace(root / path.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    aggregate(parser.parse_args().root)
