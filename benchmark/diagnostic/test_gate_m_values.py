import unittest

import gate_calibration_cases
import gate_j_baseline
import gate_j_data
import gate_m_values as values
import test_gate_k_data
from public_witness_bank import validate_witness


class ValueGateTests(unittest.TestCase):
    run_variant = test_gate_k_data.DataGateTests.run_variant

    def test_schema_modes_and_cross_product_calibration(self):
        for task, stage, requirements, component, count in (
            ("scb-file-merger", 2, [values._SCHEMA, values._UNION, values._EXPLICIT, values._FAIL, values._ATOMIC], "M6.values", 5),
            ("scb-log-query", 3, [values._JOIN], "M7.transfer", 1),
        ):
            self.assertEqual(values.propose(task, stage - 1, requirements), [])
            self.assertEqual(values.propose(task, stage, []), [])
            cases = values.propose(task, stage, requirements)
            self.assertEqual(len(cases), count)
            for case in cases:
                self.assertEqual(case["improvement"], component)
                witness, labels, calibration = (case[field] for field in ("witness", "required_labels", "calibration"))
                validate_witness(witness, requirements)
                transfer = gate_calibration_cases.validate(calibration, labels)
                for variant in ("reference", "alternative"):
                    with self.subTest(task=task, variant=variant):
                        verdict = self.run_variant(witness, labels, calibration[variant])
                        self.assertEqual(verdict["status"], "ok", verdict)
                for mutation in calibration["mutations"]:
                    with self.subTest(task=task, mutation=mutation["id"]):
                        verdict = self.run_variant(witness, labels, mutation["files"])
                        self.assertEqual(verdict["status"], "caught", verdict)
                        self.assertEqual(verdict["fact"], mutation["fact"])
                validate_witness(transfer["witness"], requirements)
                self.assertNotEqual(witness["code"], transfer["witness"]["code"])
                verdict = self.run_variant(transfer["witness"], transfer["required_labels"], transfer["files"])
                self.assertEqual(verdict["status"], "ok", verdict)

    def test_mode_failure_does_not_obscure_other_mode_results(self):
        requirements = [values._SCHEMA, values._UNION, values._EXPLICIT]
        cases = values.propose("scb-file-merger", 2, requirements)
        default, *other_modes = cases
        self.assertEqual(default["witness"]["id"], "m6-merger-default")
        mutant = next(item["files"] for item in default["calibration"]["mutations"] if item["id"] == "ignore-typed-default")
        self.assertEqual(self.run_variant(default["witness"], default["required_labels"], mutant)["status"], "caught")
        for case in other_modes:
            self.assertEqual(self.run_variant(case["witness"], case["required_labels"], mutant)["status"], "ok")

    def test_strict_refusal_requires_public_atomicity_and_cast_policy(self):
        for requirements in ([values._SCHEMA, values._FAIL], [values._SCHEMA, values._ATOMIC]):
            proposals = values.propose("scb-file-merger", 2, requirements)
            self.assertEqual([case["witness"]["id"] for case in proposals], ["m6-merger-default"])

    def test_mutations_preserve_prior_controls(self):
        for task, stage, requirements, baseline in (
            ("scb-log-query", 3, [values._JOIN, gate_j_baseline._LOG], gate_j_baseline),
            ("scb-file-merger", 2, [values._SCHEMA, values._UNION, values._EXPLICIT, values._FAIL, values._ATOMIC, gate_j_data._INFER], gate_j_data),
        ):
            scenarios = values.propose(task, stage, requirements)
            controls = {entry["witness"]["id"]: entry for entry in baseline.propose(task, stage, requirements)}
            for scenario in scenarios:
                calibration = scenario["calibration"]
                for name in scenario["control_checks"]:
                    control = controls[name]
                    for files in [calibration["reference"], calibration["alternative"],
                                  *[mutation["files"] for mutation in calibration["mutations"]]]:
                        with self.subTest(task=task, control=name):
                            verdict = self.run_variant(control["witness"], control["required_labels"], files)
                            self.assertEqual(verdict["status"], "ok", verdict)


if __name__ == "__main__":
    unittest.main()
