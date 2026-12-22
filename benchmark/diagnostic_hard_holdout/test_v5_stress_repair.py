"""Known-fault repair calibration has independent frozen and cumulative cases."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
import shutil

with patch.object(sys, "path", list(sys.path)):
    import v5_stress_repair as pilot
    from public_witness_driver import run_witness


class StressRepairTest(unittest.TestCase):
    def test_exact_prior_records_carried(self):
        for domain in pilot.base.DOMAINS:
            prior = [{**w, "id": f"stage-1-{w['id']}"}
                     for purpose in ("smoke", "generated") for w in pilot.base.bank(domain, 1, 0, purpose)]
            public = pilot.public_bank(domain)
            self.assertEqual(public[:len(prior)], prior)
            self.assertEqual(len({w["id"] for w in public}), len(public))
            self.assertFalse({w["code"] for w in public} & {w["code"] for w in pilot.heldout_bank(domain)})

    @unittest.skipUnless(shutil.which("node"), "Node unavailable")
    def test_selected_mutants_are_non_equivalent_and_controls_pass(self):
        for domain, mutation in (*pilot.MUTANTS, *pilot.CONTROLS):
            with self.subTest(domain=domain, mutation=mutation), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                for name, content in pilot.source(domain, mutation)["files"].items():
                    (root/name).write_text(content)
                statuses = [run_witness(root, w["code"])["status"] for w in pilot.heldout_bank(domain)]
                self.assertTrue(set(statuses) <= {"ok", "caught"}, statuses)
                self.assertEqual("caught" in statuses, mutation is not None)

    def test_unknown_status_does_not_count_as_failure(self):
        with self.assertRaisesRegex(ValueError, "Inconclusive"):
            pilot.measure([{"status": "timeout"}])

    def test_select_by_heldout_and_token_cost(self):
        rows = [{"domain": d, "mutation": m, "stages": [{
            "V2": {"passed": 10, "total": 12, "tokens": 100},
            "A": {"passed": 10, "total": 12, "tokens": 50},
            "B": {"passed": 12, "total": 12, "tokens": 80}}]}
                for d,m in pilot.MUTANTS]
        rows.extend({"domain": d, "mutation": m, "stages": [{}]} for d,m in pilot.CONTROLS)
        summary = pilot.summarize(rows)
        self.assertEqual(summary["winner"], "B")
        self.assertEqual(summary["completed_chains"], summary["planned_chains"])
        self.assertEqual(summary["planned_chains"], 12)


if __name__ == "__main__":
    unittest.main()
