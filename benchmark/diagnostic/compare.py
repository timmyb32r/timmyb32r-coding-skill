"""Compare completed diagnostic receipts without attributing incomplete work to an arm."""

import argparse
from collections import Counter
from pathlib import Path

from compare_full import completed_receipt
from diagnostic import read
from grade_result import is_green


ARMS = {"vanilla", "baseline", "current"}


def summarize(root):
    manifest = read(root / "manifest.json")
    results = {}
    for task in manifest["tasks"]:
        for number in range(1, task["stages"] + 1):
            receipt = completed_receipt(root, task["id"], number)
            if receipt is None:
                continue
            results[task["id"], number] = {
                "group": task["group"],
                "green": is_green(receipt.grade),
                "findings": Counter(item["severity"] for item in receipt.result["initial"]["findings"]),
            }
    return manifest, results


def compare(roots):
    manifests, results = {}, {}
    for root in roots:
        manifest, stages = summarize(root)
        arm = manifest["arm"]
        if arm in manifests:
            raise ValueError(f"Duplicate arm {arm}")
        manifests[arm], results[arm] = manifest, stages
    if manifests.keys() != ARMS:
        raise ValueError("Exactly one manifest per arm is required")
    first = manifests["vanilla"]
    for manifest in manifests.values():
        for field in ("model", "effort", "tasks", "scope", "task_filter", "selected_ids", "provenance"):
            if manifest.get(field) != first.get(field):
                raise ValueError(f"Different comparison setting: {field}")
        if manifest.get("author_workflow", "direct") != first.get("author_workflow", "direct"):
            raise ValueError("Different comparison setting: author_workflow")
    matched = set.intersection(*(set(stages) for stages in results.values()))
    print(f"Matched completed stages: {len(matched)}")
    print("| Arm | Completed | Green (matched) | Critical | Major | Minor | Hypothesis |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for arm, stages in sorted(results.items()):
        counts = Counter()
        for key in matched:
            counts.update(stages[key]["findings"])
        green = sum(stages[key]["green"] for key in matched)
        print(f"| {arm} | {len(stages)} | {green}/{len(matched)} | " + " | ".join(str(counts[key]) for key in ("critical", "major", "minor", "hypothesis")) + " |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs=3)
    compare(parser.parse_args().directories)


if __name__ == "__main__":
    main()
