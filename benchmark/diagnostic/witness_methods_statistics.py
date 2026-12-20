"""Coverage, held-out selection and feedback for the witness comparison.

Input rows contain only observations available before official grading.
Calibration detections require independently established mutant attribution.
"""

from collections import Counter, defaultdict
from fractions import Fraction
from hashlib import sha256
from itertools import combinations
import json

import witness_methods_bank

METHODS = tuple(witness_methods_bank.METHODS)
SIGNALS = {"semantic", "execution"}
KEY_FIELDS = ("task_id", "checkpoint", "profile", "repeat")
TERMINAL = {
    "passed", "semantic", "execution", "not_applicable", "invalid",
    "rejected", "inconclusive", "timeout", "unstable",
}


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return sha256(_canonical(value).encode()).hexdigest()


def pair_key(row):
    return tuple(row[field] for field in KEY_FIELDS)


def _stable_signals(row):
    if row.get("status") in {"unstable", "infrastructure_error"}:
        return []
    return [
        signal for signal in row.get("signals", [])
        if signal.get("class", signal.get("status")) in SIGNALS
        and signal.get("stable", row.get("stable", False))
    ]


def _signal_class(signal):
    return signal.get("class", signal.get("status"))


def _cost(records, name):
    values = [record.get(name) for record in records]
    if any(value is None for value in values):
        return None
    return sum(values)


def _sum_cost(left, right):
    return None if left is None or right is None else left + right


def _ratio(count, total):
    return {"count": count, "total": total, "fraction": count / total if total else None}


def _row_masks(rows, expected, methods):
    positions = {key: 1 << index for index, key in enumerate(expected)}
    masks = {method: {"semantic": 0, "any": 0} for method in methods}
    for row in rows:
        bit = positions[pair_key(row)]
        signals = _stable_signals(row)
        if signals:
            masks[row["method"]]["any"] |= bit
        if any(_signal_class(signal) == "semantic" for signal in signals):
            masks[row["method"]]["semantic"] |= bit
    return masks


def _calibration(calibration, methods):
    mutants = {method: set() for method in methods}
    alternatives = {method: set() for method in methods}
    unconfirmed = {method: set() for method in methods}
    for row in calibration:
        method = row["method"]
        if not _stable_signals(row):
            continue
        if row["kind"] == "alternative":
            alternatives[method].add(row["case_id"])
        elif row["kind"] == "mutant":
            if row.get("detected") is True:
                mutants[method].add(row["case_id"])
            else:
                unconfirmed[method].add(row["case_id"])
    return mutants, alternatives, unconfirmed


def _family_masks(expected):
    family_masks = defaultdict(int)
    for index, key in enumerate(expected):
        family_masks[key[0]] |= 1 << index
    return dict(family_masks)


def _macro(mask, family_masks):
    if not family_masks:
        return Fraction(0)
    return sum(
        Fraction((mask & family).bit_count(), family.bit_count())
        for family in family_masks
    ) / len(family_masks)


def _union(masks, selected, name):
    union = 0
    for method in selected:
        union |= masks[method][name]
    return union


def _select(masks, mutants, alternatives, bank, family_masks, max_methods, expected):
    eligible = sorted(method for method in masks if method != "C0" and not alternatives[method])
    best_score = None
    tied = []
    for size in range(min(max_methods, len(eligible)) + 1):
        for selected in combinations(eligible, size):
            found_mutants = set().union(*(mutants[method] for method in selected))
            score = (
                _macro(_union(masks, selected, "semantic"), family_masks.values()),
                _macro(_union(masks, selected, "any"), family_masks.values()),
                len(found_mutants),
                -size,
            )
            if best_score is None or score > best_score:
                best_score, tied = score, [selected]
            elif score == best_score:
                tied.append(selected)
    costs = []
    for selected in tied:
        records = [row for row in bank if row["task_id"] in family_masks and row["method"] in selected]
        cost = _cost(records, "tokens")
        # A missing generation receipt is an unknown cost, not a cheap method.
        required = {
            (task, checkpoint, method) for task, checkpoint, _, _ in expected
            if task in family_masks for method in selected
        }
        present = {(row["task_id"], row["checkpoint"], row["method"]) for row in records}
        costs.append(cost if required <= present else None)
    if all(cost is not None for cost in costs):
        return min(zip(costs, tied))[1]
    return min(tied)


def _all_combinations(methods, masks, mutants, alternatives, costs):
    """Dynamic unions keep the complete subset search independent of execution."""
    entries = [(0, 0, set(), set(), 0, ())]
    for method in methods:
        previous = entries[:]
        for semantic, any_signal, found, false, seconds, selected in previous:
            entries.append((
                semantic | masks[method]["semantic"],
                any_signal | masks[method]["any"],
                found | mutants[method],
                false | alternatives[method],
                _sum_cost(seconds, costs[method]),
                (*selected, method),
            ))
    return [
        {
            "methods": list(selected),
            "semantic": semantic.bit_count(),
            "any": any_signal.bit_count(),
            "mutants": len(found),
            "false_positives": len(false),
            "seconds": seconds,
            "unique_semantic": {
                method: (semantic & ~_union(masks, (other for other in selected if other != method), "semantic")).bit_count()
                for method in selected
            },
        }
        for semantic, any_signal, found, false, seconds, selected in entries[1:]
    ]


def _pareto(entries):
    known = [entry for entry in entries if entry["seconds"] is not None]
    known.sort(key=lambda entry: (entry["seconds"], -entry["semantic"], entry["methods"]))
    best_coverage = -1
    best_price = None
    frontier = []
    for entry in known:
        coverage, price = entry["semantic"], entry["seconds"]
        if coverage > best_coverage:
            best_coverage, best_price = coverage, price
            frontier.append(entry["methods"])
        elif coverage == best_coverage and price == best_price:
            frontier.append(entry["methods"])
    return frontier


def _method_summary(method, rows, expected, masks, mutants, alternatives, unconfirmed):
    statuses = Counter(row["status"] for row in rows)
    semantic = masks[method]["semantic"]
    any_signal = masks[method]["any"]
    stages = defaultdict(set)
    for row in rows:
        stages[(row["task_id"], row["checkpoint"])].add(row["status"])
    phases = defaultdict(set)
    reached = set()
    for row in rows:
        key = pair_key(row)
        if (row.get("status") in {"semantic", "passed"} or row.get("reached_comparison")
                or any(item["kind"] == "comparison" for item in row.get("observations", []))):
            reached.add(key)
        for signal in _stable_signals(row):
            phases[str(signal.get("phase", "unknown"))].add(key)
    return {
        "statuses": dict(sorted(statuses.items())),
        "reached_comparison": len(reached),
        "stable_signals_by_phase": {phase: len(keys) for phase, keys in sorted(phases.items())},
        "missing": len(expected) - len(rows),
        "incomplete": len(expected) - sum(statuses[status] for status in TERMINAL),
        "stages_seen": len(stages),
        "stages_accepted": sum(bool(statuses - {"not_applicable", "invalid", "rejected", "infrastructure_error"}) for statuses in stages.values()),
        "semantic": _ratio(semantic.bit_count(), len(expected)),
        "any": _ratio(any_signal.bit_count(), len(expected)),
        "mutants": sorted(mutants[method]),
        "false_positives": sorted(alternatives[method]),
        "unconfirmed_mutants": sorted(unconfirmed[method]),
    }


def summarize(rows, calibration=(), *, expected_keys=None, bank=(), methods=METHODS):
    """Compute coverage from fixed inputs and select on other whole families.

    Rows must be unique by pair and method. Missing cells count as missing and
    never earn coverage. Expected keys should come from the frozen input plan.
    """
    rows, calibration, bank = list(rows), list(calibration), list(bank)
    methods = tuple(sorted(methods))
    identities = [(pair_key(row), row["method"]) for row in rows]
    if len(set(identities)) != len(identities):
        raise ValueError("Duplicate observation for pair and method")
    if any(method not in methods for _, method in identities):
        raise ValueError("Unknown observation method")
    observed = {key for key, _ in identities}
    expected = sorted(set(expected_keys) if expected_keys is not None else observed)
    if not observed <= set(expected):
        raise ValueError("Observation outside registered corpus")

    masks = _row_masks(rows, expected, methods)
    mutants, alternatives, unconfirmed = _calibration(calibration, methods)
    families = _family_masks(expected)
    ordinary = [method for method in methods if method != "C0"]
    costs = {}
    observed_cells = set(identities)
    for method in ordinary:
        complete = all((key, method) in observed_cells for key in expected)
        records = [row for row in rows + calibration + bank if row["method"] == method]
        costs[method] = _cost(records, "seconds") if complete and records else None
    method_metrics = {}
    for method in methods:
        method_rows = [row for row in rows if row["method"] == method]
        method_metrics[method] = _method_summary(
            method, method_rows, expected, masks, mutants, alternatives, unconfirmed,
        )
        method_metrics[method]["by_family"] = {
            family: {
                name: _ratio((masks[method][name] & mask).bit_count(), mask.bit_count())
                for name in ("semantic", "any")
            }
            for family, mask in families.items()
        }
        for profile in sorted({key[2] for key in expected}):
            mask = sum(1 << index for index, key in enumerate(expected) if key[2] == profile)
            profile_metrics = {
                name: _ratio((masks[method][name] & mask).bit_count(), mask.bit_count())
                for name in ("semantic", "any")
            }
            method_metrics[method].setdefault("by_profile", {})[profile] = profile_metrics

    selections = {}
    for held_out in (*families, "all"):
        training = {family: mask for family, mask in families.items() if family != held_out}
        result = {}
        for label, limit in (("single", 1), ("methods", 3)):
            chosen = _select(masks, mutants, alternatives, bank, training, limit, expected)
            result[label] = list(chosen)
            if held_out in families:
                held_mask = families[held_out]
                result[label + "_held_out"] = {
                    name: _ratio((_union(masks, chosen, name) & held_mask).bit_count(), held_mask.bit_count())
                    for name in ("semantic", "any")
                }
        selections[held_out] = result

    entries = _all_combinations(ordinary, masks, mutants, alternatives, costs)
    return {
        "expected_pairs": len(expected),
        "methods": method_metrics,
        "combinations": entries,
        "pareto": _pareto(entries),
        "selections": selections,
        "intersections": {
            name: {
                left: {right: (masks[left][name] & masks[right][name]).bit_count() for right in methods}
                for left in methods
            }
            for name in ("semantic", "any")
        },
        "undetected_pairs": [
            list(key) for index, key in enumerate(expected)
            if not _union(masks, ordinary, "any") & (1 << index)
        ],
    }


def complements(rows, summary, existing):
    """Post-hoc set cover. Neither held-out selection nor author inputs read this."""
    eligible = {method for method, result in summary["methods"].items()
                if method != "C0" and not result["false_positives"]
                and not summary["reviewed"][method]["recommendation_blocked"]}
    additions = {method: set() for method in eligible}
    for row in rows:
        if row["method"] in eligible and _stable_signals(row) and pair_key(row) not in existing:
            additions[row["method"]].add(pair_key(row))
    mutants = {method: set(summary["methods"][method]["mutants"]) for method in eligible}

    def covered(group, methods):
        return set().union(*(group[method] for method in methods))

    extra = covered(additions, eligible)
    controls = covered(mutants, eligible)
    smallest = []
    for size in range(len(eligible) + 1):
        smallest = [list(combo) for combo in combinations(sorted(eligible), size)
                    if covered(additions, combo) == extra and covered(mutants, combo) == controls]
        if smallest:
            break
    return {"base": len(existing), "extra": len(extra), "mutants": len(controls),
            "smallest_sets": smallest,
            "additional_by_method": {method: len(additions[method]) for method in sorted(eligible)}}


def _public_observation(signal):
    return {
        key: signal[key]
        for key in ("class", "status", "phase", "step", "property", "requirement", "input", "expected", "observed", "message")
        if key in signal
    }


def _message(signal, include_class):
    # Signal evidence belongs to the public scenario. Never forward the row,
    # method ID, grading result or profile.
    public = _public_observation(signal)
    if not include_class:
        # A failed comparison may be an exit-code check. Give the author
        # the evidence, without asserting a semantic defect before review.
        public.pop("class", None)
        public.pop("status", None)
    return _canonical(public)


def feedback_details(rows, selected_methods, *, include_class=True):
    """Build the frozen public feedback text and record omitted examples."""
    selected = set(selected_methods)
    if len(selected) > 3:
        raise ValueError("At most three methods can contribute feedback")
    candidates = []
    for row in rows:
        if row["method"] not in selected:
            continue
        for signal in _stable_signals(row):
            message = _message(signal, include_class)
            candidates.append((
                0 if _signal_class(signal) == "semantic" else 1,
                signal.get("step", 0), row["method"], _digest(message), message,
            ))
    kept, seen, methods, omissions = [], set(), set(), []
    for _, _, method, identity, message in sorted(candidates):
        if identity in seen:
            reason = "duplicate"
        elif method in methods:
            reason = "method_already_selected"
        elif len("\n\n".join((*kept, message))) > 4000:
            reason = "length_limit"
        else:
            kept.append(message)
            methods.add(method)
            reason = None
        seen.add(identity)
        if reason:
            omissions.append({"method": method, "id": identity, "reason": reason})
    return {"text": "\n\n".join(kept) or None, "methods": sorted(methods), "omissions": omissions}


def feedback(rows, selected_methods):
    return feedback_details(rows, selected_methods)["text"]


def blind_packets(rows):
    packets = {}
    links = defaultdict(set)
    for row in rows:
        for signal in _stable_signals(row):
            public = _public_observation(signal)
            identity = _digest(public)
            packets[identity] = {"id": identity, **public}
            links[identity].add((*pair_key(row), row["method"]))
    return {
        "packets": [packets[key] for key in sorted(packets)],
        "links": {key: [list(link) for link in sorted(links[key])] for key in sorted(links)},
    }


def reviewed_coverage(rows, expected_keys, green_by_key, verdicts=None, *, classes=None, methods=METHODS):
    """Report observed and reviewed coverage without feeding grades into selection.

    verdicts maps blind packet IDs to confirmed, false_positive or inconclusive.
    Missing verdicts remain explicit. green_by_key maps pair keys to bool/None.
    """
    verdicts = verdicts or {}
    if any(value not in {"confirmed", "false_positive", "inconclusive"} for value in verdicts.values()):
        raise ValueError("Unknown blind verdict")
    classes = classes or {}
    if any(value not in SIGNALS for value in classes.values()):
        raise ValueError("Unknown reviewed signal class")
    expected = set(expected_keys)
    groups = {
        "red": {key for key in expected if green_by_key.get(key) is False},
        "green": {key for key in expected if green_by_key.get(key) is True},
        "unknown": {key for key in expected if green_by_key.get(key) is None},
    }
    result = {}
    for method in (*methods, "union"):
        observed, confirmed, reviewed = set(), set(), set()
        observed_semantic, confirmed_semantic = set(), set()
        for row in rows:
            if row["method"] != method and (method != "union" or row["method"] == "C0"):
                continue
            key = pair_key(row)
            if key not in expected:
                raise ValueError("Observation outside registered corpus")
            for signal in _stable_signals(row):
                packet_id = _digest(_public_observation(signal))
                reviewed.add(packet_id)
                observed.add(key)
                semantic = _signal_class(signal) == "semantic"
                if semantic:
                    observed_semantic.add(key)
                if verdicts.get(packet_id) == "confirmed":
                    confirmed.add(key)
                    if classes.get(packet_id, _signal_class(signal)) == "semantic":
                        confirmed_semantic.add(key)
        counts = Counter(verdicts.get(packet_id, "missing") for packet_id in reviewed)
        result[method] = {
            "groups": {
                label: {
                    "any": _ratio(len(observed & keys), len(keys)),
                    "semantic": _ratio(len(observed_semantic & keys), len(keys)),
                    "confirmed": _ratio(len(confirmed & keys), len(keys)),
                    "confirmed_semantic": _ratio(len(confirmed_semantic & keys), len(keys)),
                }
                for label, keys in groups.items()
            },
            "verdicts": dict(sorted(counts.items())),
            "precision": _ratio(counts["confirmed"], counts["confirmed"] + counts["false_positive"]),
            "review_complete": not counts["missing"],
            "recommendation_blocked": bool(counts["false_positive"] or counts["missing"] or counts["inconclusive"]),
        }
    return result
