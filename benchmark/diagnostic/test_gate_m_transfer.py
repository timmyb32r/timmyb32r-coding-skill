import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_m_transfer as transfer
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class RecurringJobTransferTest(unittest.TestCase):
    requirements = [transfer._DAILY, transfer._WEEKLY, transfer._WINDOW, transfer._EXECUTION]

    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness['code'], required_labels=labels)

    def test_coincident_jobs_and_calibration(self):
        proposal, = transfer.propose('scb-file-backup', 1, self.requirements)
        self.assertEqual(proposal['improvement'], 'M7.transfer')
        self.assertEqual(proposal['origin_stage'], 1)
        witness, labels, case = (proposal[key] for key in ('witness', 'required_labels', 'calibration'))
        validate_witness(witness, self.requirements)
        changed = gate_calibration_cases.validate(case, labels)
        for variant in ('reference', 'alternative'):
            with self.subTest(variant=variant):
                verdict = self.run_variant(witness, labels, case[variant])
                self.assertEqual(verdict['status'], 'ok', verdict)
        for mutation in case['mutations']:
            with self.subTest(mutation=mutation['id']):
                verdict = self.run_variant(witness, labels, mutation['files'])
                self.assertEqual(verdict['status'], 'caught', verdict)
                self.assertEqual(verdict['fact'], mutation['fact'])
        validate_witness(changed['witness'], self.requirements)
        verdict = self.run_variant(changed['witness'], changed['required_labels'], changed['files'])
        self.assertEqual(verdict['status'], 'ok', verdict)

    def test_stage_and_public_basis(self):
        self.assertEqual(transfer.propose('other', 1, self.requirements), [])
        self.assertEqual(transfer.propose('scb-file-backup', 0, self.requirements), [])
        self.assertEqual(transfer.propose('scb-file-backup', 1, self.requirements[:-1]), [])
        proposal, = transfer.propose('scb-file-backup', 3, self.requirements)
        self.assertEqual(proposal['origin_stage'], 1)
        self.assertIn('k5-backup-modes', proposal['control_checks'])


if __name__ == '__main__':
    unittest.main()
