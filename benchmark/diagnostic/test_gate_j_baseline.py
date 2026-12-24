import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_baseline as baseline
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class BaselineGateTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                (workspace / name).write_text(source, encoding="utf-8")
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_scenario_calibration(self):
        for task, requirement, checkpoints in (
            ("scb-file-backup", baseline._BACKUP, (1, 3)),
            ("scb-log-query", baseline._LOG, (1, 3)),
            ("scb-migrate-configs", baseline._MIGRATE, (1,)),
        ):
            requirements = [requirement]
            for checkpoint in checkpoints:
                case, = baseline.propose(task, checkpoint, requirements)
                with self.subTest(task=task, checkpoint=checkpoint):
                    self.assertEqual(case["improvement"], "J0.baseline")
                    self.assertEqual(case["origin_stage"], 1)
                    witness = case["witness"]
                    labels = case["required_labels"]
                    calibration = case["calibration"]
                    validate_witness(witness, requirements)
                    transfer = gate_calibration_cases.validate(calibration, labels)
                    for variant in ("reference", "alternative"):
                        verdict = self.run_variant(witness, labels, calibration[variant])
                        self.assertEqual(verdict["status"], "ok", verdict)
                    for mutation in calibration["mutations"]:
                        verdict = self.run_variant(witness, labels, mutation["files"])
                        self.assertEqual(verdict["status"], "caught", verdict)
                        self.assertEqual(verdict["fact"], mutation["fact"])
                    validate_witness(transfer["witness"], requirements)
                    self.assertNotEqual(transfer["witness"]["code"], witness["code"])
                    verdict = self.run_variant(transfer["witness"], transfer["required_labels"], transfer["files"])
                    self.assertEqual(verdict["status"], "ok", verdict)

    def test_stage_compatibility_and_stable_identity(self):
        for task, requirement, end, changed in (
            ("scb-file-backup", baseline._BACKUP, 4, 3),
            ("scb-log-query", baseline._LOG, 5, 3),
            ("scb-migrate-configs", baseline._MIGRATE, 5, None),
        ):
            with self.subTest(task=task):
                initial, = baseline.propose(task, 1, [requirement])
                self.assertEqual(baseline.propose(task, 0, [requirement]), [])
                self.assertEqual(baseline.propose(task, end, []), [])
                previous = initial
                for checkpoint in range(2, end + 1):
                    current, = baseline.propose(task, checkpoint, [requirement])
                    self.assertEqual(current["witness"]["id"], initial["witness"]["id"])
                    self.assertEqual(current["origin_stage"], 1)
                    if checkpoint == changed:
                        self.assertNotEqual(current["witness"]["code"], previous["witness"]["code"])
                    else:
                        self.assertEqual(current, previous)
                    previous = current
        self.assertEqual(baseline.propose("other", 1, [baseline._LOG]), [])


if __name__ == "__main__":
    unittest.main()
