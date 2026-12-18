"""Publish a four-profile, receipt-backed aggregate without candidate or finding text."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from statistics import mean

import compare_full as comparison
import corpus as corpus_index
import design_compare
import exercises
import regressions


PROFILES = ("vanilla", "baseline", "v2", "v3")
OUTCOMES = ("win", "loss", "tie", "incomparable")


def count_outcomes(values):
    counts = Counter(values)
    return {outcome: counts[outcome] for outcome in OUTCOMES}


def comparable_normalized(grades):
    """Invalid submissions contribute zero; skip unknown or unequal denominators."""
    counts = [comparison.checked(grade) for grade in grades]
    if any(grade.get("skipped", 0) for grade in grades):
        return False
    if any(grade["status"] not in ("tested", "invalid_submission") for grade in grades):
        return False
    denominators = {count[1] for count in counts if count is not None}
    return len(denominators) <= 1


def normalized_fraction(grade):
    counts = comparison.checked(grade)
    return counts[0] / counts[1] if counts else 0.0


def macro(fractions):
    if not fractions:
        return {"stage": None, "task": None}
    tasks = defaultdict(list)
    for (task, _), value in fractions.items():
        tasks[task].append(value)
    return {
        "stage": round(mean(fractions.values()), 6),
        "task": round(mean(mean(values) for values in tasks.values()), 6),
    }


def summarize_group(selected, by_profile):
    selected = set(selected)
    matched = selected.intersection(*(set(grades) for grades in by_profile.values()))
    normalized = {
        key for key in matched
        if comparable_normalized([grades[key] for grades in by_profile.values()])
    }
    equal_denominator = {
        key for key in normalized
        if all(comparison.checked(grades[key]) is not None for grades in by_profile.values())
    }
    task_stages = Counter(task for task, _ in selected)
    normalized_task_stages = Counter(task for task, _ in normalized)
    metrics = {}
    for profile, grades in by_profile.items():
        observed = selected & grades.keys()
        metrics[profile] = {
            "completed": len(observed),
            "missing": len(selected - observed),
            "green_matched": sum(comparison.green(grades[key]) for key in matched),
            "green_observed": sum(comparison.green(grades[key]) for key in observed),
            "checks_passed_equal_denominator": sum(grades[key]["passed"] for key in equal_denominator),
            "checks_total_equal_denominator": sum(grades[key]["total"] for key in equal_denominator),
            "normalized_pass_fraction": macro({key: normalized_fraction(grades[key]) for key in normalized}),
            "green_fraction": macro({key: int(comparison.green(grades[key])) for key in matched}),
        }
    return {
        "expected_stages": len(selected),
        "expected_tasks": len(task_stages),
        "matched_stages": len(matched),
        "equal_denominator_stages": len(equal_denominator),
        "normalized_stages": len(normalized),
        "normalized_tasks": len(normalized_task_stages),
        "fully_normalized_tasks": sum(
            normalized_task_stages[task] == stages for task, stages in task_stages.items()
        ),
        "profiles": metrics,
    }


def paired(selected, current, other):
    common = set(selected) & current.keys() & other.keys()
    return count_outcomes(comparison.pair_result(current[key], other[key]) for key in common)


def comparison_roots(run_root, current):
    return {
        (arm, scope): run_root / f"{current if arm == 'current' else arm}-{scope}"
        for arm in comparison.ARMS for scope in comparison.SCOPES
    }


def load_profiles(run_root, corpus):
    keys = comparison.stage_keys(corpus["tasks"])
    manifests = {}
    stages = {}
    roots = {}
    for profile, name in (("v2", "current"), ("v3", "v3-full")):
        scope_roots = comparison_roots(run_root, name)
        validated = comparison.verify_full_manifests(scope_roots, corpus)
        loaded = comparison.load_stages(scope_roots, keys, {})
        for arm in comparison.ARMS:
            label = profile if arm == "current" else arm
            identity = {scope: validated[arm, scope] for scope in comparison.SCOPES}
            if label in stages and (stages[label] != loaded[arm] or manifests[label] != identity):
                raise ValueError(f"Shared arm changed during comparison: {label}")
            manifests[label] = identity
            stages[label] = loaded[arm]
            roots[label] = [scope_roots[arm, scope] for scope in comparison.SCOPES]
    if comparison.skill_identity(manifests["v2"]["host"]) == comparison.skill_identity(manifests["v3"]["host"]):
        raise ValueError("V2 and V3 must use distinct skill content")
    return keys, manifests, stages, roots


def design_receipt(folder, key, records):
    task, stage = key
    case = folder / "cases" / task / str(stage)
    assignment = comparison.read_json(case / "assignment.json")
    if assignment != design_compare.blind_order(f"design:{task}:{stage}"):
        raise ValueError(f"Design blind assignment differs: {task}/{stage}")
    model_receipt = comparison.read_json(case / "assessment.json")
    prompt = design_compare.prompt(records, assignment)
    if (case / "assessment.tool-retry").is_file():
        # This is the protocol prefix used by diagnostic.model_sample for a
        # rejected tool call. No model is invoked when rebuilding the digest.
        prompt = (
            "Text-only benchmark. Do not call any tools, including plans, file edits, "
            "shell, lookup, review, or delegation. Return the requested JSON directly. "
            "Any tool-related workflow in the supplied materials is unavailable.\n"
        ) + prompt
    if model_receipt["prompt_sha256"] != design_compare.model.digest(prompt):
        raise ValueError(f"Design prompt does not match candidate receipts: {task}/{stage}")
    if model_receipt["answer"].keys() != assignment.keys():
        raise ValueError(f"Design answer identities differ: {task}/{stage}")
    return {arm: model_receipt["answer"][alias] for alias, arm in assignment.items()}


def design_summary(folder, corpus, corpus_sha256, manifests, profile, stages):
    manifest = comparison.read_json(folder / "manifest.json")
    report = comparison.read_json(folder / "summary.json")
    expected = [list(key) for key in design_compare.selected(corpus)]
    arms = (("vanilla", "vanilla"), ("baseline", "baseline"), ("current", profile))
    identities = {
        arm: [manifests[label]["host"]["arm"], *comparison.skill_identity(manifests[label]["host"])]
        for arm, label in arms
    }
    if (manifest["selection"] != expected or manifest["identities"] != identities
            or manifest["corpus_sha256"] != corpus_sha256
            or any(manifest[field] != corpus[field] for field in ("model", "effort"))):
        raise ValueError(f"Different design study identity for {profile}")
    seen = set()
    for row in report["stages"]:
        key = row["task"], row["stage"]
        if key in seen or list(key) not in expected:
            raise ValueError(f"Unexpected or duplicate design assessment: {profile}/{key}")
        seen.add(key)
        records = {}
        for arm, label in arms:
            if key not in stages[label]:
                raise ValueError(f"Design assessment lacks official receipt: {profile}/{key}")
            receipt = stages[label][key][1]
            material = comparison.read_json(receipt.folder / "input.json")
            candidate = comparison.read_json(receipt.folder / "candidate.json")
            if candidate.get("invalid") is not None or not candidate["files"]:
                raise ValueError(f"Design assessment has no valid candidate: {profile}/{key}")
            records[arm] = {"requirement": material["requirement"], "previous": material["files"],
                            "files": candidate["files"], "grade": receipt.grade}
            if any(type(row["scores"][arm][criterion]) is not int
                   or not 0 <= row["scores"][arm][criterion] <= 4
                   for criterion in design_compare.CRITERIA):
                raise ValueError(f"Invalid design score: {profile}/{key}")
        if len({record["requirement"] for record in records.values()}) != 1:
            raise ValueError(f"Design assessment public requirement differs: {profile}/{key}")
        if design_receipt(folder, key, records) != row["scores"]:
            raise ValueError(f"Design scores differ from blind receipt: {profile}/{key}")
        expected_green = all(comparison.green(record["grade"]) for record in records.values())
        if row["all_green"] != expected_green:
            raise ValueError(f"Design assessment official status changed: {profile}/{key}")
    unfinished = [tuple(row[:2]) for field in ("missing", "errors") for row in report[field]]
    if len(set(unfinished)) != len(unfinished) or seen & set(unfinished) or seen | set(unfinished) != {tuple(key) for key in expected}:
        raise ValueError(f"Design study stage coverage differs for {profile}")
    computed = design_compare.summary(report["stages"])
    if any(report[field] != value for field, value in computed.items()) or report["selected"] != len(expected):
        raise ValueError(f"Design study summary differs for {profile}")
    return {
        "manifest_sha256": corpus_index.digest(manifest),
        "selected": len(expected),
        "missing": len(report["missing"]),
        "errors": len(report["errors"]),
        **computed,
    }


def aggregate(run_root, corpus_path, design_folders=None):
    corpus = comparison.read_json(corpus_path)
    corpus_index.validate(corpus)
    keys, manifests, stages, roots = load_profiles(run_root, corpus)
    grades = {profile: {key: pair[1].grade for key, pair in stages[profile].items()}
              for profile in PROFILES}
    targets = {(row["task"], row["checkpoint"]) for row in corpus["stages"]
               if row["regression"] in regressions.TARGET_KINDS}
    selections = {source: {key for key, group in keys.items() if group == source}
                  for source in comparison.SOURCES}
    selections.update(all=set(keys), original_failures=targets)
    groups = {}
    for label, selected in selections.items():
        groups[label] = {
            "four_profile": summarize_group(selected, grades),
            "v3_vs_v2": {
                **summarize_group(selected, {profile: grades[profile] for profile in ("v2", "v3")}),
                "paired_outcomes": paired(selected, grades["v3"], grades["v2"]),
            },
            "paired_outcomes": {
                f"{profile}_vs_{other}": paired(selected, grades[profile], grades[other])
                for profile in ("v2", "v3") for other in ("vanilla", "baseline")
            },
        }
    profile_metadata = {}
    for profile in PROFILES:
        revision, content = comparison.skill_identity(manifests[profile]["host"])
        profile_metadata[profile] = {
            "revision": revision,
            "content_sha256": content,
            "manifest_sha256": {scope: corpus_index.digest(manifests[profile][scope]) for scope in comparison.SCOPES},
            "provenance_sha256": {scope: corpus_index.digest(manifests[profile][scope]["provenance"])
                                  for scope in comparison.SCOPES},
            "usage_completed_stage_receipts": comparison.model_usage(stages[profile].values()),
            "regression_target_counts": regressions.report(corpus, roots[profile])["counts"],
        }
    design_folders = design_folders or {}
    corpus_sha256 = hashlib.sha256(corpus_path.read_bytes()).hexdigest()
    designs = {profile: design_summary(folder, corpus, corpus_sha256, manifests, profile, stages)
               for profile, folder in design_folders.items()}
    return {
        "schema": 1,
        "mode": "first_attempt_four_profile_comparison",
        "model": corpus["model"],
        "effort": corpus["effort"],
        "tasks": len(corpus["tasks"]),
        "stages": len(keys),
        "corpus_sha256": corpus_sha256,
        "complete": groups["all"]["four_profile"]["matched_stages"] == len(keys),
        "normalized_method": "Average per-stage passed/total, then equally weighted task means. Invalid submissions count as zero. Incomparable or skipped checks are excluded; fully normalized task count is explicit within each selected group.",
        "official_suite_exclusions": {f"ex-go-{exercise}": [test] for exercise, test in exercises.GO_OFFICIAL_EXCLUDED_TESTS.items()},
        "pairing_scope": "Each direct pair uses its own completed intersection. Four-profile metrics use the shared four-profile intersection.",
        "runner_provenance": {
            scope: {field: manifests["vanilla"][scope]["provenance"][field]
                    for field in ("local_runner", "shared_runner", "tool_versions", "system",
                                  "slop_archive_sha256", "slop_image_ids", "docker_resources")
                    if field in manifests["vanilla"][scope]["provenance"]}
            for scope in comparison.SCOPES
        },
        "profiles": profile_metadata,
        "groups": groups,
        "independent_design_triples": designs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_root", type=Path)
    parser.add_argument("--corpus", type=Path, default=Path(__file__).with_name("corpus.json"))
    parser.add_argument("--design-v2", type=Path)
    parser.add_argument("--design-v3", type=Path)
    args = parser.parse_args()
    designs = {profile: folder for profile, folder in (("v2", args.design_v2), ("v3", args.design_v3)) if folder}
    print(json.dumps(aggregate(args.run_root, args.corpus, designs), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
