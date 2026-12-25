"""Consolidate three-arm diagnostic results across host and SlopCodeBench scopes."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path

from grade_result import official_counts as checked, is_green as green


ARMS = ("vanilla", "baseline", "current")
SCOPES = ("host", "slop")
SOURCES = ("ex-go", "ex-python", "fx", "slop")
USAGE_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "output_tokens", "reasoning_output_tokens")
DAG_TASK = "scb-dag-execution"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def stage_keys(tasks):
    return {(task["id"], number): task["group"] for task in tasks
            for number in range(1, task["stages"] + 1)}


def skill_identity(manifest):
    return manifest["skill_sha"], manifest["skill_digest"]


def provider_identity(manifest):
    if not manifest.get("client"):
        raise ValueError("Missing client in run manifest")
    return manifest["client"], manifest["provenance"].get("endpoint")


def verify_full_manifests(roots, corpus):
    expected_tasks = {task["id"]: task for task in corpus["tasks"]}
    manifests = {}
    for arm in ARMS:
        for scope in SCOPES:
            manifest = read_json(roots[arm, scope] / "manifest.json")
            if manifest["arm"] != arm or manifest["scope"] != scope:
                raise ValueError(f"Manifest arm/scope mismatch: {arm}/{scope}")
            if {task["id"]: task for task in manifest["tasks"]} != expected_tasks:
                raise ValueError(f"Different pinned task set: {arm}/{scope}")
            if any(manifest.get(field) != corpus[field] for field in ("model", "effort")):
                raise ValueError(f"Model or effort mismatch: {arm}/{scope}")
            if manifest.get("author_workflow", "direct") != corpus.get("author_workflow", "direct"):
                raise ValueError(f"Author workflow mismatch: {arm}/{scope}")
            if manifest.get("selected_ids") is not None or manifest.get("task_filter") is not None:
                raise ValueError(f"Expected a full-scope manifest: {arm}/{scope}")
            manifests[arm, scope] = manifest
    if len({provider_identity(manifest) for manifest in manifests.values()}) != 1:
        raise ValueError("Client or endpoint differs across scopes or arms")
    for arm in ARMS:
        if skill_identity(manifests[arm, "host"]) != skill_identity(manifests[arm, "slop"]):
            raise ValueError(f"Skill identity differs across scopes: {arm}")
    if skill_identity(manifests["vanilla", "host"]) != ("none", "none"):
        raise ValueError("Vanilla arm must have no skill content")
    if manifests["baseline", "host"]["skill_sha"] != corpus["skill_revision"]:
        raise ValueError("Baseline must use the historical skill revision")
    if manifests["current", "host"]["skill_digest"] == manifests["baseline", "host"]["skill_digest"]:
        raise ValueError("Current and baseline skill content is identical")
    for scope in SCOPES:
        if any(manifests[arm, scope]["provenance"] != manifests["vanilla", scope]["provenance"]
               for arm in ARMS):
            raise ValueError(f"Runner provenance differs within scope: {scope}")
    return manifests


@dataclass(frozen=True)
class Receipt:
    root: Path
    folder: Path
    grade: dict
    result: dict


def validate_author_receipt(material, submission):
    if not isinstance(material, dict) or not isinstance(submission, dict):
        raise ValueError("Invalid candidate or input receipt")
    if not isinstance(material.get("requirement"), str) or "invalid" not in submission:
        raise ValueError("Missing author requirement or submission status")
    invalid = submission["invalid"]
    if invalid is not None and not isinstance(invalid, str):
        raise ValueError("Invalid author submission status")
    for packet in (material, submission):
        files = packet.get("files")
        if not isinstance(files, dict) or any(not isinstance(path, str) or not isinstance(content, str)
                                               for path, content in files.items()):
            raise ValueError("Invalid candidate or input files")


def validate_verdict(verdict):
    if (not isinstance(verdict, dict) or set(verdict) != {"findings", "strength"}
            or not isinstance(verdict["findings"], list) or not isinstance(verdict["strength"], str)):
        raise ValueError("Invalid blind verdict receipt")
    fields = {"severity", "category", "location", "scenario", "consequence", "minimal_change"}
    for finding in verdict["findings"]:
        if (not isinstance(finding, dict) or set(finding) != fields
                or any(not isinstance(value, str) for value in finding.values())
                or finding["severity"] not in {"critical", "major", "minor", "hypothesis"}):
            raise ValueError("Invalid blind finding receipt")


def requires_corroboration(verdict):
    validate_verdict(verdict)
    return any(finding["severity"] in {"critical", "hypothesis"} for finding in verdict["findings"])


def completed_receipt(root, task, number, verify_lineage=True):
    folder = root / "tasks" / task / str(number)
    if not (folder / "result.json").is_file():
        return None
    for name in ("input.json", "candidate.json", "grade.json"):
        if not (folder / name).is_file():
            raise ValueError(f"Completed stage lacks {name}: {task}/{number}")
    material = read_json(folder / "input.json")
    submission = read_json(folder / "candidate.json")
    validate_author_receipt(material, submission)
    result = read_json(folder / "result.json")
    grade = read_json(folder / "grade.json")
    if not isinstance(grade, dict) or grade.get("status") not in ("tested", "invalid_submission"):
        raise ValueError(f"Invalid official grade status: {task}/{number}")
    checked(grade)
    if submission.get("invalid") is not None and grade["status"] != "invalid_submission":
        raise ValueError(f"Rejected author receipt was graded as accepted: {task}/{number}")
    alias = result["identity"]
    if not isinstance(alias, str) or not alias or alias in (".", "..") or Path(alias).name != alias or "\\" in alias:
        raise ValueError(f"Invalid blind receipt identity: {task}/{number}")
    anonymous = folder / "anonymous.json"
    if anonymous.is_file() and read_json(anonymous)["id"] != alias:
        raise ValueError(f"Blind receipt identity differs: {task}/{number}")
    if result["outcome"] != grade["status"]:
        raise ValueError(f"Outcome differs from grade: {task}/{number}")
    blind = root / "blind" / f"{result['identity']}.json"
    if requires_corroboration(result["initial"]) and result["second"] is None:
        raise ValueError(f"Missing required corroboration: {task}/{number}")
    if read_json(blind)["answer"] != result["initial"]:
        raise ValueError(f"Primary verdict differs from receipt: {task}/{number}")
    if result["second"] is not None:
        validate_verdict(result["second"])
        if read_json(blind.with_name(f"{blind.stem}-second.json"))["answer"] != result["second"]:
            raise ValueError(f"Secondary verdict differs from receipt: {task}/{number}")
    if verify_lineage and number > 1:
        previous = root / "tasks" / task / str(number - 1) / "candidate.json"
        if not previous.is_file() or read_json(previous)["files"] != material["files"]:
            raise ValueError(f"Broken candidate ancestry: {task}/{number}")
    return Receipt(root, folder, grade, result)


def verify_overlay_manifests(overlays, manifests, keys):
    if not overlays:
        return
    if overlays.keys() != set(ARMS):
        raise ValueError("DAG correction requires exactly one overlay for every arm")
    if {key for key, source in keys.items() if key[0] == DAG_TASK and source == "slop"} != {
        (DAG_TASK, number) for number in (1, 2, 3)
    }:
        raise ValueError("Expected exactly three DAG correction targets")
    overlay_provenance = None
    for arm, root in overlays.items():
        overlay = read_json(root / "manifest.json")
        base = manifests[arm, "slop"]
        for field in ("arm", "scope", "skill_sha", "skill_digest", "model", "effort", "tasks"):
            if overlay.get(field) != base[field]:
                raise ValueError(f"DAG correction differs in {field}: {arm}")
        if provider_identity(overlay) != provider_identity(base):
            raise ValueError(f"DAG correction differs in client or endpoint: {arm}")
        if overlay.get("author_workflow", "direct") != base.get("author_workflow", "direct"):
            raise ValueError(f"DAG correction differs in author_workflow: {arm}")
        if overlay.get("selected_ids", overlay.get("task_filter")) != [DAG_TASK]:
            raise ValueError("DAG correction must select only scb-dag-execution")
        expected = {(DAG_TASK, str(number)) for number in (1, 2, 3)}
        actual = {(path.parent.parent.name, path.parent.name) for path in root.glob("tasks/*/*/result.json")}
        if actual != expected:
            raise ValueError(f"DAG correction stage set differs: {arm}")
        provenance = overlay["provenance"]
        if provenance == base["provenance"]:
            raise ValueError(f"DAG correction requires separate runner provenance: {arm}")
        original_provenance = base["provenance"]
        for field in (provenance.keys() | original_provenance.keys()) - {"local_runner"}:
            if provenance.get(field) != original_provenance.get(field):
                raise ValueError(f"DAG correction changed environment field {field}: {arm}")
        old_runner = original_provenance["local_runner"]
        new_runner = provenance["local_runner"]
        if old_runner.keys() != new_runner.keys() or any(old_runner[name] != new_runner[name] for name in old_runner if name != "slop.py") or old_runner.get("slop.py") == new_runner.get("slop.py"):
            raise ValueError(f"DAG correction must change only the Slop grader: {arm}")
        if overlay_provenance is not None and provenance != overlay_provenance:
            raise ValueError("DAG correction provenance differs between arms")
        overlay_provenance = provenance


def load_stages(roots, keys, overlays):
    stages = {}
    for arm in ARMS:
        stages[arm] = {}
        for (task, number), source in sorted(keys.items()):
            root = roots[arm, "slop" if source == "slop" else "host"]
            receipt = completed_receipt(root, task, number)
            if overlays and task == DAG_TASK:
                if receipt is None:
                    raise ValueError("DAG correction cannot replace an incomplete original receipt")
                replacement = completed_receipt(overlays[arm], task, number)
                for name in ("input.json", "candidate.json"):
                    if read_json(receipt.folder / name) != read_json(replacement.folder / name):
                        raise ValueError(f"DAG correction changed {name}: {arm}/{number}")
                if replacement.result["identity"] == receipt.result["identity"]:
                    raise ValueError("DAG correction must use a fresh blind receipt")
                if replacement.grade.get("environment") != receipt.grade.get("environment"):
                    raise ValueError(f"DAG correction changed Docker image: {arm}/{number}")
                stages[arm][task, number] = (receipt, replacement)
            elif receipt is not None:
                stages[arm][task, number] = (receipt, receipt)
    return stages


def score(grade):
    counts = checked(grade)
    return {"status": grade["status"], "green": green(grade),
            "passed": counts[0] if counts else None,
            "total": counts[1] if counts else None,
            "skipped": grade.get("skipped", 0)}


def pair_result(current, other):
    """Use comparable official counts, never judge impressions, for paired wins."""
    current_counts, other_counts = checked(current), checked(other)
    if current.get("skipped", 0) or other.get("skipped", 0):
        return "incomparable"
    if current_counts and other_counts and current_counts[1] != other_counts[1]:
        return "incomparable"
    if not current_counts and current["status"] != "invalid_submission":
        return "incomparable"
    if not other_counts and other["status"] != "invalid_submission":
        return "incomparable"
    # Invalid submissions have no executable official checks and lose to a tested
    # solution with positive passing checks. A tested all-red stage is a tie.
    a = (green(current), current_counts[0] if current_counts else 0)
    b = (green(other), other_counts[0] if other_counts else 0)
    return "win" if a > b else "loss" if a < b else "tie"


def author_paths(receipt):
    return [receipt.folder / (action + suffix)
            for action in ("writer", "writer_detail", "writer_delta", "writer_delta_retry", "preflight")
            for suffix in (".json", ".tool-retry")]


def judge_paths(receipt):
    blind = receipt.root / "blind"
    alias = receipt.result["identity"]
    return [blind / f"{name}{suffix}" for name in (alias, f"{alias}-second")
            for suffix in (".json", ".tool-retry")]


def model_usage(pairs):
    paths = set()
    for original, effective in pairs:
        paths.update(author_paths(original))
        paths.update(judge_paths(original))
        if effective != original:
            paths.update(judge_paths(effective))
    usage = Counter()
    calls = 0
    for path in paths:
        if not path.is_file():
            continue
        receipt = read_json(path)
        if "usage" in receipt:
            calls += 1
            for field in USAGE_FIELDS:
                usage[field] += receipt["usage"].get(field, 0)
    return {"calls": calls, **{field: usage[field] for field in USAGE_FIELDS}}


def primary_findings(receipt):
    return Counter(finding["severity"] for finding in receipt.result["initial"]["findings"])


def views(keys, stages, targets):
    matched = set(keys).intersection(*(set(stages[arm]) for arm in ARMS))
    comparable_checks = {key for key in matched
        if all(checked(stages[arm][key][1].grade) and not stages[arm][key][1].grade.get("skipped", 0) for arm in ARMS)
        and len({stages[arm][key][1].grade["total"] for arm in ARMS}) == 1}
    views = {}
    for label in (*SOURCES, "all", "original_failures"):
        selected = set(targets) if label == "original_failures" else {
            key for key, source in keys.items() if label == "all" or source == label}
        common = matched & selected
        checks = comparable_checks & selected
        per_arm = {}
        for arm in ARMS:
            observed = set(stages[arm]) & selected
            effective = [stages[arm][key][1] for key in common]
            metrics = [item.grade for item in effective]
            pairs = [stages[arm][key] for key in observed]
            findings = sum((primary_findings(item) for item in effective), Counter())
            per_arm[arm] = {
                "completed": len(observed), "missing": len(selected - observed),
                "green_matched": sum(green(grade) for grade in metrics),
                "green_observed": sum(green(pair[1].grade) for pair in pairs),
                "invalid_matched": sum(grade["status"] == "invalid_submission" for grade in metrics),
                "checks_passed": sum(stages[arm][key][1].grade["passed"] for key in checks),
                "checks_total": sum(stages[arm][key][1].grade["total"] for key in checks),
                "primary_findings_matched": dict(sorted(findings.items())),
                "usage_completed_stage_receipts": model_usage(pairs),
            }
        pairings = {}
        judge_pairings = {}
        for other in ("vanilla", "baseline"):
            outcomes = Counter(pair_result(stages["current"][key][1].grade, stages[other][key][1].grade)
                               for key in common)
            pairings[other] = {key: outcomes[key] for key in ("win", "loss", "tie", "incomparable")}
            review_counts = Counter()
            for key in common:
                current_findings = primary_findings(stages["current"][key][1])
                other_findings = primary_findings(stages[other][key][1])
                severities = ("critical", "major", "minor")
                current_tuple = tuple(current_findings[severity] for severity in severities)
                other_tuple = tuple(other_findings[severity] for severity in severities)
                review_counts["fewer" if current_tuple < other_tuple else "more" if current_tuple > other_tuple else "equal"] += 1
            judge_pairings[other] = {key: review_counts[key] for key in ("fewer", "more", "equal")}
        views[label] = {"expected": len(selected), "matched": len(common),
                        "matched_comparable_check_stages": len(checks),
                        "arms": per_arm, "current_vs": pairings, "primary_judge_current_vs": judge_pairings}
    return matched, views


def consolidate(roots, corpus, overlays=None):
    overlays = overlays or {}
    keys = stage_keys(corpus["tasks"])
    targets = {(row["task"], row["checkpoint"]) for row in corpus["stages"]
               if row["regression"] in {"official_failure", "invalid_submission"}}
    manifests = verify_full_manifests(roots, corpus)
    verify_overlay_manifests(overlays, manifests, keys)
    stages = load_stages(roots, keys, overlays)
    matched, summary = views(keys, stages, targets)
    status = []
    worse = []
    for key, source in sorted(keys.items()):
        available = {arm: score(stages[arm][key][1].grade) if key in stages[arm] else {"status": "missing"} for arm in ARMS}
        stage = {"task": key[0], "checkpoint": key[1], "source": source,
                 "original_failure": key in targets, "arms": available}
        if overlays and key[0] == DAG_TASK:
            stage["before_dag_correction"] = {arm: score(stages[arm][key][0].grade) for arm in ARMS}
        status.append(stage)
        if key in matched:
            lost_to = [other for other in ("vanilla", "baseline")
                       if pair_result(stages["current"][key][1].grade, stages[other][key][1].grade) == "loss"]
            if lost_to:
                worse.append({**stage, "current_lost_to": lost_to})
    original_summary = None
    if overlays:
        original_stages = {arm: {key: (pair[0], pair[0]) for key, pair in stages[arm].items()} for arm in ARMS}
        _, original_summary = views(keys, original_stages, targets)
    client, endpoint = provider_identity(manifests["vanilla", "host"])
    return {"model": corpus["model"], "effort": corpus["effort"],
            "client": client, "endpoint": endpoint,
            "skill_identity": {arm: dict(zip(("revision", "content_sha256"), skill_identity(manifests[arm, "host"]))) for arm in ARMS},
            "runner_provenance": {scope: {field: manifests["vanilla", scope]["provenance"][field]
                                           for field in ("local_runner", "shared_runner", "tool_versions", "system", "slop_archive_sha256", "slop_image_ids", "docker_resources")
                                           if field in manifests["vanilla", scope]["provenance"]}
                                  for scope in SCOPES},
            "dag_correction_applied": bool(overlays), "groups": summary,
            "groups_before_dag_correction": original_summary,
            "stage_status": status, "current_worse": worse}


def markdown(result):
    yield "# Matched diagnostic comparison"
    yield ""
    yield f"Model: `{result['model']}`, effort: `{result['effort']}`. DAG corrected: `{result['dag_correction_applied']}`."
    yield ""
    yield "| Source | Arm | Complete | Missing | Matched | Green (matched) | Checks (same denominator) |"
    yield "|---|---|---:|---:|---:|---:|---:|"
    for label, group in result["groups"].items():
        for arm, metrics in group["arms"].items():
            yield (f"| {label} | {arm} | {metrics['completed']}/{group['expected']} | {metrics['missing']} | "
                   f"{group['matched']} | {metrics['green_matched']} | {metrics['checks_passed']}/{metrics['checks_total']} |")
    yield ""
    if result["groups_before_dag_correction"]:
        yield "## Before DAG grader correction"
        yield ""
        yield "| Source | Arm | Green (matched) | Checks (same denominator) |"
        yield "|---|---|---:|---:|"
        for label in ("slop", "all", "original_failures"):
            for arm, metrics in result["groups_before_dag_correction"][label]["arms"].items():
                yield f"| {label} | {arm} | {metrics['green_matched']} | {metrics['checks_passed']}/{metrics['checks_total']} |"
        yield ""
    yield "Paired outcomes use the three-way completed subset. Different test denominators and skipped checks are incomparable; invalid submissions score zero. Check totals include only stages with measured equal denominators and no skips in all three arms. Green requires all checks passed and no skipped checks."
    yield ""
    yield "| Source | Current vs | Wins | Losses | Ties | Incomparable |"
    yield "|---|---|---:|---:|---:|---:|"
    for label, group in result["groups"].items():
        for other, counts in group["current_vs"].items():
            yield f"| {label} | {other} | {counts['win']} | {counts['loss']} | {counts['tie']} | {counts['incomparable']} |"
    yield ""
    yield "## Blind-review findings (separate from official score)"
    yield ""
    yield "| Source | Arm | Critical | Major | Minor | Hypothesis |"
    yield "|---|---|---:|---:|---:|---:|"
    for label, group in result["groups"].items():
        for arm, metrics in group["arms"].items():
            counts = metrics["primary_findings_matched"]
            yield f"| {label} | {arm} | " + " | ".join(str(counts.get(severity, 0)) for severity in ("critical", "major", "minor", "hypothesis")) + " |"
    yield ""
    yield "Fewer findings is a descriptive reviewer signal, computed lexicographically by counts of critical, major and minor findings. Hypotheses are listed separately. It ignores official scores but reviewers do see test evidence. Findings have not all been independently verified."
    yield ""
    yield "| Source | Current vs | Fewer | More | Equal |"
    yield "|---|---|---:|---:|---:|"
    for label, group in result["groups"].items():
        for other, counts in group["primary_judge_current_vs"].items():
            yield f"| {label} | {other} | {counts['fewer']} | {counts['more']} | {counts['equal']} |"
    yield ""
    yield "| Arm | Calls | Input tokens | Cached input tokens | Output tokens | Reasoning output tokens |"
    yield "|---|---:|---:|---:|---:|---:|"
    for arm, metrics in result["groups"]["all"]["arms"].items():
        usage = metrics["usage_completed_stage_receipts"]
        yield f"| {arm} | {usage['calls']} | {usage['input_tokens']} | {usage['cached_input_tokens']} | {usage['output_tokens']} | {usage['reasoning_output_tokens']} |"
    yield ""
    yield "Usage includes authoritative receipts attached to completed stages, plus their explicitly corrected judges. It excludes unfinished and superseded attempts. Judge counts are diagnostic signals, not objective architecture scores."
    yield ""
    yield "## Current losses"
    yield ""
    yield "| Task | Checkpoint | Worse than |"
    yield "|---|---:|---|"
    for row in result["current_worse"]:
        yield f"| {row['task']} | {row['checkpoint']} | {', '.join(row['current_lost_to'])} |"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Parent of {vanilla,baseline,current}-{host,slop}")
    parser.add_argument("--corpus", type=Path, default=Path(__file__).with_name("corpus.json"))
    parser.add_argument("--dag-overlay-root", type=Path, help="Parent of {vanilla,baseline,current} correction dirs")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args()
    from corpus import validate

    corpus = read_json(args.corpus)
    validate(corpus)
    roots = {(arm, scope): args.root / f"{arm}-{scope}" for arm in ARMS for scope in SCOPES}
    overlays = {arm: args.dag_overlay_root / arm for arm in ARMS} if args.dag_overlay_root else {}
    result = consolidate(roots, corpus, overlays)
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("\n".join(markdown(result)))


if __name__ == "__main__":
    main()
