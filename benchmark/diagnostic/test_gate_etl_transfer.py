import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_etl_transfer as etl
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class EtlTransferTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_public_stage_boundaries_and_calibration(self):
        requirements = [etl._NORMALIZATION, etl._ARITHMETIC, etl._ORDERING]
        first = etl.propose(1, requirements)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["improvement"], "I3.formats")
        later = etl.propose(2, requirements)
        self.assertEqual(len(later), 3)
        self.assertEqual(first[0], later[0])
        self.assertEqual(later, etl.propose(5, requirements))
        self.assertEqual(etl.propose(5, []), [])
        self.assertEqual([p["improvement"] for p in later], ["I3.formats", "I4.transforms", "I4.transforms"])
        for p in later:
            witness, labels, case = (p[key] for key in ("witness", "required_labels", "calibration"))
            with self.subTest(witness=witness["id"]):
                validate_witness(witness, requirements)
                transfer = gate_calibration_cases.validate(case, labels)
                for variant in ("reference", "alternative"):
                    verdict = self.run_variant(witness, labels, case[variant])
                    self.assertEqual(verdict["status"], "ok", verdict)
                for mutation in case["mutations"]:
                    verdict = self.run_variant(witness, labels, mutation["files"])
                    self.assertEqual(verdict["status"], "caught", verdict)
                    self.assertEqual(verdict["fact"], mutation["fact"])
                validate_witness(transfer["witness"], requirements)
                self.assertNotEqual(transfer["witness"]["code"], witness["code"])
                verdict = self.run_variant(transfer["witness"], labels, transfer["files"])
                self.assertEqual(verdict["status"], "ok", verdict)


if __name__ == "__main__":
    unittest.main()
