"""Publishable summaries: evidence and scores only, never raw model outputs."""

import json
from datetime import datetime, timezone
from statistics import mean

import evaluate
import model
import scoring
import sources

TITLES = {"A": "Code Search", "B": "ETL Pipeline", "C": "Go · Uber Fx"}


def receipt(record):
    text = json.dumps(record["answer"], sort_keys=True, ensure_ascii=False)
    return {
        "prompt_sha256": record["prompt_sha256"],
        "answer_sha256": model.digest(text),
        "seconds": record["seconds"],
        "usage": record["usage"],
    }


def cell(grades, review, first):
    scores = scoring.score(grades, review)
    result = {
        name: None if value is None else round(value, 6)
        for name, value in scores.items()
    }
    result.update(
        passed=sum(grades["first"].values()),
        checks=len(grades["first"]),
        compiled=grades["compiled"],
        selftest=grades["selftest"],
        tokens=first["usage"]["output_tokens"],
        seconds=first["seconds"],
        note={lang: review[lang] for lang in ("en", "ru")},
    )
    if "lifecycle" in grades["first"]:
        result["startup_and_lifecycle_failed"] = grades["compiled"] and not any(
            grades["first"][k] for k in ("lifecycle", "startup")
        )
    if "new" in grades:
        result.update(
            new_passed=sum(grades["new"].values()),
            new_checks=len(grades["new"]),
            retained=sum(grades["retained"].values()),
        )
    return result


def verdict(votes):
    first = votes[0]["winner"]
    return first if all(v["winner"] == first for v in votes) else "inconclusive"


def sensitivity(evidence):
    general = {key: tasks for key, tasks in evidence.items() if key != "fx"}
    tasks = list(general["timmy"])
    scenarios = {
        **{name: (weights, tasks) for name, weights in scoring.ALTERNATIVES.items()},
        **{
            "without_" + omit: (scoring.WEIGHTS, [t for t in tasks if t != omit])
            for omit in tasks
        },
    }
    result = {}
    for name, (weights, selected) in scenarios.items():

        def overall(runs):
            return round(
                mean(
                    scoring.score(runs[t]["grades"], runs[t]["assessment"], weights)[
                        "total"
                    ]
                    for t in selected
                ),
                2,
            )

        result[name] = {k: overall(runs) for k, runs in general.items()}
    return result


def assemble(data, date):
    rows = []
    for key, (title, repo, rev, path) in sources.ENTRANTS.items():
        url = f"https://github.com/{repo}/blob/{rev}/{path}" if repo else None
        tasks = data[key]
        rows.append(
            {
                "id": key,
                "name": title,
                "url": url,
                "runs": {
                    task: cell(e["grades"], e["assessment"], e["receipts"]["first"])
                    for task, e in tasks.items()
                },
            }
        )
    return {
        "date": date,
        "model": model.MODEL + " · " + model.EFFORT,
        "tasks": {t: TITLES[t] for t in data["timmy"]},
        "weights": scoring.WEIGHTS,
        "rows": rows,
    }


def build(run, items):
    evidence = {}
    order = evaluate.read(run / "order.json")
    controls = {task: alias for task, k, alias in items if k == "timmy"}
    for task, key, alias in items:

        def record(stage):
            return evaluate.read(run / stage / (alias + ".json"))

        stages = ["first", "review"] + ([] if task == "C" else ["handoff"])
        entry = {
            "blind_id": alias,
            "grades": record("grade"),
            "assessment": record("review")["answer"],
        }
        if key != "timmy":
            stages.append("pairs")
            if evaluate.reverse_needed(run, alias, controls[task]):
                stages.append("reverse")
            votes = []
            for stage in stages:
                if stage in ("pairs", "reverse"):
                    votes.append(
                        {
                            "x": key if order[alias] == (stage == "pairs") else "timmy",
                            "winner": evaluate.outcome(run, alias, stage),
                            **record(stage)["answer"],
                        }
                    )
            entry.update(votes=votes, verdict=verdict(votes))
        entry["receipts"] = {s: receipt(record(s)) for s in stages}
        evidence.setdefault(key, {})[task] = entry
    stamp = datetime.now(timezone.utc).date().isoformat()
    report = run / "report"
    report.mkdir(exist_ok=True)
    for name, data in {
        "results": assemble(evidence, stamp),
        "evidence": {"sensitivity": sensitivity(evidence), "runs": evidence},
    }.items():
        (report / f"{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        )
    print(json.dumps(sensitivity(evidence), indent=2))
