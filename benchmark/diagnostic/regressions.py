"""Select failed diagnostic chains, replay them and report official regression coverage."""

import argparse
from collections import Counter
import json
import re
from pathlib import Path
import subprocess
import sys

import diagnostic
from grade_result import is_green, official_counts


ROOT = Path(__file__).resolve().parent
TARGET_KINDS = {"official_failure", "invalid_submission"}
SUPPLEMENTAL_FILE = ROOT / "supplemental_regressions.json"
SUPPLEMENTAL_PROFILES = ("v2", "v3")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def stage_key(row):
    return row["task"], row["checkpoint"]


def historical_targets(corpus):
    return [row for row in corpus["stages"] if row["regression"] in TARGET_KINDS]


def validate_supplemental(corpus, supplemental):
    from corpus import digest

    if supplemental["schema"] != 1 or supplemental["corpus_sha256"] != digest(corpus):
        raise ValueError("Supplemental regression corpus differs")
    if set(supplemental["profiles"]) != set(SUPPLEMENTAL_PROFILES):
        raise ValueError("Supplemental regression profiles differ")
    originals = {stage_key(row): row for row in corpus["stages"]}
    observed = set()
    counts = Counter()
    for row in supplemental["stages"]:
        key = stage_key(row)
        original = originals.get(key)
        if (key in observed or original is None or original["regression"] in TARGET_KINDS
                or row["source"] != original["source"] or row["historical_kind"] != original["regression"]):
            raise ValueError(f"Invalid supplemental target: {key}")
        observed.add(key)
        if set(row["profiles"]) != set(SUPPLEMENTAL_PROFILES):
            raise ValueError(f"Missing supplemental profile evidence: {key}")
        failed = []
        for profile in SUPPLEMENTAL_PROFILES:
            evidence = row["profiles"][profile]
            grade = evidence["grade"]
            if grade["status"] not in ("tested", "invalid_submission") or evidence["green"] is not is_green(grade):
                raise ValueError(f"Invalid supplemental grade: {key}/{profile}")
            hashes = evidence["artifact_sha256"]
            if (set(hashes) != {"input.json", "candidate.json", "grade.json", "result.json"}
                    or not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in hashes.values())):
                raise ValueError(f"Invalid supplemental artifact hashes: {key}/{profile}")
            if not evidence["green"]:
                counts[profile] += 1
                failed.append(profile)
        if not failed or row["failed_profiles"] != failed:
            raise ValueError(f"Supplemental target has no matching failure: {key}")
    for profile, metadata in supplemental["profiles"].items():
        if (metadata["complete_stages"] != len(originals) or metadata["new_non_green"] != counts[profile]
                or not counts[profile] <= metadata["non_green_total"] <= len(originals)):
            raise ValueError(f"Supplemental profile coverage differs: {profile}")
        for field in ("manifest_sha256", "provenance_sha256"):
            hashes = metadata[field]
            if set(hashes) != {"host", "slop"} or not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in hashes.values()):
                raise ValueError(f"Invalid supplemental source provenance: {profile}")
    if supplemental["profiles"]["v2"]["skill_digest"] == supplemental["profiles"]["v3"]["skill_digest"]:
        raise ValueError("Supplemental profiles must use distinct skill content")
    if supplemental["profiles"]["v2"]["provenance_sha256"] != supplemental["profiles"]["v3"]["provenance_sha256"]:
        raise ValueError("Supplemental profiles must use the same runner provenance")
    return observed


def supplemental_targets(corpus, supplemental):
    if supplemental is None:
        return []
    selected = validate_supplemental(corpus, supplemental)
    return [row for row in corpus["stages"] if stage_key(row) in selected]


def plan(corpus, supplemental=None):
    targets = historical_targets(corpus) + supplemental_targets(corpus, supplemental)
    tasks = {task["id"]: task for task in corpus["tasks"]}
    selected = sorted({row["task"] for row in targets})
    return {
        "tasks": selected,
        "target_stages": len(targets),
        "replay_stages": sum(tasks[task_id]["stages"] for task_id in selected),
    }


def replay_command(corpus, arm, output, jobs, skill_root=None, supplemental=None):
    command = [sys.executable, "-B", str(ROOT / "diagnostic.py"), "all",
               "--arm", arm, "--output", str(output), "--jobs", str(jobs)]
    if skill_root is not None:
        command.extend(("--skill-root", str(skill_root)))
    for task in plan(corpus, supplemental)["tasks"]:
        command.extend(("--task", task))
    return command


def roots_by_task(corpus, roots):
    expected = {task["id"]: task for task in corpus["tasks"]}
    result = {}
    arm_identity = None
    for root in roots:
        manifest = read_json(root / "manifest.json")
        tasks = {task["id"]: task for task in manifest["tasks"]}
        if tasks != expected:
            raise ValueError(f"Different pinned task set in {root}")
        if any(manifest.get(key) != corpus[key] for key in ("model", "effort")):
            raise ValueError(f"Different model or reasoning effort in {root}")
        if diagnostic.model.legacy_client(manifest) != diagnostic.model.CLIENT:
            raise ValueError(f"Different client in {root}")
        if diagnostic.model.client_endpoint() and \
                manifest.get("provenance", {}).get("endpoint") != diagnostic.model.client_endpoint():
            raise ValueError(f"Different endpoint in {root}")
        identity = tuple(manifest[key] for key in ("arm", "skill_sha", "skill_digest"))
        if arm_identity is None:
            arm_identity = identity
        elif identity != arm_identity:
            raise ValueError("Report receipts must belong to one arm and skill content")
        scope = manifest.get("scope")
        selected = set(manifest.get("selected_ids", tasks)) & set(manifest.get("task_filter", tasks))
        for task_id in selected:
            task = tasks[task_id]
            if scope == "host" and task["group"] == "slop":
                continue
            if scope not in (None, "host", task["group"]):
                continue
            if task_id in result:
                raise ValueError(f"Overlapping receipt scopes for {task_id}")
            result[task_id] = root / "tasks" / task_id
    return arm_identity, result


def build_supplemental(corpus, run_root):
    """Derive exact newly non-green targets from two complete canonical runs."""
    from compare_full import completed_receipt
    from corpus import digest

    historical = {stage_key(row) for row in historical_targets(corpus)}
    profiles = {}
    evidence = {}
    for profile, prefix in (("v2", "current"), ("v3", "v3-full")):
        roots = [run_root / f"{prefix}-{scope}" for scope in ("host", "slop")]
        identity, locations = roots_by_task(corpus, roots)
        manifests = {scope: read_json(root / "manifest.json")
                     for scope, root in zip(("host", "slop"), roots)}
        for scope, manifest in manifests.items():
            if (manifest["scope"] != scope or manifest["arm"] != "current"
                    or manifest.get("task_filter") is not None or manifest.get("selected_ids") is not None):
                raise ValueError(f"Expected a full canonical {profile}/{scope} run")
        profile_evidence = {}
        for row in corpus["stages"]:
            key = stage_key(row)
            task_root = locations.get(row["task"])
            if task_root is None:
                raise ValueError(f"Missing canonical task scope: {profile}/{key}")
            receipt = completed_receipt(task_root.parent.parent, *key)
            if receipt is None:
                raise ValueError(f"Missing canonical result: {profile}/{key}")
            grade = receipt.grade
            if grade["status"] not in ("tested", "invalid_submission"):
                raise ValueError(f"Unmeasured canonical result: {profile}/{key}")
            profile_evidence[key] = {
                "grade": {field: grade[field] for field in ("status", "passed", "total", "skipped", "suite_ok")
                          if field in grade},
                "green": is_green(grade),
                "artifact_sha256": {name: digest(read_json(receipt.folder / name))
                                    for name in ("input.json", "candidate.json", "grade.json", "result.json")},
            }
        evidence[profile] = profile_evidence
        profiles[profile] = {
            "skill_sha": identity[1],
            "skill_digest": identity[2],
            "manifest_sha256": {scope: digest(manifest) for scope, manifest in manifests.items()},
            "provenance_sha256": {scope: digest(manifest["provenance"]) for scope, manifest in manifests.items()},
            "complete_stages": len(profile_evidence),
            "non_green_total": sum(not row["green"] for row in profile_evidence.values()),
            "new_non_green": sum(not row["green"] for key, row in profile_evidence.items() if key not in historical),
        }
    if profiles["v2"]["skill_digest"] == profiles["v3"]["skill_digest"]:
        raise ValueError("Supplemental profiles must use distinct skill content")
    if profiles["v2"]["provenance_sha256"] != profiles["v3"]["provenance_sha256"]:
        raise ValueError("Supplemental profiles must use the same runner provenance")
    stages = []
    for row in corpus["stages"]:
        key = stage_key(row)
        if key in historical:
            continue
        observed = {profile: evidence[profile][key] for profile in SUPPLEMENTAL_PROFILES}
        failed = [profile for profile, profile_row in observed.items() if not profile_row["green"]]
        if failed:
            stages.append({"task": key[0], "checkpoint": key[1], "source": row["source"],
                           "historical_kind": row["regression"], "failed_profiles": failed,
                           "profiles": observed})
    supplemental = {"schema": 1, "corpus_sha256": digest(corpus), "profiles": profiles,
                    "stages": sorted(stages, key=stage_key)}
    validate_supplemental(corpus, supplemental)
    return supplemental


def ancestry_and_grade(task_root, checkpoint):
    previous = None
    for number in range(1, checkpoint + 1):
        stage = task_root / str(number)
        if not (stage / "input.json").is_file() or not (stage / "candidate.json").is_file():
            return None, f"Missing candidate ancestry at checkpoint {number}"
        material = read_json(stage / "input.json")
        if previous is not None and material["files"] != previous:
            return None, f"Candidate ancestry differs at checkpoint {number}"
        previous = read_json(stage / "candidate.json")["files"]
    grade_path = task_root / str(checkpoint) / "grade.json"
    if not grade_path.is_file():
        return None, "Missing official grade receipt"
    return read_json(grade_path), None


def target_result(row, task_root):
    if task_root is None:
        return "missing", "No matching run scope"
    grade, reason = ancestry_and_grade(task_root, row["checkpoint"])
    if grade is None:
        return "missing", reason
    if grade["status"] == "invalid_submission":
        return "failed", "Submission rejected before official checks"
    if grade["status"] != "tested":
        return "missing", f"Unmeasured grade status: {grade['status']}"
    try:
        passed, total = official_counts(grade)
    except (ValueError, KeyError):
        return "missing", "Official test result is incomplete or invalid"
    skipped = grade.get("skipped", 0)
    expected = row["grade"]["total"] + row["grade"].get("skipped", 0)
    if total + skipped != expected:
        return "missing", f"Official check count differs ({total + skipped} vs {expected})"
    if skipped and passed == total:
        return "missing", "Official checks were skipped"
    return ("passed" if is_green(grade) else "failed"), f"{passed}/{total} executed official checks, {skipped} skipped"


def report(corpus, roots, supplemental=None):
    identity, locations = roots_by_task(corpus, roots)
    rows = []
    for row in corpus["stages"]:
        if row["regression"] in TARGET_KINDS:
            status, reason = target_result(row, locations.get(row["task"]))
        elif row["regression"] == "judge_only":
            status, reason = "pending_verification", "Requires an independently reproduced defect"
        else:
            continue
        rows.append({"task": row["task"], "checkpoint": row["checkpoint"],
                     "source": row["source"], "kind": row["regression"],
                     "status": status, "reason": reason})
    counts = Counter(row["status"] for row in rows)
    counts = {status: counts[status] for status in ("passed", "failed", "missing", "pending_verification")}
    result = {"arm": identity[0] if identity else None,
              "skill_sha": identity[1] if identity else None,
              "skill_digest": identity[2] if identity else None,
              "counts": counts, "stages": rows}
    if supplemental is not None:
        extra = []
        for row in supplemental_targets(corpus, supplemental):
            status, reason = target_result(row, locations.get(row["task"]))
            extra.append({"task": row["task"], "checkpoint": row["checkpoint"], "source": row["source"],
                          "kind": "supplemental_official_failure", "status": status, "reason": reason})
        counts = Counter(row["status"] for row in extra)
        result["supplemental_counts"] = {status: counts[status] for status in ("passed", "failed", "missing")}
        result["supplemental_stages"] = extra
    return result


def markdown(result):
    yield "# Diagnostic regression replay"
    yield ""
    yield f"Arm: `{result['arm']}`"
    yield ""
    for status, count in result["counts"].items():
        yield f"- {status}: {count}"
    yield ""
    yield "| Task | Checkpoint | Outcome | Evidence |"
    yield "|---|---:|---|---|"
    for row in result["stages"]:
        reason = row["reason"].replace("|", "\\|").replace("\n", " ")
        yield f"| {row['task']} | {row['checkpoint']} | {row['status']} | {reason} |"

    if "supplemental_counts" in result:
        yield ""
        yield "## Supplemental official failures from V2 and V3"
        yield ""
        for status, count in result["supplemental_counts"].items():
            yield f"- {status}: {count}"
        yield ""
        yield "| Task | Checkpoint | Outcome | Evidence |"
        yield "|---|---:|---|---|"
        for row in result["supplemental_stages"]:
            reason = row["reason"].replace("|", "\\|").replace("\n", " ")
            yield f"| {row['task']} | {row['checkpoint']} | {row['status']} | {reason} |"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ROOT / "corpus.json")
    parser.add_argument("--supplemental", action="store_true", help="include newly non-green V2/V3 targets")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("plan")
    supplemental_command = commands.add_parser("supplemental")
    supplemental_command.add_argument("--run-root", required=True, type=Path)
    supplemental_command.add_argument("--verify", type=Path)
    replay = commands.add_parser("replay")
    replay.add_argument("--arm", choices=("vanilla", "baseline", "current"), required=True)
    replay.add_argument("--output", type=Path, required=True)
    replay.add_argument("--jobs", type=int, default=12)
    replay.add_argument("--skill-root", type=Path)
    summary = commands.add_parser("report")
    summary.add_argument("roots", type=Path, nargs="+")
    summary.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args()
    from corpus import validate

    data = read_json(args.corpus)
    validate(data)
    if args.action == "supplemental":
        value = build_supplemental(data, args.run_root)
        if args.verify is not None and read_json(args.verify) != value:
            raise ValueError("Saved supplemental regression index differs from complete source receipts")
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    supplemental = read_json(SUPPLEMENTAL_FILE) if args.supplemental else None
    if args.action == "replay":
        if args.jobs < 1:
            parser.error("--jobs must be positive")
        return subprocess.run(replay_command(data, args.arm, args.output, args.jobs, args.skill_root, supplemental)).returncode
    if args.action == "plan":
        value = plan(data, supplemental)
    else:
        value = report(data, args.roots, supplemental)
        if args.format == "markdown":
            print("\n".join(markdown(value)))
            return 0
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
