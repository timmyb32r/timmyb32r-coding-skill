import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import review_eval


class ReviewEvalTests(unittest.TestCase):
    def test_pairs_have_same_contract_and_one_defective_case(self):
        cases = review_eval.holdout.load_cases(review_eval.diagnostic.REPO / 'bench/diagnostic_review_cases.json')
        self.assertEqual(len(cases), 36)
        for name in cases:
            if not name.endswith('-a'):
                continue
            good = cases[name[:-1] + 'b']
            self.assertEqual(cases[name]['task'].split('\n\n')[0], good['task'].split('\n\n')[0])
            self.assertTrue(cases[name]['defects'])
            self.assertFalse(good['defects'])

    def test_case_identifier_cannot_escape_output_directory(self):
        with TemporaryDirectory() as directory:
            for name in ('..', '../outside', '/absolute', 'folder/case', 'folder\\case'):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    review_eval.run_case(Path(directory), name, {}, {})

    def test_reviewer_does_not_get_rubric_and_judge_does_not_get_arms(self):
        case = {'task': 'contract and snippet', 'defects': {'id': 'secret rubric'}}
        profiles = {arm: 'guidance ' + arm for arm in review_eval.ARMS}
        seen = []

        def sample(path, prompt, schema, timeout):
            seen.append(prompt)
            if path.name == 'judgment.json':
                return {'answer': {alias: [] for alias in review_eval.blind_order('example')}}
            return {'answer': {'findings': ['assertion']}}

        with TemporaryDirectory() as directory, patch.object(review_eval.model, 'sample', sample):
            self.assertEqual(review_eval.run_case(Path(directory), 'example', case, profiles), {arm: [] for arm in profiles})
        self.assertEqual(len(seen), 4)
        for prompt in seen[:3]:
            self.assertNotIn('secret rubric', prompt)
        for arm in profiles:
            self.assertNotIn('guidance ' + arm, seen[3])
        self.assertIn('secret rubric', seen[3])


if __name__ == '__main__':
    unittest.main()
