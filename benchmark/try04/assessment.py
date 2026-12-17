"""Blind absolute reviews and comparison in both possible orders."""

import json
import secrets
from statistics import mean

import aggregate
import evaluate
import experiment
import judging
import profiles
import report
import scoring


def freeze_order(folder, items):
    path = folder / "order.json"
    if not path.exists():
        evaluate.store(
            path, {alias: bool(secrets.randbits(1)) for _, _, alias in items}
        )


def judge(folder, task, phase, alias):
    description = f"{experiment.environment(task)}\n{experiment.requirement(folder / 'cache', task)}"
    path = folder / phase / f"{alias}.json"
    code = evaluate.submission(folder, alias, "first")
    if phase == "review":
        judging.review(path, description, code)
        return
    baseline = evaluate.read(folder / "allocation.json")[task]["timmy"]
    pair = [code, evaluate.submission(folder, baseline, "first")]
    if evaluate.read(folder / "order.json")[alias] != (phase == "pairs"):
        pair.reverse()
    judging.compare(path, description, *pair)


def entry(folder, task, key, alias):
    result = {
        "blind_id": alias,
        "grades": evaluate.read(folder / "grade" / f"{alias}.json"),
        "assessment": evaluate.read(folder / "review" / f"{alias}.json")["answer"],
    }
    phases = ["first", "review"]
    if task != "C":
        phases.append("handoff")
    if key != "timmy":
        pairs = ("pairs", "reverse")
        phases.extend(pairs)
        variant_first = evaluate.read(folder / "order.json")[alias]
        votes = [
            {
                "variant_first": variant_first == (phase == "pairs"),
                "winner": evaluate.outcome(folder, alias, phase),
                **evaluate.read(folder / phase / f"{alias}.json")["answer"],
            }
            for phase in pairs
        ]
        result.update(votes=votes, verdict=report.verdict(votes))
    result["receipts"] = {
        stage: report.receipt(evaluate.read(folder / stage / f"{alias}.json"))
        for stage in phases
    }
    roster = evaluate.read(folder / "allocation.json")[task]
    route_key = profiles.SHARED.get(key, key)
    selected, record = profiles.selection(folder, key, roster[route_key])
    if record:
        result["routing"] = {
            "source": route_key,
            "selected": selected,
            **report.receipt(record),
        }
    return result


def summarize(root, rounds, labels):
    template = evaluate.read(aggregate.FROZEN)["runs"]["timmy"]
    expected = dict.fromkeys(labels, template)
    seen = set()
    reports = []
    for folder, items in rounds:
        runs = {key: {} for key in labels}
        for task, key, alias in items:
            runs[key][task] = entry(folder, task, key, alias)
        path = folder / "report" / "evidence.json"
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"runs": runs}, ensure_ascii=False, indent=2))
        reports.append(aggregate.read_round(temporary, expected, seen))
        temporary.replace(path)
    rows = {}
    for key in labels:
        row = aggregate.summarize(key, reports)
        entries = [e for data in reports for e in data[key].values()]
        row["sensitivity"] = {
            name: mean(
                scoring.score(e["grades"], e["assessment"], weights)["total"]
                for e in entries
            )
            for name, weights in scoring.ALTERNATIVES.items()
        }
        row["checks"] = {
            phase: [
                sum(
                    sum(e["grades"][phase].values())
                    for e in entries
                    if phase in e["grades"]
                ),
                sum(len(e["grades"][phase]) for e in entries if phase in e["grades"]),
            ]
            for phase in aggregate.PHASES
        }
        row["own_tests"] = sum(e["grades"]["selftest"] for e in entries)
        row["mean_writer_input"] = mean(
            e["receipts"]["first"]["usage"]["input_tokens"] for e in entries
        )
        row["mean_router_input"] = mean(
            e["routing"]["usage"]["input_tokens"] if "routing" in e else 0
            for e in entries
        )
        rows[key] = row
    summary = {"scores": rows, "labels": labels}
    temporary = root / "summary.tmp"
    temporary.write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    temporary.replace(root / "summary.json")
