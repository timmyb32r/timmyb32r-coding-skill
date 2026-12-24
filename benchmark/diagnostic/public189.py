"""Portable historical first submissions. No model, private receipts or host paths."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

import feedback_inputs
import feedback_run
import grade_result
import slop


ROOT = Path(__file__).with_suffix("")
MANIFEST_SHA256 = "b97ddc975cecd7c07529997bc783a29638a09093081665e80877ce577adb018f"


def _read(path, expected):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected:
        raise ValueError(f"Public replay checksum mismatch: {path.name}")
    return json.loads(content)


def manifest():
    data = _read(ROOT / "manifest.json", MANIFEST_SHA256)
    if data["revision"] != slop.REVISION:
        raise ValueError("Public replay requires the original SlopCodeBench revision")
    return data


def descriptor():
    """Identify a historical development set without embedding a checkout path."""
    manifest()
    return {"id": "historical", "kind": "historical", "evaluation_role": "development",
            "public_bundle": MANIFEST_SHA256}


def load_bank():
    return _read(ROOT / "bank.json", manifest()["bank_sha256"])


def load_drafts():
    """Validate all 189 exact file trees before opening any candidate."""
    drafts = {}
    for entry in manifest()["drafts"]:
        task_id, checkpoint, profile, repeat = feedback_run.key(entry).values()
        key = task_id, checkpoint, profile, repeat
        name = f"{profile}-{repeat}-{checkpoint}.json"
        files = _read(ROOT / task_id / name, entry["sha256"])
        if key in drafts or feedback_run.fingerprint(files) != entry["files_sha256"]:
            raise ValueError("Duplicate or changed public draft")
        drafts[key] = (files, entry["input_sha256"])
    return drafts


def load_pairs():
    """Reconstruct the original input from the pinned contract and preceding draft."""
    drafts = load_drafts()
    tasks = {task["id"]: task for task in slop.load_tasks()}
    pairs = []
    for task_id, count in feedback_inputs.PILOT_TASKS.items():
        task = tasks[task_id]
        if task["stages"] != count or slop._assets(task["name"]):
            raise ValueError("Public task differs from the original pilot")
        requirements = [slop.stage(task, i)["requirement"] for i in range(1, count + 1)]
        for profile in feedback_inputs.PROFILES:
            for repeat in feedback_inputs.REPEATS:
                previous = {}
                for checkpoint in range(1, count + 1):
                    files, expected = drafts.pop((task_id, checkpoint, profile, repeat))
                    material = {"requirements": requirements[:checkpoint], "input_files": previous,
                                "draft_files": files, "draft_invalid": False}
                    if feedback_run.fingerprint(material) != expected:
                        raise ValueError("Public replay input or draft ancestry differs")
                    pairs.append({"task_id": task_id, "checkpoint": checkpoint, "profile": profile,
                                  "repeat": repeat, "task": task, "asset_roots": [],
                                  "prior_specs": requirements[:checkpoint - 1], "input": material})
                    previous = files
    if drafts:
        raise ValueError("Unexpected public drafts")
    return pairs


def load_grades():
    return _read(ROOT / "grades.json", manifest()["grades_sha256"])


def summarize_capture(output, *, contributions=False):
    """Report observations only. A signal is not a confirmed cause of failure."""
    import gate_metrics

    receipt = json.loads((output / "observations.json").read_bytes())
    payload = receipt["payload"]
    if feedback_run.fingerprint(payload) != receipt["payload_sha256"]:
        raise ValueError("Changed capture receipt")
    plan, rows, grades = payload["planned"], payload["observations"], payload["grades"]
    if len(grades) != 189 or len(rows) != len(plan) or not rows:
        raise ValueError("Incomplete public replay")
    if {gate_metrics.row_key(row) for row in rows} != {gate_metrics.row_key(row) for row in plan}:
        raise ValueError("Incomplete public replay matrix")
    report = gate_metrics.summarize_controls(plan, rows, grades, {})
    dataset = report["datasets"]["historical"]
    counts = {}
    for mode in ("base", "full"):
        groups = dataset[mode]["groups"]
        counts[mode] = {name: groups[name]["observed"]["count"] for name in ("red", "green")}
    summary = {"drafts": len(grades), "rows": len(rows), "observed_signals_on_drafts": counts,
               "blocked": payload["blocked"]}
    if contributions:
        summary["contributions"] = gate_metrics.contribution_counts(dataset)
    print(json.dumps(summary))


def regrade(jobs, *, compare_groups=False):
    """Run the pinned official tests separately from the public gate."""
    import gate_inputs

    slop.verify_source()
    slop.pin_images(True, families={"default", "dynamic_buffer"})
    pairs = gate_inputs.load_pairs(descriptor())

    def grade(pair):
        result = slop.grade(pair["task"], pair["checkpoint"], pair["input"]["draft_files"])
        return {"status": "tested", **{key: result[key] for key in ("passed", "total", "skipped")}}

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(grade, pairs))
    expected = gate_inputs.load_grades(descriptor(), pairs)
    mismatches = []
    group_changes = []
    for pair, actual, original in zip(pairs, results, expected, strict=True):
        archived = original["grade"]
        if actual == archived:
            continue
        key = feedback_run.key(pair)
        mismatches.append({"draft": key, "archived": archived, "actual": actual})
        if (grade_result.is_green(actual) != grade_result.is_green(archived)
                or actual["total"] != archived["total"] or actual["skipped"] != archived["skipped"]):
            group_changes.append(key)
    green = sum(grade_result.is_green(result) for result in results)
    print(json.dumps({"drafts": len(results), "green": green, "red": len(results) - green,
                      "passed": sum(row["passed"] for row in results),
                      "total": sum(row["total"] for row in results), "mismatches": mismatches,
                      "group_changes": group_changes}))
    return int(bool(group_changes if compare_groups else mismatches))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--compare-groups", action="store_true",
                        help="report all score changes and require the same red/green groups and test counts")
    parser.add_argument("--summarize", type=Path, help="report signals from a frozen gate capture")
    parser.add_argument("--contributions", action="store_true", help="include per-component counts")
    args = parser.parse_args()
    if not 1 <= args.jobs <= 32:
        parser.error("--jobs must be in 1..32")
    if args.contributions and not args.summarize:
        parser.error("--contributions requires --summarize")
    if args.summarize:
        summarize_capture(args.summarize, contributions=args.contributions)
    else:
        raise SystemExit(regrade(args.jobs, compare_groups=args.compare_groups))
