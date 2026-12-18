import unittest
import audit_index


class AuditIndexTest(unittest.TestCase):
    def test_every_failed_stage_and_judge_only_finding_is_accounted_for(self):
        findings, failures = audit_index.checked_join()
        self.assertEqual(len(failures), 207)
        self.assertEqual(len(findings), 139)
        self.assertEqual(len({(task, stage) for task, stage, _, _ in findings}), 85)
        self.assertTrue(all(row['status'] for row in failures.values()))
        self.assertEqual(sum(audit_index.grouped_failures(failures).values()), 207)


if __name__ == '__main__':
    unittest.main()
