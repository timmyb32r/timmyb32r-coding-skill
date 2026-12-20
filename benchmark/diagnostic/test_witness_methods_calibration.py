import unittest
from unittest.mock import patch

import witness_methods_calibration as calibration


class CalibrationTest(unittest.TestCase):
    def test_all_mutants_and_correct_alternatives(self):
        self.assertEqual(len(calibration.CASES), 4)
        self.assertEqual(sum(len(case.mutations) for case in calibration.CASES), 12)
        calibration.verify()

    def test_correct_alternative_must_change_the_representation(self):
        original = calibration.Case.files

        def identical_alternative(case, variant):
            return original(case, "reference" if variant == "alternative" else variant)

        with patch.object(calibration.Case, "files", identical_alternative):
            with self.assertRaisesRegex(ValueError, "Indistinguishable alternative"):
                calibration.verify()


if __name__ == "__main__":
    unittest.main()
