"""Public scenario registration and contract-bound evidence for the coverage replay."""

import importlib

import feedback_run
import gate_metrics
import public_witness_bank
import public_witness_driver


VERSION = 1
COMPONENTS = {
    "G3.state": ("scb-mvvault", "gate_state"),
    "G4.formats": ("scb-execution-server", "gate_formats"),
    "G5.transform": ("scb-dynamic-buffer", "gate_transform"),
    "G6.sql": ("scb-file-query-tool", "gate_sql"),
}
NEXT_COMPONENTS = {
    "H1.sql-order": "G6.sql",
    "H2.sql-membership": "G6.sql",
    "H3.sql-client": "G6.sql",
    "H4.sql-other": "G6.sql",
    "H5.media-identity": "G3.state",
    "H6.state-other": "G3.state",
    "H7.formats": "G4.formats",
    "H8.transform-count": "G5.transform",
    "H9.transform-inference": "G5.transform",
    "H10.transform-client": "G5.transform",
}
NEXT_CARRY = "H11.carry"
NEXT_POLICY = "H12.reproducibility"
THIRD_CARRY = "I6.carry"
THIRD_COMPONENTS = {
    "scb-file-query-tool": ("gate_sql_third", "propose", ("I1.sql-order", "I5.interfaces")),
    "scb-mvvault": ("gate_state", "propose_third", ("I2.media",)),
    "scb-execution-server": ("gate_formats", "propose_third", ("I3.formats",)),
    "scb-dynamic-buffer": ("gate_transform", "propose_third", ("I4.transforms", "I5.interfaces")),
    "scb-database-migration": ("gate_migration_transfer", "propose", ("I2.media",)),
    "scb-file-merger": ("gate_merger_transfer", "propose", ("I1.sql-order", "I3.formats")),
    "scb-etl-pipeline": ("gate_etl_transfer", "propose", ("I3.formats", "I4.transforms")),
}
FOURTH_COMPONENTS = {
    "J2.state": "gate_j_state",
    "J3.data": "gate_j_data",
    "J4.errors": "gate_j_errors",
    "J5.transitions": "gate_j_transitions",
    "J6.inference": "gate_j_inference",
}
FOURTH_PREPARATION = "J0.baseline"


def next_improvements():
    return [*NEXT_COMPONENTS, NEXT_CARRY, NEXT_POLICY]


def third_improvements():
    return sorted({THIRD_CARRY, *(component for _, _, components in THIRD_COMPONENTS.values()
                                  for component in components)})


def fourth_improvements():
    return ["J1.stage", *FOURTH_COMPONENTS]


def contract(task_id, checkpoint, requirements, clarifications=None):
    """The active requirements already include the public API and amendments."""
    return {"schema": VERSION, "task_id": task_id, "checkpoint": checkpoint,
            "requirements": list(requirements), "clarifications": clarifications}


def fingerprint(material):
    return feedback_run.fingerprint(material)


def bind_row(row, material, *, properties=(), admitted=True, carried=False):
    return {**row, "contract": material, "contract_fingerprint": fingerprint(material),
            "properties": list(properties), "admitted": admitted, "carried": carried}


def bind_observation(identity, result):
    if "contract_fingerprint" not in identity:
        return result
    material = identity["contract"]
    if identity["contract_fingerprint"] != fingerprint(material):
        raise ValueError("Invalid work contract fingerprint")
    signals = []
    for signal in result["signals"]:
        public, phase = signal["public"], signal["phase"]
        digest = fingerprint(material)
        evidence_id = gate_metrics.evidence_id(public, phase, digest)
        if "contract_fingerprint" in signal and (signal["contract_fingerprint"] != digest or signal["id"] != evidence_id):
            raise ValueError("Observation evidence belongs to another contract")
        source_input = public.get("input")
        form = ("unminimized_script" if isinstance(source_input, dict) and "script" in source_input
                else "structured" if source_input is not None else "unstructured")
        signals.append({**signal, "id": evidence_id, "contract_fingerprint": digest, "evidence_form": form})
    attempts = result.get("attempts", [])
    properties = {}
    for label in identity["properties"]:
        reached = [attempt["verdict"] for attempt in attempts if "verdict" in attempt
                   and label not in attempt["verdict"].get("missing_labels", [label])]
        compared = bool(attempts and len(reached) == len(attempts) and result["status"] in {"ok", "caught"})
        if label == "public-result" and attempts:
            compared = (result["status"] == "ok" or (result["status"] == "caught"
                        and any(signal["phase"] == "semantic" for signal in signals)))
            reached = attempts if compared else []
        if "trace" in result:
            trace_attempts = result["trace"].get("attempts", [])
            reached = [attempt for attempt in trace_attempts if method_comparison(attempt, label) is not None]
            compared = bool(trace_attempts and len(reached) == len(trace_attempts)
                            and result["status"] in {"passed", "semantic", "execution"})
        properties[label] = "compared" if compared else "reached" if reached else "missing"
    return {**identity, **result, "signals": signals, "properties": properties}


def packet(row, signal):
    result = {key: signal[key] for key in ("id", "phase", "public")}
    if "contract_fingerprint" not in row:
        if "contract" in row or "contract_fingerprint" in signal:
            raise ValueError("Missing contract fingerprint in bound packet")
        return result
    material = row["contract"]
    digest = fingerprint(material)
    if (row["contract_fingerprint"] != digest or signal.get("contract_fingerprint") != digest
            or signal["id"] != gate_metrics.evidence_id(signal["public"], signal["phase"], digest)):
        raise ValueError("Evidence does not match registered public contract")
    return {**result, "contract": material, "contract_fingerprint": digest,
            "evidence_form": signal["evidence_form"]}


def proposal_list(proposal, component, requirements):
    """Normalize legacy adapters and the sequence of new scenarios."""
    if isinstance(proposal, str):
        return [{"check": component, "status": "not_applicable", "reason": proposal}]
    if isinstance(proposal, tuple):
        witness, labels = proposal
        proposal = [{"witness": witness, "required_labels": labels}]
    if not isinstance(proposal, list):
        raise ValueError("Scenario generator must return a list or applicability reason")
    if not proposal:
        return [{"check": component, "status": "inconclusive", "reason": "empty scenario generator"}]
    result = []
    ids = set()
    for entry in proposal:
        if "witness" in entry:
            witness = entry["witness"]
            public_witness_bank.validate_witness(witness, requirements)
            labels = public_witness_driver.normalize_required_labels(entry["required_labels"])
            if not labels:
                raise ValueError("Scenario requires a semantic comparison")
            row = {**entry, "check": entry.get("check", witness["id"]),
                   "required_labels": sorted(labels), "status": entry.get("status", "proposed")}
            row["fingerprint"] = fingerprint([witness, row["required_labels"]])
        else:
            row = entry
            if row.get("status") not in {"not_applicable", "inconclusive", "hypothesis"} or not row.get("reason"):
                raise ValueError("Unexplained scenario omission")
        key = row["check"]
        if not isinstance(key, str) or not key or key in ids:
            raise ValueError("Repeated or missing scenario check")
        ids.add(key)
        result.append(row)
    return result


def propose(task_id, checkpoint, requirements, *, next_round=False, third_round=False, fourth_round=False):
    result = {}
    for component, (family, module) in COMPONENTS.items():
        raw = (importlib.import_module(module).propose(checkpoint, requirements) if task_id == family
               else "different task family")
        result[component] = proposal_list(raw, component, requirements)
        if (next_round or third_round) and task_id == family:
            additions = importlib.import_module(module).propose_next(checkpoint, requirements)
            groups = {name: [] for name, owner in NEXT_COMPONENTS.items() if owner == component}
            for entry in additions:
                group = entry.get("improvement")
                if group not in groups:
                    raise ValueError(f"Unknown improvement for {component}: {group}")
                groups[group].append(entry)
            for group, entries in groups.items():
                result[group] = proposal_list(entries or "No additional scenario for this public stage",
                                               group, requirements)
    if third_round and task_id in THIRD_COMPONENTS:
        module, method, owners = THIRD_COMPONENTS[task_id]
        groups = {name: [] for name in owners}
        for entry in getattr(importlib.import_module(module), method)(checkpoint, requirements):
            owner = entry["improvement"]
            if owner not in groups:
                raise ValueError(f"Unknown third-round improvement: {owner}")
            groups[owner].append(entry)
        for owner, entries in groups.items():
            result[owner] = proposal_list(entries or "No additional scenario for this public stage",
                                          owner, requirements)
    if fourth_round:
        fourth_modules = {FOURTH_PREPARATION: "gate_j_baseline", **FOURTH_COMPONENTS}
        for owner, module in fourth_modules.items():
            entries = importlib.import_module(module).propose(task_id, checkpoint, requirements)
            if any(entry.get("improvement") != owner for entry in entries):
                raise ValueError(f"Unknown fourth-round improvement for {owner}")
            result[owner] = proposal_list(entries or "No reviewed scenario for this property and public stage",
                                          owner, requirements)
        if not any("witness" in entry for owner in FOURTH_COMPONENTS for entry in result[owner]):
            result["J1.stage"] = [{"check": "stage-coverage", "status": "inconclusive",
                                   "reason": "No fourth-round public scenario has been authored for this stage"}]
    return result


def registered_rows(extras):
    for component, scenarios in extras.items():
        for entry in (scenarios if isinstance(scenarios, list) else [scenarios]):
            yield component, entry


def carry_portfolio(stages):
    """Use each current public proposal as an explicit compatibility decision.

    Omitting a previously registered scenario cannot silently erase its
    obligation. The missing client/input review leaves it unadmitted.
    """
    import gate_carry
    registry, active = [], {}
    for number, stage in enumerate(stages, 1):
        changes = []
        for component, entries in stage["proposals"].items():
            for entry in entries:
                key = component + ":" + entry["check"]
                before = active.get(key)
                if entry["status"] == "proposed":
                    digest = entry["fingerprint"]
                    change = {"id": key, "fingerprint": digest, "compatible": True,
                              "reason": entry.get("carry_reason") or entry["witness"]["requirement"]}
                    if before is None or before != digest:
                        change.update(action="add" if before is None else "replace",
                                      scenario={"component": component, "entry": entry},
                                      required_labels=entry["required_labels"])
                    else:
                        change.update(action="retain", current=entry.get("origin_stage", number) == number)
                    active[key] = digest
                    changes.append(change)
                elif before is not None and entry.get("retire"):
                    changes.append({"id": key, "fingerprint": before, "action": "retire",
                                    "reason": entry["reason"]})
                    del active[key]
        registry.append({"stage": number, "contract_sha256": fingerprint(stage["contract"]), "changes": changes})
    plans = gate_carry.plan_stages(registry)
    results = []
    for stage, registered in zip(stages, plans, strict=True):
        proposals = {component: {entry["check"]: entry for entry in entries}
                     for component, entries in stage["proposals"].items()}
        for check in registered["checks"]:
            component = check["scenario"]["component"]
            original = check["scenario"]["entry"]
            previous = proposals[component].get(original["check"], original)
            if check["compatible"] is not True:
                previous = {**original, "status": "inconclusive", "reason": check["reason"]}
            proposals[component][original["check"]] = {**previous, "carried": check["carried"],
                                                        "origin_stage": check["origin_stage"],
                                                        "origin_contract_sha256": check["origin_contract_sha256"]}
        results.append({"contract": stage["contract"], "registry": registered, "policies": stage.get("policies", {}),
                        "proposals": {component: list(entries.values()) for component, entries in proposals.items()}})
    return results


def method_policy(task_id, checkpoint, witness, requirements, *, next_round=False):
    """Explicit comparison policy for the frozen v1 to v3 digest scenario.

    This is derived from the public migration contract and the scenario's own
    fixture/labels. A different script requires a separate registration.
    """
    import witness_methods_bank as bank
    import witness_methods_execution as execution
    if task_id != "scb-mvvault" or witness["id"] != "M12":
        return None
    if checkpoint == 4:
        script_digest = "7f82de262bb71503a4454234dee63fd7dca50e3810713d44817e44232ceabd52"
    elif checkpoint == 5 and next_round:
        script_digest = "053ac88e7e2635f9d4a1b8aa97c40355b75b918c9349d6132a9ab9a6e2f75682"
    else:
        return None
    quote = "Each migration-added `removed` timestamp must be ISO 8601; cross-entry equality is not required"
    if bank.digest(witness["code"]) != script_digest or not any(quote in item for item in requirements):
        return None

    def operation(step, *argv):
        return {"kind": "operation", "step": step, "label": "CLI",
                "input": {"argv": list(argv), "stdin": None, "expected_returncode": 0}}

    def compare(step, label, expected, observed):
        return {"kind": "comparison", "step": step, "label": label,
                "expected": expected, "observed": observed, "matched": "*"}

    def digest_checks(step):
        title = {"current_title": True, "previous_title": False, "title_update": True}
        return [compare(step, "Changed-entry link count", 1, 1),
                compare(step, "Current title and changed field", title, title),
                compare(step, "Resolved source URL present", True, True)]

    old, new = "2001-09-09T01:46:39", "2001-09-09T01:46:40"
    title = {old: "Amber Lantern", new: "Silver Comet"}
    episode = {"id": "item42", "published": "2001-09-01T00:00:00", "width": 640, "height": 480,
               "title": title, "description": {old: "A description"}, "views": {old: 12},
               "likes": {old: None}, "preview": {old: "preview42"}, "annotations": [],
               "removed": {"$history": [["migration", False]]}}
    trace = [operation(1, "digest", "direct"), *digest_checks(1),
             compare(1, "Direct digest preserves legacy catalog", True, True),
             compare(1, "Direct digest creates no backup", False, False),
             operation(2, "migrate", "converted"),
             compare(2, "property", "JSON object", "dict"),
             compare(2, "Migrated catalog version", 3, 3),
             compare(2, "property", "one episode object", [episode]),
             compare(2, "Converted title history", title, title),
             operation(3, "digest", "converted"), *digest_checks(3)]
    if checkpoint == 5:
        def direct_checks(step):
            return [compare(step, "property", "Nonempty digest stdout", "*"),
                    compare(step, "Current title reported with viewer link", True, True)]

        title = {old: "Earlier Witness Title", new: "Current Witness Title"}
        episode = {**episode, "id": "witness123", "published": "2001-01-01T00:00:00", "title": title,
                   "description": {old: "Sample description"}, "views": {old: 17},
                   "preview": {old: "samplehash"}}
        trace = [operation(1, "digest", "direct"), *direct_checks(1),
                 compare(1, "Direct digest preserves legacy catalog", "*", "*"),
                 compare(1, "Direct digest creates no backup", False, False),
                 operation(2, "migrate", "converted"),
                 compare(2, "property", "Migrated catalog exists", True),
                 compare(2, "property", "Catalog object", "dict"),
                 compare(2, "Migrated version", 3, 3),
                 compare(2, "Migrated source URL", "https://media.example.com/channel/sample",
                         "https://media.example.com/channel/sample"),
                 compare(2, "property", "One migrated episode object", {"$literal": [episode]}),
                 compare(2, "Migrated title history", title, title),
                 operation(3, "digest", "converted"), *direct_checks(3)]
    policy = {"version": execution.COMPARISON_VERSION, "method": "M12", "code_sha256": script_digest,
              "public_sha256": bank.digest(requirements), "requirement": quote,
              "requirement_stage": next(index for index, item in enumerate(requirements, 1) if quote in item),
              "trace": trace, "timestamps": {"migration": {"type": "iso8601"}}, "strictly_before": []}
    return execution.policy_for(witness, requirements, policy=policy)


def history(planned, observations):
    """Evaluate continuity from per-property receipts, including failed/missing ones."""
    import gate_carry
    indexed = {gate_metrics.row_key(row): row for row in planned}
    effective = gate_metrics.effective_rows(indexed, indexed)
    effective = {key: row for key, row in effective.items()
                 if not ("supersedes" in row and not row["admitted"])}
    chains = {}
    for row in effective.values():
        chain = (row["dataset"], row["task_id"], row["profile"], row["repeat"])
        stage = chains.setdefault(chain, {}).setdefault(row["checkpoint"], {
            "stage": row["checkpoint"], "contract_sha256": row["contract_fingerprint"], "checks": []})
        if "scenario_fingerprint" not in row:
            continue
        stage["checks"].append({"stage": row["checkpoint"], "id": row.get("history_id", row["component"] + ":" + row["check"]),
                                "fingerprint": row["scenario_fingerprint"], "contract_sha256": row["contract_fingerprint"],
                                "origin_stage": row["origin_stage"], "required_labels": row["properties"],
                                "carried": row["carried"], "compatible": row["admitted"]})
    observed = {}
    for row in observations:
        if gate_metrics.row_key(row) not in effective:
            continue
        if "scenario_fingerprint" not in row:
            continue
        chain = (row["dataset"], row["task_id"], row["profile"], row["repeat"])
        for label, status in row["properties"].items():
            outcome = "unknown"
            if status == "compared" and row["status"] in {"ok", "passed"}:
                outcome = "ok"
            elif status == "compared" and "trace" in row:
                failure = any(method_comparison(attempt, label) is False
                              for attempt in row["trace"]["attempts"])
                outcome = "caught" if failure else "ok"
            elif status == "compared" and row["status"] == "caught":
                failure = any(attempt.get("verdict", {}).get("fact", {}).get("label") == label
                              for attempt in row["attempts"] if attempt.get("verdict", {}).get("fact"))
                outcome = "caught" if failure or label == "public-result" else "ok"
            observed.setdefault(chain, []).append({"stage": row["checkpoint"],
                "id": row.get("history_id", row["component"] + ":" + row["check"]), "label": label,
                "fingerprint": row["scenario_fingerprint"], "contract_sha256": row["contract_fingerprint"],
                "status": outcome})
    return [{"chain": list(chain), "observations": gate_carry.compare_stages(
        [stages[number] for number in sorted(stages)], observed.get(chain, []))}
        for chain, stages in sorted(chains.items())]


def coverage_cards(metrics, planned, observations, calibration):
    """Summarize measured component cost and infrastructure independently of coverage gain."""
    import math
    import statistics
    from collections import Counter

    def cost(rows):
        times = sorted(row["seconds"] for row in rows if row["executions"])
        return {"executions": sum(row["executions"] for row in rows), "seconds": sum(times),
                "median_seconds": statistics.median(times) if times else None,
                "p95_seconds": times[math.ceil(.95 * len(times)) - 1] if times else None}

    plans = {gate_metrics.row_key(row) for row in planned}
    actual = {gate_metrics.row_key(row) for row in observations}
    def improvement(value):
        if value is None:
            return None
        def delta(part):
            red = part["groups"]["red"]
            return {"complete": part["complete"], **{metric: red[metric]["delta"]
                                                     for metric in ("observed", "attributed")}}
        return {"status": value["status"], "applicable_drafts": len(value["applicable"]),
                "standalone": delta(value["standalone"]), "marginal": delta(value["marginal"])}

    screens = [entry for tasks in calibration.values() for stages in tasks.values() for stage in stages.values()
               for entries in stage["extras"].values() for entry in (entries if isinstance(entries, list) else [entries])]
    calibration_times = sorted(seconds for entry in screens for seconds in entry.get("attempt_seconds", []))
    evidence_forms = Counter(signal.get("evidence_form", "unstructured") for row in observations
                             if row["source"] != "hypothesis" for signal in row["signals"])
    cards = {"G0": {"planned": len(plans), "observed": len(actual), "missing": len(plans - actual),
                    **cost(observations)},
             "G7": {"calibrated_datasets": sorted(calibration), "evidence_forms": dict(evidence_forms),
                    "screen_status_counts": dict(Counter(entry["status"] for entry in screens)),
                    "executions": len(calibration_times), "seconds": sum(calibration_times),
                    "median_seconds": statistics.median(calibration_times) if calibration_times else None,
                    "p95_seconds": calibration_times[math.ceil(.95 * len(calibration_times)) - 1] if calibration_times else None},
             "G8": {"datasets": sorted(metrics)},
             "G9": {"datasets": sorted(metrics), "population_cost": cost(observations)}}
    components = ("G1.reproducibility", "G2.carry-control", *COMPONENTS)
    for component in components:
        card = component.split(".", 1)[0]
        rows = [row for row in observations if row["component"] == component and row["applicable"]]
        cards[card] = {"component": component, **cost(rows), "status_counts": dict(Counter(
            row["status"] for row in rows)), "datasets": {key: improvement(value["components"].get(component))
                                                          for key, value in metrics.items()}}
    cards["G1"]["reference_pairs"] = [entry["comparison"] for entry in screens if "comparison" in entry]
    cards["G2"]["cumulative_delta"] = {key: {"complete": value["carry"]["full_delta"]["complete"],
        **{metric: value["carry"]["full_delta"]["groups"]["red"][metric]["delta"]
           for metric in ("observed", "attributed")}} for key, value in metrics.items()}
    return cards


def registration(datasets):
    """Fixed report strata and target registered before any saved D is opened."""
    fresh = [{"id": row["id"], "families": row.get("independent_families"),
              "power_registration": row.get("power_registration")}
             for row in datasets if row["kind"] == "new" and not row.get("clarifications")
             and row.get("evaluation_role") != "development"]
    if len(fresh) > 1 and any(row.get("coverage_seventh") for row in datasets):
        raise ValueError("Seventh-round registration supports one confirmatory comparison per plan")
    clarified = [{"id": row["id"], "clarifications": row["clarifications"]}
                 for row in datasets if row["kind"] == "new" and row.get("clarifications")]
    result = {"version": VERSION, "population": [{"id": row["id"], "kind": row["kind"],
                                                  "clarifications": row.get("clarifications")}
                                                 for row in datasets],
            "fresh_families": fresh or "not available in historical registration",
            "clarified_populations": clarified or "not available in historical registration",
            "target_percentage_points": 15, "confidence": .95, "resampling_unit": "whole family",
            "strata": {"small_failure_counts": [1, 3], "failure_share_bounds": [.05, .20]},
            "repeat_policy": "repeat caught failures once in independent environments; resume missing receipts",
            "admission_policy": "clean, alternative, two distinct mutations, transfer, two official reference runs",
            "cause_policy": "blind contract verdict then independent per-D first-divergence attribution",
            "feedback_budget": {"messages": 3, "characters": 4000},
            "limits": {"witness_seconds": 30, "cli_default_seconds": 10,
                       "method_trace_entries": 32, "method_operations": 8}}
    if any(row.get("coverage_next") for row in datasets):
        result["comparison"] = {"baseline": "G0–G9", "additions": next_improvements()}
    if any(row.get("coverage_third") for row in datasets):
        if not all(row.get("coverage_third") and row.get("coverage_next") for row in datasets):
            raise ValueError("Third-round comparisons require the same portfolio in all populations")
        from gate_third_report import validate_family_design
        for row in datasets:
            if row["kind"] == "new" and not row.get("clarifications"):
                validate_family_design(row)
        result["comparison"] = {"baseline": "H1–H12", "additions": third_improvements(),
                                "earlier_baseline": "G0–G9", "earlier_additions": next_improvements()}
        result["family_bootstrap"] = {"samples": 10000, "seed": 82431, "confidence": .95}
    if any(row.get("coverage_fourth") for row in datasets):
        if not all(row.get("coverage_fourth") and row.get("coverage_third") and row.get("coverage_next")
                   for row in datasets):
            raise ValueError("Fourth-round comparisons require the same preceding portfolios")
        result["comparison"] = {"baseline": "I0–I7", "additions": fourth_improvements(),
                                "shared_preparation": [FOURTH_PREPARATION],
                                "earlier_baseline": "G0–G9",
                                "earlier_additions": next_improvements() + third_improvements()}
        result["evaluation_roles"] = {row["id"]: row.get("evaluation_role", "unspecified")
                                      for row in datasets}
    if any(row.get("coverage_fifth") for row in datasets):
        if not all(row.get("coverage_fifth") and row.get("coverage_fourth") for row in datasets):
            raise ValueError("Fifth-round comparisons require the same preceding portfolios")
        import gate_k_portfolio
        result["fifth_comparison"] = {
            "baseline": "J0–J8 with common technical preparation",
            "additions": list(gate_k_portfolio.COMPONENTS),
            "shared_preparation": list(gate_k_portfolio.PREPARATIONS),
            "fifth_banks": {row["id"]: row.get("fifth_bank") for row in datasets},
        }
    if any(row.get("coverage_sixth") for row in datasets):
        if not all(row.get("coverage_sixth") and row.get("coverage_fifth") for row in datasets):
            raise ValueError("Sixth-round comparisons require the same preceding portfolios")
        import gate_l_portfolio
        result["sixth_comparison"] = {
            "baseline": "K0–K9 with common technical preparation",
            "additions": list(gate_l_portfolio.COMPONENTS),
            "shared_preparation": list(gate_l_portfolio.PREPARATIONS),
            "sixth_banks": {row["id"]: row.get("sixth_bank") for row in datasets},
            "independent_calibration": {row["id"]: row.get("sixth_holdouts") for row in datasets},
        }
    if any(row.get("coverage_seventh") for row in datasets):
        if not all(row.get("coverage_seventh") and row.get("coverage_sixth") for row in datasets):
            raise ValueError("Seventh-round comparisons require the same preceding portfolios")
        import gate_m_portfolio
        result["seventh_comparison"] = {
            "baseline": "L with common public control preparation",
            "additions": list(gate_m_portfolio.COMPONENTS),
            "preparations": list(gate_m_portfolio.PREPARATIONS),
            "banks": {row["id"]: row.get("seventh_bank") for row in datasets},
            "shared_controls": {row["id"]: row.get("seventh_controls") for row in datasets},
            "clause_reviews": {row["id"]: row.get("seventh_clause_reviews") for row in datasets},
            "independent_calibration": {row["id"]: row.get("seventh_holdouts") for row in datasets},
            "designs": {row["id"]: row.get("seventh_design") for row in datasets},
        }
        for row in datasets:
            gate_m_portfolio.validate_design(row)
    return result


def failure_strata(metrics, grades):
    """After observations freeze, compute the previously registered grade strata."""
    from grade_result import official_counts
    result = {}
    for dataset, value in metrics.items():
        groups = {name: set() for name in ("1–3 failures", "up to 5%", "over 5% up to 20%", "over 20%",
                                             "unknown count")}
        for row in grades:
            if (row["dataset"] != dataset or row["grade"] is None
                    or gate_metrics._group(row["grade"]) != "red"):
                continue
            grade = row["grade"]
            counts = official_counts(grade)
            key = gate_metrics.draft_key(row)
            if counts is None:
                groups["unknown count"].add(key)
                continue
            passed, total = counts
            failed = total - passed
            if 1 <= failed <= 3:
                groups["1–3 failures"].add(key)
            ratio = failed / total
            groups["up to 5%" if ratio <= .05 else "over 5% up to 20%" if ratio <= .20 else "over 20%"].add(key)
        compositions = {"base": value["base"], "full": value["full"]}
        compositions.update({component: entry["only"] for component, entry in value["components"].items()})
        if "seventh_comparison" in value:
            seventh = value["seventh_comparison"]
            compositions.update(L_prime=seventh["preceding"], B=seventh["baseline"])
        result[dataset] = {}
        for group, members in groups.items():
            result[dataset][group] = {"total": len(members), "compositions": {
                name: {metric: len(members & {tuple(row) for row in data["groups"]["red"][metric]["drafts"]})
                       for metric in ("observed", "attributed")}
                for name, data in compositions.items()}}
    return result


# Current-stage compatibility was reviewed on the frozen public method scripts
# and the published checkpoint conditions, before any D or outcome was opened.
CONTROL_CARRY = {
    ("scb-mvvault", 2, "M08", "00c5d213c9ee721769d5c2b827524a645c7bb3eaeb967ff203214682c809e2c5"):
        ([6], "Checkpoint 6 retains v1 epoch conversion and full legacy catalog migration."),
    ("scb-mvvault", 5, "M08", "f0558cb8c1c12dc19b527b20c4855b017d71da508f4cc851d72925bbffca4b33"):
        ([6], "Checkpoint 6 retains the migration command and numeric epoch conversion."),
    ("scb-execution-server", 2, "M12", "8194f232d3df23544e571469bdea24bd9bdb8ec46d6a49f7a18889694ca4e11f"):
        ([3, 4, 5], "The string command response and exact-path/glob file tracking remain available."),
    ("scb-execution-server", 3, "M09", "1263ec755f886e481d9ad6c0575df31d825b59c98f4a1181581283792f48cbbf"):
        ([4, 5], "Previous structured JSONL row normalization and the string command API remain available."),
    ("scb-execution-server", 3, "M12", "af89d8223191afa186599fbde7101c6d950d44388f453674f4e6296cf34fded4"):
        ([4, 5], "Previous row/column CSV serialization and the string command API remain available."),
    ("scb-dynamic-buffer", 1, "M12", "8c09e6d6b5d92cd24fc3e66ba2737787a3be41126718d691004fa9de4fd00b5a"):
        ([2, 3, 4], "Later stages retain the Python API, per-row transform and exact resumed sequence."),
    ("scb-dynamic-buffer", 2, "M09", "8baced7f54eeed216511429926fb2ce4b89cb1d097729923ff8594b88621eb04"):
        ([3, 4], "Later stages retain prefix transforms and the Python API."),
    ("scb-file-query-tool", 1, "M08", "fb06d1d5f5e2b423248608fa1f0ab240ed06e0b3049ac53a6b706447e9f09460"):
        ([2, 3, 4, 5], "Additive stages preserve CSV input, projected result and raw/file SQL invocation."),
    ("scb-file-query-tool", 2, "M08", "9e7eba729d0e6a0e9ffce30d2316485aa976330f59c1ebc56094cdbdbabbe145"):
        ([3, 4, 5], "Additive stages preserve the named CSV/gzip TSV inputs and ordered SQL output."),
    ("scb-file-query-tool", 4, "M09", "bb25f81dfe94e0fce8c19daf0cdcb7a1255bccf12e60be2aba1015aa4ded7a91"):
        ([5], "Checkpoint 5 retains the window SUM, partition and ordered query interface."),
}

# Additional, script-specific reviews of additive public interfaces.
# Stage six of Execution Server requires an environment, so the earlier
# clients cannot be carried verbatim there.
NEXT_CONTROL_CARRY = {
    ("scb-execution-server", 1, "run_io", "9c93a042ea99ae6aa5301d2a2eb6d1ba117b9075d4a06e9eafa91ffb61d72051"):
        ([2, 3, 4, 5], "Legacy string execution and isolated ephemeral directories remain available."),
    ("scb-execution-server", 1, "timeout_stats", "35511c3fc0791ea3dee00276da42c82051a1890e6b6dbb7feb98da67dce1e2d0"):
        ([2, 3], "Initial exact stats schema and timeout handling are unchanged before chain statistics."),
    ("scb-execution-server", 1, "invalid_requests", "3508a3ce76f12a967c1fa627ac273b36dff08d0b956f985935d5f705a479801c"):
        ([2], "Initial stats and raw-text input validation remain unchanged before structured values."),
    ("scb-execution-server", 2, "tracked_failure", "c413cf26872383fb6452fdbfff10fad6781ae537f4f477dff42fd50d95a8e6c0"):
        ([3, 4, 5], "String execution retains the final tracked files after failure."),
    ("scb-execution-server", 2, "tracked_timeout", "023b4bb337631468569dac7d496fc97992e8f994d593377628a0f1f454b5e156"):
        ([3, 4, 5], "Single commands still report timeout and preserve tracked artifacts."),
    ("scb-execution-server", 2, "track_optional", "a073d4d39da19c75784b33268d5c6ae422c138b90acbd369aa3cb038a2ce22cf"):
        ([3], "Optional tracking and the exact initial stats schema are unchanged at stage three."),
    ("scb-execution-server", 3, "w1", "a8e8b6ad6e042e37f91efb5d4cf9c52cdd6b1ee872e580be8577b5a73a581579"):
        ([4, 5], "Row/column tabular encoding and tracked output remain available."),
    ("scb-execution-server", 3, "w2", "1afd35530533b69ac984a939d73bf20a5aa1a8dccfd383601ac54caf7409588b"):
        ([4, 5], "Compressed formats and homogeneous JSONL, including omitted tracking, remain supported."),
    ("scb-execution-server", 4, "required_after_failure", "b0ae6321f8b85fc3b8f889789975654c1cb7629850f71e88f0ff2fb065820e49"):
        ([5], "Required cleanup after failure and command counts remain public."),
    ("scb-execution-server", 4, "continue_and_structured", "a786875781434eb7356d8f61bcb32c107acd8627115714a72fbd91649c885363"):
        ([5], "Separate chain and string requests preserve their behavior with caching."),
    ("scb-execution-server", 4, "timeout_chain", "552561c448617a6735e8caeca7354fbc71f11feaad54974235e16b17eec9ede8"):
        ([5], "Chain timeout and cleanup remain public."),
    ("scb-mvvault", 1, "init_preserve", "a535a86a5368ee3993f212cdb37b7b68c7aae70e8f273d1dcfd2b2ca6b12c62f"):
        ([2, 3, 4, 5, 6], "Initial v3 catalog creation and preservation on a second init remain public."),
    ("scb-mvvault", 1, "invalid_source_atomic", "e423eef7227578ec5cf5c1dd084c5b45a5f19cdf557abeb914d751aa6260d786"):
        ([2, 3, 4, 5, 6], "Required metadata fields and atomicity are retained; the fixture supports downloads."),
    ("scb-mvvault", 2, "v1_migration", "0bbb0e2e54d6a5c6c6337069ead61d671dc562588f527ab9a8958ac297306660"):
        ([3, 4, 5, 6], "Legacy migration and repeated no-op migration remain public."),
    ("scb-mvvault", 2, "legacy_sync", "09aeb07d66793a22276ed4f8e156e8a554dd3aa4f8b2125820e4108584cc2695"):
        ([3, 4, 5, 6], "Automatic migration, backup, metadata update and recovery are retained."),
    ("scb-mvvault", 3, "legacy-digest", "b4b861eaab2686c243a0058cdb4c29d587c1ee4888c72cfc44eded941c109e57"):
        ([4, 5, 6], "Read-only digest, numeric title order and change classification remain public."),
    ("scb-mvvault", 3, "legacy-sync", "e870cf8ad69834cf342e0de46ec5cde2fb20a32bfb7737e2ab18bd911bf03224"):
        ([4, 5, 6], "Metadata-only sync and backup preservation remain public."),
    ("scb-mvvault", 3, "selective-download", "5d526946de4c00fcf06a1f1e80826e00f9930bd7f512b11a7628f51440aa7cbb"):
        ([4, 5, 6], "Download flags, limits, bytes, requests and catalog preservation remain public."),
    ("scb-mvvault", 4, "legacy-digest", "ad4e45e1b1e9d49bff71d87f7367f62ec5006a1c1fd3d18ff17934f2ee0c13e7"):
        ([5, 6], "Version-aware title/change links and read-only digest remain public."),
    ("scb-mvvault", 4, "viewer-routes", "31bc198408dcf46c93ec71ea9bf8e1ada9ebf22154cdb1bf4b07c3d3e3d469d3"):
        ([5, 6], "Category links, redirects and read-only GET remain public with the added detail route."),
    ("scb-mvvault", 4, "sync-migrated-links", "63b463843035877b71b5c5eebe181f51f3f134b255b3e5808757c6cfa629fdc3"):
        ([5, 6], "Metadata-only migration and summary links remain public."),
    ("scb-mvvault", 5, "legacy_detail", "09668df9547339077da6874eaf07db1b91719ae8f2f33a33156a1bb58ff3c485"):
        ([6], "Read-only legacy detail remains public."),
    ("scb-mvvault", 5, "static_scope", "b4be6597bc72cc744278034869619619ee79e323377d7331504f5f461d3b65ea"):
        ([6], "Static asset lookup and its local directory boundary remain public."),
    ("scb-mvvault", 5, "legacy_sync", "8e45186486159d579489a29ce17d6ac2226e0fe6dcacd3cae8a5b52e1e4"):
        ([6], "Legacy metadata-only sync, backup and summary links remain public."),
    ("scb-mvvault", 1, "M12", "f36b8a1ef79456c91c4e875f67a967ad593611471c8490ff33281de8328ba0a1"):
        ([2, 3, 4, 5, 6], "V3 metadata sync retains ordering by date and ID without requiring a specific download output."),
    ("scb-mvvault", 2, "M08", "00c5d213c9ee721769d5c2b827524a645c7bb3eaeb967ff203214682c809e2c5"):
        ([3, 4, 5], "Legacy epoch conversion and tracked-field histories remain part of migration."),
    ("scb-mvvault", 2, "M09", "9889df1749916e012a502507bb0749aba4701207e08838338bb3ddd8fbb3cc4d"):
        ([3, 4, 5, 6], "Migration still preserves the number and IDs of version one entries."),
    ("scb-mvvault", 3, "M08", "04626db7cd0f69d40b3b13600c54520b00a5b799366b6849540a52a0b3258c3c"):
        ([4, 5, 6], "Numeric v1 digest history ordering, title and changed field remain visible."),
    ("scb-mvvault", 3, "M12", "5f807ee5c51cd94ef5f9ad953cfb57ed378dc327a87a5fa57dabab4d874f8390"):
        ([4, 5, 6], "V2 digest remains read-only and agrees with migrated digest title and source."),
    ("scb-mvvault", 4, "M12", "7f82de262bb71503a4454234dee63fd7dca50e3810713d44817e44232ceabd52"):
        ([5, 6], "Direct and migrated digest consistency remains public, subject to reference screening."),
    ("scb-mvvault", 5, "M09", "f2547ddb931cf2ea5003c8ec07a531753c71183c4c4bb8dd4579e1a4e4ba250a"):
        ([6], "Legacy migration still preserves entry count and IDs."),
    ("scb-mvvault", 5, "M12", "053ac88e7e2635f9d4a1b8aa97c40355b75b918c9349d6132a9ab9a6e2f75682"):
        ([6], "Version-aware digest viewer links continue to distinguish legacy and migrated catalogs."),
    ("scb-dynamic-buffer", 1, "tsv_determinism", "ad0bacbfaf873a86889e8fe9b266d8c1e94e4e09d4790df75463862d8c801852"):
        ([2, 3, 4], "TSV, Python callable, generation layout and deterministic per-row transformations remain public."),
    ("scb-dynamic-buffer", 1, "cache_resume", "9b71eb7bf945d9cae5245783996e089b4ecff78e97aaaa0b9d1439a6ab011c9c"):
        ([2, 3, 4], "JSON Python cache isolation, interruption and replay retain their public semantics."),
    ("scb-dynamic-buffer", 2, "last_in_run", "bc92c9e684bfcd1200286a357ca487eebdead4a3b6a8b4fb712ff6da1faa60c4"):
        ([3, 4], "Neighbor-aware filtering and the Python JSON interface remain available."),
    ("scb-dynamic-buffer", 3, "cpp_prefix_resume", "bc995e57c1deb69cc54c1cecde5d3044b278365d8c584ea81c6eecf1df605615"):
        ([4], "The C++ consumer, cumulative transform and cross-process cache remain public."),
    ("scb-dynamic-buffer", 3, "rust_neighbor_last", "4beb4cee7b6dcd3e10b759d4f52d14ceba1b59b0548050b3cec00db1c9f473b0"):
        ([4], "The Rust iterator, crate layout, cache and neighbor-aware filtering remain public."),
    ("scb-file-query-tool", 1, "w1", "6bf8a02265324df1149f5d2814e6fe6a94a2058d033f3dac5bf07a51de37af4a"):
        ([2, 3, 4, 5], "Grouped filtering, HAVING, ordering and pagination retain both result interfaces."),
    ("scb-file-query-tool", 1, "w2", "773aeebae7ed7fcfdad710d8c167910a50d3e06f92f21830f240d68ec4409ed4"):
        ([2, 3, 4, 5], "FULL JOIN still preserves unmatched rows and duplicate matching pairs."),
    ("scb-file-query-tool", 1, "w3", "f89a13a7cb036d5490e7403ffe91cdd05db5b320a0feeb00c588106a2732d72c"):
        ([2, 3, 4, 5], "Nested dotted names, DISTINCT, LIKE, query files and both output interfaces are retained."),
    ("scb-file-query-tool", 2, "mixed_format_merge", "07f9026fe07bcbaada2bcff9ac918b9a0d66bec4927c5f010a4b274c43352372"):
        ([3, 4, 5], "Multiple supported compressed and uncompressed files sharing a table name still merge."),
    ("scb-file-query-tool", 2, "json_left_join_nulls", "28957ad2d7bc1b25409e802d38c93c686411a5c53f10920b86189f515838421a"):
        ([3, 4, 5], "Nested CSV and column-oriented JSON retain left-join values and null presentation."),
    ("scb-file-query-tool", 2, "schema_mismatch", "ad9062293ab34032b7357676826bc03672dfae2fb3b237ccbc7f86a4458cbd30"):
        ([3, 4, 5], "Merged tables must still reject mismatched schemas."),
    ("scb-file-query-tool", 3, "multiple_shard_join", "24db7b1b6e2b80fe2f4a863a1d9e1f72aba0d56c25f939bdde2c8525802ec222"):
        ([4, 5], "Multiple shard mappings, unmatched shard patterns, JOIN and HAVING remain supported."),
    ("scb-file-query-tool", 4, "window_ranking", "7938323659e305e80c5627dbb27a371af1f8ce29373b57428bac37f4aae22612"):
        ([5], "Partitioned window ranking with ties and null ordering retains its contract."),
    ("scb-file-query-tool", 4, "window_frames", "7a1d8680eb5cf123641b745d790fc7b266d79b9d3d230c70dbd9621eefb9f507"):
        ([5], "RANGE/ROWS frames and window aggregates retain their contract."),
    ("scb-dynamic-buffer", 3, "M08", "49f76be6a414d707c6d4b8341b65075b30ad8e066dfe359b4514815b5beb4722"):
        ([4], "The Python callable consumer, JSONL input, prefix sum and buffer-independent ordering remain public."),
    ("scb-file-query-tool", 1, "M09", "4e37377216259701d399585c111b60d4a176f76f13c6476a899ba2da89859d39"):
        ([2, 3, 4, 5], "Numeric CSV filtering, COUNT(*) and CSV result output are retained."),
    ("scb-file-query-tool", 1, "M12", "46a5c4710ba26272ef5959649317f05c2de4b2d69106abf1fe92dd5bd60b2dac"):
        ([2, 3, 4, 5], "Raw and file SQL, numeric filtering, ordering, pagination and CSV output are retained."),
    ("scb-file-query-tool", 2, "M09", "4dd71a77d1a5d38a93b8f9c0c4e683d1fccb1eb32be89273320c871b6c2c24a5"):
        ([3, 4, 5], "CSV and compressed TSV inputs with the same table name remain supported."),
    ("scb-file-query-tool", 3, "M08", "4b5c2e511f15a5a6eee294b1331f1b938657660116256975fb6fef5672a4e980"):
        ([4, 5], "Sharded input, lexicographic concatenation and LIMIT/OFFSET remain public."),
    ("scb-file-query-tool", 3, "M12", "56327159f4f6a60d7c28f98f05ee140a40b6406f01e0043e080a264a2f1b9ff6"):
        ([4, 5], "Single structured tables and mixed-format shards use the same SELECT and output API."),
    ("scb-file-query-tool", 4, "M08", "7f85070fb6f7b342798009377701e675e1ce06e2a367a7b3453798444ea9975b"):
        ([5], "Implicit and explicit RANGE counts with tied ordering values remain supported."),
    ("scb-file-query-tool", 4, "M12", "c9bfa2b2470dc6261f916fd46cff4bc552c0d8ba92c0c6f8f2ce9ad21c57954d"):
        ([5], "Partitioned RANGE count semantics and the Markdown table response remain supported."),
    ("scb-execution-server", 1, "M08", "ca0999413eaf9340169e67b6ce1bfd132a02829b8c1ab1ffac2ae93cfc13ee80"):
        ([2, 3, 4, 5], "String command execution, supplied plain text files and result fields remain supported."),
    ("scb-execution-server", 1, "M09", "52bb38fd83da27826c4f173c69ee4338e987a0cabd67970538a94a3141fb85e1"):
        ([2, 3, 4, 5], "String commands still use the resource timeout and report the documented exit code."),
    ("scb-execution-server", 4, "M08", "95f09c1fdccaff4d9538b128c077d3fa009886905921d04669e1273790bec35a"):
        ([5], "Structured CSV rows and columns still serialize through the string command API."),
    ("scb-execution-server", 4, "M09", "05c1272dd0df330ff175910d69c5e046c97432cd9945dad9d27a2b4adb82bccb"):
        ([5], "Required cleanup after failure and the executed-commands response remain public."),
}


def method_labels(witness):
    return [f"{index}:{step}:{label}" for index, (step, label) in enumerate(witness.get("reference_checks", []))]


def method_comparison(attempt, label):
    index, step, name = label.split(":", 2)
    comparisons = [entry for entry in attempt.get("observations", []) if entry["kind"] == "comparison"]
    index = int(index)
    if index < len(comparisons):
        item = comparisons[index]
        if item["step"] == int(step) and item["label"] == name:
            return item["matched"]
    return None


def control_carry(task_id, stages, *, next_round=False, third_round=False):
    """Keep every original public check visible until a reviewed disposition."""
    from witness_methods_bank import digest
    active = {}
    result = []
    for stage in stages:
        material = stage["contract"]
        number = material["checkpoint"]
        requirements = material["requirements"]
        current = {}
        for field in ("witnesses", "model_witnesses", "method_witnesses"):
            for witness in stage.get("control", {}).get(field, []):
                if field == "model_witnesses" and not witness["id"].startswith("model-contract-"):
                    continue
                key = fingerprint([field, {k: v for k, v in witness.items() if k != "reference_checks"}])
                current[key] = (field, witness)
        rows = []
        additions = []
        third_additions = []
        for key, (origin, origin_contract, field, witness) in active.items():
            if key in current:
                continue  # The identical current-stage control already executes this scenario.
            policy = CONTROL_CARRY.get((task_id, origin, witness["id"], digest(witness["code"])))
            compatible = (field == "method_witnesses" and policy is not None and number in policy[0]
                          and any(witness["requirement"] in spec for spec in requirements))
            label_ids = method_labels(witness) if field == "method_witnesses" else ["public-result"]
            check = f"control-{origin}-{witness['id']}-{key[:12]}"
            row = {"check": check, "history_id": check, "carried": True, "origin_stage": origin,
                   "origin_contract_sha256": origin_contract, "fingerprint": key, "required_labels": label_ids,
                   "status": "proposed" if compatible else "inconclusive", "kind": "method" if compatible else "none",
                   "reason": policy[1] if compatible else "Earlier obligation needs current public client/input review"}
            if compatible:
                row["witness"] = witness
            if next_round and not compatible and field in {"method_witnesses", "witnesses"}:
                reviewed = NEXT_CONTROL_CARRY.get((task_id, origin, witness["id"], digest(witness["code"])))
                if reviewed and number in reviewed[0] and any(witness["requirement"] in spec for spec in requirements):
                    additions.append({**row, "check": "next-" + check,
                                      "status": "proposed", "kind": "method" if field == "method_witnesses" else "legacy_witness",
                                      "witness": witness,
                                      "supersedes": ["extra", "G2.carry-control", check],
                                      "reason": reviewed[1]})
            if third_round and not compatible and field in {"method_witnesses", "witnesses"}:
                from gate_third_carry import THIRD_CONTROL_CARRY
                reviewed = THIRD_CONTROL_CARRY.get((task_id, origin, witness["id"], digest(witness["code"])))
                if reviewed and number in reviewed[0] and any(witness["requirement"] in spec for spec in requirements):
                    if any(item["supersedes"] == ["extra", "G2.carry-control", check] for item in additions):
                        raise ValueError("Third-round carry duplicates a previously reviewed transition")
                    third_additions.append({**row, "check": "third-" + check,
                                            "status": "proposed", "kind": "method" if field == "method_witnesses"
                                            else "legacy_witness", "witness": witness,
                                            "supersedes": ["extra", "G2.carry-control", check],
                                            "reason": reviewed[1]})
            if (task_id == "scb-execution-server" and number == 6 and policy is not None):
                row.update(status="not_applicable", reason="Checkpoint 6 requires an environment in the execution request; earlier reviewed client omits it.")
            rows.append(row)
        lineage = {}
        for key, (field, witness) in current.items():
            origin, origin_contract, _, _ = active.setdefault(key, (number, fingerprint(material), field, witness))
            check = f"control-{origin}-{witness['id']}-{key[:12]}"
            prefix = {"witnesses": "witness:", "model_witnesses": "model:", "method_witnesses": ""}[field]
            lineage[prefix + witness["id"]] = {"history_id": check, "scenario_fingerprint": key,
                "origin_stage": origin, "origin_contract_sha256": origin_contract,
                "properties": method_labels(witness) if field == "method_witnesses" else ["public-result"]}
        result.append({"rows": rows or [{"check": "G2.carry-control", "status": "not_applicable",
                                         "reason": "No earlier control scenario absent from this stage"}],
                       "lineage": lineage, "additions": additions or [
                           {"check": NEXT_CARRY, "status": "not_applicable",
                            "reason": "No additional reviewed control scenario for this stage"}]})
        if third_round:
            result[-1]["third_additions"] = third_additions or [
                {"check": THIRD_CARRY, "status": "not_applicable",
                 "reason": "No additional reviewed compatible control scenario for this stage"}]
    return result


def migration_digest_input():
    """Complete compact public fixture of the one registered comparison-policy script."""
    older, newer = "999999999", "1000000000"
    catalog = {"version": 1, "source_id": "witness", "entries": [{"id": "item42",
        "published": "2001-09-01T00:00:00", "width": 640, "height": 480,
        "title": {older: "Amber Lantern", newer: "Silver Comet"},
        "description": {older: "A description"}, "views": {older: 12}, "likes": {older: None},
        "preview": {older: "preview42"}}]}
    return {"files": {"direct/catalog.json": catalog, "converted/catalog.json": catalog},
            "operations": [["digest", "direct"], ["migrate", "converted"], ["digest", "converted"]]}
