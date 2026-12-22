import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'diagnostic'), *sys.path]):
    import disclosure_pilot as experiment


def score(*passed):
    return {'passed': sum(passed), 'total': len(passed), 'checks': [{'pass': flag, 'error': ''} for flag in passed]}


class DisclosureTest(unittest.TestCase):
    def test_all_mechanisms_route_details_at_the_intended_phase(self):
        expected = {'A': (1, 0), 'B': (2, 1), 'C': (2, 1), 'D': (1, 3), 'E': (3, 1), 'F': (3, 1), 'G': (2, 1), 'H': (2, 0)}
        index = 'I02 D21 D79 D03'
        catalog = {key: key + '_DETAIL' for key in index.split()}
        for arm, totals in expected.items():
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as temp:
                prompts = []

                def ask(folder, prompt, schema):
                    prompts.append(prompt)
                    if 'code' not in schema['properties']:
                        answer = {'plan': 'Check ambiguity'}
                        if 'requested_rules' in schema['properties']:
                            answer['requested_rules'] = ['I02']
                    else:
                        answer = {'code': 'code', 'self_tests': '', 'requested_rules': ['I02'] if arm == 'B' else []}
                    return {'answer': answer, 'usage': {}}

                _, result = experiment.stage(Path(temp), arm, ['infer examples'], {}, index, catalog,
                                             {'public': ['PUBLIC'], 'holdout': ['SECRET']}, 'image', ask=ask,
                                             grade=lambda folder, name, checks, code, image: score(True))
                self.assertEqual((result['calls'], result['lookups']), totals)
                self.assertNotIn('SECRET', repr(prompts))
                self.assertEqual(any('I02_DETAIL' in prompt for prompt in prompts), totals[1] > 0)

    def test_repair_must_preserve_public_behavior(self):
        with tempfile.TemporaryDirectory() as temp:
            samples = iter([{'answer': {'code': 'draft'}}, {'answer': {'code': 'broken'}}])
            grades = iter([score(True, False, False), score(False, True, True), score(True)])
            candidate, result = experiment.stage(Path(temp), 'A', ['spec'], {}, '', {},
                                                 {'public': ['one', 'two', 'three'], 'holdout': ['secret']}, 'image',
                                                 ask=lambda *args: next(samples), grade=lambda *args: next(grades))
            self.assertEqual(candidate['code'], 'draft')
            self.assertFalse(result['repair_accepted'])

    def test_resume_registers_nested_tuple_tasks_without_conflict(self):
        manifest = {'tasks': ({'id': 'case', 'stages': ({'requirement': 'first'},)},)}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            first = experiment.register(path, manifest)
            second = experiment.register(path, manifest)
            self.assertEqual(first, second)
            self.assertEqual(first['tasks'][0]['stages'], [{'requirement': 'first'}])

    def test_generic_routing_uses_contract_terms_not_task_ids(self):
        self.assertEqual(experiment.deterministic_ids(['infer observations']), ['I02', 'D21', 'D79'])
        self.assertEqual(experiment.deterministic_ids(['atomic rollback']), ['D09', 'D23', 'D66'])


if __name__ == '__main__':
    unittest.main()
