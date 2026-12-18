from array import array
import unittest

import adjudicate_reviews


class AdjudicationTest(unittest.TestCase):
    def test_numeric_label_conversion_rejects_valid_letters(self):
        with self.assertRaises(ValueError):
            int('Ab01')

    def test_nonnegative_adjustment_can_leave_negative_stock(self):
        stock, adjustment = -5, 2
        self.assertGreaterEqual(adjustment, 0)
        self.assertLess(stock + adjustment, 0)

    def test_replacing_stop_iteration_loses_value(self):
        original = StopIteration(42)
        replacement = StopIteration()
        self.assertEqual(original.value, 42)
        self.assertIsNone(replacement.value)

    def test_multibyte_buffer_slice_is_not_three_bytes(self):
        values = array('H', [1, 2, 3, 4])
        self.assertEqual(len(bytes(memoryview(values)[:3])), 3 * values.itemsize)
        self.assertEqual(len(bytes(memoryview(values).cast('B')[:3])), 3)

    def test_adjudication_checks_exact_claim_before_remapping(self):
        case = {'case': {'task': 'contract', 'defects': {}}, 'clean': {'task': 'clean', 'defects': {}}}
        claim = {'finding': 'reason', 'defect': None, 'reason': 'concrete'}
        assessments = {arm: {'case': [dict(claim)], 'clean': []} for arm in adjudicate_reviews.ARMS}
        addition = {'rubric_additions': {'case': {'new': 'confirmed'}}, 'claims': [
            {'arm': arm, 'case': 'case', 'index': 1, 'finding_sha256': adjudicate_reviews.digest(claim), 'defect': 'new'} for arm in assessments]}
        scores = adjudicate_reviews.corrected(case, assessments, addition)
        self.assertTrue(all(score['true_positives'] == 1 and score['false_positives'] == 0 for score in scores.values()))
        assessments['current']['case'][0]['finding'] = 'changed'
        with self.assertRaises(ValueError):
            adjudicate_reviews.corrected(case, assessments, addition)


if __name__ == '__main__':
    unittest.main()
