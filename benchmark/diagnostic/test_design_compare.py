import json
from pathlib import Path
import unittest

import design_compare


class DesignComparisonTest(unittest.TestCase):
    def test_selection_frozen_by_ids_and_source_not_outcomes(self):
        corpus = json.loads(Path(__file__).with_name('corpus.json').read_text())
        selected = design_compare.selected(corpus)
        self.assertEqual(len(selected), 61)
        task_by_id = {task['id']: task for task in corpus['tasks']}
        self.assertEqual(36, sum(task_by_id[task]['group'] == 'slop' for task, _ in selected))
        self.assertTrue(all(stage == task_by_id[task]['stages'] for task, stage in selected))
        self.assertEqual(selected, design_compare.selected({'tasks': list(reversed(corpus['tasks']))}))

    def test_rubric_is_masked_and_keeps_correctness_separate(self):
        records = {arm: {'requirement': 'same contract', 'previous': {}, 'files': {'main.py': 'return 1'}, 'grade': {'status': 'tested','passed': 2,'total': 3}} for arm in design_compare.ARMS}
        prompt = design_compare.prompt(records, design_compare.blind_order('task'))
        self.assertIn('same contract', prompt)
        self.assertNotIn('"passed": 2', prompt)
        for arm in design_compare.ARMS:
            self.assertNotIn('"'+arm+'"', prompt)


if __name__ == '__main__':
    unittest.main()
