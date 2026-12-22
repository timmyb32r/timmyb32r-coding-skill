import sys
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "diagnostic"), *sys.path]):
    import profile_design as design


def assessment(score):
    return {**{criterion: score for criterion in design.CRITERIA}, 'evidence': 'a concrete decision'}


def behavior(tokens):
    return {'final_fraction': 1, 'green_chains': 2, 'first_fraction': 1, 'tokens': tokens}


class DesignTest(unittest.TestCase):
    def test_blind_inputs_and_randomization(self):
        records = {arm: {'requirement': 'same contract', 'previous': {'solution.py': 'old'},
                         'files': {'solution.py': f'candidate_{ord(arm)}'}, 'grade': 'secret grade'}
                   for arm in 'ABCDEFGH'}
        first = design.assignment('domain', 1, 1, tuple(records))
        second = design.assignment('domain', 1, 2, tuple(records))
        self.assertNotEqual(first, second)
        self.assertEqual(set(first.values()), set(records))
        prompt = design.prompt(records, first)
        self.assertNotIn('secret grade', prompt)
        self.assertIn('8 anonymous implementations', prompt)
        self.assertIn('same contract', prompt)
        self.assertIn('old', prompt)
        self.assertIn('candidate_65', prompt)
        for criterion in design.CRITERIA:
            self.assertIn(criterion, prompt)

    def test_validated_scores(self):
        mapping = {'item_01': 'A'}
        receipt = {'answer': {'item_01': assessment(3)}}
        self.assertEqual(design.decoded(receipt, mapping), {'A': assessment(3)})
        receipt['answer']['item_01']['contracts'] = 5
        with self.assertRaises(ValueError):
            design.decoded(receipt, mapping)
        receipt['answer']['item_01'] = assessment(2)
        receipt['answer']['item_01']['evidence'] = ''
        with self.assertRaises(ValueError):
            design.decoded(receipt, mapping)

    def test_independent_agreement_and_fallback(self):
        pilot = {'winner': 'A', 'totals': {'A': behavior(1), 'B': behavior(2)}}
        manifest = {'pilot_sha': 'frozen'}
        rows = [{'group': f'd/1/{presentation}', 'tokens': 10,
                 'scores': {'A': assessment(2), 'B': assessment(3)}} for presentation in (1, 2)]
        result = design.select(pilot, rows, manifest)
        self.assertEqual(result['winner'], 'B')
        self.assertTrue(result['agreed'])
        rows[-1]['scores']['A'] = assessment(4)
        result = design.select(pilot, rows, manifest)
        self.assertEqual(result['winner'], 'A')
        self.assertFalse(result['agreed'])

    def test_design_cannot_override_behavior(self):
        pilot = {'winner': 'A', 'totals': {'A': behavior(1), 'B': behavior(2)}}
        pilot['totals']['B']['final_fraction'] = .9
        manifest = {'pilot_sha': 'frozen'}
        rows = [{'group': f'd/1/{presentation}', 'tokens': 10,
                 'scores': {'A': assessment(1), 'B': assessment(4)}} for presentation in (1, 2)]
        self.assertEqual(design.select(pilot, rows, manifest)['winner'], 'A')


if __name__ == '__main__':
    unittest.main()
