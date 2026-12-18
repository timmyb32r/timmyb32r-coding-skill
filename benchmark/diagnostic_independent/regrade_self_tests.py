"""Regrade only author self-tests from completed private receipts, with no model calls."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import run


def load_completed(source):
    manifest = json.loads((source / "manifest.json").read_text())
    manifest_sha = run.integrity.value_digest(manifest)
    records = []
    for path in sorted((source / "receipts").glob("*/*/*/*/result.json")):
        folder = path.parent
        result = json.loads(path.read_text())
        if result["manifest_sha256"] != manifest_sha:
            raise ValueError("Stage receipt does not belong to source manifest")
        task, arm, repeat, checkpoint = folder.relative_to(source / "receipts").parts
        if [task, arm, int(repeat), int(checkpoint)] != [
            result["task"], result["arm"], result["repeat"], result["checkpoint"],
        ]:
            raise ValueError("Stage receipt identity mismatch")
        first = run.accepted_answer(folder / "author.json")
        details = folder / "details.json"
        final = run.accepted_answer(details) if run.accepted_receipt(details) else first
        for label, candidate in (("first", first), ("final", final)):
            expected_sha = result[label]["candidate_sha256"]
            if run.integrity.candidate_digest(candidate) != expected_sha:
                raise ValueError("Stage candidate differs from completed receipt")
        records.append((arm, first, final))
    if not records:
        raise ValueError("No completed stages found")
    return manifest, records


def status(candidate, image):
    grade = run.grade_self_tests(candidate, image)
    if grade is None:
        return "absent"
    run.integrity.validate_grade(grade, 1)
    return "passed" if grade["passed"] else "failed"


def grade_stage(record, image):
    arm, first, final = record
    first_status = status(first, image)
    final_status = first_status if final == first else status(final, image)
    return arm, first_status, final_status


def regrade(source, docker_dir):
    run.integrity.prepare_private_directories(run.BENCHMARK.parent, docker_dir)
    run.holdout.SHARED = docker_dir
    manifest, records = load_completed(source)
    image = run.integrity.image_id(manifest["docker_image_id"])
    totals = defaultdict(lambda: {"first": Counter(), "final": Counter()})
    for record in records:
        arm, first, final = grade_stage(record, image)
        totals[arm]["first"][first] += 1
        totals[arm]["final"][final] += 1
    return {
        "source_manifest_sha256": run.integrity.value_digest(manifest),
        "completed_stages": len(records),
        "counts": {
            arm: {
                label: {outcome: counter[outcome] for outcome in ("passed", "failed", "absent")}
                for label, counter in stages.items()
            }
            for arm, stages in totals.items()
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--docker-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    summary = regrade(args.source.resolve(), args.docker_dir.resolve())
    run.model.write_json_exclusive(args.output, summary, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
