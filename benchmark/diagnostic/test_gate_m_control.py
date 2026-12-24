import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_m_control as control
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class EarlyControlTest(unittest.TestCase):
    requirements = [control._ORDER, control._RENAME, control._SKIP_ABSENT]

    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                path = workspace / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source)
            return run_witness(workspace, witness['code'], required_labels=labels)

    def test_ordered_local_rule_control(self):
        proposal, = control.propose('scb-migrate-configs', 1, self.requirements)
        self.assertEqual(proposal['improvement'], 'J3.data')
        self.check_proposal(proposal, self.requirements)

    def test_backup_source_path_control(self):
        requirements = [control._PATHS, control._FIRST_MATCH]
        for checkpoint in (1, 2):
            with self.subTest(checkpoint=checkpoint):
                proposal, = control.propose('scb-file-backup', checkpoint, requirements)
                self.assertEqual(proposal['improvement'], 'J3.data')
                self.assertEqual(proposal['origin_stage'], 1)
                self.check_proposal(proposal, requirements)
        self.assertEqual(control.propose('scb-file-backup', 1, requirements[:1]), [])

    def check_proposal(self, proposal, requirements):
        witness, labels, case = (proposal[key] for key in ('witness', 'required_labels', 'calibration'))
        validate_witness(witness, requirements)
        transfer = gate_calibration_cases.validate(case, labels)
        for variant in ('reference', 'alternative'):
            verdict = self.run_variant(witness, labels, case[variant])
            self.assertEqual(verdict['status'], 'ok', verdict)
        for mutation in case['mutations']:
            with self.subTest(mutation=mutation['id']):
                verdict = self.run_variant(witness, labels, mutation['files'])
                self.assertEqual(verdict['status'], 'caught', verdict)
                self.assertEqual(verdict['fact'], mutation['fact'])
        validate_witness(transfer['witness'], requirements)
        verdict = self.run_variant(transfer['witness'], transfer['required_labels'], transfer['files'])
        self.assertEqual(verdict['status'], 'ok', verdict)

    def test_requires_public_contract(self):
        self.assertEqual(control.propose('other', 1, self.requirements), [])
        self.assertEqual(control.propose('scb-migrate-configs', 0, self.requirements), [])
        self.assertEqual(control.propose('scb-migrate-configs', 1, self.requirements[:-1]), [])
        carried, = control.propose('scb-migrate-configs', 2, self.requirements)
        self.assertEqual(carried['origin_stage'], 1)


if __name__ == '__main__':
    unittest.main()
