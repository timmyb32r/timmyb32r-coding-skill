"""Offline checks for v3 policy and frozen-chain integration."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import subprocess
import clarified_run as run


class ReviewWorkflowTest(unittest.TestCase):
    def test_blind_review_carries_verified_witness_into_recheck(self):
        with tempfile.TemporaryDirectory() as directory:
            task={'id':'example','name':'example','stages':1}
            draft={'files':{'main.py':'draft'},'invalid':None}
            fixed={'files':{'main.py':'fixed'},'invalid':None}
            witness={'id':'review-a','code':'check','description':'contract'}
            observation={'id':'review-a','status':'caught','code':'check'}
            review={'witnesses':[witness],'semantic_witnesses':[observation],'rejected':[]}
            clean={'semantic_witnesses':[{**observation, 'status': 'ok'}]}
            graded={'passed':1,'total':1,'status':'tested'}
            calls=[]
            def public(folder,name,pair,policy,model_witnesses):
                calls.append((name,pair['witnesses'],policy,model_witnesses))
                run.d.record(folder/(name+'-model.json'), [])
                return clean if name == 'revision-public' else {'semantic_witnesses': []}
            with patch.object(run,'ROOT',Path(directory)), \
                 patch.object(run.slop,'stage',return_value={'requirement':'public'}), \
                 patch.object(run.slop,'_assets',return_value=[]), \
                 patch.object(run,'wait_bank',return_value=([],[],[{'id':'model-contract-x'}])), \
                 patch.object(run,'sample',side_effect=[{},{}]), \
                 patch.object(run.fr,'candidate_from_sample',side_effect=[draft,fixed]), \
                 patch.object(run,'public_diagnostics',side_effect=public), \
                 patch.object(run,'independent_review',return_value=review), \
                 patch.object(run,'grade',return_value=graded):
                run.chain(task,'vanilla',1,'','B')
            result=run.d.read(Path(directory)/'runs/vanilla/1/example/1/result.json')
            self.assertTrue(result['repaired'])
            self.assertEqual(calls,[('public',[],'B',[{'id':'model-contract-x'}]),
                                    ('revision-public',[witness],'B',[{'id':'model-contract-x'}])])

    def test_final_observations_follow_the_promoted_candidate(self):
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        draft = {'files': {'main.py': 'draft'}, 'invalid': None}
        fixed = {'files': {'main.py': 'fixed'}, 'invalid': None}
        witness = {'id': 'model-contract-x'}
        initial = {'syntax': {'status': 'caught'}, 'import': {'status': 'ok'}}
        passed = {'syntax': {'status': 'ok'}, 'import': {'status': 'ok'}}
        regression = {'syntax': {'status': 'ok'}, 'import': {'status': 'caught'}}
        uncertain = {'syntax': {'status': 'ok'}, 'import': {'status': 'timeout'}}
        for outcome, checks, states, expected in (
                ('accepted', [initial, passed], ['caught', 'ok'], 'ok'),
                ('rejected', [initial, regression], ['caught', 'ok'], 'caught'),
                ('retried', [initial, uncertain, initial, passed], ['caught', 'caught', 'caught', 'ok'], 'ok')):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                observations = [[{**witness, 'status': status}] for status in states]
                with patch.object(run, 'ROOT', Path(directory)), \
                     patch.object(run.slop, 'stage', return_value={'requirement': 'public'}), \
                     patch.object(run.slop, '_assets', return_value=[]), \
                     patch.object(run, 'wait_bank', return_value=([], [], [witness])), \
                     patch.object(run, 'sample', return_value={}), \
                     patch.object(run.fr, 'candidate_from_sample', side_effect=[draft, fixed]), \
                     patch.object(run.fi, 'public_feedback', side_effect=checks), \
                     patch.object(run.fi, 'evaluate_witnesses', side_effect=observations), \
                     patch.object(run, 'grade', return_value={'passed': 1, 'total': 1}):
                    run.chain(task, 'current', 1, '', 'A')
                folder = Path(directory)/'runs/current/1/example/1'
                self.assertEqual(run.d.read(folder/'final.json'), draft if outcome == 'rejected' else fixed)
                self.assertEqual(run.d.read(folder/'final-public-model.json'), [{**witness, 'status': expected}])

    def test_model_checks_are_shadow_in_A_and_actionable_in_B(self):
        pair={'input':{'draft_files':{'main.py':'pass'},'draft_invalid':None},
              'method_witnesses':[]}
        observation={'id':'model-contract-x','status':'caught','description':'semantic'}
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            with patch.object(run.fi,'public_feedback',return_value={'semantic_witnesses':[]}), \
                 patch.object(run.fi,'evaluate_witnesses',return_value=[observation]):
                a=run.public_diagnostics(folder,'A',pair,'A',[{'id':'model-contract-x'}])
                b=run.public_diagnostics(folder,'B',pair,'B',[{'id':'model-contract-x'}])
            self.assertFalse(run.fi.has_signal(a))
            self.assertTrue(run.fi.has_signal(b))
            self.assertEqual(run.d.read(folder/'A-model.json'),[observation])

    def test_v4_bounded_hypothesis_alone_is_not_a_contract_signal(self):
        pair = {'input': {'draft_files': {'main.py': 'pass'}, 'draft_invalid': None}, 'method_witnesses': []}
        observation = {'id': 'model-hypothesis-example', 'status': 'caught', 'description': 'possible alternative'}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}), \
             patch.object(run.fi, 'public_feedback', return_value={'semantic_witnesses': []}), \
             patch.object(run.fi, 'evaluate_witnesses', return_value=[observation]):
            feedback = run.public_diagnostics(Path(directory), 'B', pair, 'B', [observation])
            self.assertFalse(run.fi.has_signal(feedback))
            self.assertEqual(feedback['model_hypotheses'], [observation])

    def test_strict_v3_hypothesis_alone_cannot_trigger_or_credit_repair(self):
        pair = {'input': {'draft_files': {'main.py': 'pass'}, 'draft_invalid': None}, 'method_witnesses': []}
        caught = {'id': 'model-hypothesis-alternative', 'status': 'caught', 'description': 'possible alternative'}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v3'}), \
             patch.object(run.fi, 'public_feedback', return_value={'semantic_witnesses': []}), \
             patch.object(run.fi, 'evaluate_witnesses', return_value=[caught]):
            strict = run.public_diagnostics(Path(directory), 'strict', pair, 'B', [caught])
        self.assertFalse(run.fi.has_signal(strict))
        self.assertEqual(strict['model_hypotheses'], [caught])
        self.assertEqual(run.confirmed_targets(strict), [])
        passed = {'semantic_witnesses': [{**caught, 'status': 'ok'}]}
        self.assertFalse(run.repair_decision(strict, passed)['accepted'])
        self.assertEqual(run.public_regressions(passed, strict), [])
        self.assertEqual(run.repair_evidence(passed, strict)['regressions'], [])

    def test_strict_v3_chain_does_not_repair_hypothesis_alone(self):
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        draft = {'files': {'main.py': 'draft'}, 'invalid': None}
        hypothesis = {'id': 'model-hypothesis-alternative', 'status': 'caught', 'description': 'possible alternative'}
        review = {'witnesses': [], 'semantic_witnesses': [], 'rejected': []}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v3'}), \
             patch.object(run, 'ROOT', Path(directory)), patch.object(run.slop, 'stage', return_value={'requirement': 'public'}), \
             patch.object(run.slop, '_assets', return_value=[]), patch.object(run, 'wait_bank', return_value=([], [], [hypothesis])), \
             patch.object(run, 'sample', return_value={}) as sample, patch.object(run.fr, 'candidate_from_sample', return_value=draft), \
             patch.object(run.fi, 'public_feedback', return_value={}), patch.object(run.fi, 'evaluate_witnesses', return_value=[hypothesis]), \
             patch.object(run, 'independent_review', return_value=review), patch.object(run, 'grade', return_value={'passed': 1, 'total': 1}):
            run.chain(task, 'current', 1, '', 'B')
            sample.assert_called_once()
            self.assertFalse(run.d.read(Path(directory)/'runs/current/1/example/1/result.json')['repaired'])

    def test_strict_v3_method_only_proof_can_trigger_repair_and_protect_pass(self):
        pair = {'input': {'draft_files': {'main.py': 'pass'}, 'draft_invalid': None},
                'method_witnesses': [{'id': 'method'}]}
        before = {'checks': [{'method': 'target', 'status': 'semantic', 'stable': True},
                             {'method': 'protected', 'status': 'passed', 'stable': False}], 'text': ''}
        after = {'checks': [{'method': 'target', 'status': 'passed', 'stable': False},
                            {'method': 'protected', 'status': 'execution', 'stable': True}], 'text': ''}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v3'}), \
             patch.object(run.fi, 'public_feedback', return_value={}), \
             patch.object(run.fi, 'method_report', side_effect=[before, after]):
            first = run.public_diagnostics(Path(directory), 'before', pair, 'B', [])
            second = run.public_diagnostics(Path(directory), 'after', pair, 'B', [])
        self.assertEqual(run.confirmed_targets(first), ['method_checks:target'])
        decision = run.repair_decision(first, second)
        self.assertEqual(decision['fixed'], ['method_checks:target'])
        self.assertEqual(decision['regressions'], ['method_checks:protected'])
        self.assertFalse(decision['accepted'])

    def test_compact_feedback_retains_every_failure_and_three_reproductions(self):
        observations=[{'id':str(i),'status':'caught','code':'reproduce','evidence':'failure'}
                      for i in range(8)]
        compact=run.compact_model_feedback(observations)
        self.assertEqual([x['id'] for x in compact],[str(i) for i in range(8)])
        self.assertEqual(sum('code' in x for x in compact),3)
        self.assertTrue(all('code' in x for x in observations))

    def test_C_runs_author_tests_only_as_evidence(self):
        pair={'input':{'draft_files':{'main.py':'pass'},'draft_invalid':None},'method_witnesses':[]}
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            with patch.object(run.fi,'public_feedback',return_value={'semantic_witnesses':[]}), \
                 patch.object(run.fi,'draft_context',return_value={}), \
                 patch.object(run.self_test_feedback,'evaluate',return_value={'status':'caught','evidence':'failure'}):
                c=run.public_diagnostics(folder,'C',pair,'C',[])
            self.assertTrue(run.fi.has_signal(c))
            self.assertEqual(c['self_tests']['evidence'],'failure')

    def test_reviewer_timeout_never_creates_false_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)
            pair={'input':{'requirements':['public'],'draft_files':{'main.py':'pass'}},
                  'witnesses':[],'method_witnesses':[]}
            with patch.object(run,'sample',side_effect=subprocess.TimeoutExpired('review',1)):
                review=run.independent_review(folder,pair,[])
            self.assertEqual(review['witnesses'],[])
            self.assertFalse(run.fi.has_signal(run.wb.add_review_feedback({},review)))
            with patch.object(run,'sample',side_effect=AssertionError('duplicate cost')):
                self.assertEqual(run.independent_review(folder,pair,[]),review)

    def test_public_regression_guard_ignores_inconclusive_and_changed_self_tests(self):
        original = {'semantic_witnesses': [{'id': 'old', 'status': 'ok'},
                                            {'id': 'uncertain', 'status': 'timeout'},
                                            {'id': 'candidate-self-tests', 'status': 'ok'}]}
        revised = {'semantic_witnesses': [{'id': 'old', 'status': 'caught'},
                                           {'id': 'uncertain', 'status': 'caught'},
                                           {'id': 'candidate-self-tests', 'status': 'caught'}]}
        self.assertEqual(run.public_regressions(original, revised), ['semantic_witnesses:old'])

    def test_strict_repair_requires_confirmed_fix_and_keeps_proven_checks(self):
        def evidence(target, old):
            rows = [{'id': 'target', 'status': target}]
            if old is not None:
                rows.append({'id': 'old', 'status': old})
            return {'semantic_witnesses': rows}
        before = evidence('caught', 'ok')
        self.assertTrue(run.repair_decision(before, evidence('ok', 'ok'))['accepted'])
        self.assertEqual(run.repair_decision(before, before)['reason'], 'no confirmed target fix')
        for status in ('timeout', 'inconclusive', None):
            with self.subTest(status=status):
                decision = run.repair_decision(before, evidence('ok', status))
                self.assertFalse(decision['accepted'])
                self.assertEqual(decision['unverified'], ['semantic_witnesses:old'])
        self.assertEqual(run.repair_decision(before, evidence('ok', 'caught'))['regressions'],
                         ['semantic_witnesses:old'])

    def test_recheck_requires_original_target_and_original_guarantees(self):
        before = {'semantic_witnesses': [{'id': 'target', 'status': 'caught'}, {'id': 'old', 'status': 'ok'}]}
        uncertain = {'semantic_witnesses': [{'id': 'target', 'status': 'ok'}, {'id': 'old', 'status': 'timeout'}]}
        fixed = {'semantic_witnesses': [{'id': 'target', 'status': 'ok'}, {'id': 'old', 'status': 'ok'}]}
        first = run.repair_decision(before, uncertain)
        result, observed = run.recheck_uncertain_repair(before, first, lambda: (before, fixed))
        self.assertTrue(result['accepted'])
        self.assertEqual(observed, fixed)
        self.assertFalse(run.recheck_uncertain_repair(before, first, lambda: (before, uncertain))[0]['accepted'])
        self.assertFalse(run.recheck_uncertain_repair(before, first, lambda: (fixed, fixed))[0]['accepted'])
        self.assertFalse(run.recheck_uncertain_repair(before, first, lambda: (uncertain, fixed))[0]['accepted'])

    def test_v4_rejects_repair_that_breaks_previous_public_behavior(self):
        draft = {'files': {'main.py': 'draft'}, 'invalid': None}
        proposed = {'files': {'main.py': 'proposal'}, 'invalid': None}
        before = {'semantic_witnesses': [{'id': 'A', 'status': 'caught'}, {'id': 'B', 'status': 'ok'}]}
        after = {'semantic_witnesses': [{'id': 'A', 'status': 'ok'}, {'id': 'B', 'status': 'caught'}]}
        review = {'witnesses': [], 'semantic_witnesses': [], 'rejected': []}
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}), \
             patch.object(run, 'ROOT', Path(directory)), patch.object(run.slop, 'stage', return_value={'requirement': 'public'}), \
             patch.object(run.slop, '_assets', return_value=[]), patch.object(run, 'wait_bank', return_value=([], [], [])), \
             patch.object(run, 'sample', side_effect=[{}, {}]), patch.object(run.fr, 'candidate_from_sample', side_effect=[draft, proposed]), \
             patch.object(run.fi, 'public_feedback', side_effect=[before, after]), patch.object(run, 'independent_review', return_value=review), \
             patch.object(run, 'grade', return_value={'passed': 1, 'total': 1}) as grade:
            run.chain(task, 'current', 1, '', 'B')
            folder = Path(directory)/'runs/current/1/example/1'
            self.assertEqual(run.d.read(folder/'final.json'), draft)
            self.assertTrue(run.d.read(folder/'result.json')['revision_rejected'])
            self.assertEqual(grade.call_count, 1)

    def test_v4_method_statuses_preserve_passes_and_only_reproduced_failures(self):
        report = {'checks': [{'method': 'one', 'status': 'passed', 'stable': False},
                              {'method': 'two', 'status': 'execution', 'stable': True},
                              {'method': 'three', 'status': 'semantic', 'stable': False}]}
        self.assertEqual(run.method_checks(report), [{'id': 'one', 'status': 'ok'},
                                                     {'id': 'two', 'status': 'caught'},
                                                     {'id': 'three', 'status': 'inconclusive'}])

    def test_public_diagnostics_retains_successful_method_even_without_feedback_text(self):
        pair = {'input': {'draft_files': {'main.py': 'pass'}, 'draft_invalid': None},
                'method_witnesses': [{'id': 'method'}]}
        report = {'checks': [{'method': 'method', 'status': 'passed', 'stable': False}], 'text': ''}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}), \
             patch.object(run.fi, 'public_feedback', return_value={}), patch.object(run.fi, 'method_report', return_value=report):
            observation = run.public_diagnostics(Path(directory), 'public', pair, 'B', [])
            self.assertEqual(observation['method_checks'], [{'id': 'method', 'status': 'ok'}])
            self.assertFalse(run.fi.has_signal(observation))

    def test_v4_rejects_repair_that_breaks_frozen_method(self):
        draft = {'files': {'main.py': 'draft'}, 'invalid': None}
        proposed = {'files': {'main.py': 'proposal'}, 'invalid': None}
        before = {'entry': 'present', 'semantic_witnesses': [{'id': 'A', 'status': 'caught'}],
                  'method_checks': [{'id': 'method', 'status': 'ok'}]}
        after = {'entry': 'present', 'semantic_witnesses': [{'id': 'A', 'status': 'ok'}],
                 'method_checks': [{'id': 'method', 'status': 'caught'}]}
        review = {'witnesses': [], 'semantic_witnesses': [], 'rejected': []}
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}), \
             patch.object(run, 'ROOT', Path(directory)), patch.object(run.slop, 'stage', return_value={'requirement': 'public'}), \
             patch.object(run.slop, '_assets', return_value=[]), patch.object(run, 'wait_bank', return_value=([], [], [])), \
             patch.object(run, 'sample', side_effect=[{}, {}]), patch.object(run.fr, 'candidate_from_sample', side_effect=[draft, proposed]), \
             patch.object(run.fi, 'public_feedback', side_effect=[before, after]), patch.object(run, 'independent_review', return_value=review), \
             patch.object(run, 'grade', return_value={'passed': 1, 'total': 1}) as grade:
            run.chain(task, 'current', 1, '', 'B')
            folder = Path(directory)/'runs/current/1/example/1'
            self.assertEqual(run.d.read(folder/'final.json'), draft)
            self.assertEqual(run.d.read(folder/'revision-rejected.json')['regressions'], ['method_checks:method'])
            self.assertEqual(grade.call_count, 1)

    def test_v4_rejects_repair_that_deletes_required_entrypoint(self):
        draft = {'files': {'main.py': 'draft'}, 'invalid': None}
        proposed = {'files': {'other.py': 'proposal'}, 'invalid': None}
        before = {'entry': 'present', 'semantic_witnesses': [{'id': 'A', 'status': 'caught'}]}
        after = {'entry': 'missing', 'semantic_witnesses': [{'id': 'A', 'status': 'inconclusive'}]}
        review = {'witnesses': [], 'semantic_witnesses': [], 'rejected': []}
        task = {'id': 'example', 'name': 'example', 'stages': 1}
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}), \
             patch.object(run, 'ROOT', Path(directory)), patch.object(run.slop, 'stage', return_value={'requirement': 'public'}), \
             patch.object(run.slop, '_assets', return_value=[]), patch.object(run, 'wait_bank', return_value=([], [], [])), \
             patch.object(run, 'sample', side_effect=[{}, {}]), patch.object(run.fr, 'candidate_from_sample', side_effect=[draft, proposed]), \
             patch.object(run.fi, 'public_feedback', side_effect=[before, after]), patch.object(run, 'independent_review', return_value=review), \
             patch.object(run, 'grade', return_value={'passed': 1, 'total': 1}) as grade:
            run.chain(task, 'current', 1, '', 'B')
            folder = Path(directory)/'runs/current/1/example/1'
            self.assertEqual(run.d.read(folder/'final.json'), draft)
            self.assertEqual(run.d.read(folder/'revision-rejected.json')['regressions'], ['entry'])
            self.assertEqual(grade.call_count, 1)

    def test_v4_semantic_or_peripheral_build_signal_does_not_skip_review(self):
        draft = {'files': {'main.py': 'pass'}, 'invalid': None}
        public = {'build': [{'status': 'caught'}], 'semantic_witnesses': [{'status': 'caught'}]}
        with patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}):
            self.assertTrue(run.review_eligible(public, draft))
            self.assertFalse(run.review_eligible({**public, 'syntax': {'status': 'caught'}}, draft))
            self.assertFalse(run.review_eligible({**public, 'import': {'status': 'caught'}}, draft))
            self.assertFalse(run.review_eligible(public, {'files': {}, 'invalid': 'bad'}))
        with patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v3'}):
            self.assertFalse(run.review_eligible(public, draft))

    def test_v4_policy_uses_complete_multistage_pilot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict('os.environ', {'TIMMY_SCB_CLARIFICATIONS': 'v4'}):
                pilot = {'completed_chains': 12, 'planned_chains': 12, 'winner': 'A',
                         'totals': {policy: {'passed': 40, 'total': 40} for policy in ('A', 'B', 'C')}}
                stress = {'completed_mutants': 12, 'planned_mutants': 12, 'confirmed_mutants': 12, 'winner': 'B'}
                run.d.record(root/'pilot-v4'/'summary.json', pilot)
                run.d.record(root/'codegen-stress'/'summary.json', stress)
                self.assertEqual(run.select_policy(root, None), ('B', pilot, stress))

    def test_policy_selection_is_independent_of_official_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            tied={'pairs':16,'totals':{'A':{'official':12,'supplemental':20},
                                        'B':{'official':12,'supplemental':20}},
                  'winner':'A'}
            stress={'pairs':16,'winner':'C'}
            run.d.record(root/'pilot'/'summary.json',tied)
            run.d.record(root/'stress'/'summary.json',stress)
            self.assertEqual(run.select_policy(root,None),('C',tied,stress))
            self.assertEqual(run.select_policy(root,'B'),('B',None,None))

    def test_bank_contents_are_frozen_before_author_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            task={'id':'example','stages':1}
            requirements=['public']
            result={'public_sha256':run.digest(requirements),'witnesses':[],
                    'method_witnesses':[],'model_witnesses':[]}
            path=root/'banks/example/1/result.json'
            run.d.record(path,result)
            with patch.object(run.slop,'stage',return_value={'requirement':'public'}):
                frozen=run.freeze_banks(root,[task])
            with patch.object(run,'ROOT',root),patch.object(run,'BANK_HASHES',frozen):
                self.assertEqual(run.wait_bank(task,1,requirements),([],[],[]))
                path.write_text('{"public_sha256":"changed"}')
                with self.assertRaisesRegex(ValueError,'Frozen bank content changed'):
                    run.wait_bank(task,1,requirements)

    def test_second_runner_stops_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with run.d.acquire_output_lock(root), \
                 patch.object(run,'execute_locked',side_effect=AssertionError('unexpected execution')):
                with self.assertRaisesRegex(ValueError,'Another benchmark process'):
                    run.main(['--output',str(root)])

    def test_interrupted_timeout_write_recovers_draft_without_model_call(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            folder=root/'runs/vanilla/1/example/1'
            run.d.record(folder/'author-intent.json',{'prompt_sha256':'test'})
            run.d.record(folder/'author-timeout.json',{'seconds':1200})
            with patch.object(run,'sample',side_effect=AssertionError('unexpected model call')):
                self.assertEqual(run.recover_author_timeouts(root),1)
                self.assertEqual(run.recover_author_timeouts(root),0)
            self.assertEqual(run.d.read(folder/'draft.json'),{
                'files':{},'invalid':'author timeout','seconds':1200,'usage':None})


if __name__=='__main__':
    unittest.main()
