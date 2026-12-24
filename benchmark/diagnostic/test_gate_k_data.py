import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_baseline
import gate_j_data
import gate_k_data as data
import gate_merger_transfer
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class DataGateTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                (workspace / name).write_text(source, encoding="utf-8")
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_scenario_calibration(self):
        for task, checkpoint, requirements, expected in (
            ("scb-file-backup", 4, [data._WINDOW], [("K4a.boundaries", 1)]),
            ("scb-log-query", 2, [data._GROUP_TYPES], [("K4b.values", 2)]),
            ("scb-log-query", 5, [data._GROUP_TYPES], [("K4b.values", 2)]),
            ("scb-file-merger", 4, [data._DUPLICATES, data._KEEP_STRING, data._LOOSE_NUMERIC],
             [("K4a.boundaries", 2), ("K4b.values", 1), ("K4b.values", 1)]),
        ):
            cases = data.propose(task, checkpoint, requirements)
            self.assertEqual([(case["improvement"], case["origin_stage"]) for case in cases], expected)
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

    def test_calibration_variants_against_earlier_public_controls(self):
        tasks = {
            "scb-file-backup": [data._WINDOW, gate_j_baseline._BACKUP],
            "scb-log-query": [data._GROUP_TYPES, gate_j_baseline._LOG],
            "scb-file-merger": [data._DUPLICATES, data._KEEP_STRING, data._LOOSE_NUMERIC,
                                 gate_merger_transfer._STABLE, gate_merger_transfer._SCHEMA,
                                 gate_merger_transfer._MIXED, gate_j_data._INFER],
        }
        for task, requirements in tasks.items():
            controls = (gate_j_baseline.propose(task, 4, requirements) +
                        gate_j_data.propose(task, 4, requirements))
            if task == "scb-file-merger":
                controls.extend(gate_merger_transfer.propose(4, requirements))
            by_id = {control["witness"]["id"]: control for control in controls}
            for case in data.propose(task, 4, requirements):
                self.assertTrue(case["control_checks"])
                calibration = case["calibration"]
                variants = {"reference": calibration["reference"], "alternative": calibration["alternative"]}
                variants.update({mutation["id"]: mutation["files"] for mutation in calibration["mutations"]})
                for control_id in case["control_checks"]:
                    control = by_id[control_id]
                    for variant, files in variants.items():
                        with self.subTest(witness=case["witness"]["id"], control=control_id, variant=variant):
                            verdict = self.run_variant(control["witness"], control["required_labels"], files)
                            self.assertEqual(verdict["status"], "ok", verdict)

    def test_stage_one_merger_excludes_later_contract(self):
        cases = data.propose("scb-file-merger", 1, [data._DUPLICATES, data._KEEP_STRING, data._LOOSE_NUMERIC])
        self.assertEqual([case["witness"]["id"] for case in cases], ["k4b-merger-text", "k4b-merger-loose-numeric"])


if __name__ == "__main__":
    unittest.main()
