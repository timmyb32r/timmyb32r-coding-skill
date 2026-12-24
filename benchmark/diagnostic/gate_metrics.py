"""Paired, offline attribution of observed public gate signals."""

from collections import Counter, defaultdict
from itertools import combinations

from feedback_report import KNOWN_FAILURES
from gate_attribution import index_relations
from grade_result import is_green
from witness_methods_statistics import _digest, _message


D_FIELDS = ("dataset", "task_id", "checkpoint", "profile", "repeat")
ROW_FIELDS = (*D_FIELDS, "source", "component", "check")
PHASES = {"execution", "semantic", "unknown"}
METRICS = ("observed", "confirmed", "semantic", "deliverable", "false_positive")


def draft_key(row):
    return tuple(row[field] for field in D_FIELDS)


def row_key(row):
    return tuple(row[field] for field in ROW_FIELDS)


def _index(rows, key):
    result = {}
    for row in rows:
        identity = key(row)
        if identity in result:
            raise ValueError(f"Duplicate record: {identity}")
        result[identity] = row
    return result


def effective_rows(selected, registered):
    """Keep earlier receipts for controls, but replace an unadmitted obligation
    in compositions selecting its admitted, independently registered replacement.
    """
    replaced = set()
    for key, row in selected.items():
        if "supersedes" in row and row.get("admitted", True):
            previous = (*key[:len(D_FIELDS)], *row["supersedes"])
            if previous not in registered or registered[previous].get("admitted", True):
                raise ValueError("A replacement must name an unadmitted obligation")
            if previous in selected:
                replaced.add(previous)
    return {key: row for key, row in selected.items() if key not in replaced}


def _group(grade):
    status = grade.get("status")
    if status in KNOWN_FAILURES:
        return "red"
    if status == "tested":
        return "green" if is_green(grade) else "red"
    return "unknown"


def _ratio(count, total):
    return {"count": count, "total": total, "fraction": count / total if total else None}


def describe_hypotheses(planned, observed, grades):
    """Count optional diagnostic observations without adding them to coverage."""
    grade_rows = _index(grades, draft_key)
    planned_groups = defaultdict(list)
    observed_groups = defaultdict(list)
    for row in planned:
        planned_groups[row["dataset"], row["component"]].append(row)
    for row in observed:
        observed_groups[row["dataset"], row["component"]].append(row)
    result = {}
    for key, registered in planned_groups.items():
        actual = observed_groups[key]
        signaled = {draft_key(row) for row in actual if row["observed"]}
        counts = Counter(_group(grade_rows.get(draft, {}).get("grade") or {}) for draft in signaled)
        result[key] = {"planned": len(registered), "observed_rows": len(actual),
                       "executions": sum(row["executions"] for row in actual),
                       "signals": {name: counts[name] for name in ("red", "green", "unknown")}}
    return result


def _ordered(keys):
    return [list(key) for key in sorted(keys)]


def evidence_id(public, phase, contract_fingerprint=None):
    """Identify a public fact without attaching method, profile or grade."""
    fact = {"phase": phase, "public": public}
    if contract_fingerprint is not None:
        fact["contract_fingerprint"] = contract_fingerprint
    return _digest(fact)


def _feedback(candidates):
    """Select stable public examples with the registered shared budget."""
    ordered = []
    for method, signal in candidates:
        message = _message({**signal["public"], "class": signal["phase"]}, False)
        ordered.append((signal["phase"] != "semantic", signal["public"].get("step", 0),
                        method, _digest(message), message, signal["id"]))
    messages, chosen, omissions = [], [], []
    seen, methods = set(), set()
    for _, _, method, identity, message, signal_id in sorted(ordered):
        if identity in seen:
            reason = "duplicate"
        elif method in methods:
            reason = "method_already_selected"
        elif len(messages) == 3:
            reason = "example_limit"
        elif len("\n\n".join((*messages, message))) > 4000:
            reason = "length_limit"
        else:
            reason = None
            messages.append(message)
            methods.add(method)
            chosen.append(signal_id)
        seen.add(identity)
        if reason:
            omissions.append({"id": signal_id, "method": method, "reason": reason})
    return {"selected": chosen, "omissions": omissions}


def _property_counts(plan, data):
    """Count registered comparisons, including ones never reached."""
    properties = defaultdict(set)
    for key, row in plan.items():
        if not row["applicable"]:
            continue
        statuses = data.get(key, {}).get("properties", {})
        for property_id in set(row.get("properties", ())) | set(statuses):
            status = statuses.get(property_id, "missing")
            properties[status].add((*key, property_id))
    return {
        "missing": len(properties["missing"]),
        "reached": len(properties["reached"] | properties["compared"]),
        "compared": len(properties["compared"]),
        "missing_properties": _ordered(properties["missing"]),
        "reached_properties": _ordered(properties["reached"] | properties["compared"]),
        "compared_properties": _ordered(properties["compared"]),
    }


def _execution_cost(observations, data):
    executions = {}
    for row in observations:
        key = tuple(row.get("shared_execution", row_key(row)))
        owner = data.get(key)
        if (owner is None or draft_key(owner) != draft_key(row)
                or owner.get("contract_fingerprint") != row.get("contract_fingerprint")):
            raise ValueError("Invalid shared execution receipt")
        executions[key] = owner
    return (sum(row.get("seconds", 0) for row in executions.values()),
            sum(row.get("executions", 0) for row in executions.values()))


def _prepared_public_result(row, replacements):
    """Keep the original receipts and resolve only specifically bound command gaps."""
    if row["component"] != "public" or row["source"] != "base" or not row.get("uncertain"):
        return row
    if not replacements or not row.get("attempts"):
        return row
    unknown = {"timeout", "inconclusive", "unrunnable"}
    resolved = False
    statuses = []
    for attempt in row["attempts"]:
        public = attempt["public"]
        statuses.extend(public.get(field, {}).get("status") for field in ("syntax", "import"))
        statuses.extend(check["status"] for field in ("static", "build") for check in public.get(field, []))
        for command in public.get("commands", []):
            key = (tuple(command["argv"]), command["origin"], command["expect"])
            if command["status"] in {"unrunnable", "inconclusive"} and key in replacements:
                resolved = True
            else:
                statuses.append(command["status"])
    if not resolved:
        return row
    status = "caught" if row["observed"] else next(
        (state for state in ("timeout", "inconclusive", "unrunnable") if state in statuses), "ok")
    return {**row, "status": status, "uncertain": bool(unknown.intersection(statuses))}


def _coverage(plan, data, groups, verdicts, attribution=None, *, include_unadmitted=False):
    applicable = {key[:len(D_FIELDS)] for key, row in plan.items() if row["applicable"]}
    refused = {key for key, row in plan.items() if row["applicable"] and not row.get("admitted", True)}
    selected_plan = plan
    if not include_unadmitted:
        plan = {key: row for key, row in plan.items() if key not in refused}
    observations = [data[key] for key, row in plan.items() if row["applicable"] and key in data]
    prepared = defaultdict(set)
    for row in observations:
        binding = plan[row_key(row)].get("command_binding")
        if binding != row.get("command_binding"):
            raise ValueError("Prepared command observation differs from its registration")
        compared = row["status"] == "ok" or (
            row["status"] == "caught" and any(signal["stable"] and signal["phase"] == "semantic"
                                               for signal in row["signals"]))
        if (row["component"] in {"K2.baseline", "L1.commands", "M0.commands"} and row.get("admitted", True) and binding
                and compared and not row.get("uncertain") and row.get("properties")
                and all(state == "compared" for state in row["properties"].values())):
            prepared[draft_key(row)].add((tuple(binding["argv"]), binding["origin"], binding["expect"]))
    if prepared:
        observations = [_prepared_public_result(row, prepared.get(draft_key(row), set())) for row in observations]
    missing = {key for key, row in plan.items() if row["applicable"] and key not in data}
    found = {metric: set() for metric in METRICS}
    evidence, candidates, causes = {}, defaultdict(list), defaultdict(set)
    uncertain = set()
    relations = defaultdict(set)
    if attribution is not None:
        found.update(attributed=set(), false_blocking=set())
    for row in observations:
        draft = draft_key(row)
        if row["observed"]:
            found["observed"].add(draft)
        if (row.get("uncertain") or row["status"] in {"timeout", "unstable", "inconclusive", "unrunnable",
                                                     "infrastructure_error", "not_run"}
                or any(not signal["stable"] for signal in row["signals"])):
            uncertain.add(draft)
        for signal in row["signals"]:
            identity = signal["id"]
            verdict = verdicts.get(identity, {})
            state = verdict.get("verdict", "missing")
            phase = signal["phase"] if attribution is not None else verdict.get("phase", "unknown")
            evidence[identity] = state
            if state == "false_positive":
                found["false_positive"].add(draft)
                if attribution is not None and row["observed"] and signal["stable"]:
                    found["false_blocking"].add(draft)
            if state == "confirmed" and signal["stable"]:
                found["confirmed"].add(draft)
                causes[draft].add(identity)
                if phase == "semantic":
                    found["semantic"].add(draft)
                    if attribution is not None and draft in groups["red"]:
                        relation = attribution.get((draft, identity), "missing")
                        relations[relation].add((*draft, identity))
                        if relation == "matched":
                            found["attributed"].add(draft)
            if signal["stable"] and signal["public"]:
                candidates[draft].append((row["component"], signal))
    delivery = []
    for draft, signals in sorted(candidates.items()):
        details = _feedback(signals)
        delivery.append({"draft": list(draft), **details})
        if any(verdicts.get(identity, {}).get("verdict") == "confirmed"
               and verdicts[identity].get("phase") == "semantic" for identity in details["selected"]):
            found["deliverable"].add(draft)
    counts = Counter(evidence.values())
    unresolved = {identity for identity, state in evidence.items() if state in {"missing", "inconclusive"}}
    incomplete = {draft_key(row) for row in observations if row["observed"] and not row["signals"]}

    def counts_by_group(selected_groups):
        return {
            group: {
                metric: {**_ratio(len(drafts & keys), len(keys)), "drafts": _ordered(drafts & keys),
                         "applicable": _ratio(len(drafts & keys & applicable), len(keys & applicable))}
                for metric, drafts in found.items()
            }
            for group, keys in selected_groups.items()
        }

    by_group = counts_by_group(groups)
    all_drafts = set().union(*groups.values())
    strata = {}
    for field in ("task_id", "profile"):
        offset = D_FIELDS.index(field)
        strata[field] = {
            value: counts_by_group({group: {d for d in keys if d[offset] == value}
                                    for group, keys in groups.items()})
            for value in sorted({draft[offset] for draft in all_drafts})
        }
    result = {
        "groups": by_group, "strata": strata, "applicable": _ordered(applicable),
        "missing": _ordered(missing), "unresolved": sorted(unresolved),
        "incomplete_evidence": _ordered(incomplete), "uncertain": _ordered(uncertain),
        "precision": _ratio(counts["confirmed"], counts["confirmed"] + counts["false_positive"]),
        "verdicts": dict(sorted(counts.items())),
        "complete": not (missing or unresolved or incomplete or uncertain or set(groups["unknown"])),
        "delivery": delivery,
        "confirmed_causes": [{"draft": list(draft), "ids": sorted(ids)} for draft, ids in sorted(causes.items())],
        "seconds_sum": sum(row.get("seconds", 0) for row in observations),
        "executions": sum(row.get("executions", 0) for row in observations),
    }
    if attribution is not None:
        chain_fields = ("dataset", "task_id", "profile", "repeat")
        def chain(draft):
            return tuple(draft[D_FIELDS.index(field)] for field in chain_fields)

        strata["chain"] = [
            {"chain": list(value), "groups": counts_by_group({
                group: {draft for draft in keys if chain(draft) == value}
                for group, keys in groups.items()})}
            for value in sorted({chain(draft) for draft in all_drafts})
        ]
        result.update(
            property_counts=_property_counts(selected_plan, {key: row for key, row in data.items() if key in plan}),
            not_admitted=_ordered(refused),
            attribution={name: _ordered(relations[name]) for name in
                         ("matched", "different_cause", "insufficient_data", "missing")},
        )
        result["complete"] &= not (refused or relations["missing"] or relations["insufficient_data"])
        measured_properties = _property_counts(plan, data)
        result["complete"] &= measured_properties["compared"] == (
            measured_properties["missing"] + measured_properties["reached"])
        result["seconds_sum"], result["executions"] = _execution_cost(observations, data)
    return result


def _delta(before, after):
    groups = {}
    for group, metrics in before["groups"].items():
        groups[group] = {}
        for metric, previous in metrics.items():
            earlier = {tuple(key) for key in previous["drafts"]}
            later = {tuple(key) for key in after["groups"][group][metric]["drafts"]}
            gained, lost = later - earlier, earlier - later
            difference = len(gained) - len(lost)
            groups[group][metric] = {
                "gained": _ordered(gained), "lost": _ordered(lost),
                "gained_count": len(gained), "lost_count": len(lost), "delta": difference,
                "percentage_points": 100 * difference / previous["total"] if previous["total"] else None,
            }
    return {"groups": groups, "complete": before["complete"] and after["complete"]}


def contribution_counts(dataset):
    """Count signalled drafts per component. Extra deltas use the same frozen matrix."""
    counts = {}
    for kind in ("base_components", "components"):
        for name, component in dataset[kind].items():
            isolated = component if kind == "base_components" else component["isolated"]
            item = {"observed": {group: isolated["groups"][group]["observed"]["count"]
                                 for group in ("red", "green")}}
            if kind == "components":
                item["status"] = component["status"]
                for comparison in ("standalone", "marginal"):
                    groups = component[comparison]["groups"]
                    item[comparison] = {group: groups[group]["observed"]["delta"]
                                        for group in ("red", "green")}
            counts[name] = item
    return counts


def comparisons_complete(report):
    """All registered controls and portfolio comparisons must be complete."""
    earlier = report.get("earlier_comparison")
    intermediate = report.get("intermediate_comparison")
    preparation = report.get("preparation_comparison")
    if "sixth_comparison" in report:
        for name in ("next_comparison", "fifth_comparison", "sixth_comparison", "seventh_comparison"):
            comparison = report.get(name, {})
            for key in ("components", "preparation_components"):
                if any(not entry["standalone"]["complete"] or not entry["marginal"]["complete"]
                       for entry in comparison.get(key, {}).values()):
                    return False
    return (report["delta"]["complete"]
            and report.get("seventh_comparison", {}).get("delta", {"complete": True})["complete"]
            and report.get("seventh_comparison", {}).get("preparation_delta", {"complete": True})["complete"]
            and report.get("sixth_comparison", {}).get("delta", {"complete": True})["complete"]
            and report.get("sixth_comparison", {}).get("preparation_delta", {"complete": True})["complete"]
            and report.get("fifth_comparison", {}).get("delta", {"complete": True})["complete"]
            and report.get("fifth_comparison", {}).get("preparation_delta", {"complete": True})["complete"]
            and report.get("next_comparison", {}).get("delta", {"complete": True})["complete"]
            and (earlier is None or
                 (earlier["delta"]["complete"] and earlier["preceding_delta"]["complete"]))
            and (intermediate is None or
                 (intermediate["delta"]["complete"] and intermediate["preceding_delta"]["complete"]))
            and (preparation is None or preparation["delta"]["complete"]))


def _validate_contracts(plan, data, verdicts):
    contracts = {}
    facts = {}
    for key, row in plan.items():
        fingerprint = row.get("contract_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            raise ValueError("Missing contract fingerprint in registered row")
        stage = key[:3]
        if contracts.setdefault(stage, fingerprint) != fingerprint:
            raise ValueError("Conflicting public contracts for one stage")
        for field in ("admitted", "carried"):
            if field in row and type(row[field]) is not bool:
                raise ValueError(f"Invalid {field} flag")
        if row.get("switch_group", row["component"]) in (None, ""):
            raise ValueError("Missing switch group")
    for key, row in data.items():
        fingerprint = plan[key]["contract_fingerprint"]
        if row.get("contract_fingerprint") != fingerprint:
            raise ValueError("Observation contract fingerprint mismatch")
        if not isinstance(row.get("properties", {}), dict) or any(
                value not in {"missing", "reached", "compared"} for value in row.get("properties", {}).values()):
            raise ValueError("Invalid property status")
        for signal in row["signals"]:
            identity = signal["id"]
            if (signal.get("contract_fingerprint") != fingerprint
                    or identity != evidence_id(signal["public"], signal["phase"], fingerprint)):
                raise ValueError("Evidence contract fingerprint mismatch")
            facts[identity] = (fingerprint, signal["phase"])
    for identity, verdict in verdicts.items():
        fingerprint = verdict.get("contract_fingerprint")
        if not fingerprint or (identity in facts and fingerprint != facts[identity][0]):
            raise ValueError("Blind verdict contract fingerprint mismatch")
        if identity in facts and verdict["phase"] != facts[identity][1]:
            raise ValueError("Blind verdict phase mismatch")


def _gained_overlaps(components, metrics):
    overlaps = {}
    for metric in metrics:
        gains = {name: {tuple(draft) for draft in result["standalone"]["groups"]["red"][metric]["gained"]}
                 for name, result in components.items()}
        overlaps[metric] = [
            {"components": [first, second], "additional_drafts": _ordered(gains[first] & gains[second])}
            for first, second in combinations(sorted(gains), 2)
        ]
    return overlaps


def summarize_controls(planned, observations, grades, verdicts, **options):
    """Keep exploratory hypotheses outside the gate in both reports."""
    controls = [row for row in planned if row["source"] != "hypothesis"]
    measured = [row for row in observations if row["source"] != "hypothesis"]
    return summarize(controls, measured, grades, verdicts, **options)


def summarize(planned, observations, grades, verdicts, *, attribution=None, additions=(),
              earlier_additions=(), intermediate_additions=(), shared_preparation=(),
              fifth_additions=(), fifth_preparation=(), sixth_additions=(), sixth_preparation=(),
              seventh_additions=(), seventh_preparation=()):
    """Summarize JSON-ready records with the same D population in every composition.

    Plan rows use ROW_FIELDS and applicable (bool); observation rows use the
    same fields, status, observed (bool), seconds, executions, and signals.
    Each signal uses id, phase, stable, public (witness-style public fields).
    Grades use D_FIELDS and grade (official receipt, or None). Verdicts map
    signal IDs to {verdict, phase}. The input never contains generated repairs.

    The contract-bound schema additionally requires `contract_fingerprint`
    on all plan/observation rows, signals and verdicts. Plan rows can register
    `carried`, `admitted`, `switch_group` and `properties` (required label IDs).
    Observations can contain `properties` mapping label IDs to comparison
    status. `attribution` is a sequence of evaluator-only judgements with
    D_FIELDS, id and relation, independent from the blind verdicts.
    If additions are registered, also compare against the complete preceding
    gate with only those additions disabled. The seventh-round overlaps
    compare red gains against the prepared baseline B.
    """
    plan = _index(planned, row_key)
    data = _index(observations, row_key)
    grade_rows = _index(grades, draft_key)
    drafts = {key[:len(D_FIELDS)] for key in plan}
    if set(data) - set(plan) or set(grade_rows) - drafts:
        raise ValueError("Unexpected record outside registered plan")
    for key, row in plan.items():
        if key[-3] not in {"base", "extra"} or type(row["applicable"]) is not bool:
            raise ValueError("Invalid source or applicability")
    for key, row in data.items():
        if not plan[key]["applicable"] and row["observed"]:
            raise ValueError("Signal on inapplicable input")
        for signal in row["signals"]:
            if signal["phase"] not in PHASES or type(signal["stable"]) is not bool:
                raise ValueError("Invalid signal")
    for verdict in verdicts.values():
        if verdict["verdict"] not in {"confirmed", "false_positive", "inconclusive"} or verdict["phase"] not in PHASES:
            raise ValueError("Invalid blind verdict")
    contract_bound = attribution is not None or any(
        "contract_fingerprint" in row for row in (*plan.values(), *data.values(), *verdicts.values()))
    if contract_bound:
        _validate_contracts(plan, data, verdicts)
        observed_facts = {(draft_key(row), signal["id"]) for row in data.values() for signal in row["signals"]}
        attribution = index_relations(attribution or (), observed_facts, D_FIELDS)
    datasets = {}
    for dataset in sorted({key[0] for key in drafts}):
        registered = {key: row for key, row in plan.items() if key[0] == dataset}
        groups = {name: set() for name in ("red", "green", "unknown")}
        for draft in drafts:
            if draft[0] == dataset:
                groups[_group(grade_rows.get(draft, {}).get("grade") or {})].add(draft)
        switches = {key: row.get("switch_group", key[-2]) if contract_bound else key[-2]
                    for key, row in registered.items()}
        extras = {switches[key] for key in registered if key[-3] == "extra"}
        cache = {}

        def composition(enabled, *, include_carried=True, include_unadmitted=False):
            identity = (frozenset(enabled), include_carried, include_unadmitted)
            if identity not in cache:
                selected = {key: row for key, row in registered.items()
                            if (key[-3] == "base" or switches[key] in enabled)
                            and (include_carried or not row.get("carried", False))}
                selected = effective_rows(selected, registered)
                cache[identity] = _coverage(selected, data, groups, verdicts, attribution,
                                            include_unadmitted=include_unadmitted)
            return cache[identity]

        base, full = composition(set()), composition(extras)
        components = {}
        for component in sorted(extras):
            only, without = composition({component}), composition(extras - {component})
            selected = {key: row for key, row in registered.items()
                        if key[-3] == "extra" and switches[key] == component}
            isolated = _coverage(selected, data, groups, verdicts, attribution)
            eligible = {key[:len(D_FIELDS)] for key, row in selected.items() if row["applicable"]}
            executed = any(key in data and data[key]["status"] != "not_run"
                           for key, row in selected.items() if row["applicable"] and row.get("admitted", True))
            components[component] = {
                "applicable": _ordered(eligible),
                "status": "N/A" if not eligible else ("measured" if executed else "not measured"),
                "only": only, "without": without,
                "isolated": isolated,
                "overlap_with_base": {
                    group: {
                        metric: _ordered({tuple(d) for d in isolated["groups"][group][metric]["drafts"]}
                                         & {tuple(d) for d in base["groups"][group][metric]["drafts"]})
                        for metric in ("observed", "confirmed", "semantic")
                    }
                    for group in groups
                },
                "standalone": _delta(base, only), "marginal": _delta(without, full),
            }
            if contract_bound:
                components[component]["members"] = sorted({key[-2] for key in selected})
                if eligible and all(not row.get("admitted", True) for row in selected.values() if row["applicable"]):
                    components[component]["status"] = "not admitted"
        overlap_metrics = ("observed", "confirmed", "semantic", "attributed") if contract_bound else (
            "observed", "confirmed", "semantic")
        overlaps = {}
        for metric in overlap_metrics:
            found = {}
            new = {}
            for component, result in components.items():
                found[component] = {tuple(key) for key in result["isolated"]["groups"]["red"][metric]["drafts"]}
                new[component] = {tuple(key) for key in result["standalone"]["groups"]["red"][metric]["gained"]}
            overlaps[metric] = [
                {"components": [a, b], "drafts": _ordered(found[a] & found[b]),
                 "additional_drafts": _ordered(new[a] & new[b])}
                for a, b in combinations(sorted(new), 2)
            ]
            if contract_bound:
                memberships = defaultdict(list)
                for component, keys in new.items():
                    for key in keys:
                        memberships[key].append(component)
                overlaps[metric + "_membership"] = [
                    {"draft": list(key), "components": sorted(owners)}
                    for key, owners in sorted(memberships.items())
                ]
        base_components = {}
        for component in sorted({key[-2] for key in registered if key[-3] == "base"}):
            selected = {key: row for key, row in registered.items()
                        if key[-3] == "base" and key[-2] == component}
            base_components[component] = _coverage(selected, data, groups, verdicts, attribution)
        datasets[dataset] = {"base": base, "full": full, "delta": _delta(base, full),
                             "components": components, "base_components": base_components, "overlaps": overlaps}
        if additions:
            previous_enabled = extras
            if seventh_additions:
                seventh = extras.intersection(seventh_additions)
                seventh_prepared = extras.intersection(seventh_preparation)
                previous_enabled = extras - seventh - seventh_prepared
                previous_full = composition(previous_enabled)
                prepared = previous_enabled | seventh_prepared
                prepared_full = composition(prepared)
                seventh_components = {
                    name: {"standalone": _delta(prepared_full, composition(prepared | {name})),
                           "marginal": _delta(composition(extras - {name}), full),
                           "status": components[name]["status"] if name in components else "N/A"}
                    for name in sorted(set(seventh_additions))}
                datasets[dataset]["seventh_comparison"] = {
                    "preceding": previous_full, "baseline": prepared_full,
                    "preparation_delta": _delta(previous_full, prepared_full),
                    "preparation_components": {
                        name: {"standalone": _delta(previous_full, composition(previous_enabled | {name})),
                               "marginal": _delta(composition(prepared - {name}), prepared_full),
                               "status": components[name]["status"] if name in components else "N/A"}
                        for name in sorted(set(seventh_preparation))},
                    "delta": _delta(prepared_full, full),
                    "components": seventh_components,
                    "overlaps": _gained_overlaps(seventh_components, overlap_metrics)}
            if sixth_additions:
                sixth_enabled = previous_enabled
                sixth = extras.intersection(sixth_additions)
                preparation_sixth = extras.intersection(sixth_preparation)
                previous_enabled = sixth_enabled - sixth - preparation_sixth
                previous_full = composition(previous_enabled)
                prepared = previous_enabled | preparation_sixth
                prepared_full = composition(prepared)
                datasets[dataset]["sixth_comparison"] = {
                    "preceding": previous_full, "baseline": prepared_full,
                    "preparation_delta": _delta(previous_full, prepared_full),
                    "preparation_components": {
                        name: {"standalone": _delta(previous_full, composition(previous_enabled | {name})),
                               "marginal": _delta(composition(prepared - {name}), prepared_full),
                               "status": components[name]["status"] if name in components else "N/A"}
                        for name in sorted(set(sixth_preparation))},
                    "delta": _delta(prepared_full, composition(sixth_enabled)),
                    "components": {
                        name: {"standalone": _delta(prepared_full, composition(prepared | {name})),
                               "marginal": _delta(composition(sixth_enabled - {name}), composition(sixth_enabled)),
                               "status": components[name]["status"] if name in components else "N/A"}
                        for name in sorted(set(sixth_additions))}}
            fifth = extras.intersection(fifth_additions)
            preparation_fifth = extras.intersection(fifth_preparation)
            preceding = previous_enabled - fifth - preparation_fifth
            preceding_full = composition(preceding)
            if fifth_additions:
                prepared = preceding | preparation_fifth
                prepared_full = composition(prepared)
                datasets[dataset]["fifth_comparison"] = {
                    "baseline": prepared_full,
                    "preceding": preceding_full,
                    "preparation_delta": _delta(preceding_full, prepared_full),
                    "preparation_components": {
                        name: {"standalone": _delta(preceding_full, composition(preceding | {name})),
                               "marginal": _delta(composition(prepared - {name}), prepared_full),
                               "status": components[name]["status"] if name in components else "N/A"}
                        for name in sorted(set(fifth_preparation))
                    },
                    "delta": _delta(prepared_full, composition(previous_enabled)),
                    "components": {
                        name: {"standalone": _delta(prepared_full, composition(prepared | {name})),
                               "marginal": _delta(composition(previous_enabled - {name}), composition(previous_enabled)),
                               "status": components[name]["status"] if name in components else "N/A"}
                        for name in sorted(set(fifth_additions))
                    },
                }
            added = preceding.intersection(additions)
            previous = preceding - added
            previous_full = composition(previous)
            datasets[dataset]["next_comparison"] = {
                "baseline": previous_full,
                "delta": _delta(previous_full, preceding_full),
                "components": {
                    name: {"standalone": _delta(previous_full, composition(previous | {name})),
                           "marginal": _delta(composition(preceding - {name}), preceding_full),
                           "status": components[name]["status"] if name in components else "N/A"}
                    for name in sorted(set(additions))
                },
            }
            if earlier_additions:
                earlier = extras.intersection(earlier_additions)
                preparation = extras.intersection(shared_preparation)
                initial = previous - earlier - preparation
                initial_full = composition(initial)
                datasets[dataset]["earlier_comparison"] = {
                    "baseline": initial_full,
                    "preceding": previous_full,
                    "preceding_delta": _delta(initial_full, previous_full),
                    "delta": _delta(initial_full, preceding_full),
                }
                if intermediate_additions:
                    raw_previous = composition(previous - preparation)
                    intermediate = composition(previous - preparation - extras.intersection(intermediate_additions))
                    datasets[dataset]["intermediate_comparison"] = {
                        "baseline": intermediate,
                        "initial_delta": _delta(initial_full, intermediate),
                        "preceding_delta": _delta(intermediate, raw_previous),
                        "delta": _delta(intermediate, preceding_full),
                    }
                    if shared_preparation:
                        datasets[dataset]["preparation_comparison"] = {
                            "baseline": raw_previous, "prepared": previous_full,
                            "delta": _delta(raw_previous, previous_full),
                            "marginal": _delta(composition(preceding - preparation), preceding_full),
                        }
        if contract_bound:
            def causes(coverage):
                return {(tuple(row["draft"]), identity) for row in coverage["confirmed_causes"]
                        for identity in row["ids"]}

            base_causes = causes(base)
            component_causes = {component: causes(result["isolated"])
                                for component, result in components.items()}
            def ordered_causes(keys):
                return [{"draft": list(draft), "id": identity} for draft, identity in sorted(keys)]

            overlaps["confirmed_causes"] = [
                {"components": [a, b], "causes": ordered_causes(component_causes[a] & component_causes[b])}
                for a, b in combinations(sorted(component_causes), 2)
            ]
            for component, result in components.items():
                result["overlap_with_base"]["confirmed_causes"] = ordered_causes(
                    base_causes & component_causes[component])
            current_base = composition(set(), include_carried=False)
            current_full = composition(extras, include_carried=False)
            unfiltered = composition(extras, include_unadmitted=True)
            datasets[dataset].update(
                carry={"current_base": current_base, "current_full": current_full,
                       "cumulative_base": base, "cumulative_full": full,
                       "base_delta": _delta(current_base, base), "full_delta": _delta(current_full, full)},
                admission={"unfiltered": unfiltered, "admitted": full, "delta": _delta(unfiltered, full)},
            )
    result = {"datasets": datasets}
    if contract_bound:
        result["status"] = ("complete" if all(comparisons_complete(value) for value in datasets.values())
                            else "BLOCKED")
    return result
