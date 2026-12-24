import copy
import unittest

import gate_calibration_cases
import gate_calibration
from test_gate_calibration import WITNESS, LABELS, REQUIREMENT, output_files, synthetic_evaluate, transfer_case


def calibration():
    def mutation(name, observed):
        return {"id": name, "files": {"main.py": name},
                "fact": {"phase": "semantic", "label": "count", "complete": True,
                         "expected": 2, "observed": observed}}
    return {"reference": {"main.py": "clean"}, "alternative": {"main.py": "alternative"},
            "mutations": [mutation("first", 1), mutation("second", 3)],
            "transfer": {"files": {"main.py": "transfer"}, "explanation": "Separate input"}}


class CalibrationCasesTest(unittest.TestCase):
    def test_distinct_mutations_and_transfer_required(self):
        case = calibration()
        self.assertEqual(gate_calibration_cases.validate(case, ["count"]), case["transfer"])
        duplicate = copy.deepcopy(case)
        duplicate["mutations"][1]["fact"] = duplicate["mutations"][0]["fact"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            gate_calibration_cases.validate(duplicate, ["count"])
        del case["transfer"]
        with self.assertRaisesRegex(ValueError, "transfer"):
            gate_calibration_cases.validate(case, ["count"])


    def test_legacy_fact_keeps_public_fixture_when_no_minimal_input(self):
        from test_gate_calibration import IDENTITY, receipt, verdict, fact
        row = gate_calibration.observe({**IDENTITY, "contract_fingerprint": "active"}, {}, {}, WITNESS, LABELS,
                                       run_attempt=lambda _: receipt(verdict("caught", fact(["d"]))))
        self.assertIn('["a", "b", "c", "d"]', row["signals"][0]["public"]["input"]["script"])

    def test_screen_records_transfer_and_keeps_reference_conflict_unadmitted(self):
        case = transfer_case(["c", "d"], (("repeat", ["b", "c", "d"], "repeat consumed row"),
                                          ("skip", ["d"], "skip pending row")))
        transfer = {**WITNESS, "id": "export-transfer",
                    "code": WITNESS["code"].replace('"a", "b", "c", "d"', '"x", "y", "z", "w"').replace(
                        '["c", "d"]', '["z", "w"]')}
        case["transfer"] = {"files": output_files(["z", "w"]), "witness": transfer,
                            "required_labels": ["result"], "explanation": "Separate row IDs"}
        result = gate_calibration.screen(WITNESS, LABELS, [REQUIREMENT], {}, case=case,
                                         reference_files=output_files(["d"]), evaluate=synthetic_evaluate,
                                         require_transfer=True)
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["transfer"]["status"], "ok")
        self.assertEqual(len(result["transfer"]["attempts"]), 2)
        self.assertEqual(result["conflict"]["labels"], ["result"])

if __name__ == "__main__":
    unittest.main()
