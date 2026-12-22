import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "diagnostic"), *sys.path]):
    import profile_ablation_run as pilot


def receipt(code, rules=()):
    return {'answer': {'code': code, 'self_tests': '', 'requested_rules': list(rules)},
            'usage': {'input_tokens': 2, 'output_tokens': 1}}


def result(*flags):
    return {'passed': sum(flags), 'total': len(flags),
            'checks': [{'pass': flag, **({'error': 'failure'} if not flag else {})} for flag in flags]}


class PilotTest(unittest.TestCase):
    def test_exact_lookup_once(self):
        samples = [receipt('draft', ['D1', 'D1', 'MISSING9', 'D2', 'D3']), receipt('updated', ['D3'])]
        with patch.object(pilot.base, 'ask', side_effect=samples) as ask:
            returned, tokens, details, count = pilot.author_receipt(Path('/unused'), 'prompt',
                'D1 D2 D3', {'D1': 'exact one', 'D2': 'exact two', 'D3': 'exact three'}, pilot.SCHEMA)
        self.assertEqual(returned, samples[-1])
        self.assertEqual((tokens, details, count), (6, {'D1': 'exact one', 'D2': 'exact two'}, 1))
        self.assertEqual(ask.call_count, 2)
        self.assertIn('exact one', ask.call_args.args[1])
        self.assertNotIn('exact three', ask.call_args.args[1])

    def test_one_public_repair_without_holdout_leak(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch.object(pilot.base, 'ask', side_effect=[receipt('draft'), receipt('fixed')]) as ask, \
                 patch.object(pilot, 'grade', side_effect=[result(True, False), result(True, True),
                                                            result(False), result(True)]) as grade:
                final, outcome = pilot.evaluate_stage(folder, ['spec'], {}, '', {},
                    {'public': ['show', 'show-failure'], 'holdout': ['SECRET']}, 'image')
            self.assertEqual(final['code'], 'fixed')
            self.assertEqual((outcome['first_passed'], outcome['final_passed'], outcome['repairs']), (0, 1, 1))
            self.assertNotIn('SECRET', repr(ask.call_args_list))
            self.assertEqual([x.args[1] for x in grade.call_args_list],
                ['public', 'public', 'holdout-first', 'holdout-final'])

    def test_public_regressions_reject_repair(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(pilot.base, 'ask', side_effect=[receipt('draft'), receipt('bad')]), \
                 patch.object(pilot, 'grade', side_effect=[result(True, False, False),
                                                            result(False, True, True), result(True)]):
                final, outcome = pilot.evaluate_stage(Path(temp), ['spec'], {}, '', {},
                    {'public': ['a', 'b', 'c'], 'holdout': ['d']}, 'image')
            self.assertEqual(final['code'], 'draft')
            self.assertFalse(outcome['repair_accepted'])

    def test_selection_equal_weights_and_token_tiebreak(self):
        def stage(passed, total, tokens):
            return {'first_passed': passed, 'final_passed': passed, 'total': total, 'tokens': tokens,
                    'lookups': 0, 'repairs': 0, 'repair_accepted': False}
        rows = [dict(arm='A', domain='d', repeat=1, stages=[stage(1,1,3),stage(0,100,3)]),
                dict(arm='B', domain='d', repeat=1, stages=[stage(0,1,1),stage(100,100,1)])]
        summary = pilot.summarize(rows, ('A','B'))
        self.assertEqual(summary['winner'], 'B')
        self.assertEqual(summary['totals']['A']['final_fraction'], .5)


if __name__ == '__main__':
    unittest.main()
