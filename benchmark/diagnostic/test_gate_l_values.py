import unittest

import gate_calibration_cases
import gate_l_values as values
import test_gate_k_data
from public_witness_bank import validate_witness


class ValueGateTests(unittest.TestCase):
    run_variant = test_gate_k_data.DataGateTests.run_variant

    def test_mixed_source_calibration(self):
        requirements = [values._UNION, values._NULL]
        self.assertEqual(values.propose("other", 2, requirements), [])
        self.assertEqual(values.propose("scb-file-merger", 1, requirements), [])
        cases = values.propose("scb-file-merger", 2, requirements)
        self.assertEqual(len(cases), 2)
        for case in cases:
            self.assertEqual(case["improvement"], "L7.values")
            witness, labels, calibration = (case[field] for field in ("witness", "required_labels", "calibration"))
            with self.subTest(witness=witness["id"]):
                validate_witness(witness, requirements)
                transfer = gate_calibration_cases.validate(calibration, labels)
                for variant in ("reference", "alternative"):
                    verdict = self.run_variant(witness, labels, calibration[variant])
                    self.assertEqual(verdict["status"], "ok", verdict)
                for mutation in calibration["mutations"]:
                    verdict = self.run_variant(witness, labels, mutation["files"])
                    self.assertEqual(verdict["status"], "caught", verdict)
                    self.assertEqual(verdict["fact"], mutation["fact"])
                verdict = self.run_variant(transfer["witness"], transfer["required_labels"], transfer["files"])
                self.assertEqual(verdict["status"], "ok", verdict)


if __name__ == "__main__":
    unittest.main()
