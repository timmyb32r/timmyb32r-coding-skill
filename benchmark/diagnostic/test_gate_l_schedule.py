import unittest

import gate_calibration_cases
import gate_l_schedule as schedule
import test_gate_k_data
from public_witness_bank import validate_witness


class ScheduleGateTests(unittest.TestCase):
    run_variant = test_gate_k_data.DataGateTests.run_variant

    def test_recurring_calibration(self):
        requirements = [schedule._DAILY, schedule._WEEKLY, schedule._WINDOW]
        self.assertEqual(schedule.propose("other", 1, requirements), [])
        self.assertEqual(schedule.propose("scb-file-backup", 1, requirements[:1]), [])
        case, = schedule.propose("scb-file-backup", 1, requirements)
        self.assertEqual(case["improvement"], "L4.schedule")
        witness, labels, calibration = (case[field] for field in ("witness", "required_labels", "calibration"))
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
