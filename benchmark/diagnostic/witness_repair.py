"""Repair public-contract witness failures, separately from first-attempt scores."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

import corpus
import diagnostic
import exercises
from host_audit import replay
from repair_replay import QuotaGuard, prepare_output


# The approved contract decisions and semantic variants live with the witnesses.
CONTRACT_CATALOG = replay.load_contracts(replay.load_witnesses() + replay.load_loss_witnesses())
CONTRACTS = {key: (row["status"], row["reason"]) for key, row in CONTRACT_CATALOG.items()}


def semantic_witness(witness):
    return replay.semantic_witness(witness, CONTRACT_CATALOG[witness["id"]])


def official_failures(grade):
    if grade.get("status", "tested") != "tested":
        return None
    line = grade.get("log", "").splitlines()[0]
    prefix = "Official failures: "
    delimiter = ". Candidate tests pass: "
    if not line.startswith(prefix) or delimiter not in line:
        raise ValueError("Missing canonical official test failure list")
    value = line[len(prefix):].split(delimiter, 1)[0]
    failures = set() if value == "none" else set(value.split(", "))
    if len(failures) != grade["total"] - grade["passed"]:
        raise ValueError("Official failure identity count does not match grade")
    return failures


def comparison(before, after):
    old = official_failures(before)
    new = official_failures(after)
    if old is None or new is None or before["total"] != after["total"]:
        return {"comparable": False, "preserved": False}
    return {
        "comparable": True,
        "before_passed": before["passed"],
        "after_passed": after["passed"],
        "total": before["total"],
        "preserved": not bool(new - old),
        "recovered_checks": len(old - new),
        "lost_checks": len(new - old),
    }


def witnesses_by_task(witnesses, before):
    indexed = {row["id"]: row for row in before["witnesses"]}
    if indexed.keys() != CONTRACTS.keys() or {w["id"] for w in witnesses} != indexed.keys():
        raise ValueError("Witness coverage changed")
    grouped = defaultdict(list)
    for witness in witnesses:
        result = indexed[witness["id"]]
        contract, reason = CONTRACTS[witness["id"]]
        if result["test_sha256"] != replay.digest(witness["test"]):
            raise ValueError("Witness hash mismatch")
        if result.get("contract_result", result["status"]) == "failed" and contract.startswith("confirmed"):
            grouped[witness["task"]].append(semantic_witness(witness))
    return grouped


def replay_set(witnesses, location, task, image, scratch):
    return [replay.replay_one(witness, location, task, exercises, image, scratch)
            for witness in witnesses]


def repair_task(task, source, requested, originals, output, guard, image, scratch, attempts):
    folder = output / "tasks" / task["id"]
    folder.mkdir(parents=True, exist_ok=True)
    public = exercises.stage(task, 1)
    original_input = diagnostic.read(source / "input.json")
    if public != original_input:
        raise ValueError("Pinned public material differs from original input")
    candidate = diagnostic.read(source / "candidate.json")
    grade = diagnostic.read(source / "grade.json")
    diagnostic.record(folder / "source.json", {
        "input_sha256": corpus.digest(original_input),
        "candidate_sha256": corpus.digest(candidate),
        "grade_sha256": corpus.digest(grade),
    })
    before = replay_set(requested, source, task, image, scratch)
    diagnostic.record(folder / "before.json", before)
    if not all(row["status"] == "failed" for row in before):
        return {"task": task["id"], "status": "semantic_witness_not_red", "before": before}
    results = []
    previous = candidate
    for attempt in range(1, attempts + 1):
        attempt_dir = folder / f"attempt-{attempt}"
        attempt_dir.mkdir(exist_ok=True)
        candidate_path = attempt_dir / "candidate.json"
        if candidate_path.exists():
            repaired = diagnostic.read(candidate_path)
        else:
            if not guard.available():
                break
            material = {
                "requirement": public["requirement"],
                "files": previous["files"],
                "repair_instruction": (
                    "The independent public-contract witness below is known to fail on the original candidate. "
                    "Inspect the cause independently and repair general behavior, preserving existing correct cases. "
                    "Do not special-case the witness. Check public APIs and your own tests. "
                    "Official tests and their outputs are unavailable."
                ),
                "independent_public_witnesses": [
                    {"description": witness["reason"], "test": witness["test"]} for witness in requested
                ],
            }
            files, invalid = diagnostic.write(attempt_dir, task, material)
            repaired = diagnostic.record(candidate_path, {"files": files, "invalid": invalid})
        witness_results = replay_set(requested, attempt_dir, task, image, scratch)
        original_results = replay_set(originals, attempt_dir, task, image, scratch)
        diagnostic.record(attempt_dir / "witnesses.json", witness_results)
        diagnostic.record(attempt_dir / "original_witnesses.json", original_results)
        grade_path = attempt_dir / "grade.json"
        if grade_path.exists():
            new_grade = diagnostic.read(grade_path)
        else:
            if repaired["invalid"] is not None:
                new_grade = {"status": "invalid_submission"}
            else:
                new_grade = {"status": "tested", **exercises.grade(task, 1, repaired["files"])}
            diagnostic.record(grade_path, new_grade)
        delta = comparison(grade, new_grade)
        green = all(row["status"] == "passed" for row in witness_results)
        result = {
            "attempt": attempt, "witnesses": witness_results,
            "original_witnesses": original_results, "official": delta,
            "status": "repaired" if green and delta["preserved"] else "not_repaired",
        }
        diagnostic.record(attempt_dir / "result.json", result)
        results.append(result)
        if result["status"] == "repaired":
            break
        # A second author receives only the same public feedback and candidate;
        # no official failures, test names, score or hints are disclosed.
        previous = repaired if repaired["invalid"] is None else candidate
    return {"task": task["id"], "status": results[-1]["status"] if results else "not_run",
            "before": before, "attempts": results}


def run(args):
    roots = [path.resolve() for path in args.run]
    output = prepare_output(args.output, [*roots, args.skill_root])
    witnesses = replay.load_witnesses() + replay.load_loss_witnesses()
    official = {t["id"]: t for t in exercises.load_tasks()}
    tasks = {w["task"]: official[w["task"]] for w in witnesses}
    identity, locations = replay.selected_roots(roots, tasks)
    diagnostic.SKILL_ROOT = args.skill_root.resolve()
    diagnostic.SKILL_MODE = identity[0]
    diagnostic.SKILL_PROFILES.clear()
    diagnostic.freeze_skill({"go", "python"})
    sha = subprocess.check_output(["git", "-C", str(args.skill_root), "rev-parse", "HEAD"], text=True).strip()
    if (identity[1], identity[2], identity[3], identity[4]) != (
        diagnostic.model.MODEL, diagnostic.model.EFFORT, sha, diagnostic.skill_digest()
    ):
        raise ValueError("Author identity does not match frozen original run")
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", args.python_image], text=True
    ).strip()
    args.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    with diagnostic.acquire_output_lock(output):
        diagnostic.record(output / "manifest.json", {
            "mode": "feedback_assisted_public_witness_repair",
            "model": identity[1], "effort": identity[2],
            "skill_sha": sha, "skill_digest": identity[4],
            "attempts": args.attempts, "image_id": image_id,
            "source_manifests": [corpus.digest(diagnostic.read(root / "manifest.json")) for root in roots],
            "witnesses": {w["id"]: replay.digest(w["test"]) for w in witnesses},
            "contracts": {key: list(value) for key, value in CONTRACTS.items()},
        })
        first = output / "before.json"
        if first.exists():
            before = diagnostic.read(first)
        else:
            before = replay.report(roots, exercises, image_id, args.scratch, args.jobs)
            diagnostic.record(first, before)
        selected = witnesses_by_task(witnesses, before)
        guard = QuotaGuard(args.max_weekly_used)
        def one(task_id):
            row = repair_task(tasks[task_id], locations[task_id], selected[task_id],
                              [w for w in witnesses if w["task"] == task_id],
                              output, guard, image_id, args.scratch, args.attempts)
            print(task_id, row["status"], flush=True)
            return row

        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            outcomes = list(pool.map(one, sorted(selected)))
        classified = [
            {**row, "contract_status": CONTRACTS[row["id"]][0],
             "contract_reason": CONTRACTS[row["id"]][1]}
            for row in before["witnesses"]
        ]
        report = {"mode": "feedback_assisted_public_witness_repair",
                  "skill_digest": identity[4], "python_image_id": image_id,
                  "first_attempt": classified, "first_attempt_counts": before["counts"],
                  "repair_counts": dict(Counter(row["status"] for row in outcomes)),
                  "contract_counts": before.get("contract_counts"),
                  "repairs": outcomes}
        print(json.dumps(report, ensure_ascii=False))
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--skill-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--python-image", default="python:3.12.13")
    parser.add_argument("--jobs", type=int, default=3, choices=range(1, 5))
    parser.add_argument("--attempts", type=int, default=2, choices=(1, 2))
    parser.add_argument("--max-weekly-used", type=int, default=95, choices=range(1, 101))
    args = parser.parse_args()
    error = diagnostic.model.codex_only_error('witness_repair')
    if error:
        parser.error(error)
    run(args)


if __name__ == "__main__":
    main()
