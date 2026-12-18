"""Replay new comparative host witnesses in the existing secure adapters."""

import argparse
import json
import subprocess
from pathlib import Path

import exercises
from corpus import digest
from host_audit import replay

from v3_host_loss.audit import ARMS, validate_manifests


ROOT = Path(__file__).parent


def load_witnesses():
    witnesses = replay.read_json(ROOT / "witnesses.json")
    if len({witness["id"] for witness in witnesses}) != len(witnesses):
        raise ValueError("Duplicate comparative witness")
    for witness in witnesses:
        if replay.digest(witness["test"]) != witness["test_sha256"]:
            raise ValueError("Comparative witness hash differs")
    return witnesses


def report(roots, image, scratch):
    manifests = {arm: replay.read_json(root / "manifest.json") for arm, root in roots.items()}
    tasks = {task["id"]: task for task in exercises.load_tasks()}
    selected = validate_manifests(manifests)
    image_id = subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image], text=True
    ).strip()
    result = []
    for witness in load_witnesses():
        task = witness["task"]
        if task not in selected:
            raise ValueError("Witness not in the selected V3 task subset")
        for arm in ARMS:
            outcome = replay.replay_one(witness, roots[arm] / "tasks" / task / "1",
                                        tasks[task], exercises, image_id, scratch)
            result.append({**outcome, "arm": arm})
    return {
        "schema": 1,
        "python_image_id": image_id,
        "source_manifests": {arm: digest(manifest) for arm, manifest in manifests.items()},
        "results": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in ARMS:
        parser.add_argument(f"--{arm}", required=True, type=Path)
    parser.add_argument("--python-image", default="python:3.12.13")
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    roots = {arm: getattr(args, arm) for arm in ARMS}
    args.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    print(json.dumps(report(roots, args.python_image, args.scratch), indent=2))


if __name__ == "__main__":
    main()
