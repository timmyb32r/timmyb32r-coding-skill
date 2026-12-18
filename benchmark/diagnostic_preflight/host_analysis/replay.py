"""Replay the isolated I/O contract witnesses on a diagnostic Host run."""

import argparse
import importlib
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
DIAGNOSTIC = ROOT.parents[1] / "diagnostic"
SPEC = importlib.util.spec_from_file_location(
    "diagnostic_host_replay", DIAGNOSTIC / "host_audit/replay.py"
)
replay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(replay)
ARMS = {"direct", "plan", "details"}


def load_witnesses(folder=ROOT):
    witnesses = replay.read_json(folder / "witnesses.json")
    receipts = replay.read_json(folder / "witness_results.json")
    expected = {(witness["id"], arm): witness for witness in witnesses for arm in ARMS}
    if len(witnesses) != 2 or len(expected) != 2 * len(ARMS):
        raise ValueError("Invalid preflight Host witness set")
    for receipt in receipts:
        witness = expected.pop((receipt["id"], receipt["arm"]), None)
        if (
            witness is None
            or receipt["test_sha256"] != replay.digest(witness["test"])
            or witness["task"] != "ex-python-paasio"
            or witness["language"] != "python"
        ):
            raise ValueError("Preflight Host witness provenance mismatch")
    if expected:
        raise ValueError("Missing preflight Host witness receipts")
    return witnesses


def report(root, exercises, image, scratch):
    witnesses = load_witnesses()
    official = {task["id"]: task for task in exercises.load_tasks()}
    tasks = {witness["task"]: official[witness["task"]] for witness in witnesses}
    identity, locations = replay.selected_roots([root], tasks)
    rows = [
        replay.replay_one(
            witness,
            locations.get(witness["task"]),
            tasks[witness["task"]],
            exercises,
            image,
            scratch,
        )
        for witness in witnesses
    ]
    manifest = replay.read_json(root / "manifest.json")
    return {
        "author_workflow": manifest.get("author_workflow", "direct"),
        "arm": identity[0],
        "model": identity[1],
        "effort": identity[2],
        "skill_sha": identity[3],
        "skill_digest": identity[4],
        "witnesses": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--python-image", default="python:3.12.13")
    parser.add_argument(
        "--scratch", type=Path, help="Private Docker-shared temporary directory"
    )
    args = parser.parse_args()
    if args.scratch is not None:
        args.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    sys.path.insert(0, str(DIAGNOSTIC))
    exercises = importlib.import_module("exercises")
    result = report(args.run, exercises, args.python_image, args.scratch)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if all(row["status"] == "passed" for row in result["witnesses"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
