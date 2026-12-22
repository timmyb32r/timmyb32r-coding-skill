"""Paired, offline attribution of observed public gate signals."""

from collections import Counter, defaultdict
from itertools import combinations

from feedback_report import KNOWN_FAILURES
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


def _group(grade):
    status = grade.get("status")
    if status in KNOWN_FAILURES:
        return "red"
    if status == "tested":
        return "green" if is_green(grade) else "red"
    return "unknown"


def _ratio(count, total):
    return {"count": count, "total": total, "fraction": count / total if total else None}


def _ordered(keys):
    return [list(key) for key in sorted(keys)]


def evidence_id(public, phase):
    """Identify a public fact without attaching method, profile or grade."""
    return _digest({"phase": phase, "public": public})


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


def _coverage(plan, data, groups, verdicts):
    applicable = {key[:len(D_FIELDS)] for key, row in plan.items() if row["applicable"]}
    observations = [data[key] for key, row in plan.items() if row["applicable"] and key in data]
    missing = {key for key, row in plan.items() if row["applicable"] and key not in data}
    found = {metric: set() for metric in METRICS}
    evidence, candidates, causes = {}, defaultdict(list), defaultdict(set)
    uncertain = set()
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
            phase = verdict.get("phase", "unknown")
            evidence[identity] = state
            if state == "false_positive":
                found["false_positive"].add(draft)
            if state == "confirmed" and signal["stable"]:
                found["confirmed"].add(draft)
                causes[draft].add(identity)
                if phase == "semantic":
                    found["semantic"].add(draft)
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
    return {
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


def summarize(planned, observations, grades, verdicts):
    """Summarize JSON-ready records with the same D population in every composition.

    Plan rows use ROW_FIELDS and applicable (bool); observation rows use the
    same fields, status, observed (bool), seconds, executions, and signals.
    Each signal uses id, phase, stable, public (witness-style public fields).
    Grades use D_FIELDS and grade (official receipt, or None). Verdicts map
    signal IDs to {verdict, phase}. The input never contains generated repairs.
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
    datasets = {}
    for dataset in sorted({key[0] for key in drafts}):
        registered = {key: row for key, row in plan.items() if key[0] == dataset}
        groups = {name: set() for name in ("red", "green", "unknown")}
        for draft in drafts:
            if draft[0] == dataset:
                groups[_group(grade_rows.get(draft, {}).get("grade") or {})].add(draft)
        extras = {key[-2] for key in registered if key[-3] == "extra"}
        cache = {}

        def composition(enabled):
            identity = frozenset(enabled)
            if identity not in cache:
                selected = {key: row for key, row in registered.items()
                            if key[-3] == "base" or key[-2] in identity}
                cache[identity] = _coverage(selected, data, groups, verdicts)
            return cache[identity]

        base, full = composition(set()), composition(extras)
        components = {}
        for component in sorted(extras):
            only, without = composition({component}), composition(extras - {component})
            selected = {key: row for key, row in registered.items()
                        if key[-3] == "extra" and key[-2] == component}
            isolated = _coverage(selected, data, groups, verdicts)
            eligible = {key[:len(D_FIELDS)] for key, row in registered.items()
                        if key[-3] == "extra" and key[-2] == component and row["applicable"]}
            executed = any(key in data and data[key]["status"] != "not_run"
                           for key, row in selected.items() if row["applicable"])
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
        overlaps = {}
        for metric in ("observed", "confirmed", "semantic"):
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
        base_components = {}
        for component in sorted({key[-2] for key in registered if key[-3] == "base"}):
            selected = {key: row for key, row in registered.items()
                        if key[-3] == "base" and key[-2] == component}
            base_components[component] = _coverage(selected, data, groups, verdicts)
        datasets[dataset] = {"base": base, "full": full, "delta": _delta(base, full),
                             "components": components, "base_components": base_components, "overlaps": overlaps}
    return {"datasets": datasets}
