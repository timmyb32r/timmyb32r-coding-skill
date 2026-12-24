"""Admission gaps and paired family-level estimates from frozen observations."""

from collections import defaultdict
from math import ceil
from random import Random

import gate_metrics
from gate_third_carry import THIRD_CARRY_DISPOSITIONS


def admission_gaps(planned, observations, coverage, verdicts=None):
    """Keep each unadmitted obligation and its reason visible at the public stage."""
    plan = {gate_metrics.row_key(row): row for row in planned}
    actual = {gate_metrics.row_key(row): row for row in observations}
    groups = defaultdict(list)
    for fields in coverage["not_admitted"]:
        key = tuple(fields)
        row = plan[key]
        reason = row.get("reason") or "No recorded admission reason"
        groups[(row["task_id"], row["checkpoint"], row["component"], row["check"], reason)].append(key)
    def disposition(task, stage, component, check):
        if task != "scb-execution-server" or component != "G2.carry-control":
            return None
        reviewed = THIRD_CARRY_DISPOSITIONS.get(check)
        if reviewed and stage in reviewed[0]:
            return reviewed[1]
        if stage == 6:
            return "Checkpoint 6 introduces a required environment field; review the earlier request for adaptation before admission."
        return None

    unresolved = set(coverage["unresolved"])
    packets = defaultdict(set)
    phases = {}
    for row in observations:
        if row["source"] == "hypothesis":
            continue
        for signal in row["signals"]:
            identity = signal["id"]
            if identity in unresolved:
                packets[identity].add(row["component"])
                phases[identity] = signal["phase"]
    verdicts = verdicts or {}
    return {
        "unadmitted": [
            {"task_id": task, "checkpoint": stage, "component": component, "check": check,
             "reason": reason, "reviewed_disposition": disposition(task, stage, component, check),
             "rows": [list(key) for key in sorted(keys)],
             "draft_count": len({key[:len(gate_metrics.D_FIELDS)] for key in keys})}
            for (task, stage, component, check, reason), keys in sorted(groups.items())
        ],
        "unresolved": coverage["unresolved"],
        "unresolved_details": [
            {"id": identity, "phase": phases.get(identity), "components": sorted(packets[identity]),
             "assessment": verdicts.get(identity, {}).get("verdict", "missing"),
             "reason": verdicts.get(identity, {}).get("reason")}
            for identity in sorted(unresolved)],
        "incomplete_evidence": coverage["incomplete_evidence"],
        "missing_comparisons": coverage["property_counts"]["missing_properties"],
        "uncertain_rows": [
            {"row": list(key), "status": row["status"]}
            for key, row in sorted(actual.items())
            if row["source"] != "hypothesis" and row["applicable"] and row.get("admitted", True)
            and (row.get("uncertain") or row["status"] in {
                "timeout", "unstable", "inconclusive", "unrunnable", "infrastructure_error", "not_run"}
                or any(not signal["stable"] for signal in row["signals"]))]
    }


def _fraction(numerator, denominator):
    return 100 * numerator / denominator if denominator else None


def validate_family_design(descriptor):
    """Validate the pre-registered partition and any declared power calculation."""
    families = descriptor.get("independent_families")
    if families is None:
        return
    if not isinstance(families, dict) or not families:
        raise ValueError("Independent families must be a nonempty mapping")
    if any(not isinstance(members, list) or not members or
           not all(isinstance(task, str) for task in members) for members in families.values()):
        raise ValueError("Each independent family needs a nonempty list of tasks")
    tasks = [task for members in families.values() for task in members]
    if len(set(tasks)) != len(tasks) or set(tasks) != set(descriptor["tasks"]):
        raise ValueError("Independent families must partition the registered tasks")
    power = descriptor.get("power_registration")
    if isinstance(power, dict) and power.get("adequate") is True:
        if (not isinstance(power.get("calculation"), str) or not power["calculation"].strip()
                or type(power.get("minimum_red_families")) is not int
                or not 2 <= power["minimum_red_families"] <= len(families)
                or type(power.get("minimum_red_drafts")) is not int
                or power["minimum_red_drafts"] < power["minimum_red_families"]):
            raise ValueError("An adequate-power claim needs a registered calculation and minimum sample sizes")
        if descriptor.get("coverage_fifth") and (
                type(power.get("minimum_green_drafts")) is not int or power["minimum_green_drafts"] < 1):
            raise ValueError("Fifth-round power registration needs a green control minimum")
        if descriptor.get("coverage_sixth") and (
                type(power.get("minimum_green_per_component")) is not int
                or power["minimum_green_per_component"] < 1):
            raise ValueError("Sixth-round power registration needs a green minimum per component")
        if descriptor.get("coverage_sixth") and descriptor.get("evaluation_role") != "development":
            import gate_l_power
            from gate_l_portfolio import COMPONENTS
            gate_l_power.validate(descriptor, COMPONENTS)


def family_estimate(descriptor, grades, comparison, full):
    """Bootstrap whole pre-registered families, preserving paired gains and losses."""
    if descriptor["kind"] != "new" or descriptor.get("clarifications"):
        return {"status": "descriptive", "reason": "Not an independently registered unclarified population"}
    if descriptor.get("evaluation_role") == "development":
        return {"status": "descriptive", "target_met": False,
                "reason": "Earlier results were opened for development of this round"}
    families = descriptor.get("independent_families")
    if not isinstance(families, dict) or not families:
        return {"status": "unavailable", "reason": "Independent family membership was not registered"}
    validate_family_design(descriptor)
    deltas = comparison["delta"]["groups"]["red"]["attributed"]
    gained = {tuple(key) for key in deltas["gained"]}
    lost = {tuple(key) for key in deltas["lost"]}
    red = {gate_metrics.draft_key(row) for row in grades
           if row["dataset"] == descriptor["id"] and gate_metrics._group(row.get("grade") or {}) == "red"}
    counts = []
    for name, members in sorted(families.items()):
        drafts = {key for key in red if key[1] in members}
        counts.append({"family": name, "red": len(drafts), "gained": len(drafts & gained),
                       "lost": len(drafts & lost)})
    total = sum(row["red"] for row in counts)
    change = sum(row["gained"] - row["lost"] for row in counts)
    rng = Random(82431)
    samples = []
    for _ in range(10000):
        selected = rng.choices(counts, k=len(counts))
        value = _fraction(sum(row["gained"] - row["lost"] for row in selected),
                          sum(row["red"] for row in selected))
        if value is not None:
            samples.append(value)
    samples.sort()
    interval = ([samples[int(.025 * (len(samples) - 1))], samples[ceil(.975 * (len(samples) - 1))]]
                if samples else None)
    power = descriptor.get("power_registration")
    sufficient = (isinstance(power, dict) and power.get("adequate") is True
                  and sum(row["red"] > 0 for row in counts) >= power["minimum_red_families"]
                  and total >= power["minimum_red_drafts"])
    if sufficient and descriptor.get("coverage_fifth"):
        sufficient = full["groups"]["green"]["false_blocking"]["total"] >= power["minimum_green_drafts"]
    complete = comparison["delta"]["complete"]
    false_blocking = full["groups"]["green"]["false_blocking"]["count"]
    passes = bool(sufficient and complete and interval and interval[0] > 0
                  and _fraction(change, total) >= 15 and not false_blocking)
    return {
        "status": "measured" if sufficient and complete else "exploratory",
        "target_met": passes, "power_registered_as_adequate": sufficient,
        "complete": complete, "false_blocking": false_blocking,
        "percentage_points": _fraction(change, total), "interval_95": interval,
        "valid_bootstrap_samples": len(samples), "bootstrap_seed": 82431,
        "families": counts,
        "leave_one_family_out": [
            {"family": row["family"], "percentage_points": _fraction(
                change - (row["gained"] - row["lost"]), total - row["red"])}
            for row in counts]
    }
