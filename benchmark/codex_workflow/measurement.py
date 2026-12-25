"""Read-only comparison of frozen Codex cycles and independent assessments."""

import argparse
import hashlib
import json
import math
import random
import sys
from collections import Counter, defaultdict
from statistics import mean, median


POINTS = ("P0", "P1", "P2", "P3", "P4", "P5")
ARMS = ("A", "B")
SAMPLES = 10_000


def _fingerprint(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def schedule(plan):
    """Pin every assignment before seeing any results, including missing cycles."""
    tasks, repeats = plan["tasks"], plan["repeats"]
    if not tasks or type(repeats) is not int or repeats < 1:
        raise ValueError("Expected registered tasks and positive repeat count")
    if set(plan["arms"]) != set(ARMS):
        raise ValueError("Expected two registered arms")
    conditions = []
    for arm in ARMS:
        config = dict(plan["arms"][arm])
        if not config.pop("workflow"):
            raise ValueError("Missing installed workflow fingerprint")
        for field in ("model", "client", "profile", "tools", "limits"):
            if not config[field]:
                raise ValueError(f"Missing {field}")
        conditions.append(config)
    if _fingerprint(conditions[0]) != _fingerprint(conditions[1]):
        raise ValueError("A/B conditions differ outside the workflow")
    version = _fingerprint(plan)
    rng = random.Random(plan["seed"])
    pairs = [(task, repeat) for task in sorted(tasks) for repeat in range(1, repeats + 1)]
    orders = [ARMS, ARMS[::-1]] * (len(pairs) // 2)
    if len(pairs) % 2:
        orders.append(rng.choice((ARMS, ARMS[::-1])))
    rng.shuffle(orders)
    assignments = {}
    for (task, repeat), order in zip(pairs, orders, strict=True):
        registration = tasks[task]
        family = registration["family"]
        if not family or not registration["project"]:
            raise ValueError("Missing family or project version")
        requirements = registration.get("requirements")
        if not isinstance(requirements, str) or not requirements.strip():
            raise ValueError("Missing requirements version")
        if registration.get("chain"):
            followup = registration.get("followup_requirements")
            if not isinstance(followup, str) or not followup.strip() or followup == requirements:
                raise ValueError("Expected distinct follow-up requirements")
        for arm in order:
            run = _fingerprint([version, family, task, repeat, arm])
            assignments[run] = {"task": task, "family": family, "repeat": repeat, "arm": arm,
                                "points": {point: _fingerprint([run, point]) for point in POINTS}}
    return assignments


def contributions(cycles):
    """Count the union and exclusive contributions without modifying any verdict."""
    sources = defaultdict(set)
    verdicts = Counter()
    for run, cycle in cycles.items():
        for signal in cycle.get("signals", ()):
            verdict = signal["verdict"]
            if verdict not in ("confirmed", "false", "disputed", "blocked", "unresolved"):
                raise ValueError("Unknown signal verdict")
            verdicts[verdict] += 1
            if verdict == "confirmed":
                if not all(signal[field] for field in ("snapshot", "cause", "source")):
                    raise ValueError("Missing signal identity")
                sources[run, signal["snapshot"], signal["cause"]].add(signal["source"])
    return {
        "verdicts": dict(verdicts),
        "defects": len(sources),
        "overlap": sum(len(group) > 1 for group in sources.values()),
        "by_source": {
            source: {
                "detected": sum(source in group for group in sources.values()),
                "lost_without": sum(group == {source} for group in sources.values()),
            }
            for source in sorted({source for group in sources.values() for source in group})
        },
    }


def _observation(cycle, scores, task):
    """Separate the independently judged code from completion of the protocol."""
    snapshots = cycle.get("snapshots", {})
    if not snapshots.keys() <= set(POINTS):
        raise ValueError("Unknown observation point")
    outcomes = {}
    for point in POINTS:
        snapshot = snapshots.get(point)
        if snapshot is not None and (not isinstance(snapshot, str) or not snapshot):
            raise ValueError("Invalid snapshot reference")
        if point == "P5" and not task.get("chain"):
            outcomes[point] = None
            continue
        version = task["followup_requirements"] if point == "P5" else task["requirements"]
        outcome = scores.get(version, {}).get(snapshot)
        if outcome is not None and type(outcome) is not bool:
            raise ValueError("Expected a closed-test verdict")
        outcomes[point] = outcome
    required = ("P4", "P5") if task.get("chain") else ("P4",)
    verdicts = [outcomes[point] for point in required]
    code = all(verdicts)
    protocol = cycle.get("protocol", False)
    if type(protocol) is not bool:
        raise ValueError("Expected a protocol verdict")
    missing = None in verdicts
    if protocol and not all(snapshots.get(point) for point in required):
        raise ValueError("Completed cycle lacks a required snapshot")
    reason = cycle.get("reason")
    if not reason and (missing or not protocol):
        reason = "missing assessment" if missing else "incomplete protocol"
    return {
        "points": outcomes, "code": code, "protocol": protocol,
        "success": code and protocol, "missing": missing, "reason": reason,
        "could_succeed": missing and False not in verdicts and cycle.get("protocol") is not False,
        "false_block": reason == "false block" and code and not protocol,
    }


def _transitions(observations):
    transitions = {}
    for before, after in zip(POINTS, POINTS[1:]):
        counts = Counter()
        for observation in observations:
            points = observation["points"]
            old, new = points[before], points[after]
            if old is None or new is None:
                counts["missing"] += 1
            elif old == new:
                counts["tie"] += 1
            else:
                counts["fixed" if new else "regressed"] += 1
        transitions[f"{before}->{after}"] = dict(counts)
    return transitions


def _resources(cycles):
    totals = {}
    for field in ("seconds", "tokens", "cost"):
        samples = sorted(cycle[field] for cycle in cycles if field in cycle)
        if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
               for value in samples):
            raise ValueError("Invalid resource usage")
        totals[field] = {
            "observed": len(samples), "total": sum(samples),
            "median": median(samples) if samples else None,
            "p95": samples[math.ceil(0.95 * len(samples)) - 1] if samples else None,
        }
    return totals


def _arm_summary(records, cycles):
    correct = sum(record["code"] for record in records)
    blocked = sum(record["false_block"] for record in records)
    return {
        "assigned": len(records),
        "successful": sum(record["success"] for record in records),
        "correct_code": correct,
        "completed_protocol": sum(record["protocol"] for record in records),
        "false_blocks": blocked,
        "false_block_rate": blocked / correct if correct else None,
        "reasons": dict(Counter(record["reason"] for record in records if record["reason"])),
        "transitions": _transitions(records),
        "resources": _resources(cycles),
    }


def _interval(families, seed):
    """Sample families intact, weighting each task equally within a draw."""
    groups = [families[family] for family in sorted(families)]
    rng = random.Random(seed)
    samples = sorted(
        mean(delta for group in rng.choices(groups, k=len(groups)) for delta in group)
        for _ in range(SAMPLES)
    )
    tail = SAMPLES // 40
    return [samples[tail - 1], samples[SAMPLES - tail - 1]]


def _comparison(plan, pairs):
    task_deltas = defaultdict(list)
    comparable = defaultdict(list)
    lower, upper = [], []
    for (task, _), pair in pairs.items():
        a, b = pair["A"], pair["B"]
        delta = b["success"] - a["success"]
        task_deltas[task].append(delta)
        if not a["missing"] and not b["missing"]:
            comparable[task].append(delta)
        lower.append(delta - int(a["could_succeed"]))
        upper.append(delta + int(b["could_succeed"]))
    effects = {task: 100 * mean(values) for task, values in task_deltas.items()}
    families = defaultdict(list)
    for task, effect in effects.items():
        families[plan["tasks"][task]["family"]].append(effect)
    return {
        "effect_pp": mean(effects.values()),
        "by_task_pp": effects,
        "wins": sum(effect > 0 for effect in effects.values()),
        "ties": sum(effect == 0 for effect in effects.values()),
        "losses": sum(effect < 0 for effect in effects.values()),
        "comparable_pairs": sum(map(len, comparable.values())),
        "comparable_pp": 100 * mean(map(mean, comparable.values())) if comparable else None,
        "missing_bounds_pp": [100 * mean(lower), 100 * mean(upper)],
        "bootstrap95_pp": _interval(families, plan["seed"]),
        "without_family_pp": {
            family: mean(effect for name, group in families.items() if name != family
                         for effect in group)
            for family in sorted(families)
        } if len(families) > 1 else {},
    }


def measure(plan, cycles, scores):
    """Recompute a report without executing candidates, tests or model calls."""
    assignments = schedule(plan)
    if not cycles.keys() <= assignments.keys():
        raise ValueError("Cycle not in registered schedule")
    pairs = defaultdict(dict)
    records, usage = defaultdict(list), defaultdict(list)
    for run, assignment in assignments.items():
        task, arm = assignment["task"], assignment["arm"]
        cycle = cycles.get(run, {})
        record = _observation(cycle, scores, plan["tasks"][task])
        if run not in cycles:
            record["reason"] = "missing cycle"
        pairs[task, assignment["repeat"]][arm] = record
        records[arm].append(record)
        usage[arm].append(cycle)
    return {
        "registration": _fingerprint(plan),
        "missing_cycles": sorted(assignments.keys() - cycles.keys()),
        "arms": {arm: _arm_summary(records[arm], usage[arm]) for arm in ARMS},
        "comparison": _comparison(plan, pairs),
        "contributions": contributions(cycles),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--contributions", action="store_true")
    mode.add_argument("--schedule", action="store_true")
    args = parser.parse_args()
    data = json.load(sys.stdin)
    if args.schedule:
        report = schedule(data["plan"])
    elif args.contributions:
        report = contributions(data["cycles"])
    else:
        report = measure(data["plan"], data["cycles"], data["scores"])
    print(json.dumps(report, sort_keys=not args.schedule, allow_nan=False))


if __name__ == "__main__":
    main()
