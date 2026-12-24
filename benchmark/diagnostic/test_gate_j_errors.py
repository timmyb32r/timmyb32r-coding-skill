import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_errors as errors
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class ErrorGateTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_scenario_calibration(self):
        for task, checkpoint, requirements, origins in (
            ("scb-file-merger", 4, [errors._NESTED_KEY], [4]),
            ("scb-etl-pipeline", 5, [errors._UNKNOWN_OP, errors._MISSING_COLUMN, errors._BRANCH_PATH,
                                     errors._UNKNOWN_DEF, errors._UNKNOWN_NAMESPACE], [1, 2, 3, 4, 5]),
            ("scb-log-query", 5, [errors._STRICT], [4]),
            ("scb-migrate-configs", 5, [errors._VALIDATION], [5]),
        ):
            cases = errors.propose(task, checkpoint, requirements)
            self.assertEqual([case["origin_stage"] for case in cases], origins)
            self.assertEqual(errors.propose(task, 0, requirements), [])
            self.assertEqual(errors.propose(task, checkpoint, []), [])
            for scenario in cases:
                witness, labels, calibration = (scenario[key] for key in ("witness", "required_labels", "calibration"))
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
                    validate_witness(transfer["witness"], requirements)
                    self.assertNotEqual(transfer["witness"]["code"], witness["code"])
                    verdict = self.run_variant(transfer["witness"], transfer["required_labels"], transfer["files"])
                    self.assertEqual(verdict["status"], "ok", verdict)


if __name__ == "__main__":
    unittest.main()
