"""Validate the retained aggregate against the frozen experiment scope."""

import json
from pathlib import Path
from statistics import mean
import unittest

import run

SOURCE = Path(__file__).resolve().parent


class ResultsTest(unittest.TestCase):
    def test_retained_results_match_frozen_tasks_and_selection(self):
        data = json.loads((SOURCE / "results.json").read_text())
        for part in ("selection", "confirmation"):
            record = data[part]
            tasks_path = SOURCE / part / "tasks.json"
            tasks = json.loads(tasks_path.read_text())
            manifest = record["manifest"]
            summary = record["summary"]
            self.assertEqual(manifest["fixtures_sha256"], run.integrity.file_digest(tasks_path))
            self.assertEqual(summary["manifest_sha256"], run.integrity.value_digest(manifest))
            repetitions = manifest["profiles"]["repeat"]
            stages = repetitions * sum(len(task["stages"]) for task in tasks)
            checks = repetitions * sum(
                sum(sum(len(stage["checks"]) for stage in task["stages"][:number])
                    for number in range(1, len(task["stages"]) + 1))
                for task in tasks
            )
            arms = summary["first"]["averages"]
            self.assertEqual(summary["expected_stages"], len(arms) * stages)
            self.assertEqual(record["self_tests_regrade"]["completed_stages"], summary["expected_stages"])
            for arm, metrics in arms.items():
                self.assertEqual(metrics["stages"], stages)
                self.assertEqual(record["official_checks"][arm]["total"], checks)
                self.assertEqual(sum(record["self_tests_regrade"]["counts"][arm]["first"].values()), stages)
                by_task = summary["first"]["by_task"][arm]
                self.assertEqual(set(by_task), {task["id"] for task in tasks})
                for axis in ("correctness", "architecture", "readability", "tests"):
                    self.assertAlmostEqual(metrics[axis], mean(row[axis] for row in by_task.values()))
        arms = data["selection"]["summary"]["first"]["averages"]
        selected = max(arms, key=lambda arm: tuple(arms[arm][key] for key in ("correctness", "architecture", "readability")))
        self.assertEqual(selected, data["selection_decision"]["selected"])
        self.assertEqual(set(data["confirmation"]["summary"]["first"]["averages"]), {"previous", selected})

    def test_public_repair_preserves_first_attempt_evidence(self):
        data = json.loads((SOURCE / "results.json").read_text())
        confirmation = data["confirmation"]
        repairs = data["public_self_test_repair"]
        self.assertEqual(repairs["source_manifest_sha256"], confirmation["summary"]["manifest_sha256"])
        for arm, counts in repairs["counts"].items():
            original = confirmation["self_tests_regrade"]["counts"][arm]["first"]
            self.assertEqual(counts.get("already_green", 0), original["passed"])
            self.assertEqual(counts.get("repaired_public_green", 0) + counts.get("repair_failed", 0), original["failed"])
        for repair in repairs["independent_snapshot_repairs"]:
            evidence = repair["check_changes"]
            self.assertEqual(evidence["previously_passing"], evidence["preserved"])
            self.assertEqual(evidence["regressions"], [])
            self.assertEqual(repair["original_correct"], repair["repaired_correct"])


if __name__ == "__main__":
    unittest.main()
