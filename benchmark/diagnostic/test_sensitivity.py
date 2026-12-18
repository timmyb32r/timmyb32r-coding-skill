import unittest
import sensitivity


class SensitivityTest(unittest.TestCase):
    def test_exclusion_uses_original_audit_and_restores_corrected_dag(self):
        rows = []
        for task in ('scb-dag-execution', 'other', 'ordinary'):
            rows.append({'task': task, 'checkpoint': 1, 'arms': {arm: {'status': 'tested', 'green': arm == 'current'} for arm in sensitivity.ARMS}})
        failures = {('scb-dag-execution', 1): {'status': 'environment_interference'}, ('other', 1): {'status': 'contract_or_fixture_conflict'}}
        original = sensitivity.summarize({'dag_correction_applied': False, 'stage_status': rows}, failures)
        corrected = sensitivity.summarize({'dag_correction_applied': True, 'stage_status': rows}, failures)
        self.assertEqual(original['matched_after'], 1)
        self.assertEqual(corrected['matched_after'], 2)
        self.assertEqual(corrected['green_after']['current'], 2)


if __name__ == '__main__':
    unittest.main()
