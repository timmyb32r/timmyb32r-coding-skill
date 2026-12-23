"""Fourth-round coverage, stage inventory and calibration accounting."""

from collections import Counter, defaultdict
from math import ceil
import re
from statistics import median

import gate_metrics
import feedback_run


def _public_clauses(requirement):
    """Keep the text of the new stage's reviewable non-code paragraphs."""
    without_comments = re.sub(r"<!--.*?-->", "", requirement, flags=re.DOTALL)
    fenced = False
    paragraphs, current = [], []
    for line in without_comments.splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        text = line.strip()
        if not text or text.startswith("#") or text.startswith(("- ", "* ", "|")):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            if text and not text.startswith("#") and not re.fullmatch(r"[|:\- ]+", text):
                paragraphs.append(text)
        else:
            current.append(text)
    if current:
        paragraphs.append(" ".join(current))
    return list(dict.fromkeys(paragraphs))


def public_inventory(stage):
    """Record which public obligations have been translated to real clients."""
    contract = stage["contract"]
    obligations = []
    for component, entries in stage["proposals"].items():
        if not component.startswith("J"):
            continue
        for entry in entries:
            witness = entry.get("witness")
            obligations.append({
                "component": component, "check": entry["check"], "status": entry["status"],
                "role": "prepared_control" if component == "J0.baseline" else "addition",
                "origin_stage": entry.get("origin_stage"), "carried": entry.get("carried", False),
                "requirement": witness["requirement"] if witness else None,
                "operation": witness["description"] if witness else None,
                "public_input": entry.get("public_input"),
                "required_labels": entry.get("required_labels", []), "reason": entry.get("reason"),
            })
    clauses = []
    for text in _public_clauses(contract["requirements"][-1]):
        matching = [row for row in obligations if row["requirement"] and
                    " ".join(row["requirement"].split()) in " ".join(text.split())]
        additions = [row["check"] for row in matching if row["role"] == "addition"]
        controls = [row["check"] for row in matching if row["role"] == "prepared_control"]
        clauses.append({"text": text, "checks": additions, "prepared_control_checks": controls,
                        "review_status": "scenario_registered" if additions else
                        "control_only" if controls else "unreviewed"})
    return {"task_id": contract["task_id"], "checkpoint": contract["checkpoint"],
            "contract_fingerprint": feedback_run.fingerprint(contract), "obligations": obligations,
            "public_clauses": clauses}


def describe(planned, observations, calibration, comparison):
    """Keep gaps visible even when the new checks all happen to pass."""
    inventory = defaultdict(lambda: {"current": set(), "carried": set(), "missing": set()})
    for row in planned:
        if not row["component"].startswith("J"):
            continue
        if row["component"] == "J0.baseline":
            continue
        stage = inventory[row["task_id"], row["checkpoint"]]
        if not row["applicable"]:
            continue
        if row.get("admitted", True) and row["source"] != "hypothesis":
            stage["carried" if row.get("carried") else "current"].add(row["check"])
        elif row["source"] != "hypothesis":
            stage["missing"].add(row["check"])

    stages = [{"task_id": task, "checkpoint": checkpoint,
               **{name: sorted(values) for name, values in entries.items()}}
              for (task, checkpoint), entries in sorted(inventory.items())]
    components = {}
    for name in ("J0.baseline", *comparison["components"]):
        rows = [row for row in observations if row["component"] == name and row["applicable"]]
        times = sorted(row["seconds"] for row in rows if row["executions"])
        components[name] = {
            "drafts": len({gate_metrics.draft_key(row) for row in rows}),
            "status_counts": dict(Counter(row["status"] for row in rows)),
            "executions": sum(row["executions"] for row in rows),
            "seconds": sum(times),
            "median_seconds": median(times) if times else None,
            "p95_seconds": times[ceil(.95 * len(times)) - 1] if times else None,
        }
    screens = [entry for checkpoints in calibration.values() for stage in checkpoints.values()
               for component, entries in stage["extras"].items() if component.startswith("J")
               for entry in entries]
    blocked_control = []
    for row in observations:
        if row["source"] != "base" or row["component"] != "public":
            continue
        if row["status"] == "ok" and not row.get("uncertain"):
            continue
        commands = [command for attempt in row.get("attempts", [])
                    for command in attempt.get("public", {}).get("commands", [])
                    if command["status"] in {"unrunnable", "inconclusive", "timeout"}]
        blocked_control.append({"draft": list(gate_metrics.draft_key(row)), "status": row["status"],
                                "commands": commands})
    contrasts = [item for row in screens for item in row.get("contrasts", [])]
    public_inventory_rows = [stage["fourth_inventory"] for checkpoints in calibration.values()
                             for stage in checkpoints.values() if "fourth_inventory" in stage]
    return {
        "stages": stages,
        "stages_without_current_check": len([row for row in stages if not row["current"]]),
        "components": components,
        "control_public_gaps": blocked_control,
        "public_inventory": public_inventory_rows,
        "public_clause_review": dict(Counter(clause["review_status"] for stage in public_inventory_rows
                                             for clause in stage["public_clauses"])),
        "calibration": {
            "status_counts": dict(Counter(row["status"] for row in screens)),
            "executions": sum(row.get("executions", 0) for row in screens),
            "seconds": sum(row.get("seconds", 0) for row in screens),
            "mutations": dict(Counter(status for row in screens for status in row.get("mutations", {}).values())),
            "contrasts": contrasts,
            "contrast_executions": sum(item["executions"] for item in contrasts),
            "contrast_seconds": sum(item["seconds"] for item in contrasts),
            "contrast_statuses": dict(Counter(
                f'{item["clean"]}/{item["mutant"]}' for item in contrasts)),
            "confirmed_contrast_phases": dict(Counter(
                item["fact"]["phase"] for item in contrasts if item.get("stable") and item.get("fact"))),
        },
    }
