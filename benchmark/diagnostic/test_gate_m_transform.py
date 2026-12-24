import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_m_transform as transform
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class StatePropertyTest(unittest.TestCase):
    requirements = [transform._STATE, transform._COUNTER, transform._BUFFER, transform._RESUME, transform._NEIGHBOR]

    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness['code'], required_labels=labels)

    def test_comparisons_and_calibration(self):
        proposals = transform.propose('scb-dynamic-buffer', 2, self.requirements)
        self.assertEqual(len(proposals), 8)
        for proposal in proposals:
            witness, labels, case = (proposal[key] for key in ('witness', 'required_labels', 'calibration'))
            validate_witness(witness, self.requirements)
            transfer = gate_calibration_cases.validate(case, labels)
            for variant in ('reference', 'alternative'):
                with self.subTest(witness=witness['id'], variant=variant):
                    verdict = self.run_variant(witness, labels, case[variant])
                    self.assertEqual(verdict['status'], 'ok', verdict)
            for mutation in case['mutations']:
                with self.subTest(witness=witness['id'], variant=mutation['id']):
                    verdict = self.run_variant(witness, labels, mutation['files'])
                    self.assertEqual(verdict['status'], 'caught', verdict)
                    self.assertEqual(verdict['fact'], mutation['fact'])
            with self.subTest(witness=witness['id'], variant='transfer'):
                validate_witness(transfer['witness'], self.requirements)
                verdict = self.run_variant(transfer['witness'], transfer['required_labels'], transfer['files'])
                self.assertEqual(verdict['status'], 'ok', verdict)

    def test_public_basis_and_retirement(self):
        self.assertEqual(transform.propose('other', 2, self.requirements), [])
        self.assertEqual(transform.propose('scb-dynamic-buffer', 1, self.requirements), [])
        self.assertEqual(transform.propose('scb-dynamic-buffer', 2, []), [])
        self.assertEqual(transform.propose('scb-dynamic-buffer', 2, [transform._BUFFER]), [])
        later = transform.propose('scb-dynamic-buffer', 4, self.requirements)
        retirement = next(case for case in later if case.get('retire'))
        self.assertEqual(retirement['check'], 'm4-state-prefix')
        self.assertEqual({case['improvement'] for case in later}, {'M4.transform'})


if __name__ == '__main__':
    unittest.main()
