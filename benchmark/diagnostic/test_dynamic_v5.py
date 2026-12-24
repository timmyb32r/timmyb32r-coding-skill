"""Offline workflow regressions for the four-stage Dynamic Buffer runner."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dynamic_v5 as dynamic


def submission(code):
    return {'files': {'main.py': code}, 'invalid': None}


def witness(identifier):
    return {'id': identifier, 'requirement': 'public', 'description': 'contract',
            'code': f'run_cli(); check(True, {identifier!r}, {identifier!r})'}


def observation(identifier, status):
    return {'id': identifier, 'status': status}


class DynamicWorkflowTest(unittest.TestCase):
    def test_observe_history_keeps_legacy_output_and_retries_pair(self):
        task = {'id': 'example', 'name': 'example', 'stages': 2}
        x, y = witness('x'), witness('y')
        draft, repair = submission('second'), submission('repair')
        outcomes = {'first': [('x', 'ok')], 'second': [('x', 'timeout'), ('y', 'caught')],
                    'repair': [('x', 'timeout'), ('y', 'ok')]}

        def public(folder, name, pair, policy, model, *, strict=False):
            code = pair['input']['draft_files']['main.py']
            return {'entry': 'present', 'semantic_witnesses': [observation(i, s) for i, s in outcomes[code]]}

        empty = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.slop, 'stage', return_value={'requirement': 'public'}), \
             patch.object(dynamic.run, 'independent_review', return_value=empty), \
             patch.object(dynamic.run, 'grade', return_value={'passed': 1, 'total': 1}):
            reports = []
            for mode in (False, True):
                root = Path(directory)/str(mode)
                with patch.object(dynamic.run, 'ROOT', root), \
                     patch.object(dynamic.run, 'wait_bank', side_effect=[([x], [], []), ([x, y], [], [])]), \
                     patch.object(dynamic, 'candidate', side_effect=[submission('first'), draft, repair]), \
                     patch.object(dynamic.run, 'public_diagnostics', side_effect=public) as checks:
                    options = {'observe_history': True} if mode else {}
                    dynamic.chain(task, 'current', 1, '', 'A', **options)
                    stage = root/'runs/current/1/example/2'
                    result = dynamic.d.read(stage/'result.json')
                    self.assertTrue(result['repaired'])
                    self.assertEqual(result['unresolved_prior_regressions'], [])
                    self.assertEqual(dynamic.d.read(stage/'final.json'), repair)
                    reports.append(dynamic.d.read(stage/'carry.json'))
                    expected = ['public', 'public', 'revision-1-public']
                    if mode:
                        expected += ['revision-1-retry-before', 'revision-1-retry-after']
                        history = dynamic.d.read(stage/'revision-1-history.json')
                        self.assertTrue(history['old']['accepted'])
                        self.assertFalse(history['proposed']['accepted'])
                        self.assertEqual(history['retry']['after']['unverified'], ['semantic_witnesses:x'])
                    self.assertEqual([call.args[1] for call in checks.call_args_list], expected)
            self.assertEqual(*reports)

    def test_method_fingerprint_includes_required_reference_comparisons(self):
        method = dict(witness('M08'), method_data='{}', reference_checks=[[1, 'total'], [2, 'total']])
        identity = 'method_checks:M08'
        original = dynamic.history_catalog([], [method], [])[identity]['fingerprint']
        unchanged = dict(method, description='Updated explanation')
        self.assertEqual(dynamic.history_catalog([], [unchanged], [])[identity]['fingerprint'], original)
        for required in ([[1, 'total']], [[1, 'total'], [2, 'other']],
                         [[1, 'total'], [2, 'total'], [2, 'total']]):
            with self.subTest(required=required):
                changed = dict(method, reference_checks=required)
                self.assertNotEqual(dynamic.history_catalog([], [changed], [])[identity]['fingerprint'], original)

    def test_method_history_rejects_drift_in_protected_reference_comparisons(self):
        method = dict(witness('M08'), method_data='{}', reference_checks=[[1, 'total'], [2, 'total']])
        identity = 'method_checks:M08'
        catalog = dynamic.history_catalog([], [method], [])
        changes = dynamic.history_changes([], {}, catalog, ['public'], 1)
        protected = dynamic.compare_history([], changes, [
            {'id': identity, 'fingerprint': catalog[identity]['fingerprint'], 'status': 'ok'},
        ])['next_protected']
        self.assertEqual(dynamic.history_changes(protected, catalog, catalog, ['public'], 2), [])
        changed = dict(method, reference_checks=[[1, 'total']])
        current = dynamic.history_catalog([], [changed], [])
        with self.assertRaisesRegex(ValueError, 'Independent check changed without replacement: method_checks:M08'):
            dynamic.history_changes(protected, catalog, current, ['public'], 2)

    def test_replay_decision_distinguishes_loss_gap_recovery_and_retirement(self):
        x, y = witness('x'), witness('y')
        catalog = dynamic.history_catalog([x, y], [], [])
        checks = list(catalog.values())
        protected = [{'id': 'semantic_witnesses:x', 'fingerprint': catalog['semantic_witnesses:x']['fingerprint']}]
        changes = dynamic.history_changes(protected, catalog, catalog, ['public'], 2)

        def feedback(x_status, y_status, extras=()):
            return {'semantic_witnesses': [observation('x', x_status), observation('y', y_status), *extras]}

        before = feedback('timeout', 'caught')
        for status, accepted, reason, retry_needed in (
            ('caught', False, 'confirmed history loss', False),
            ('timeout', False, 'history obligations unverified', True),
            ('ok', True, '', True),
        ):
            with self.subTest(status=status):
                after = feedback(status, 'ok')
                original = dynamic.replay_repair(protected, changes, checks, before, after)
                self.assertEqual(original['retry_needed'], retry_needed)
                kwargs = {'retry_before': before, 'retry_after': after} if retry_needed else {}
                result = dynamic.replay_repair(protected, changes, checks, before, after, **kwargs)
                self.assertTrue(result['old']['accepted'])
                self.assertEqual(result['proposed']['accepted'], accepted)
                self.assertEqual(result['difference_reason'], reason)
                self.assertEqual(result['initial'], original['initial'])

        retired = [dict(protected[0], action='retire', stage=3, reason='explicit supersession'), *changes]
        result = dynamic.replay_repair(protected, retired, [catalog['semantic_witnesses:y']],
                                       before, feedback('caught', 'ok'))
        self.assertTrue(result['proposed']['accepted'])
        self.assertEqual(result['initial']['before']['retired'], ['semantic_witnesses:x'])
        self.assertFalse(result['retry_needed'])

        extras_before = [observation('model-hypothesis-z', 'caught'), observation('candidate-self-tests', 'caught')]
        extras_after = [observation('model-hypothesis-z', 'ok'), observation('candidate-self-tests', 'ok')]
        empty_prior = dynamic.replay_repair(protected, changes, checks, feedback('ok', 'caught', extras_before),
                                           feedback('ok', 'caught', extras_after))
        self.assertFalse(empty_prior['proposed']['accepted'])
        self.assertEqual(empty_prior['proposed']['reason'], 'no confirmed target fix')

    def test_history_resumes_after_two_stages_and_retains_loss_with_valid_tree(self):
        task = {'id': 'example', 'name': 'example', 'stages': 2}
        x, y = witness('x'), witness('y')
        toggle = dict(witness('toggle'), description='toggle rising edge')
        outcomes = {'first': [('x', 'ok'), ('toggle', 'ok')],
                    'second': [('toggle', 'ok'), ('y', 'ok')],
                    'third': [('x', 'caught'), ('y', 'ok')]}

        def public(folder, name, pair, policy, model, *, strict=False):
            code = pair['input']['draft_files']['main.py']
            return {'entry': 'present', 'semantic_witnesses': [observation(i, s) for i, s in outcomes[code]]}

        empty = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        invalid = {'files': {}, 'invalid': 'invalid revision'}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.run, 'ROOT', Path(directory)), \
             patch.object(dynamic.slop, 'stage', return_value={'requirement': 'public'}), \
             patch.object(dynamic.run, 'public_diagnostics', side_effect=public), \
             patch.object(dynamic.run, 'independent_review', return_value=empty), \
             patch.object(dynamic.run, 'grade', return_value={'passed': 1, 'total': 1}):
            with patch.object(dynamic.run, 'wait_bank', side_effect=[([x, toggle], [], []), ([toggle, y], [], [])]), \
                 patch.object(dynamic, 'candidate', side_effect=[submission('first'), submission('second')]):
                dynamic.chain(task, 'current', 1, '', 'A', observe_history=True)
            root = Path(directory)/'runs/current/1/example'
            stage2 = dynamic.d.read(root/'2/gate-history.json')
            self.assertEqual(stage2['final']['unverified'], ['semantic_witnesses:x'])
            with patch.object(dynamic.run, 'wait_bank', return_value=([x, y], [], [])), \
                 patch.object(dynamic, 'candidate', side_effect=[submission('third'), invalid]) as author:
                dynamic.chain(dict(task, stages=3), 'current', 1, '', 'A', observe_history=True)
                self.assertEqual(author.call_count, 2)
            stage3 = dynamic.d.read(root/'3/gate-history.json')
            self.assertEqual(stage3['draft']['retired'], ['semantic_witnesses:toggle'])
            self.assertEqual(stage3['final']['lost'], ['semantic_witnesses:x'])
            self.assertEqual(stage3['origin'], 3)
            self.assertEqual(dynamic.d.read(root/'3/carry.json')['files'], submission('third')['files'])
            with patch.object(dynamic, 'candidate', side_effect=AssertionError('repeated call')), \
                 patch.object(dynamic.run, 'wait_bank', side_effect=AssertionError('repeated bank')):
                dynamic.chain(dict(task, stages=3), 'current', 1, '', 'A', observe_history=True)
            self.assertEqual(dynamic.d.read(root/'2/gate-history.json'), stage2)
            self.assertEqual(dynamic.d.read(root/'3/gate-history.json'), stage3)

    def test_incomplete_pilot_cannot_select_policy(self):
        pilot = {'winner': 'B', 'completed_chains': 9, 'planned_chains': 12,
                 'totals': {'V2': {'passed': 30}, 'A': {'passed': 30}, 'B': {'passed': 31}}}
        with self.assertRaises(ValueError):
            dynamic.policy_from_pilot(pilot)
        self.assertEqual(dynamic.policy_from_pilot({**pilot, 'completed_chains': 12}), 'B')

    def test_stress_pilot_breaks_clean_policy_tie(self):
        base = {'winner': 'A', 'completed_chains': 12, 'planned_chains': 12,
                'totals': {'V2': {'passed': 40}, 'A': {'passed': 40}, 'B': {'passed': 40}}}
        with self.assertRaisesRegex(ValueError, 'stress repair pilot'):
            dynamic.policy_from_pilot(base)
        stress = {**base, 'winner': 'B'}
        self.assertEqual(dynamic.policy_from_pilot(base, stress), 'B')
        self.assertEqual(dynamic.policy_from_pilot({**base, 'totals': {**base['totals'], 'A': {'passed': 41}}}, stress), 'A')

    def test_pilot_guidance_must_match_frozen_benchmark_arms(self):
        profiles = {'baseline': 'old', 'current': 'new'}
        manifest = {'guidance_sha': dynamic.run.digest({'V2': 'old', 'A': 'new', 'B': 'new'}),
                    'model': dynamic.d.model.MODEL, 'effort': dynamic.d.model.EFFORT}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            dynamic.d.record(path/'manifest.json', manifest)
            self.assertEqual(dynamic.verify_pilot_guidance(path, profiles), dynamic.run.digest(manifest))
            with self.assertRaises(ValueError):
                dynamic.verify_pilot_guidance(path, {**profiles, 'current': 'modified'})

    def test_preserve_verified_review_and_reject_regression_then_fix(self):
        task = {'id': 'example', 'name': 'example', 'stages': 2}
        carried = witness('review-old')
        repair1, repair2 = submission('bad repair'), submission('good repair')
        check_sets = {
            'first': [('review-old','ok')],
            'second': [('review-old','caught'), ('new','ok')],
            'bad repair': [('review-old','ok'), ('new','caught')],
            'good repair': [('review-old','ok'), ('new','ok')],
        }
        def checks(folder, name, pair, policy, model, *, strict=False):
            code = pair['input']['draft_files']['main.py']
            ids = {w['id'] for w in pair['witnesses']}
            return {'entry': 'present', 'semantic_witnesses': [observation(i,s) for i,s in check_sets[code] if i in ids]}

        review1 = {'witnesses': [carried], 'rejected': [], 'semantic_witnesses': [observation('review-old','ok')]}
        empty = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        grade = {'passed': 1, 'total': 1, 'status': 'tested'}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.run,'ROOT',Path(directory)), \
             patch.object(dynamic.slop,'stage',return_value={'requirement':'public'}), \
             patch.object(dynamic.run,'wait_bank',side_effect=[([], [], []), ([witness('new')], [], [])]), \
             patch.object(dynamic,'candidate',side_effect=[submission('first'),submission('second'),repair1,repair2]) as author, \
             patch.object(dynamic.run,'public_diagnostics',side_effect=checks), \
             patch.object(dynamic.run,'independent_review',side_effect=[review1,empty]), \
             patch.object(dynamic.run,'grade',return_value=grade) as grader:
            dynamic.chain(task,'current',1,'','B')
            folder = Path(directory)/'runs/current/1/example/2'
            data = dynamic.d.read(folder/'result.json')
            self.assertEqual(data['unresolved_prior_regressions'], [])
            self.assertEqual([x['accepted'] for x in data['repairs']], [False, True])
            self.assertEqual(dynamic.d.read(folder/'final.json'), repair2)
            self.assertIn('review-old',author.call_args_list[2].args[2])
            self.assertEqual(grader.call_count,3)
            with patch.object(dynamic,'candidate',side_effect=AssertionError('repeated call')):
                dynamic.chain(task,'current',1,'','B')

    def test_repair_keeps_draft_when_passing_check_becomes_unverified(self):
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        before = {'entry': 'present', 'semantic_witnesses': [observation('target', 'caught'), observation('protected', 'ok')]}
        after = {'entry': 'present', 'semantic_witnesses': [observation('target', 'ok'), observation('protected', 'timeout')]}
        review = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        def public(folder, name, pair, policy, model, *, strict=False):
            return before if pair['input']['draft_files']['main.py'] == 'draft' else after
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.run,'ROOT',Path(directory)), \
             patch.object(dynamic.slop,'stage',return_value={'requirement':'public'}), \
             patch.object(dynamic.run,'wait_bank',return_value=([], [], [])), \
             patch.object(dynamic,'candidate',side_effect=[submission('draft'),submission('repair')]) as author, \
             patch.object(dynamic.run,'public_diagnostics',side_effect=public) as checks, \
             patch.object(dynamic.run,'independent_review',return_value=review), \
             patch.object(dynamic.run,'grade',return_value={'passed':0,'total':1}):
            dynamic.chain(task,'current',1,'','A')
            folder = Path(directory)/'runs/current/1/example/1'
            result = dynamic.d.read(folder/'result.json')
            self.assertFalse(result['repaired'])
            self.assertEqual(dynamic.d.read(folder/'final.json'), submission('draft'))
            self.assertEqual([call.args[1] for call in checks.call_args_list],
                             ['public', 'revision-1-public', 'revision-1-retry-before', 'revision-1-retry-after'])
            self.assertIn('protected_checks', author.call_args_list[1].args[2])

    def test_historical_mode_preserves_previous_acceptance(self):
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        before = {'entry': 'present', 'semantic_witnesses': [observation('target', 'caught'), observation('protected', 'ok')]}
        after = {'entry': 'present', 'semantic_witnesses': [observation('target', 'caught'), observation('protected', 'timeout')]}
        review = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.run,'ROOT',Path(directory)), \
             patch.object(dynamic.slop,'stage',return_value={'requirement':'public'}), \
             patch.object(dynamic.run,'wait_bank',return_value=([], [], [])), \
             patch.object(dynamic,'candidate',side_effect=[submission('draft'),submission('repair')]), \
             patch.object(dynamic.run,'public_diagnostics',side_effect=[before, after]) as checks, \
             patch.object(dynamic.run,'independent_review',return_value=review), \
             patch.object(dynamic.run,'grade',return_value={'passed':0,'total':1}):
            dynamic.chain(task,'current',1,'','A',strict=False)
            result = dynamic.d.read(Path(directory)/'runs/current/1/example/1/result.json')
            self.assertTrue(result['repaired'])
            self.assertEqual(checks.call_count, 2)

    def test_revision_timeout_is_preserved_in_aggregate_report(self):
        import dynamic_v5_report as report
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        draft = submission('first')
        observed = {'entry': 'present', 'semantic_witnesses': [observation('old', 'caught')]}
        grade = {'status': 'tested', 'passed': 1, 'total': 1, 'skipped': 0, 'cases': {'a': 'pass'}}
        def candidate(folder, name, prompt, task):
            if name == 'author':
                return draft
            dynamic.d.record(folder/(name+'-timeout.json'), {'seconds': 1200})
            return {'files': {}, 'invalid': 'revision timeout'}
        review = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.run,'ROOT',Path(directory)), \
             patch.object(dynamic.slop,'stage',return_value={'requirement':'public'}), \
             patch.object(dynamic.run,'wait_bank',return_value=([], [], [])), \
             patch.object(dynamic,'candidate',side_effect=candidate), \
             patch.object(dynamic.run,'public_diagnostics',return_value=observed), \
             patch.object(dynamic.run,'independent_review',return_value=review), \
             patch.object(dynamic.run,'grade',return_value=grade):
            dynamic.chain(task,'current',1,'','B')
            row = dynamic.d.read(Path(directory)/'runs/current/1/example/1/result.json')
            self.assertTrue(row['revision_timeout'])
            self.assertEqual(report.diagnostic({('current',1,1):row}, {1:{'a'}}, 'current')['revision_timeouts'],1)

    def test_one_repair_retains_new_stage_when_prior_check_unresolved(self):
        task = {'id': 'example', 'name': 'example', 'stages': 2}
        check = witness('old')
        first, second = submission('first'), submission('second')
        bad = submission('repair invalid')
        bad['invalid'] = 'malformed answer'
        def public(folder, name, pair, policy, model, *, strict=False):
            status = 'ok' if pair['input']['draft_files']['main.py']=='first' else 'caught'
            return {'entry':'present','semantic_witnesses':[observation('old',status)]}
        empty = {'witnesses': [], 'rejected': [], 'semantic_witnesses': []}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(dynamic.run,'ROOT',Path(directory)), \
             patch.object(dynamic.slop,'stage',return_value={'requirement':'public'}), \
             patch.object(dynamic.run,'wait_bank',return_value=([check], [], [])), \
             patch.object(dynamic,'candidate',side_effect=[first,second,bad]), \
             patch.object(dynamic.run,'public_diagnostics',side_effect=public), \
             patch.object(dynamic.run,'independent_review',return_value=empty), \
             patch.object(dynamic.run,'grade',return_value={'passed':0,'total':1}):
            dynamic.chain(task,'vanilla',1,'','A')
            folder = Path(directory)/'runs/vanilla/1/example/2'
            self.assertEqual(dynamic.d.read(folder/'carry.json')['files'], second['files'])
            self.assertEqual(dynamic.d.read(folder/'result.json')['unresolved_prior_regressions'], ['semantic_witnesses:old'])


if __name__ == '__main__':
    unittest.main()
