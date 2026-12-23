import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_transitions as transitions
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class TransitionTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_transitions(self):
        for task, stage, requirement in (("scb-database-migration", 2, transitions._ROLLBACK),
                                         ("scb-migrate-configs", 4, transitions._COLLISION)):
            with self.subTest(task=task):
                self.assertEqual(transitions.propose(task, stage - 1, [requirement]), [])
                self.assertEqual(transitions.propose(task, stage, []), [])
                proposal, = transitions.propose(task, stage, [requirement])
                self.assertEqual(proposal, transitions.propose(task, stage + 1, [requirement])[0])
                self.assertEqual(proposal["improvement"], "J5.transitions")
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

    def test_execution_transitions(self):
        for stage, requirement in ((2, transitions._TRACKED), (6, transitions._ENVIRONMENT)):
            with self.subTest(stage=stage):
                proposal, = transitions.propose("scb-execution-server", stage, [requirement])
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
