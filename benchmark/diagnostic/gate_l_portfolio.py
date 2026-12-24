"""Sixth-round scenario registration, pre-replay readiness and diagnostic claims."""

from collections import Counter
from math import ceil

import gate_k_portfolio
import gate_metrics
import gate_portfolio


COMPONENTS = ("L4.schedule", "L5.transform", "L6.state", "L7.values")
PREPARATIONS = ("L1.commands",)


def authored_proposals(task_id, checkpoint, requirements):
    import gate_l_schedule
    import gate_l_transform
    import gate_l_state
    import gate_l_values

    return [entry for module in (gate_l_schedule, gate_l_transform, gate_l_state, gate_l_values)
            for entry in module.propose(task_id, checkpoint, requirements)]


def proposals(task_id, checkpoint, requirements, authored=None, *, command_preparation=None):
    import gate_l_commands

    if authored is None:
        authored = authored_proposals(task_id, checkpoint, requirements)
    if command_preparation is None:
        command_preparation = gate_l_commands.prepare(task_id, checkpoint, requirements)
    grouped = {component: [] for component in COMPONENTS}
    for entry in authored:
        component = entry["improvement"]
        if (component not in grouped or set(entry) & {"kind", "policy", "supersedes", "command_binding"}
                or "witness" in entry and entry.get("status", "proposed") != "proposed"):
            raise ValueError("Invalid sixth-round authored scenario")
        grouped[component].append(entry)
    grouped[PREPARATIONS[0]] = command_preparation["proposals"]
    return {component: gate_portfolio.proposal_list(
        entries or "No registered sixth-round scenario for this public stage", component, requirements)
        for component, entries in grouped.items()}


def inventory(stage):
    from gate_j_report import _public_clauses

    properties = gate_k_portfolio.inventory(stage, components=(*COMPONENTS, *PREPARATIONS))
    requirements = stage["contract"]["requirements"]
    clauses = []
    for requirement in requirements:
        for clause in _public_clauses(requirement):
            matching = [entry["check"] for entry in properties if entry["requirement"] and
                        " ".join(entry["requirement"].split()) in " ".join(clause.split())]
            clauses.append({"text": clause, "checks": matching,
                            "review_status": "scenario_registered" if matching else "unreviewed"})
    return {"properties": properties, "clauses": clauses}


def bank_readiness(banks):
    """Assess registered admissions before accessing any submission or evaluation."""
    datasets = {}
    for name, bank in banks.items():
        gaps = []
        commands = []
        contrasts = {component: [] for component in COMPONENTS}
        independent = {component: [] for component in COMPONENTS}
        for task, stages in bank.items():
            for checkpoint, stage in stages.items():
                extras = list(gate_portfolio.registered_rows(stage["extras"]))
                for row in stage.get("rejected", []):
                    component = row.get("component", row["id"])
                    gaps.append([task, checkpoint, component, row["id"], row["reason"]])
                for component, entry in extras:
                    if entry["status"] not in {"accepted", "not_applicable", "hypothesis"}:
                        gaps.append([task, checkpoint, component, entry["check"], entry.get("reason")])
                    if component in contrasts:
                        contrasts[component].extend(entry.get("contrasts", []))
                        independent[component].extend(entry.get("independent_contrasts", []))
                registry = {}
                for row in [*stage.get("documented_commands", []), *stage.get("sixth_commands", [])]:
                    registry[tuple(row["argv"]), row.get("origin"), row.get("expect")] = row
                accepted = {(tuple(binding["argv"]), binding["origin"], binding["expect"])
                            for _, entry in extras if entry["status"] == "accepted"
                            if (binding := entry.get("command_binding"))}
                for row in registry.values():
                    if row["status"] != "prepared" or (tuple(row["argv"]), row["origin"], row["expect"]) not in accepted:
                        commands.append([task, checkpoint, row])
        datasets[name] = {"admission_gaps": gaps, "comparative_calibration": {
            component: gate_k_portfolio.contrast_readiness(rows) for component, rows in contrasts.items()},
            "independent_calibration": independent, "unresolved_commands": commands}
    return {"datasets": datasets, "admissions_ready": bool(banks) and all(
        not entry["admission_gaps"] and not entry["unresolved_commands"] for entry in datasets.values()),
        "comparative_ready": {component: any(
            entry["comparative_calibration"][component]["ready"]
            and any(row["complete_control_missed"] for row in entry["independent_calibration"][component])
            for entry in datasets.values())
            for component in COMPONENTS}}


def describe(planned, observations, calibration, grades, comparison, descriptor):
    result = gate_k_portfolio.describe(planned, observations, calibration, additions=COMPONENTS,
                                      preparations=PREPARATIONS, inventory_key="sixth_inventory")
    groups = {gate_metrics.draft_key(row): gate_metrics._group(row["grade"] or {}) for row in grades}
    families = {task: family for family, members in (descriptor.get("independent_families") or {}).items()
                for task in members}
    compared = {component: set() for component in COMPONENTS}
    for row in observations:
        if (row["component"] in compared and row.get("admitted", True)
                and "compared" in row.get("properties", {}).values()):
            compared[row["component"]].add(gate_metrics.draft_key(row))
    for component, drafts in compared.items():
        green = {gate_metrics.draft_key(row) for row in observations
                 if row["component"] == component and row.get("admitted", True)
                 and row.get("properties") and set(row["properties"].values()) == {"compared"}
                 and groups.get(gate_metrics.draft_key(row)) == "green"}
        result["components"][component]["compared_drafts"] = dict(
            Counter(groups.get(draft, "unknown") for draft in drafts))
        result["components"][component]["compared_drafts"]["green"] = len(green)
        result["components"][component]["green_families"] = sorted({families.get(draft[1], draft[1]) for draft in green})
        result["components"][component]["independent_contrasts"] = [
            row for checkpoints in calibration.values() for stage in checkpoints.values()
            for entry in stage["extras"].get(component, []) for row in entry.get("independent_contrasts", [])]
    baseline = comparison["baseline"]["groups"]["red"]
    remaining = set(map(tuple, baseline["attributed"]["drafts"]))
    available = {draft for drafts in compared.values() for draft in drafts
                 if groups.get(draft) == "red" and draft not in remaining}
    required = ceil(.15 * baseline["attributed"]["total"])
    losses = comparison["delta"]["groups"]["red"]["attributed"]["lost_count"]
    result["target_opportunity"] = {"uncredited_red_compared": len(available),
                                    "required_net_gains": required, "required_gross_gains": required + losses,
                                    "by_family": dict(Counter(families.get(draft[1], draft[1]) for draft in available))}
    return result


def acceptance(datasets, descriptors, *, complete):
    fresh = [row for row in descriptors if row["kind"] == "new" and not row.get("clarifications")
             and row.get("evaluation_role") != "development"]
    target = bool(fresh) and all(datasets.get(row["id"], {}).get("sixth_round_family_estimate", {})
                                .get("target_met", False) for row in fresh)
    green_ready = bool(fresh) and all(
        isinstance(row.get("power_registration"), dict) and
        all(datasets.get(row["id"], {}).get("sixth_round", {}).get("components", {}).get(component, {})
            .get("compared_drafts", {}).get("green", 0) >= row["power_registration"]
            .get("minimum_green_per_component", 1) for component in COMPONENTS) for row in fresh)
    contrast = {component: any(
        entry["sixth_round"]["components"][component]["contrast_readiness"]["ready"]
        and any(row["complete_control_missed"] for row in
                entry["sixth_round"]["components"][component]["independent_contrasts"])
        for entry in datasets.values()) for component in COMPONENTS}
    false_blocking = sum(entry["full"]["groups"]["green"]["false_blocking"]["count"]
                         for entry in datasets.values())
    return {"status": "met" if target and complete and green_ready and all(contrast.values())
            and not false_blocking else "not met", "independent_target_met": target,
            "all_comparisons_complete": complete, "green_control_ready": green_ready,
            "comparative_calibration_ready": contrast, "confirmed_false_blocking": false_blocking,
            "fresh_populations": [row["id"] for row in fresh]}
