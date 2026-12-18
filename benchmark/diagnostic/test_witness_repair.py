"""Offline regression tests for evidence separation and exact official preservation."""

from collections import Counter
import json
from pathlib import Path
import unittest

from host_audit import replay
from witness_repair import CONTRACTS, comparison, official_failures, semantic_witness, witnesses_by_task


def grade(failures, total=4):
    return {
        "status": "tested",
        "passed": total - len(failures),
        "total": total,
        "log": f"Official failures: {', '.join(failures) or 'none'}. Candidate tests pass: True.",
    }


class PreservationTests(unittest.TestCase):
    def test_equal_counts_can_hide_a_regression(self):
        delta = comparison(grade(["test_a"]), grade(["test_b"]))
        self.assertTrue(delta["comparable"])
        self.assertFalse(delta["preserved"])
        self.assertEqual(delta["lost_checks"], 1)
        self.assertEqual(delta["recovered_checks"], 1)

    def test_improvement_preserves_all_original_passes(self):
        delta = comparison(grade(["test_a", "test_b"]), grade(["test_b"]))
        self.assertTrue(delta["preserved"])
        self.assertEqual(delta["recovered_checks"], 1)
        self.assertEqual(delta["lost_checks"], 0)

    def test_invalid_or_different_suite_is_not_comparable(self):
        self.assertFalse(comparison(grade([]), {"status": "invalid_submission"})["preserved"])
        self.assertFalse(comparison(grade([]), grade([], total=5))["comparable"])

    def test_official_counts_must_match_test_identities(self):
        inconsistent = grade(["test_a"])
        inconsistent["passed"] -= 1
        with self.assertRaises(ValueError):
            official_failures(inconsistent)

    def test_go_subtest_names_can_contain_commas(self):
        self.assertEqual(official_failures(grade(["Test/a,_b", "Test/c"])), {"Test/a,_b", "Test/c"})


class ContractSelectionTests(unittest.TestCase):
    def setUp(self):
        self.witnesses = replay.load_witnesses() + replay.load_loss_witnesses()

    def before(self, failed):
        return {"witnesses": [
            {"id": witness["id"], "status": "failed" if witness["id"] in failed else "passed",
             "test_sha256": replay.digest(witness["test"])}
            for witness in self.witnesses
        ]}

    def test_ambiguity_does_not_drive_paid_repairs(self):
        failed = {key for key, (status, _) in CONTRACTS.items() if status == "ambiguous"}
        self.assertEqual(witnesses_by_task(self.witnesses, self.before(failed)), {})

    def test_public_semantic_witness_ignores_capitalization(self):
        original = next(w for w in self.witnesses if w["id"] == "garden-plural")
        semantic = semantic_witness(original)
        self.assertIn("casefold", semantic["test"])
        self.assertNotEqual(original["test"], semantic["test"])
        self.assertEqual(original["id"], semantic["id"])

    def test_failure_grounded_in_contract_is_selected(self):
        selected = witnesses_by_task(self.witnesses, self.before({"complex-underflow"}))
        self.assertEqual(list(selected), ["ex-python-complex-numbers"])

    def test_saved_aggregate_matches_shared_contract_catalog(self):
        result = json.loads(Path(__file__).with_name("witness_repair_results.json").read_text())
        first = result["first_attempt"]
        self.assertEqual(Counter(row["status"] for row in first), result["first_attempt_counts"])
        for row in first:
            self.assertEqual(
                (row["contract_status"], row["contract_reason"]), CONTRACTS[row["id"]]
            )
        selected = witnesses_by_task(self.witnesses, {"witnesses": first})
        self.assertEqual(set(selected), {row["task"] for row in result["repairs"]})
        self.assertEqual(Counter(row["status"] for row in result["repairs"]), result["repair_counts"])
        for row in result["repairs"]:
            expected = {w["id"]: replay.digest(w["test"]) for w in selected[row["task"]]}
            self.assertEqual(
                {w["id"]: w["test_sha256"] for w in row["before"]}, expected
            )
            for attempt in row["attempts"]:
                self.assertEqual(
                    {w["id"]: w["test_sha256"] for w in attempt["witnesses"]}, expected
                )
                if attempt["status"] == "repaired":
                    self.assertTrue(attempt["official"]["preserved"])
                    self.assertTrue(all(w["status"] == "passed" for w in attempt["witnesses"]))

    def test_changed_receipt_is_rejected(self):
        before = self.before(set())
        before["witnesses"][0]["test_sha256"] = "invalid"
        with self.assertRaises(ValueError):
            witnesses_by_task(self.witnesses, before)


if __name__ == "__main__":
    unittest.main()
