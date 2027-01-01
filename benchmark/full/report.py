"""Rebuild one private, Russian-language report from a frozen plan and stage receipts."""

from collections import Counter, defaultdict
from fractions import Fraction
from itertools import groupby, pairwise
from math import isfinite
from pathlib import Path
from statistics import mean

from .artifacts import canonical, digest, write_text
from .report_markdown import render
from . import workflow


_STATUSES = ("passed", "failed", "blocked", "skipped")
_METRICS = ("calls", "input_tokens", "output_tokens", "seconds")


def build(output: Path, plan: dict, rows: list[dict], diagnostics: dict, *, source_plan=None, pending_rows=None) -> dict:
    """Write report.md and summary.json from one run. The caller owns the output directory.

    An absent stage, required review or pending diagnostic keeps the report provisional.
    Reject conflicting receipts before replacing either file. A retry rereads the same
    inputs and publishes the JSON last. Neither submissions nor tests run here.
    """
    summary, markdown = preview(output, plan, rows, diagnostics, source_plan=source_plan, pending_rows=pending_rows)
    data = canonical(summary)
    write_text(output / "report.md", markdown)
    write_text(output / "summary.json", data + "\n")
    return summary


def preview(output: Path, plan: dict, rows, diagnostics: dict, *, source_plan=None, pending_rows=None):
    """Read accepted stages and in-flight evidence without publishing or resuming work."""
    tasks, arms = plan["tasks"], plan["arms"]
    chains, missing = _collect(tasks, arms, rows)
    for name, diagnostic in diagnostics.items():
        if diagnostic["status"] == "pending":
            missing.append({"diagnostic": name})

    results = {
        task: {arm: _result(chain) for arm, chain in participants.items()}
        for task, participants in chains.items()
    }
    totals = {}
    for arm, profile in arms.items():
        runs = [participants[arm] for participants in chains.values()]
        totals[arm] = {
            "name": profile["name"], "sha256": profile["sha256"],
            **_scores(results, arm), "usage": _usage(runs),
            "observations": _observations(runs), "transitions": _changes(runs),
        }
    summary = {
        "complete": not missing, "missing": missing, "ranking": _ranking(totals) if not missing else [],
        "arms": totals, "tasks": tasks, "results": _json_results(results),
        "suites": _breakdown(tasks, results, arms, "suite"),
        "families": _breakdown(tasks, results, arms, "family"),
        "comparisons": _comparisons(results, arms),
        "diagnostics": diagnostics,
    }
    pending = {}
    source = digest(source_plan or plan)
    by_id = {task["id"]: task for task in tasks}
    for position in missing:
        if position.get("field") == "row":
            task, arm, number = position["task"], position["arm"], position["number"]
            key = task, arm, number
            if pending_rows is None:
                pending[key] = workflow.pending(output, by_id[task], arm, number, source)
            else:
                pending[key] = pending_rows.get(key, {})
    summary["pending_observations"] = [
        dict(task=task, arm=arm, number=number, **evidence)
        for (task, arm, number), evidence in pending.items() if evidence
    ]
    return summary, render(output, tasks, chains, summary, pending)


def _collect(tasks, arms, rows):
    if not tasks or not arms:
        raise ValueError("Empty benchmark plan")
    lengths = {}
    for task in tasks:
        name, count = task["id"], task["stages"]
        if not name or name in lengths or type(count) is not int or count < 1:
            raise ValueError(f"Invalid or duplicate task: {name}")
        lengths[name] = count
    indexed = {}
    for row in rows:
        task, arm, number = key = row["task"], row["arm"], row["number"]
        if (arm not in arms or type(number) is not int or not 1 <= number <= lengths.get(task, 0)
                or key in indexed):
            raise ValueError(f"Unexpected or duplicate stage: {key}")
        indexed[key] = row

    chains = {}
    missing = []
    for task, count in lengths.items():
        # A new stage can retire checks. Its active set must agree across profiles.
        cases = {}
        chains[task] = {}
        for arm in arms:
            chain = []
            for number in range(1, count + 1):
                position = dict(task=task, arm=arm, number=number)
                row = indexed.get((task, arm, number))
                if row is None:
                    missing.append({**position, "field": "row"})
                    chain.append({**position, "status": "pending"})
                    continue
                _validate(row, chain, cases)
                if row.get("grade") and not row.get("design"):
                    missing.append({**position, "field": "design"})
                chain.append(row)
            chains[task][arm] = chain
    return chains, missing


def _validate(row, chain, cases):
    status, number = row["status"], row["number"]
    if status not in _STATUSES:
        raise ValueError(f"Unknown stage status: {status}")
    grade, design = row.get("grade"), row.get("design")
    if status == "skipped":
        if not chain or chain[-1]["status"] not in ("blocked", "skipped") or grade or design:
            raise ValueError("Skipped stage without a blocked predecessor")
    if status == "passed" and not grade:
        raise ValueError("Passed stage without a grade")
    if grade:
        checks = grade["cases"]
        _validate_cases(checks)
        if type(grade["own"]) is not bool or type(grade["passed"]) is not bool:
            raise ValueError("Expected boolean grade")
        if grade["passed"] and (not checks or not all(checks.values())):
            raise ValueError("External verdict conflicts with checks")
        if status != "blocked" and (status == "passed") != (grade["passed"] and grade["own"]):
            raise ValueError("Stage status conflicts with grade")
        if checks and cases.setdefault(number, checks.keys()) != checks.keys():
            raise ValueError(f"Different checks on {row['task']} stage {number}")
    if design:
        score = design["score"]
        if type(score) not in (int, float) or not 0 <= score <= 4:
            raise ValueError("Invalid design score")
        if not design["reason"] or not design["evidence"]:
            raise ValueError("Missing design evidence")
    for phase in row.get("phases", ()):
        _validate_cases(phase["cases"])
        if not phase["name"] or not all(isinstance(s, str) and s for s in phase.get("signals", ())):
            raise ValueError("Invalid snapshot or signal")


def _validate_cases(cases):
    if not isinstance(cases, dict) or any(
        not isinstance(name, str) or not name or type(value) is not bool for name, value in cases.items()
    ):
        raise ValueError("Expected named boolean checks")


def _result(chain):
    statuses = [row["status"] for row in chain]
    passed = None if "pending" in statuses else all(status == "passed" for status in statuses)
    # Keep decimal ties exact across both levels of averaging.
    scores = [Fraction(str(row["design"]["score"])) for row in chain if row.get("design")]
    design = mean(scores) if passed and len(scores) == len(chain) else None
    return {"passed": passed, "design": design, "stages": chain}


def _json_results(results):
    records = {}
    for task, participants in results.items():
        records[task] = {}
        for arm, result in participants.items():
            score = result["design"]
            records[task][arm] = {**result, "design": float(score) if score is not None else None}
    return records


def _breakdown(tasks, results, arms, field):
    groups = defaultdict(dict)
    for task in tasks:
        groups[task[field]][task["id"]] = results[task["id"]]
    return {name: {arm: _scores(group, arm) for arm in arms} for name, group in sorted(groups.items())}


def _scores(results, arm):
    attempts = [participants[arm] for participants in results.values()]
    passed = [attempt for attempt in attempts if attempt["passed"]]
    scores = [attempt["design"] for attempt in passed if attempt["design"] is not None]
    statuses = Counter(row["status"] for attempt in attempts for row in attempt["stages"])
    return {
        "tasks": len(attempts), "passed": len(passed), "fraction": len(passed) / len(attempts),
        "design": float(mean(scores)) if scores and len(scores) == len(passed) else None,
        "stages": sum(statuses.values()), "by_status": dict(statuses),
    }


def _ranking(totals):
    def key(arm):
        return totals[arm]["passed"], totals[arm]["design"]

    return [sorted(group) for _, group in groupby(sorted(totals, key=key, reverse=True), key=key)]


def _comparisons(results, arms):
    if "timmy" not in arms:
        return {}
    comparisons = {}
    for arm in arms:
        if arm == "timmy":
            continue
        counts = Counter()
        wins, designs = [], []
        for task, participants in results.items():
            timmy, rival = participants["timmy"], participants[arm]
            if None in (timmy["passed"], rival["passed"]):
                counts["unknown"] += 1
            elif timmy["passed"] and not rival["passed"]:
                counts["losses"] += 1
            elif rival["passed"] and not timmy["passed"]:
                wins.append(task)
            else:
                counts["ties"] += 1
                if rival["design"] is not None and timmy["design"] is not None and rival["design"] > timmy["design"]:
                    designs.append(task)
        comparisons[arm] = {
            "wins": len(wins), "losses": counts["losses"], "ties": counts["ties"],
            "unknown": counts["unknown"], "winning_tasks": wins, "design_wins": designs,
        }
    return comparisons


def _usage(chains):
    roles = defaultdict(list)
    for chain in chains:
        for row in chain:
            for role, usage in row.get("usage", {}).items():
                roles[role].append(usage)
    totals = {}
    for role, receipts in roles.items():
        totals[role] = {"unknown": {}}
        for metric in _METRICS:
            values = [receipt[metric] for receipt in receipts if receipt.get(metric) is not None]
            if any(type(n) not in (int, float) or not isfinite(n) or n < 0 for n in values):
                raise ValueError(f"Invalid usage: {role} {metric}")
            totals[role][metric] = sum(values) if values else None
            totals[role]["unknown"][metric] = len(receipts) - len(values)
    return totals


def _observations(chains):
    observations = {}
    for chain in chains:
        for row in chain:
            for phase in row.get("phases", ()):
                name, source = phase["name"], phase.get("source")
                entry = observations.setdefault((name, source), dict(
                    name=name, source=source, samples=0, checks=0, passed=0, signals=Counter(),
                ))
                entry["samples"] += 1
                entry["checks"] += len(phase["cases"])
                entry["passed"] += sum(phase["cases"].values())
                entry["signals"].update(set(phase.get("signals", ())))
    return list(observations.values())


def _changes(chains):
    transitions = defaultdict(Counter)

    def compare(before, after):
        old, new = before["cases"], after["cases"]
        counts = transitions[before["name"], after["name"]]
        common = old.keys() & new.keys()
        counts["samples"] += 1
        counts["gained"] += sum(not old[name] and new[name] for name in common)
        counts["lost"] += sum(old[name] and not new[name] for name in common)
        counts["retained"] += sum(old[name] and new[name] for name in common)
        counts["added"] += len(new.keys() - old.keys())
        counts["removed"] += len(old.keys() - new.keys())

    for chain in chains:
        for row in chain:
            for before, after in pairwise(row.get("phases", ())):
                compare(before, after)
        for before, after in pairwise(chain):
            old_grade, new_grade = before.get("grade"), after.get("grade")
            if (old_grade and new_grade and "invalid_candidate" not in old_grade["details"]
                    and "invalid_candidate" not in new_grade["details"]):
                compare(
                    {"name": f"Этап {before['number']}", "cases": old_grade["cases"]},
                    {"name": f"Этап {after['number']}", "cases": new_grade["cases"]},
                )
    return [dict(before=before, after=after, **counts) for (before, after), counts in transitions.items()]
