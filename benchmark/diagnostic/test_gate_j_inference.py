import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_inference as inference
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class InferenceTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_inference(self):
        task = "scb-dynamic-buffer"
        for stage, requirement in ((1, inference._ROWWISE), (2, inference._STATEFUL)):
            with self.subTest(stage=stage):
                self.assertEqual(inference.propose("other", stage, [requirement]), [])
                self.assertEqual(inference.propose(task, stage, []), [])
                proposal, = inference.propose(task, stage, [requirement])
                self.assertEqual(proposal["improvement"], "J6.inference")
                witness, labels, case = (proposal[key] for key in ("witness", "required_labels", "calibration"))
                validate_witness(witness, [requirement])
                transfer = gate_calibration_cases.validate(case, labels)
                for name in ("reference", "alternative"):
                    verdict = self.run_variant(witness, labels, case[name])
                    self.assertEqual(verdict["status"], "ok", verdict)
                for mutation in case["mutations"]:
                    verdict = self.run_variant(witness, labels, mutation["files"])
                    self.assertEqual(verdict["status"], "caught", verdict)
                    self.assertEqual(verdict["fact"], mutation["fact"])
                validate_witness(transfer["witness"], [requirement])
                verdict = self.run_variant(transfer["witness"], labels, transfer["files"])
                self.assertEqual(verdict["status"], "ok", verdict)
        self.assertIn("known-row-consistency", inference.propose(task, 1, [inference._ROWWISE])[0]["required_labels"])
        self.assertNotIn("known-row-consistency", inference.propose(task, 4, [inference._STATEFUL])[0]["required_labels"])
