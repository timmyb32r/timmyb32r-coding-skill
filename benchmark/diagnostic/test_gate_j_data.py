import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_data as data
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class DataGateTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_scenario_calibration(self):
        for task, checkpoint, requirements, origins in (
            ("scb-file-query-tool", 5, [data._DECIMAL_SUM], [1]),
            ("scb-file-merger", 4, [data._INFER, data._NESTED], [1, 4]),
            ("scb-etl-pipeline", 5, [data._RENAME, data._BRANCH, data._COMPOSE], [2, 3, 5]),
            ("scb-log-query", 5, [data._CANON, data._CORRELATION], [4, 5]),
        ):
            cases = data.propose(task, checkpoint, requirements)
            self.assertEqual([case["origin_stage"] for case in cases], origins)
            self.assertEqual(data.propose(task, 0, requirements), [])
            self.assertEqual(data.propose(task, checkpoint, []), [])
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
