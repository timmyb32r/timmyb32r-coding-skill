"""Exercise the public export against private reports built by the benchmark."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from benchmark.full import artifacts, catalog, publish_transferia, report
from benchmark.full.test_report import stage


class PublishTransferiaTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "private"
        self.destination = Path(directory.name) / "leaderboard.json"
        self.plan = dict(
            tasks=list(catalog._transferia()),
            runtime=dict(model="gpt-6.2-sol", effort="medium", binary="/private/secret"),
            arms={arm: dict(name="secret", sha256="a" * 64)
                  for arm in ("timmy", "vanilla", "ousterhout")},
        )
        self.rows = []
        for task in self.plan["tasks"]:
            name = task["id"]
            for arm in self.plan["arms"]:
                for number in range(1, task["stages"] + 1):
                    score = 4 if name == "P19" else 0
                    row = stage(arm, number, task=name, score=score,
                                own=name in ("P19", "E01") or arm == "vanilla")
                    row["artifacts"] = {"snapshot": "plan.json"}
                    row["reason"] = "/private/secret"
                    if arm == "timmy" and name == "L01":
                        row.update(status="blocked" if number == 1 else "skipped", grade=None, design=None)
                    self.rows.append(row)

    def build(self):
        artifacts.write_json(self.source / "plan.json", {
            **self.plan, "arms": {**self.plan["arms"], "extra": {"name": "secret"}},
        })
        summary = report.build(self.source, self.plan, self.rows, {})
        if summary["complete"]:
            self.write_final(summary)
        return summary

    def write_final(self, summary):
        artifacts.write_json(self.source / "summary.json", summary)
        artifacts.write_json(self.source / "complete.json", {"sha256": artifacts.digest(summary)})

    def test_cli_exports_only_public_fields_and_preserves_ties(self):
        summary = self.build()
        self.assertEqual(summary["ranking"], [["vanilla"], ["ousterhout", "timmy"]])
        subprocess.run([sys.executable, "-B", "-m", "benchmark.full.publish_transferia",
                        self.source, self.destination], check=True)
        public = artifacts.read_json(self.destination)
        self.assertEqual(set(public), {"schema", "model", "effort", "projects", "stages",
                                       "complete", "participants", "tasks", "profiles"})
        self.assertEqual(public["profiles"], {arm: "a" * 64 for arm in self.plan["arms"]})
        self.assertEqual((public["schema"], public["model"], public["effort"], public["complete"]),
                         (1, "gpt-6.2-sol", "medium", True))
        self.assertEqual((public["projects"], public["stages"]), (31, 60))
        self.assertEqual(public["participants"], [
            dict(id="vanilla", passed=31, design=4 / 31, stages_passed=60, failed=0,
                 blocked=0, skipped=0, pending=0),
            dict(id="ousterhout", passed=2, design=2, stages_passed=5, failed=55,
                 blocked=0, skipped=0, pending=0),
            dict(id="timmy", passed=2, design=2, stages_passed=5, failed=34,
                 blocked=1, skipped=20, pending=0),
        ])
        self.assertEqual(len(public["tasks"]), 31)
        for task in public["tasks"]:
            self.assertEqual(set(task), {"id", "stages", "results"})
            self.assertEqual(set(task["results"]), set(self.plan["arms"]))
            for result in task["results"].values():
                fields = {"passed", "design", "stages_passed", "status"}
                if not result["passed"] and result["status"] == "failed":
                    fields.add("diagnostic_design")
                self.assertEqual(set(result), fields)
        projects = {task["id"]: task["results"] for task in public["tasks"]}
        self.assertEqual(projects["L01"]["timmy"],
                         dict(passed=False, design=None, stages_passed=0, status="blocked"))
        self.assertEqual(projects["P19"]["vanilla"],
                         dict(passed=True, design=4, stages_passed=1, status="passed"))
        self.assertNotIn("secret", self.destination.read_text())

    def test_blocked_project_shows_design_outside_the_ranking(self):
        row = next(row for row in self.rows if row["task"] == "P19" and row["arm"] == "timmy")
        row["status"] = "blocked"
        self.build()
        publish_transferia.publish(self.source, self.destination)
        public = artifacts.read_json(self.destination)
        timmy = next(row for row in public["participants"] if row["id"] == "timmy")
        self.assertEqual((timmy["passed"], timmy["design"]), (1, 0))
        project = next(task for task in public["tasks"] if task["id"] == "P19")
        self.assertIsNone(project["results"]["timmy"]["design"])
        self.assertEqual(project["results"]["timmy"]["diagnostic_design"], 4)

    def test_partial_chain_and_missing_review_keep_the_report_provisional(self):
        self.rows = [row for row in self.rows if row["task"] != "E01" or row["number"] < 4]
        next(row for row in self.rows if row["arm"] == "vanilla")["design"] = None
        self.build()
        publish_transferia.publish(self.source, self.destination)
        public = artifacts.read_json(self.destination)
        self.assertIs(public["complete"], False)
        self.assertEqual([arm["id"] for arm in public["participants"]], list(self.plan["arms"]))
        self.assertEqual([arm["pending"] for arm in public["participants"]], [1, 1, 1])
        self.assertIsNone(public["participants"][1]["design"])
        project = next(task for task in public["tasks"] if task["id"] == "E01")
        self.assertEqual(project["results"]["timmy"],
                         dict(passed=False, design=None, stages_passed=3, status="pending"))

    def test_inconsistent_final_report_preserves_output_until_retry(self):
        summary = self.build()
        self.destination.write_text("previous")
        self.source.joinpath("complete.json").unlink()
        with self.assertRaises(FileNotFoundError):
            publish_transferia.publish(self.source, self.destination)
        self.write_final(summary)
        summary["ranking"].reverse()
        artifacts.write_json(self.source / "summary.json", summary)
        with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
            publish_transferia.publish(self.source, self.destination)
        self.write_final(summary)
        with self.assertRaisesRegex(ValueError, "Порядок"):
            publish_transferia.publish(self.source, self.destination)
        self.assertEqual(self.destination.read_text(), "previous")
        summary["ranking"].reverse()
        self.write_final(summary)
        publish_transferia.publish(self.source, self.destination)
        self.assertTrue(artifacts.read_json(self.destination)["complete"])

    def test_equal_pass_counts_use_design_before_alphabetical_order(self):
        row = next(row for row in self.rows if row["task"] == "E01" and row["arm"] == "timmy")
        row["design"]["score"] = 4
        self.build()
        publish_transferia.publish(self.source, self.destination)
        public = artifacts.read_json(self.destination)
        self.assertEqual([arm["id"] for arm in public["participants"]], ["vanilla", "timmy", "ousterhout"])

    def test_rejects_mismatches_even_with_matching_receipt(self):
        for change in ("participant", "profile", "task", "chain", "design", "passed", "stage_count", "suite"):
            with self.subTest(change=change):
                summary = self.build()
                participant = summary["arms"]["timmy"]
                project = summary["results"]["P19"]["timmy"]
                if change == "participant":
                    summary["arms"].pop("timmy")
                elif change == "profile":
                    participant["sha256"] = "b" * 64
                elif change == "task":
                    summary["tasks"] = [{**task, "suite": "other"} for task in summary["tasks"]]
                elif change == "chain":
                    project["stages"].clear()
                elif change == "design":
                    project["design"] = 1
                elif change == "passed":
                    participant["passed"] = 1
                elif change == "stage_count":
                    participant["by_status"]["passed"] = 4
                elif change == "suite":
                    summary["suites"]["transferia"]["timmy"]["design"] = 1
                self.write_final(summary)
                with self.assertRaises(ValueError):
                    publish_transferia.publish(self.source, self.destination)
                self.assertFalse(self.destination.exists())

    def test_rejects_output_inside_private_directory(self):
        self.build()
        with self.assertRaises(ValueError):
            publish_transferia.publish(self.source, self.source / "plan.json")
