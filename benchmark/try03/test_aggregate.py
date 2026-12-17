"""Offline publication checks using copies of the frozen Try 01 evidence."""

import json
import tempfile
import unittest
from pathlib import Path

import aggregate


class AggregateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.summary = self.root / "summary.json"
        original = aggregate.FROZEN.read_text()
        previous = self.root / "previous"
        previous.mkdir()
        (previous / "try01.json").write_text(original)
        second = json.loads(original)
        second["runs"]["vanilla"]["A"]["grades"]["compiled"] = False
        (previous / "try02.json").write_text(json.dumps(second))
        for name in ("r1", "r2", "r3"):
            path = self.root / name / "report/evidence.json"
            path.parent.mkdir(parents=True)
            data = json.loads(original)
            runs = data["runs"]
            runs["short"] = json.loads(original)["runs"]["matt"]
            for key, tasks in runs.items():
                for task, entry in tasks.items():
                    entry["blind_id"] = f"{name}-{key}-{task}"
            path.write_text(json.dumps(data))
        self.last = path

    def test_raw_means_spread_and_diagnostics(self):
        data = json.loads(self.last.read_text())
        data["runs"]["timmy"]["A"]["grades"]["compiled"] = False
        data["runs"]["short"]["B"]["verdict"] = "tie"
        self.last.write_text(json.dumps(data))
        aggregate.aggregate(self.root)
        summary = json.loads(self.summary.read_text())
        rows = {row["id"]: row for row in summary["ranking"]}
        self.assertEqual(
            list(rows), ["matt", "clean", "api", "ciembor", "vanilla", "timmy"]
        )
        self.assertEqual([row["rank"] for row in rows.values()], [1, 2, 3, 3, 5, 6])
        timmy = rows["timmy"]
        self.assertAlmostEqual(timmy["mean"], 90.07113821138212 - 92.5 / 9)
        self.assertAlmostEqual(timmy["max"] - timmy["min"], 92.5 / 3)
        self.assertEqual(timmy["tasks"]["A"]["repeats"], [92.5, 92.5, 0])
        self.assertEqual(timmy["tasks"]["A"]["failures"], {"compiled": 1})
        self.assertEqual(
            timmy["tasks"]["B"]["failures"]["first.test_rename_missing_column_error"], 3
        )
        for trial in ("try01", "try02"):
            self.assertEqual(timmy["previous"][trial]["rank"], 5)
            self.assertAlmostEqual(timmy["previous"][trial]["mean"], 90.07113821138212)
        self.assertEqual(
            summary["diagnostics"]["short"]["pairs_vs_timmy"],
            {"timmy": 3, "challenger": 2, "tie": 1, "inconclusive": 3},
        )
        self.assertEqual(summary["diagnostics"]["fx"]["mean"], 95)
        self.assertEqual(sum(summary["pairs_vs_timmy"].values()), 45)
        previous = rows["vanilla"]["previous"]
        self.assertAlmostEqual(
            previous["try01"]["mean"] - previous["try02"]["mean"], 30
        )

    def test_public_checkout_needs_no_private_history(self):
        (self.root / "previous").rename(self.root / "unavailable")
        aggregate.aggregate(self.root)
        summary = json.loads(self.summary.read_text())
        self.assertEqual(len(summary["by_repeat"]), 3)
        for repeat in summary["by_repeat"]:
            self.assertEqual(repeat["timmy"]["rank"], 5)
            self.assertEqual(len(repeat), 6)
        row = next(item for item in summary["ranking"] if item["id"] == "timmy")
        self.assertEqual(row["previous"]["try02"]["rank"], 3)
        self.assertAlmostEqual(row["previous"]["try02"]["mean"], 91.08, places=2)
        self.assertIn("evolution", row["metrics"])
        self.assertNotIn("evolution", summary["diagnostics"]["fx"]["metrics"])

    def test_incomplete_round_cannot_replace_report(self):
        aggregate.aggregate(self.root)
        saved = self.summary.read_bytes()
        original = self.last.read_text()
        for change in (
            lambda runs: runs.pop("short"),
            lambda runs: runs["timmy"].pop("A"),
            lambda runs: runs["fx"].update(A=runs["timmy"]["A"]),
            lambda runs: runs["vanilla"]["B"]["grades"].pop("new"),
            lambda runs: runs["matt"]["B"]["grades"]["first"].popitem(),
            lambda runs: runs["api"]["A"].pop("verdict"),
            lambda runs: runs["clean"]["C"].update(blind_id="r1-clean-C"),
        ):
            data = json.loads(original)
            change(data["runs"])
            self.last.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                aggregate.aggregate(self.root)
            self.assertEqual(self.summary.read_bytes(), saved)
        self.last.write_text(original)
        aggregate.aggregate(self.root)
        self.assertEqual(self.summary.read_bytes(), saved)
