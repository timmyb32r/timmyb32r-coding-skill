"""Aggregate the Dynamic Buffer V5 cohort and replay frozen candidates on V4 training."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from statistics import mean

import diagnostic as d
import slop
from witness_methods_bank import digest

TASK = "scb-dynamic-buffer"
PROFILES = ("vanilla", "baseline", "current")
PROFILE_LABELS = {"vanilla": "vanilla", "baseline": "V2 guidance", "current": "current guidance"}
PHASES = ("first", "final")
REPEATS = (1, 2, 3)
CHECKPOINTS = (1, 2, 3, 4)
HISTORICAL = {v: f"scb-clarified-{v}-189-20261221" for v in ("v2", "v3", "v4")}
KNOWN_FAILURES = {"invalid_submission", "author_timeout"}


def expected_keys(profiles):
    return {(arm, repeat, stage) for arm in profiles for repeat in REPEATS for stage in CHECKPOINTS}


def location(key):
    arm, repeat, stage = key
    return Path(arm)/str(repeat)/TASK/str(stage)


def rows_at(root, profiles):
    result = {}
    for key in expected_keys(profiles):
        path = root/"runs"/location(key)/"result.json"
        if not path.exists():
            continue
        row = d.read(path)
        if (row["profile"], row["repeat"], row["checkpoint"], row["task_id"]) != (*key, TASK):
            raise ValueError(f"Incorrect row identity at {path}")
        result[key] = row
    return result


def validated_cases(grade):
    cases = grade.get("cases")
    if not isinstance(cases, dict) or not cases:
        raise ValueError("Missing official case inventory")
    counts = Counter(cases.values())
    if not set(counts) <= {"pass", "fail", "error", "skipped"}:
        raise ValueError("Unknown official case status")
    if (grade.get("passed") != counts["pass"]
            or grade.get("skipped", 0) != counts["skipped"]
            or grade.get("total") != len(cases)-counts["skipped"]):
        raise ValueError("Official results disagree with case inventory")
    return cases


def inventory(rows):
    by_checkpoint = {}
    for key, row in rows.items():
        for phase in PHASES:
            grade = row[phase]
            if grade.get("status") != "tested":
                continue
            ids = frozenset(validated_cases(grade))
            if by_checkpoint.setdefault(key[2], ids) != ids:
                raise ValueError(f"Official case identities changed at {key}, {phase}")
    return by_checkpoint


def score(grade, expected):
    if grade.get("status") in KNOWN_FAILURES:
        return {"passed": 0, "total": len(expected), "executed": 0, "status": grade["status"]}
    if grade.get("status") != "tested":
        raise ValueError(f"Unknown grade status {grade.get('status')!r}")
    cases = validated_cases(grade)
    if set(cases) != expected:
        raise ValueError("Official case identities changed")
    return {"passed": grade["passed"], "total": len(expected), "executed": grade["total"],
            "status": "tested"}


def metrics(scores, planned):
    values = list(scores.values())
    total = sum(v["total"] for v in values)
    passed = sum(v["passed"] for v in values)
    return {"planned": len(planned), "completed": len(values), "passed": passed, "total": total,
            "executed": sum(v["executed"] for v in values),
            "micro_percent": 100 * passed/total if total else None,
            "macro_percent": 100 * mean(v["passed"]/v["total"] for v in values) if values else None,
            "green_stages": sum(v["passed"] == v["total"] and v["status"] == "tested" for v in values),
            "status_counts": dict(Counter(v["status"] for v in values))}


def group_scores(rows, ids, profile, phase):
    planned = expected_keys((profile,))
    scores = {key: score(row[phase], ids[key[2]]) for key, row in rows.items() if key in planned}
    summary = metrics(scores, planned)
    summary["stages"] = {
        str(stage): metrics({k: v for k, v in scores.items() if k[2] == stage},
                            [k for k in planned if k[2] == stage])
        for stage in CHECKPOINTS
    }
    return summary


def diagnostic(rows, ids, profile):
    result = Counter()
    for key, row in rows.items():
        if key[0] != profile:
            continue
        first, final = (score(row[phase], ids[key[2]]) for phase in PHASES)
        result["signals"] += bool(row.get("signal"))
        result["red_drafts"] += first["passed"] < first["total"]
        result["red_drafts_with_signal"] += bool(row.get("signal")) and first["passed"] < first["total"]
        result["repaired"] += bool(row.get("repaired"))
        result["reviewed"] += bool(row.get("reviewed"))
        result["author_timeouts"] += bool(row.get("author_timeout"))
        result["revision_timeouts"] += bool(row.get("revision_timeout"))
        result["net_pass_change"] += final["passed"] - first["passed"]
        result["improved"] += final["passed"] > first["passed"]
        result["regressed"] += final["passed"] < first["passed"]
    return dict(result)


def costs(root):
    result = defaultdict(Counter)
    for path in (root/"runs").glob(f"*/*/{TASK}/*/*.json"):
        name = path.stem
        if not name.startswith(("author", "revision", "functional-review")):
            continue
        kind = name.split("-intent")[0]
        if name.endswith("-intent"):
            result[kind]["intents"] += 1
            continue
        if name.endswith(("timeout", "rejected", "candidate")):
            continue
        receipt = d.read(path)
        if "usage" not in receipt:
            continue
        result[kind]["receipts"] += 1
        result[kind]["unknown_usage"] += receipt["usage"] is None
        for key, value in (receipt["usage"] or {}).items():
            if type(value) is int:
                result[kind][key] += value
    return {k: dict(v) for k,v in sorted(result.items())}


def frozen_candidate(root, key):
    candidate = d.read(root/"runs"/location(key)/"final.json")
    if not isinstance(candidate.get("files"), dict):
        raise ValueError("Invalid frozen candidate")
    return candidate


def replay_one(root, key, task, expected, frozen_digest):
    folder = root/"original-training"/location(key)
    path = folder/"grade.json"
    candidate = frozen_candidate(root, key)
    if digest(candidate) != frozen_digest:
        raise ValueError(f"Frozen candidate changed at {key}")
    if path.exists():
        receipt = d.read(path)
        if receipt["candidate_sha256"] != frozen_digest:
            raise ValueError(f"Replay candidate hash changed at {key}")
        grade = receipt["grade"]
    else:
        if candidate.get("invalid"):
            grade = {"status": "invalid_submission", "cases": {}}
        else:
            grade = slop.grade(task, key[2], candidate["files"], include_cases=True)
            grade.setdefault("status", "tested")
            grade.pop("log", None)
        score(grade, expected)
        d.record(path, {"candidate_sha256": frozen_digest, "grade": grade})
    score(grade, expected)
    print("REPLAY", *key, grade.get("passed"), "/", grade.get("total"), flush=True)
    return grade


def original_training(root, main_rows, ids, jobs):
    if set(main_rows) != expected_keys(PROFILES):
        raise ValueError("Replay requires the completed 36-stage V5 cohort")
    if os.environ.get("TIMMY_SCB_CLARIFICATIONS") != "v4":
        raise ValueError("Replay requires TIMMY_SCB_CLARIFICATIONS=v4 (original training)")
    manifest = d.read(root/"manifest.json")
    tasks = [task for task in manifest["tasks"] if task["id"] == TASK]
    if len(tasks) != 1 or tasks[0]["clarifications"]["version"] != "v5":
        raise ValueError("Expected amended V5 manifest")
    corpus = slop.verify_source()
    if corpus != manifest["corpus"]:
        raise ValueError("Pinned corpus differs from source run")
    image = slop.pin_images(True, families={"dynamic_buffer"})["dynamic_buffer"]
    if image != manifest["images"]["dynamic_buffer"]:
        raise ValueError("Pinned image differs from source run")
    task = next(task for task in slop.load_tasks() if task["id"] == TASK)
    if task["clarifications"]["version"] != "v4" or task["source_revision"] != tasks[0]["source_revision"]:
        raise ValueError("Original-training task provenance mismatch")
    frozen = {key: digest(frozen_candidate(root, key)) for key in main_rows}
    replay_manifest = {"source_manifest_sha256": digest(manifest), "task": task, "image": image,
                       "candidate_sha256": {location(k).as_posix(): v for k,v in sorted(frozen.items())},
                       "case_inventory_sha256": {str(k): digest(sorted(v)) for k,v in ids.items()},
                       "policy": "offline final candidates only; original training; no model, no carry"}
    d.record(root/"original-training"/"manifest.json", replay_manifest)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(replay_one, root, key, task, ids[key[2]], frozen[key])
                   for key in sorted(main_rows)]
        for future in futures:
            future.result()


def replay_rows(root, main_rows, ids):
    result = {}
    if not (root/"original-training"/"manifest.json").exists():
        return result
    manifest = d.read(root/"original-training"/"manifest.json")
    if manifest["source_manifest_sha256"] != digest(d.read(root/"manifest.json")):
        raise ValueError("Original-training manifest no longer matches source run")
    for key in main_rows:
        path = root/"original-training"/location(key)/"grade.json"
        if not path.exists():
            continue
        receipt = d.read(path)
        candidate_hash = digest(frozen_candidate(root, key))
        if receipt["candidate_sha256"] != candidate_hash or manifest["candidate_sha256"][location(key).as_posix()] != candidate_hash:
            raise ValueError("Original-training candidate differs from frozen source")
        score(receipt["grade"], ids[key[2]])
        result[key] = {"final": receipt["grade"]}
    return result


def compare(root, histories, rows, ids):
    replay = replay_rows(root, rows, ids)
    summaries = {
        "historical_original_training": {name: group_scores(data, ids, "current", "final")
                                        for name, data in histories.items()},
        "v5_amended_training": {arm: {phase: group_scores(rows, ids, arm, phase) for phase in PHASES}
                                | {"diagnostic": diagnostic(rows, ids, arm)} for arm in PROFILES},
        "v5_original_training": {arm: group_scores(replay, ids, arm, "final")
                                 for arm in PROFILES},
        "model_cost": costs(root),
    }
    pilot = root/"pilot-v5"/"summary.json"
    if pilot.exists():
        summaries["pilot"] = d.read(pilot)
    return summaries


def row_text(label, s):
    macro = f"{s['macro_percent']:.3f}%" if s["macro_percent"] is not None else "—"
    return f"| {label} | {s['completed']}/{s['planned']} | {s['passed']}/{s['total']} | {macro} | {s['green_stages']} |"


def markdown(report):
    result = ["# Dynamic Buffer V5 comparison", "",
              "Each arm contains three chains of four checkpoints. Macro is the mean of checkpoint pass fractions.",
              "The V5 shared public branch adds training observations; historical grades and the V4 replay use the original training.",
              "The replay evaluates frozen final submissions independently. It is not a new generation or a carried alternative chain.",
              "Only aggregate counts are reported. Missing stages are excluded from partial denominators.",
              "", "| Profile and dataset | Completed | Passed / expected | Macro | Green checkpoints |",
              "|---|---:|---:|---:|---:|"]
    for v, s in report["historical_original_training"].items():
        result.append(row_text(f"Historical {v.upper()} current, original", s))
    for arm, phases in report["v5_amended_training"].items():
        for phase in PHASES:
            result.append(row_text(f"V5 {PROFILE_LABELS[arm]} {phase}, amended", phases[phase]))
    for arm, s in report["v5_original_training"].items():
        result.append(row_text(f"V5 {PROFILE_LABELS[arm]} final, original replay", s))
    result += ["", "## Final checkpoints", "", "| Group | Checkpoint | Passed / expected | Macro |",
               "|---|---:|---:|---:|"]
    groups = {f"Historical {v}": s for v,s in report["historical_original_training"].items()}
    groups |= {f"V5 {PROFILE_LABELS[arm]} amended": phases["final"] for arm, phases in report["v5_amended_training"].items()}
    groups |= {f"V5 {PROFILE_LABELS[arm]} original": s for arm,s in report["v5_original_training"].items()}
    for group, summary in groups.items():
        for stage, s in summary["stages"].items():
            macro = f"{s['macro_percent']:.3f}%" if s["macro_percent"] is not None else "—"
            result.append(f"| {group} | {stage} | {s['passed']}/{s['total']} | {macro} |")
    result += ["", "## Public diagnostics", ""]
    for arm, phases in report["v5_amended_training"].items():
        result.append(f"- {arm}: {phases['diagnostic']}")
    result += ["", "## Model receipts", "", f"{report['model_cost']}", ""]
    if "pilot" in report:
        result += ["## Independent pilot", "", f"{report['pilot']}", ""]
    return "\n".join(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    for name in HISTORICAL:
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--original-training", action="store_true")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    root = d.private_output(args.output)
    histories = {name: rows_at(getattr(args,name) or root.parent/directory, ("current",))
                 for name,directory in HISTORICAL.items()}
    for data in histories.values():
        if set(data) != expected_keys(("current",)):
            raise ValueError("Incomplete historical cohort")
    ids = inventory(histories["v4"])
    if set(ids) != set(CHECKPOINTS) or any(inventory(data) != ids for data in histories.values()):
        raise ValueError("Historical official case identities disagree")
    with d.acquire_output_lock(root):
        rows = rows_at(root, PROFILES)
        for stage, observed in inventory(rows).items():
            if ids[stage] != observed:
                raise ValueError("V5 official case identities differ from historical cohort")
        if args.original_training:
            original_training(root, rows, ids, args.jobs)
        report = compare(root, histories, rows, ids)
        (root/"comparison.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
        (root/"comparison.md").write_text(markdown(report)+"\n")
    print(markdown(report))


if __name__ == "__main__":
    main()
