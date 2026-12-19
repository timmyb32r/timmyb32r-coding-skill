"""Recompute the public standings without network, credentials or model calls."""

import unittest
from unittest.mock import patch

import evaluate
import experiment
import fx
import judging
import report
import sources


class PublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = evaluate.read(sources.HERE / "results.json")
        cls.data = evaluate.read(sources.HERE / "evidence.json")
        cls.runs = cls.data["runs"]

    def test_published_results_are_derived(self):
        with patch.object(report.model, "MODEL", "gpt-6.2-sol"), \
                patch.object(report.model, "EFFORT", "low"):
            self.assertEqual(self.page, report.assemble(self.runs, self.page["date"]))
            self.assertEqual(self.data["sensitivity"], report.sensitivity(self.runs))

    def test_full_field_and_checks(self):
        unique = set()
        for task, (original, extra) in {
            "A": (13, 10),
            "B": (41, 31),
            "C": (len(fx.GROUPS), 0),
        }.items():
            roster = experiment.roster(task)
            self.assertCountEqual(
                [k for k, r in self.runs.items() if task in r], roster
            )
            expected = self.runs["vanilla"][task]["grades"]
            for key in roster:
                record = self.runs[key][task]
                self.assertNotIn(record["blind_id"], unique)
                unique.add(record["blind_id"])
                grades = record["grades"]
                self.assertEqual(len(grades["first"]), original)
                self.assertEqual(len(grades.get("new", {})), extra)
                for phase in ["first"] + (["retained", "new"] if extra else []):
                    self.assertEqual(grades[phase].keys(), expected[phase].keys())
                self.assertEqual(type(grades["compiled"]), bool)
                for axis in judging.AXES:
                    self.assertTrue(record["assessment"][axis]["reason"].strip())
                receipts = record["receipts"]
                stages = {"first", "review"}
                if extra:
                    stages.add("handoff")
                if key != "timmy":
                    stages.add("pairs")
                    if len(record["votes"]) == 2:
                        stages.add("reverse")
                self.assertEqual(set(receipts), stages)
                for receipt in receipts.values():
                    for field in ("prompt_sha256", "answer_sha256"):
                        self.assertRegex(receipt[field], r"^[a-f0-9]{64}$")
                    self.assertGreater(receipt["usage"]["output_tokens"], 0)
                self.assertEqual(
                    receipts["review"]["answer_sha256"],
                    report.receipt(
                        dict(receipts["review"], answer=record["assessment"])
                    )["answer_sha256"],
                )

    def test_pair_identity_position_and_retakes(self):
        def total(record):
            return report.cell(
                record["grades"], record["assessment"], record["receipts"]["first"]
            )["total"]

        for key, tasks in self.runs.items():
            if key == "timmy":
                continue
            for task, record in tasks.items():
                votes = record["votes"]
                reverse = (
                    votes[0]["winner"] == "challenger"
                    or abs(total(record) - total(self.runs["timmy"][task])) <= 3
                )
                self.assertEqual(len(votes), 2 if reverse else 1)
                if reverse:
                    self.assertCountEqual([v["x"] for v in votes], [key, "timmy"])
                for i, vote in enumerate(votes):
                    self.assertIn(vote["x"], [key, "timmy"])
                    choices = {
                        "X": vote["x"],
                        "Y": key if vote["x"] == "timmy" else "timmy",
                        "tie": "tie",
                    }
                    expected = choices[vote["choice"]]
                    self.assertEqual(
                        vote["winner"], "challenger" if expected == key else expected
                    )
                    receipt = record["receipts"]["reverse" if i else "pairs"]
                    original = {k: vote[k] for k in ("choice", "en", "ru")}
                    self.assertEqual(
                        receipt["answer_sha256"],
                        report.receipt(dict(receipt, answer=original))["answer_sha256"],
                    )
                self.assertEqual(record["verdict"], report.verdict(votes))
