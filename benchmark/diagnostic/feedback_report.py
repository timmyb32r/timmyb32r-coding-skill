"""Private grading receipts and paired summaries for the public-feedback pilot."""

from collections import Counter, defaultdict
from itertools import product
from statistics import mean
import subprocess
import xml.etree.ElementTree as ET

from grade_result import is_green, official_counts
import slop


BRANCHES = ("D", "A", "B")
COMPARISONS = (("D", "A"), ("D", "B"), ("A", "B"))
KNOWN_FAILURES = {"invalid_submission", "author_timeout"}


def known_submission_failure(snapshot):
    """An accepted invalid response has a known outcome before grading."""
    if not snapshot.get("invalid"):
        return None
    status = snapshot.get("status", "invalid_submission")
    return {"snapshot_id": snapshot.get("snapshot_id"),
            "grade": {"status": status, "reason": snapshot["invalid"]}, "cases": {}}


def evaluate(snapshot):
    """Grade one anonymous snapshot against the official task/checkpoint."""
    identity = snapshot["snapshot_id"]
    task = next((task for task in slop.load_tasks() if task["id"] == snapshot["task_id"]), None)
    if task is None or not 1 <= snapshot["checkpoint"] <= task["stages"]:
        raise ValueError("Unknown evaluation task or checkpoint")
    if failure := known_submission_failure(snapshot):
        return failure
    try:
        grade = slop.grade(task, snapshot["checkpoint"], snapshot["files"], include_cases=True)
    except (RuntimeError, OSError, subprocess.SubprocessError, ET.ParseError, ValueError) as error:
        return {"snapshot_id": identity,
                "grade": {"status": "infrastructure_error", "reason": str(error)}, "cases": {}}
    grade = {"status": "tested", **grade}
    cases = grade.pop("cases", {})
    return {"snapshot_id": identity, "grade": grade, "cases": cases}


def _grade(receipt):
    return receipt["grade"] if receipt is not None else {"status": "missing"}


def _case_problem(receipt):
    grade = _grade(receipt)
    if grade["status"] != "tested":
        return grade["status"]
    cases = receipt["cases"]
    outcomes = Counter(cases.values())
    if (not cases or any(not key for key in cases)
            or set(outcomes) - {"pass", "fail", "error", "skipped"}):
        return "missing_or_invalid_case_identity"
    counts = official_counts(grade)
    if (counts != (outcomes["pass"], len(cases) - outcomes["skipped"])
            or grade.get("skipped", 0) != outcomes["skipped"]):
        return "case_counts_disagree"
    return None


def _comparison_problem(receipts):
    grades = [_grade(receipt) for receipt in receipts]
    for receipt, grade in zip(receipts, grades):
        if grade["status"] in KNOWN_FAILURES:
            continue
        if problem := _case_problem(receipt):
            return problem
        if grade.get("skipped", 0):
            return "skipped"
    tested = [receipt for receipt in receipts if _grade(receipt)["status"] == "tested"]
    if tested and any(set(receipt["cases"]) != set(tested[0]["cases"]) for receipt in tested):
        return "different_case_sets"
    return None


def compare_pair(before, after):
    """Separate score changes from identity-level gains and regressions.

    A skip is a loss of a previously passing check. Missing case evidence
    prevents a no-loss conclusion, even when aggregate scores match.
    """
    before_cases = before["cases"] if before else {}
    after_cases = after["cases"] if after else {}
    before_known_failure = _grade(before)["status"] in KNOWN_FAILURES
    after_known_failure = _grade(after)["status"] in KNOWN_FAILURES
    if before_known_failure:
        before_cases = dict.fromkeys(after_cases, "fail")
    if after_known_failure:
        after_cases = dict.fromkeys(before_cases, "fail")
    common = before_cases.keys() & after_cases.keys()
    gained = sorted(key for key in common if before_cases[key] != "pass" and after_cases[key] == "pass")
    lost = sorted(key for key in common if before_cases[key] == "pass" and after_cases[key] != "pass")
    missing = sorted(before_cases.keys() - after_cases.keys())
    added = sorted(after_cases.keys() - before_cases.keys())
    identities_complete = (
        (before_known_failure or _case_problem(before) is None)
        and (after_known_failure or _case_problem(after) is None) and not missing and not added
    )
    problem = _comparison_problem([before, after])
    outcome = "incomparable"
    if problem is None:
        def score(receipt):
            grade = _grade(receipt)
            counts = official_counts(grade)
            return is_green(grade), counts[0] if counts else 0
        old, new = score(before), score(after)
        outcome = "win" if new > old else "loss" if old > new else "tie"
    return {
        "outcome": outcome, "reason": problem,
        "gained": gained, "lost": lost, "missing": missing, "added": added,
        "identities_complete": identities_complete,
        "previously_passed": sum(value == "pass" for value in before_cases.values()),
    }


def _fraction(receipt):
    counts = official_counts(_grade(receipt))
    return counts[0] / counts[1] if counts else 0.0


def _average(values):
    return mean(values) if values else None


def _green_flag(receipt):
    grade = _grade(receipt)
    if grade["status"] in KNOWN_FAILURES:
        return False
    if grade["status"] == "tested":
        return is_green(grade)
    return None


def _complete_average(values):
    return None if any(value is None for value in values) else _average(values)


def _chain_metrics(chains, branch):
    greens = defaultdict(list)
    last = defaultdict(list)
    first_failure = Counter()
    for (task, repeat), stages in chains.items():
        flags = [_green_flag(row[branch]) for row in stages]
        if False in flags:
            chain_flag = False
        elif None in flags:
            chain_flag = None
        else:
            chain_flag = True
        greens[task].append(chain_flag)
        last[task].append(flags[-1])
        first = "none"
        for row, flag in zip(stages, flags):
            if flag is not True:
                first = "unknown" if flag is None else str(row["checkpoint"])
                break
        first_failure[first] += 1
    task_greens = {task: _complete_average(values) for task, values in greens.items()}
    return {
        "green_chain_fraction": _complete_average(list(task_greens.values())),
        "green_last_stage_fraction": _complete_average([_complete_average(values) for values in last.values()]),
        "first_failure": dict(first_failure),
        "task_green_chains": task_greens,
    }


def _macro_fraction(chains, branch):
    tasks = defaultdict(list)
    for (task, repeat), stages in chains.items():
        comparable = [row for row in stages if _comparison_problem([row[b] for b in BRANCHES]) is None]
        if comparable:
            tasks[task].append(mean(_fraction(row[branch]) for row in comparable))
    return _average([mean(values) for values in tasks.values()])


def _transition_summary(rows, before, after):
    outcomes, reasons = Counter(), Counter()
    lost = gained = prior_pass = incomplete = 0
    for row in rows:
        result = compare_pair(row[before], row[after])
        outcomes[result["outcome"]] += 1
        if result["reason"]:
            reasons[result["reason"]] += 1
        lost += len(result["lost"])
        gained += len(result["gained"])
        if result["identities_complete"]:
            prior_pass += result["previously_passed"]
        else:
            incomplete += 1
    return {
        "outcomes": dict(outcomes), "incomparable_reasons": dict(reasons),
        "gained_checks": gained, "lost_checks": lost, "identity_incomplete_pairs": incomplete,
        # No claim about the full loss rate when some test identities are missing.
        "lost_check_fraction": lost / prior_pass if prior_pass and not incomplete else None,
    }


def _summarize_profile(rows):
    chains = defaultdict(list)
    for row in sorted(rows, key=lambda row: row["checkpoint"]):
        chains[row["task_id"], row["repeat"]].append(row)
    for stages in chains.values():
        if [row["checkpoint"] for row in stages] != list(range(1, len(stages) + 1)):
            raise ValueError("Incomplete or duplicate planned chain")
    excluded = Counter(problem for row in rows
                       if (problem := _comparison_problem([row[b] for b in BRANCHES])) is not None)
    statuses = {branch: Counter(_grade(row[branch])["status"] for row in rows) for branch in BRANCHES}
    complete = all(set(counts) <= (KNOWN_FAILURES | {"tested"}) for counts in statuses.values())
    metrics = {}
    for branch in BRANCHES:
        stage_flags = [_green_flag(row[branch]) for row in rows]
        comparable_fraction = _macro_fraction(chains, branch)
        metrics[branch] = {
            "statuses": dict(statuses[branch]),
            "green_stages": stage_flags.count(True),
            "failed_stages": stage_flags.count(False),
            "unknown_stages": stage_flags.count(None),
            "green_stage_fraction": _complete_average(stage_flags),
            "normalized_pass_fraction": comparable_fraction if complete else None,
            "observed_comparable_pass_fraction": comparable_fraction,
            **_chain_metrics(chains, branch),
        }
    transitions = {before + "_to_" + after: _transition_summary(rows, before, after)
                   for before, after in COMPARISONS}
    return {"planned_stages": len(rows), "complete": complete, "fixed_inputs": True,
            "excluded_normalized_stages": dict(excluded), "metrics": metrics,
            "transitions": transitions}


def _contract_contrast(profile, *, all_profiles_comparable):
    metrics = profile["metrics"]
    task_a = metrics["A"]["task_green_chains"]
    task_b = metrics["B"]["task_green_chains"]
    if any(value is None or task_b[task] is None for task, value in task_a.items()):
        return {"difference": None, "bootstrap_95": None, "leave_one_chain_out": None,
                "eligible_for_independent_validation": False}
    deltas = {task: task_b[task] - value for task, value in task_a.items()}
    values = list(deltas.values())
    # Four pilot chains permit the exact distribution of the cluster bootstrap.
    if len(values) > 4:
        raise ValueError("The fixed pilot has only four chains")
    distribution = sorted(mean(sample) for sample in product(values, repeat=len(values)))
    low = distribution[int(.025 * (len(distribution) - 1))]
    high = distribution[int(.975 * (len(distribution) - 1))]
    leave_one_out = {task: _average([value for other, value in deltas.items() if other != task])
                     for task in deltas}
    losses = profile["transitions"]["D_to_B"]
    versus_control = profile["transitions"]["A_to_B"]
    proceed = (all_profiles_comparable
               and not losses["lost_checks"] and not versus_control["lost_checks"]
               and not losses["identity_incomplete_pairs"] and not versus_control["identity_incomplete_pairs"]
               and mean(values) > 0 and all(value is not None and value > 0 for value in leave_one_out.values()))
    return {"difference": mean(values), "bootstrap_95": [low, high],
            "leave_one_chain_out": leave_one_out, "eligible_for_independent_validation": proceed}


def summarize(rows):
    """Aggregate only receipts indexed by the complete, frozen plan.

    The caller must pass all planned rows, including missing evaluations.
    Hidden test identities remain in private receipts and compare_pair results.
    """
    profiles = defaultdict(list)
    seen = set()
    for row in rows:
        key = tuple(row[field] for field in ("task_id", "checkpoint", "profile", "repeat"))
        if key in seen:
            raise ValueError("Duplicate planned pair")
        seen.add(key)
        profiles[row["profile"]].append(row)
    results = {profile: _summarize_profile(profile_rows) for profile, profile_rows in profiles.items()}
    complete = bool(results) and all(result["complete"] for result in results.values())
    comparable = complete and all(not result["excluded_normalized_stages"] for result in results.values())
    contrast = (_contract_contrast(results["current"], all_profiles_comparable=comparable)
                if "current" in results else None)
    return {"profiles": results, "complete": complete, "contract_contrast": contrast}
