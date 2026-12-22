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


def propose(task_id, checkpoint, requirements):
    result = {}
    for component, (family, module) in COMPONENTS.items():
        raw = (importlib.import_module(module).propose(checkpoint, requirements) if task_id == family
               else "different task family")
        result[component] = proposal_list(raw, component, requirements)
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


def method_policy(task_id, checkpoint, witness, requirements):
    """Explicit comparison policy for the frozen v1 to v3 digest scenario.

    This is derived from the public migration contract and the scenario's own
    fixture/labels. A different script requires a separate registration.
    """
    import witness_methods_bank as bank
    import witness_methods_execution as execution
    if (task_id, checkpoint, witness["id"]) != ("scb-mvvault", 4, "M12"):
        return None
    script_digest = "7f82de262bb71503a4454234dee63fd7dca50e3810713d44817e44232ceabd52"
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
    policy = {"version": execution.COMPARISON_VERSION, "method": "M12", "code_sha256": script_digest,
              "public_sha256": bank.digest(requirements), "requirement": quote,
              "requirement_stage": next(index for index, item in enumerate(requirements, 1) if quote in item),
              "trace": trace, "timestamps": {"migration": {"type": "iso8601"}}, "strictly_before": []}
    return execution.policy_for(witness, requirements, policy=policy)


def history(planned, observations):
    """Evaluate continuity from per-property receipts, including failed/missing ones."""
    import gate_carry
    chains = {}
    for row in planned:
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
             for row in datasets if row["kind"] == "new" and not row.get("clarifications")]
    clarified = [{"id": row["id"], "clarifications": row["clarifications"]}
                 for row in datasets if row["kind"] == "new" and row.get("clarifications")]
    return {"version": VERSION, "population": [{"id": row["id"], "kind": row["kind"],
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
        result[dataset] = {}
        for group, members in groups.items():
            compositions = {"base": value["base"], "full": value["full"]}
            compositions.update({component: entry["only"] for component, entry in value["components"].items()})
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


def control_carry(task_id, stages):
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
                       "lineage": lineage})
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
