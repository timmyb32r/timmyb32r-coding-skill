"""Registered fifth-round public checks and preparation diagnostics."""

from collections import Counter, defaultdict
from math import ceil, comb
from statistics import median

import gate_metrics
import gate_portfolio


COMPONENTS = ("K4a.boundaries", "K4b.values", "K5a.modes", "K5b.transitions")
PREPARATION = "K2.baseline"
CARRY = "K7.carry"
PREPARATIONS = (PREPARATION, CARRY)


def design_sensitivity(families, success_probability, readiness_probability):
    """Illustrative equal-size model: five red drafts, two gains per successful family."""
    if type(families) is not int or families < 2:
        raise ValueError("At least two independent families are required")
    if not all(0 <= value <= 1 for value in (success_probability, readiness_probability)):
        raise ValueError("Probabilities must be in [0, 1]")
    required = next(count for count in range(families + 1)
                    if 40 * count >= 15 * families and (1 - count / families) ** families < .025)
    power = sum(comb(families, count) * success_probability ** count
                * (1 - success_probability) ** (families - count)
                for count in range(required, families + 1))
    return {"families": families, "required_successes": required, "numeric_probability": power,
            "numeric_and_complete_probability": power * readiness_probability ** families}


def proposals(task_id, checkpoint, requirements, authored=None, *, command_preparation=None):
    """Accept an independently authored stage bank without a task-specific runner."""
    import gate_k_commands
    if authored is None:
        import gate_k_data
        import gate_k_state
        authored = [*gate_k_data.propose(task_id, checkpoint, requirements),
                    *gate_k_state.propose(task_id, checkpoint, requirements)]
    groups = {name: [] for name in (*COMPONENTS, PREPARATION)}
    for entry in authored:
        owner = entry["improvement"]
        if owner not in COMPONENTS:
            raise ValueError("Unknown fifth-round improvement")
        # A supplied bank is a proposal, never a pre-approved execution decision.
        if "witness" in entry and entry.get("status", "proposed") != "proposed":
            raise ValueError("Fifth-round witness must be screened")
        if set(entry).intersection({"kind", "policy", "supersedes", "command_binding"}):
            raise ValueError("Fifth-round authored check cannot change control or calibration policy")
        groups[owner].append(entry)
    if command_preparation is None:
        command_preparation = gate_k_commands.prepare(task_id, checkpoint, requirements)
    groups[PREPARATION] = command_preparation["proposals"]
    return {name: gate_portfolio.proposal_list(
        entries or "No registered fifth-round scenario for this stage", name, requirements)
        for name, entries in groups.items()}


def inventory(stage, *, components=(*COMPONENTS, *PREPARATIONS)):
    """Record actual selected properties and client labels on the active contract."""
    result = []
    for group in components:
        for entry in stage["proposals"][group]:
            witness = entry.get("witness")
            result.append({
                "component": group, "check": entry["check"], "status": entry["status"],
                "origin_stage": entry.get("origin_stage"), "carried": entry.get("carried", False),
                "requirement": witness["requirement"] if witness else None,
                "operation": witness["description"] if witness else None,
                "labels": entry.get("required_labels", []), "reason": entry.get("reason"),
                "command_binding": entry.get("command_binding"),
            })
    return result


def contrast_readiness(contrasts):
    """Distinguish a measured contrast on selected clients from the full control."""
    groups = defaultdict(list)
    for row in contrasts:
        identity = (row["task_id"], row["checkpoint"], row["check"], row["mutation"])
        groups[identity].append(row)
    selected, complete = [], []
    for identity, rows in groups.items():
        clients = [row for row in rows if row["control"] is not None]
        witnesses = [row for row in clients if row["control"].get("component") != "public"]
        if witnesses and all(row["clean"] == row["mutant"] == "ok" for row in witnesses):
            if not any(row.get("missing_controls") for row in rows):
                selected.append(list(identity))
                if all(row["control"] is not None and row["clean"] == row["mutant"] == "ok"
                       for row in rows):
                    complete.append(list(identity))
    return {"selected_controls_missed": selected, "complete_control_missed": complete,
            "ready": bool(complete)}


def acceptance(datasets, descriptors, *, complete):
    fresh = [descriptor["id"] for descriptor in descriptors
             if descriptor.get("evaluation_role") != "development"
             and descriptor["kind"] == "new" and not descriptor.get("clarifications")]
    target_met = bool(fresh) and all(datasets.get(name, {}).get("fifth_round_family_estimate", {})
                                     .get("target_met", False) for name in fresh)
    comparative_ready = {component: any(
        entry["fifth_round"]["components"][component]["contrast_readiness"]["ready"]
        for entry in datasets.values()) for component in COMPONENTS}
    false_blocking = sum(entry["full"]["groups"]["green"]["false_blocking"]["count"]
                         for entry in datasets.values())
    return {"status": "met" if target_met and complete and not false_blocking
                              and all(comparative_ready.values()) else "not met",
            "independent_target_met": target_met, "all_comparisons_complete": complete,
            "confirmed_false_blocking": false_blocking, "comparative_calibration_ready": comparative_ready,
            "fresh_populations": fresh}


def describe(planned, observations, calibration, *, additions=COMPONENTS, preparations=PREPARATIONS,
             inventory_key="fifth_inventory"):
    stages = defaultdict(lambda: {"current": [], "carried": [], "unadmitted": []})
    for row in planned:
        if row["component"] not in additions:
            continue
        stage = stages[row["task_id"], row["checkpoint"]]
        if not row["applicable"]:
            continue
        field = ("unadmitted" if not row.get("admitted", True) else
                 "carried" if row.get("carried") else "current")
        stage[field].append(row["check"])
    stages = [{"task_id": task, "checkpoint": cp,
               **{key: sorted(set(values)) for key, values in fields.items()}}
              for (task, cp), fields in sorted(stages.items())]
    components = {}
    for component in (*additions, *preparations):
        rows = [row for row in observations if row["component"] == component and row["applicable"]]
        screens = [entry for checkpoints in calibration.values() for stage in checkpoints.values()
                   for entry in stage["extras"].get(component, [])]
        times = sorted(row["seconds"] for row in rows if row["executions"])
        contrasts = [item for entry in screens for item in entry.get("contrasts", [])]
        components[component] = {
            "drafts": len({gate_metrics.draft_key(row) for row in rows}),
            "status_counts": dict(Counter(row["status"] for row in rows)),
            "executions": sum(row["executions"] for row in rows),
            "seconds": sum(times), "median_seconds": median(times) if times else None,
            "p95_seconds": times[ceil(.95 * len(times)) - 1] if times else None,
            "admission": dict(Counter(entry["status"] for entry in screens)),
            "calibration_executions": sum(entry.get("executions", 0) for entry in screens),
            "calibration_seconds": sum(entry.get("seconds", 0) for entry in screens),
            "mutations": dict(Counter(status for entry in screens
                                      for status in entry.get("mutations", {}).values())),
            "contrasts": contrasts,
            "contrast_readiness": contrast_readiness(contrasts),
            "contrast_executions": sum(item["executions"] for item in contrasts),
        }
    public_inventory = [{"task_id": task, "checkpoint": int(cp), "properties": stage[inventory_key],
                         "carry_dispositions": stage.get("carry_dispositions", []),
                         "documented_commands": stage.get("documented_commands", [])}
                        for task, checkpoints in calibration.items() for cp, stage in checkpoints.items()
                        if inventory_key in stage]
    return {"stages": stages, "stages_without_current_check": sum(not stage["current"] for stage in stages),
            "public_inventory": public_inventory, "components": components}
