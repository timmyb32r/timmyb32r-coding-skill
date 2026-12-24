"""Seventh-round public registrations, readiness and property-level diagnostics."""

import ast
from collections import Counter, defaultdict
from itertools import combinations
from math import ceil
from random import Random

import gate_inputs
import gate_k_portfolio
import gate_l_portfolio
import gate_metrics
import gate_portfolio

COMPONENTS = ("M4.transform", "M5.state", "M6.values", "M7.transfer")
PREPARATIONS = ("M1.control",)
SHARED_LAYERS = tuple(gate_portfolio.FOURTH_COMPONENTS)


def _checked_entries(entries, owners, requirements):
    groups = {owner: [] for owner in owners}
    for entry in entries:
        owner = entry.get("improvement")
        if (owner not in groups or set(entry) & {"kind", "policy", "supersedes", "command_binding"}
                or "witness" in entry and entry.get("status", "proposed") != "proposed"):
            raise ValueError("Invalid seventh-round public proposal")
        groups[owner].append(entry)
    result = {owner: gate_portfolio.proposal_list(items or "No registered scenario for this public stage",
                                                owner, requirements) for owner, items in groups.items()}
    for items in result.values():
        for entry in items:
            if "precondition_labels" not in entry and "answer_labels" not in entry:
                continue
            required = set(entry["required_labels"])
            before = set(entry.get("precondition_labels", ()))
            target = set(entry.get("answer_labels", required - before))
            if before & target or before | target != required or not target:
                raise ValueError("Invalid seventh-round comparison roles")
            entry["precondition_labels"] = sorted(before)
            entry["answer_labels"] = sorted(target)
            entry["fingerprint"] = gate_portfolio.fingerprint([entry["fingerprint"], sorted(before), sorted(target)])
    return result


def authored_proposals(task_id, checkpoint, requirements):
    import gate_m_transform
    import gate_m_state
    import gate_m_values
    import gate_m_modes
    import gate_m_transfer

    return [entry for module in (gate_m_transform, gate_m_state, gate_m_values, gate_m_modes, gate_m_transfer)
            for entry in module.propose(task_id, checkpoint, requirements)]


def proposals(task_id, checkpoint, requirements, authored=None):
    if authored is None:
        authored = authored_proposals(task_id, checkpoint, requirements)
    return _checked_entries(authored, (*COMPONENTS, *PREPARATIONS), requirements)


def stage_registration(proposals_by_owner, shared, requirements):
    """Install reviewed proposals into their original layer before carry planning.

    The normal screening path admits each client. A failed replacement remains a
    registered gap; supplying a late-round scenario cannot resolve a J-stage gap.
    """
    additions = _checked_entries(shared, SHARED_LAYERS, requirements)
    result = {owner: list(entries) for owner, entries in proposals_by_owner.items()}
    for owner, entries in additions.items():
        real = [entry for entry in entries if "witness" in entry]
        if not real:
            continue
        current = [entry for entry in result.get(owner, []) if not (
            entry["check"] == owner and entry["status"] == "not_applicable" and "witness" not in entry)]
        if {entry["check"] for entry in current} & {entry["check"] for entry in real}:
            raise ValueError("Shared stage client collides with existing check")
        result[owner] = current + [dict(entry, seventh_shared=True,
                                       seventh_stage_gap="J1.stage" in proposals_by_owner) for entry in real]
    if any("witness" in entry for owner in SHARED_LAYERS for entry in result.get(owner, [])):
        result.pop("J1.stage", None)
    return result


def load_stage_bank(descriptor, field, history, *, partial=False):
    if field not in descriptor:
        return None
    bank = gate_inputs.load_registered(descriptor[field])
    if (not isinstance(bank, dict) or set(bank) - set(history)
            or not partial and set(bank) != set(history)):
        raise ValueError(f"Invalid {field} task coverage")
    for task, stages in bank.items():
        if (not isinstance(stages, dict) or set(stages) - set(history[task])
                or not partial and set(stages) != set(history[task])
                or any(not isinstance(entries, list) for entries in stages.values())):
            raise ValueError(f"Invalid {field} stage coverage")
    return bank


def property_inventory(stage, reviews=(), controls=None):
    """A check owns its public guarantee, all required comparisons and contract version."""
    result = []
    for owner, entry in gate_portfolio.registered_rows(stage["proposals"]):
        witness = entry.get("witness")
        if not witness:
            continue
        result.append({"id": owner + ":" + entry["check"], "component": owner, "check": entry["check"],
                       "contract_sha256": gate_portfolio.fingerprint(stage["contract"]),
                       "requirement": witness.get("requirement"), "operation": witness.get("description", entry["check"]),
                       "required_labels": entry.get("required_labels", []),
                       "origin_stage": entry.get("origin_stage"), "status": entry["status"],
                       "scenario_fingerprint": entry.get("fingerprint")})
    from gate_j_report import _public_clauses

    control = controls or {}
    for field in ("witnesses", "model_witnesses", "method_witnesses"):
        for witness in control.get(field, []):
            if witness["id"].startswith("model-hypothesis-"):
                continue
            owner = {"witnesses": "witness:" + witness["id"], "model_witnesses": "model:" + witness["id"],
                     "method_witnesses": witness["id"]}[field]
            result.append({"id": owner + ":" + witness["id"], "component": owner, "check": witness["id"],
                           "contract_sha256": gate_portfolio.fingerprint(stage["contract"]),
                           "requirement": witness.get("requirement"), "status": "registered"})
    review_by_id = {row["id"]: row for row in reviews}
    if len(review_by_id) != len(reviews):
        raise ValueError("Duplicate public clause review")
    clauses = []
    for requirement in stage["contract"]["requirements"]:
        for clause in _public_clauses(requirement):
            owners = [item["id"] for item in result if isinstance(item["requirement"], str) and item["requirement"] and
                      " ".join(item["requirement"].split()) in " ".join(clause.split())]
            identity = gate_portfolio.fingerprint([stage["contract"], len(clauses), clause])
            disposition = review_by_id.pop(identity, None)
            if disposition is not None:
                status = disposition.get("status")
                checks = disposition.get("checks", [])
                if (status not in {"covered", "informational", "not_applicable", "open"}
                        or not isinstance(disposition.get("reason"), str) or not disposition["reason"].strip()
                        or not isinstance(checks, list) or any(not isinstance(check, str) for check in checks)
                        or len(set(checks)) != len(checks) or set(checks) - {row["id"] for row in result}
                        or (status == "covered") != bool(checks)):
                    raise ValueError("Invalid public clause disposition")
            clauses.append({"id": identity, "text": clause, "checks": owners,
                            "status": "scenario_registered" if owners else "unreviewed", "review": disposition})
    if review_by_id:
        raise ValueError("Public clause review refers to another contract version")
    return {"properties": result, "clauses": clauses}


def target_fact(entry, fact):
    """Only a target comparison can establish the addition's sensitivity."""
    labels = entry.get("answer_labels", entry.get("required_labels", ()))
    return bool(fact and fact.get("phase") == "semantic" and fact.get("label") in labels)


def target_comparison(entry, result):
    """Both repeat attempts must reach the prerequisites of the target fact."""
    before = set(entry.get("precondition_labels", ()))
    attempts = result.get("attempts", [])
    return (result.get("stable") is True and target_fact(entry, result.get("fact"))
            and len(attempts) == 2 and all(target_fact(entry, attempt["verdict"].get("fact"))
            and not before.intersection(attempt["verdict"].get("missing_labels", before)) for attempt in attempts))


def own_control_misses(contrasts):
    """Return mutations that the full preceding gate compared on all variants."""
    return {identity[-1] for identity in gate_k_portfolio.contrast_readiness(contrasts)["complete_control_missed"]
            if all(row.get("alternative") == "ok" for row in contrasts if row["mutation"] == identity[-1])}


def _own_targets(entry):
    control_misses = own_control_misses(entry.get("contrasts", []))
    return {(row["mutation"], row["target_label"], row["contract"])
            for row in entry.get("addition_comparisons", [])
            if row["mutation"] in control_misses and row.get("target_label") and row.get("contract")
            and all(sibling["clean"] == sibling["alternative"] == "ok" for sibling in row["siblings"])}


def _comparative_mechanisms(entry, contract):
    own = _own_targets(entry)
    return sorted({(row["target_label"], review["own_mechanism"]) for row in entry.get("independent_contrasts", [])
                   if row["complete_control_missed"] and (review := row.get("mechanism_review"))
                   and row["contract"] == contract
                   and (review["own_mutation"], row["target_label"], row["contract"]) in own})


def _transfer_material(entry):
    public_input = entry.get("public_input")
    client = (entry.get("witness") or {}).get("code")
    if not public_input or not client:
        return None
    return {"input": gate_portfolio.fingerprint(public_input),
            "client": gate_portfolio.fingerprint(ast.dump(ast.parse(client)))}


def bank_readiness(banks, descriptors=()):
    combined = {dataset: {task: {checkpoint: {**stage, "sixth_commands":
        [*stage.get("sixth_commands", []), *stage.get("seventh_commands", [])]}
        for checkpoint, stage in stages.items()} for task, stages in bank.items()}
        for dataset, bank in banks.items()}
    previous = gate_l_portfolio.bank_readiness(combined)
    shared = []
    properties = {}
    independent = []
    clause_gaps = {}
    for dataset, bank in banks.items():
        entries = []
        gaps = []
        for task, stages in bank.items():
            for checkpoint, stage in stages.items():
                accepted = {owner + ":" + entry["check"] for owner, entry in gate_portfolio.registered_rows(stage["extras"])
                            if entry["status"] == "accepted"}
                accepted.update("witness:" + row["id"] + ":" + row["id"] for row in stage.get("witnesses", []))
                accepted.update("model:" + row["id"] + ":" + row["id"] for row in stage.get("model_witnesses", [])
                                if not row["id"].startswith("model-hypothesis-"))
                accepted.update(row["id"] + ":" + row["id"] for row in stage.get("method_witnesses", []))
                inventory = stage.get("seventh_inventory")
                if not inventory:
                    gaps.append({"task": task, "checkpoint": checkpoint, "reason": "missing inventory"})
                for clause in (inventory or {}).get("clauses", []):
                    review = clause.get("review") or {}
                    if (review.get("status") not in {"covered", "informational", "not_applicable"}
                            or review["status"] == "covered" and not set(review["checks"]).issubset(accepted)):
                        gaps.append({"task": task, "checkpoint": checkpoint, "clause": clause["id"],
                                     "reason": review.get("status", "unreviewed")})
                for owner, entry in gate_portfolio.registered_rows(stage["extras"]):
                    if entry.get("seventh_shared") or (owner == "M0.commands" and entry.get("command_binding")):
                        variants = [entry.get("screening", {}).get(name) or {} for name in
                                    ("clean", "alternative", "official", "transfer")]
                        variants.extend(entry.get("screening", {}).get("mutations", []))
                        shared.append({"dataset": dataset, "task": task, "checkpoint": checkpoint,
                                       "component": owner, "check": entry["check"], "status": entry["status"],
                                       "stage_gap": entry.get("seventh_stage_gap", False),
                                       "fingerprint": entry.get("fingerprint"),
                                       "calibration_attempts": sum(len(v.get("attempts", [])) for v in variants)})
                    if owner in COMPONENTS and entry["status"] not in {"not_applicable", "hypothesis"}:
                        independent.extend({"dataset": dataset, "task": task, "checkpoint": checkpoint,
                                            "component": owner, "check": entry["check"], **row}
                                           for row in entry.get("independent_contrasts", []))
                        contract = gate_portfolio.fingerprint(stage.get("contract", {}))
                        mechanisms = _comparative_mechanisms(entry, contract) if entry["status"] == "accepted" else []
                        ready = bool(mechanisms)
                        entries.append({"task": task, "checkpoint": checkpoint, "component": owner,
                                        "property": owner + ":" + entry["check"], "status": entry["status"],
                                        "contract": contract,
                                        "scenario": entry.get("fingerprint"), "ready": ready,
                                        "comparative_target_labels": sorted({label for label, _ in mechanisms}),
                                        "comparative_mechanisms": mechanisms,
                                        "transfer_material": _transfer_material(entry) if ready else None})
        properties[dataset] = entries
        clause_gaps[dataset] = gaps
    previous["seventh_clause_gaps"] = clause_gaps
    previous["seventh_shared_preparation"] = shared
    previous["seventh_independent_calibration"] = {"applications": len(independent),
        "unique_pairs": len({tuple(row["fixture_fingerprint"]) for row in independent}),
        "reviewed_mechanisms": len({mechanism for row in independent if (review := row.get("mechanism_review"))
                                     for field in ("own_mechanism", "holdout_mechanism")
                                     if (mechanism := review.get(field))}),
        "detected": sum(row["detected"] for row in independent),
        "predicted": sum(row["independently_predicted"] for row in independent),
        "complete_control_missed": sum(row["complete_control_missed"] for row in independent),
        "rows": independent}
    previous["seventh_property_calibration"] = properties
    all_entries = [entry for entries in properties.values() for entry in entries]
    previous["seventh_comparative_ready"] = {owner: bool(owned := [entry for entry in all_entries
        if entry["component"] == owner]) and all(entry["ready"] for entry in owned) for owner in COMPONENTS}
    designs = {}
    for descriptor in descriptors:
        if descriptor.get("evaluation_role") == "development" or descriptor["kind"] != "new" or descriptor.get("clarifications"):
            continue
        declared = set(descriptor["seventh_design"]["properties"])
        actual = properties.get(descriptor["id"], [])
        observed = {entry["property"] for entry in actual}
        family_by_task = {task: family for family, tasks in descriptor.get("independent_families", {}).items()
                          for task in tasks}
        transfers = defaultdict(set)
        for entry in actual:
            material = entry["transfer_material"]
            if material and entry["task"] in family_by_task:
                for label, mechanism in entry["comparative_mechanisms"]:
                    transfers[entry["component"], entry["property"], label, mechanism].add(
                        (family_by_task[entry["task"]], material["input"], material["client"]))
        transferred = {component for (component, *_), variants in transfers.items()
                       if any(all(first != second for first, second in zip(left, right))
                              for left, right in combinations(variants, 2))}
        missing_transfers = sorted(set(COMPONENTS) - transferred)
        designs[descriptor["id"]] = {"missing": sorted(declared - observed), "unexpected": sorted(observed - declared),
                                     "unready": [entry for entry in actual if not entry["ready"]],
                                     "unreviewed_clauses": len(clause_gaps.get(descriptor["id"], [])),
                                     "missing_transfers": missing_transfers,
                                     "groups": sorted({entry["component"] for entry in actual})}
    previous["seventh_design_gaps"] = designs
    previous["seventh_design_ready"] = bool(designs) and all(not (entry["missing"] or entry["unexpected"] or entry["unready"] or entry["unreviewed_clauses"] or entry["missing_transfers"])
        and set(entry["groups"]) == set(COMPONENTS) for entry in designs.values())
    return previous


def _strata(drafts, groups, families):
    result = {}
    for color in ("red", "green", "unknown"):
        keys = {key for key in drafts if groups.get(key, "unknown") == color}
        result[color] = {"drafts": len(keys), "chains": len({(key[0], key[1], key[3], key[4]) for key in keys}),
                         "families": sorted({families.get(key[1], key[1]) for key in keys})}
    return result


def describe_properties(planned, observations, grades, verdicts, attribution, descriptor):
    """Count each required set of comparisons separately, preserving draft identity."""
    plan = gate_metrics._index(planned, gate_metrics.row_key)
    data = gate_metrics._index(observations, gate_metrics.row_key)
    if set(data) - set(plan):
        raise ValueError("Observation outside property plan")
    groups = {gate_metrics.draft_key(row): gate_metrics._group(row.get("grade") or {}) for row in grades}
    families = {task: family for family, tasks in (descriptor.get("independent_families") or {}).items() for task in tasks}
    relations = {(gate_metrics.draft_key(row), row["id"]): row["relation"] for row in attribution or []}
    stages = ("applicable", "admitted", "precondition_reached", "answer_reached", "compared", "stable_semantic",
              "confirmed", "matched")
    found = defaultdict(lambda: {name: set() for name in stages})
    labelled = defaultdict(lambda: {name: set() for name in stages})
    roles = {}
    costs = defaultdict(lambda: {"rows": 0, "executions": 0, "seconds": 0.0, "statuses": Counter()})
    for key, row in plan.items():
        if row["component"] not in (*COMPONENTS, *PREPARATIONS) or not row["applicable"]:
            continue
        prop = (row["component"], row["check"], row.get("origin_contract_sha256", row.get("contract_fingerprint")))
        draft = gate_metrics.draft_key(row)
        record = found[prop]
        required = set(row.get("properties", ()))
        preconditions = set(row.get("precondition_labels", ()))
        targets = set(row.get("answer_labels", required - preconditions))
        if (preconditions & targets or preconditions | targets != required):
            raise ValueError("Invalid property comparison roles")
        role = {"precondition_labels": sorted(preconditions), "answer_labels": sorted(targets)}
        if roles.setdefault(prop, role) != role:
            raise ValueError("Property roles changed within one version")
        record["applicable"].add(draft)
        for label in required:
            labelled[prop, label]["applicable"].add(draft)
        if not row.get("admitted", True):
            continue
        record["admitted"].add(draft)
        for label in required:
            labelled[prop, label]["admitted"].add(draft)
        actual = data.get(key)
        if actual is None:
            continue
        cost = costs[prop]
        cost["rows"] += 1
        cost["executions"] += actual.get("executions", 0)
        cost["seconds"] += actual.get("seconds", 0.0)
        cost["statuses"][actual["status"]] += 1
        states = dict(actual.get("properties", {}))
        missing_by_attempt = [attempt.get("verdict", {}).get("missing_labels")
                              for attempt in actual.get("attempts", [])]
        for label in required:
            if states.get(label) == "reached" and missing_by_attempt and all(
                    isinstance(missing, list) and label not in missing for missing in missing_by_attempt):
                states[label] = "compared"
        wrong = {(signal.get("public") or {}).get("property") for signal in actual.get("signals", [])}
        precondition_ok = all(states.get(label) == "compared" and label not in wrong for label in preconditions)
        if preconditions and precondition_ok:
            record["precondition_reached"].add(draft)
        if targets and all(states.get(label) in {"reached", "compared"} for label in targets):
            record["answer_reached"].add(draft)
        for label in required:
            state = states.get(label)
            if state in {"reached", "compared"}:
                labelled[prop, label]["answer_reached"].add(draft)
            if state == "compared":
                labelled[prop, label]["compared"].add(draft)
        if required and precondition_ok and all(states.get(label) == "compared" for label in required):
            record["compared"].add(draft)
        # A labelled, stable semantic difference is itself evidence of the reached
        # comparison, even if a separate later mandatory label is still missing.
        for signal in actual.get("signals", []):
            label = (signal.get("public") or {}).get("property")
            if not (signal["stable"] and signal["phase"] == "semantic" and label in required
                    and states.get(label) == "compared"):
                continue
            labelled[prop, label]["stable_semantic"].add(draft)
            if label in targets and precondition_ok:
                record["stable_semantic"].add(draft)
            if verdicts.get(signal["id"], {}).get("verdict") != "confirmed":
                continue
            labelled[prop, label]["confirmed"].add(draft)
            if label in targets and precondition_ok:
                record["confirmed"].add(draft)
            if groups.get(draft) == "red" and relations.get((draft, signal["id"])) == "matched":
                labelled[prop, label]["matched"].add(draft)
                if label in targets and precondition_ok:
                    record["matched"].add(draft)
    return [{"component": owner, "check": check, "origin_contract_sha256": version,
             "stages": {name: _strata(keys, groups, families) for name, keys in record.items()},
             "compared_drafts": [list(key) for key in sorted(record["compared"])],
             "compared_green_drafts": [list(key) for key in sorted(record["compared"]) if groups.get(key) == "green"],
             **roles[owner, check, version],
             "labels": {label: {name: _strata(keys, groups, families) for name, keys in values.items()}
                        for (identity, label), values in labelled.items() if identity == (owner, check, version)},
             "cost": costs[owner, check, version]}
            for (owner, check, version), record in sorted(found.items(), key=lambda item: str(item[0]))]


def opportunity(properties, grades, baseline, losses, descriptor, *, gains=(), seed=82431, draws=10000):
    red = {gate_metrics.draft_key(row) for row in grades if gate_metrics._group(row.get("grade") or {}) == "red"}
    baseline = set(map(tuple, baseline))
    compared = {tuple(key) for item in properties for key in item["compared_drafts"]} & (red - baseline)
    eligible = compared | (set(map(tuple, gains)) & (red - baseline))
    families = {task: family for family, tasks in (descriptor.get("independent_families") or {}).items() for task in tasks}

    def family(draft):
        return families.get(draft[1], draft[1])

    counts = Counter(map(family, red))
    available = Counter(map(family, eligible))
    lost = Counter(map(family, map(tuple, losses)))
    gained = Counter(map(family, map(tuple, gains)))
    registered = sorted(set(families.values()) | {family(gate_metrics.draft_key(row)) for row in grades})
    rng = Random(seed)
    samples, actual = [], []
    for _ in range(draws):
        selected = rng.choices(registered, k=len(registered)) if registered else []
        total = sum(counts[name] for name in selected)
        if total:
            samples.append(100 * sum(available[name] - lost[name] for name in selected) / total)
            actual.append(100 * sum(gained[name] - lost[name] for name in selected) / total)
    samples.sort()
    actual.sort()
    def interval(values):
        return [values[int(.025 * (len(values) - 1))],
                values[ceil(.975 * (len(values) - 1))]] if values else None
    change = sum(gained.values()) - sum(lost.values())
    return {"red": len(red), "compared_available": len(compared), "available": len(eligible), "required": ceil(.15 * len(red)) + sum(lost.values()),
            "by_family": [{"family": name, "red": counts[name], "available": available[name],
                           "gained": gained[name], "lost": lost[name]} for name in registered],
            "optimistic_interval": interval(samples), "diagnostic_interval": interval(actual),
            "leave_one_family_out": [{"family": name, "percentage_points":
                100 * (change - gained[name] + lost[name]) / (len(red) - counts[name])
                if len(red) > counts[name] else None} for name in registered]}


def validate_design(descriptor):
    """Require a pinned prospective family design for an independent claim."""
    if descriptor.get("evaluation_role") == "development" or descriptor["kind"] != "new" or descriptor.get("clarifications"):
        return
    from gate_l_power import estimate

    design = descriptor.get("seventh_design")
    power = descriptor.get("power_registration")
    if not isinstance(design, dict) or not isinstance(power, dict) or power.get("adequate") is not True:
        raise ValueError("An independent seventh-round comparison needs a prospective design")
    families = descriptor.get("independent_families") or {}
    provenance = gate_inputs.load_registered(design["provenance"])
    if (set(provenance) != set(families) or any(not isinstance(item, dict) or not all(item.get(field)
            for field in ("public_source", "reference_source", "evaluation_source", "ancestry"))
            for item in provenance.values())):
        raise ValueError("Missing independent source provenance")
    ancestry = [item["ancestry"] for item in provenance.values()]
    if any(not isinstance(value, str) or not value for value in ancestry) or len(set(ancestry)) != len(ancestry):
        raise ValueError("Registered families share ancestry")
    properties = design.get("properties")
    if (not isinstance(properties, list) or not properties or len(set(properties)) != len(properties)
            or any(not isinstance(name, str) or not name for name in properties)
            or {name.split(":", 1)[0] for name in properties} != set(COMPONENTS)):
        raise ValueError("Register key properties before collecting drafts")
    for key in ("minimum_green_per_property", "minimum_green_families_per_property"):
        if type(design.get(key)) is not int or design[key] < 1:
            raise ValueError("Missing property-level green control minimum")
    calibration = gate_inputs.load_registered(design["separate_calibration"])
    # The prospective control simulation uses the same registered property keys.
    if not isinstance(calibration, list) or not calibration:
        raise ValueError("Missing separate calibration families")
    keys = [*properties, *COMPONENTS]
    for family in calibration:
        counts = family.get("green_by_component", {})
        for owner in COMPONENTS:
            members = [counts.get(prop) for prop in properties if prop.split(":", 1)[0] == owner]
            union = counts.get(owner)
            if (not members or any(type(count) is not int or count < 0 for count in members)
                    or type(union) is not int or not max(members) <= union <= sum(members)):
                raise ValueError("Invalid calibrated group union")
    minimums = {**power, "minimum_green_by_key": {**{prop: design["minimum_green_per_property"] for prop in properties},
                    **{owner: power["minimum_green_per_component"] for owner in COMPONENTS}},
                "minimum_green_families_by_key": {prop: design["minimum_green_families_per_property"] for prop in properties}}
    result = estimate(calibration, len(families), minimums, keys)
    threshold = design.get("minimum_joint_probability")
    if (type(threshold) not in (int, float) or not 0 < threshold <= 1 or design.get("result") != result
            or result["joint_probability"] < threshold):
        raise ValueError("Seventh-round prospective design is insufficient")


def _green_ready(observed, design, power):
    """Deduplicate across versions for the prospectively registered property ID."""
    drafts, families, components = defaultdict(set), defaultdict(set), defaultdict(set)
    component_families = defaultdict(set)
    for item in observed:
        owner = item["component"]
        if owner not in COMPONENTS:
            continue
        prop = owner + ":" + item["check"]
        compared = {tuple(key) for key in item["compared_green_drafts"]}
        compared_families = item["stages"]["compared"]["green"]["families"]
        drafts[prop].update(compared)
        families[prop].update(compared_families)
        components[owner].update(compared)
        component_families[owner].update(compared_families)
    return (set(drafts) == set(design["properties"]) and set(components) == set(COMPONENTS)
            and all(len(keys) >= design["minimum_green_per_property"]
                    and len(families[prop]) >= design["minimum_green_families_per_property"]
                    for prop, keys in drafts.items())
            and all(len(keys) >= power["minimum_green_per_component"]
                    and len(component_families[owner]) >= power.get("minimum_green_families_per_component", 0)
                    for owner, keys in components.items()))


def acceptance(datasets, descriptors, readiness, *, complete):
    fresh = [row for row in descriptors if row["kind"] == "new" and not row.get("clarifications")
             and row.get("evaluation_role") != "development"]
    target = bool(fresh) and all(datasets.get(row["id"], {}).get("seventh_round_family_estimate", {})
                                .get("target_met", False) for row in fresh)
    green = bool(fresh) and all(_green_ready(datasets.get(row["id"], {}).get("seventh_round", []),
                            row["seventh_design"], row["power_registration"]) for row in fresh)
    comparative = (readiness or {}).get("seventh_comparative_ready", {})
    ready = bool((readiness or {}).get("seventh_design_ready"))
    false_blocking = sum(report["full"]["groups"]["green"]["false_blocking"]["count"] for report in datasets.values())
    return {"status": "met" if target and complete and green and ready and not false_blocking else "not met",
            "independent_target_met": target, "all_comparisons_complete": complete,
            "green_control_ready": green, "comparative_calibration_ready": comparative,
            "confirmed_false_blocking": false_blocking, "fresh_populations": [row["id"] for row in fresh]}
