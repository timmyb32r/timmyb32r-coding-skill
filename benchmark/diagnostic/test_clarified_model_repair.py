"""Public-only selection, isolated revision and resumable timeout tests."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import clarified_model_repair as repair


class ModelRepairTests(unittest.TestCase):
    def test_wrong_clarification_variant_fails_before_grading_or_model_call(self):
        with patch.dict("os.environ", {"TIMMY_SCB_CLARIFICATIONS":"v2"}), \
             patch.object(repair.slop,"verify_source",side_effect=AssertionError("unexpected run")):
            with self.assertRaisesRegex(ValueError,"Clarification variant v3 required"):
                repair.execute_locked(None,Path("source"),Path("output"))

    def test_selects_only_caught_contract_mode_and_verifies_bank(self):
        contract = {'id':'model-contract-foo','requirement':'public','code':'check'}
        hypothesis = {'id':'model-hypothesis-foo','requirement':'public','code':'check'}
        caught = {**contract,'status':'caught'}
        observations = [caught,{**hypothesis,'status':'caught'},
                        {'id':'model-contract-unknown','status':'caught'}]
        self.assertEqual(repair.caught_contracts(observations,[contract,hypothesis]),[caught])
        self.assertEqual(repair.caught_contracts([{**caught,'status':'ok'}],[contract]),[])
        with self.assertRaises(ValueError):
            repair.caught_contracts([{**caught,'code':'changed'}],[contract])

    def test_prompt_has_only_candidate_public_requirement_and_bounded_reproductions(self):
        candidate = {'files':{'main.py':'candidate'},'invalid':None,
                     'grade':'SECRET_OFFICIAL_SCORE'}
        failures = [{'id':f'model-contract-{i}','status':'caught','code':f'reproduction-{i}'}
                    for i in range(5)]
        prompt = repair.repair_prompt('guide',['public requirement'],candidate,failures)
        self.assertIn('public requirement',prompt)
        self.assertIn('candidate',prompt)
        self.assertNotIn('SECRET_OFFICIAL_SCORE',prompt)
        self.assertIn('reproduction-2',prompt)
        self.assertNotIn('reproduction-3',prompt)
        self.assertIn('model-contract-4',prompt)

    def test_timeout_freezes_source_and_never_resamples_on_resume(self):
        candidate = {'files':{'main.py':'pass'},'invalid':None}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(repair.run, 'sample', side_effect=subprocess.TimeoutExpired('model',1200)):
                self.assertEqual(repair.repair_candidate(folder,'',['public'],candidate,[],[]),candidate)
            self.assertTrue((folder/'revision-timeout.json').exists())
            with patch.object(repair.run,'sample',side_effect=AssertionError('unexpected model call')):
                self.assertEqual(repair.repair_candidate(folder,'',['public'],candidate,[],[]),candidate)

    def test_selection_does_not_read_official_grade_content(self):
        task = {'id':repair.FAMILY,'stages':4}
        witness = {'id':'model-contract-foo','requirement':'public','code':'check'}
        material = {'requirements':['public'],'prior':{},
                    'model_digest':repair.digest([witness]),
                    'witness_digest':repair.digest([]),'method_digest':repair.digest([])}
        bank = {'public_sha256':repair.digest(['public']),'witnesses':[],
                'method_witnesses':[],'model_witnesses':[witness]}
        candidate = {'files':{'main.py':'pass'},'invalid':None}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repair.d.record(root/'manifest.json',{'policy':'A','profiles':{'current':None,'vanilla':None,'baseline':None}})
            for arm in ('current','vanilla','baseline'):
                for repeat in (1,2,3):
                    for checkpoint in (1,2,3,4):
                        folder=root/'runs'/arm/str(repeat)/repair.FAMILY/str(checkpoint)
                        repair.d.record(folder/'input.json',material)
                        repair.d.record(folder/'final.json',candidate)
                        # A sentinel, deliberately not JSON. Must never be read by selection.
                        (folder/'result.json').write_text('official evaluator data')
                        repair.d.record(root/'banks'/repair.FAMILY/str(checkpoint)/'result.json',bank)
                        repair.d.record(folder/'public-model.json',[{**witness,'status':'caught'}])
                        if checkpoint==2:
                            repair.d.record(folder/'final-public.json',{})
                            repair.d.record(folder/'final-public-model.json',[{**witness,'status':'ok'}])
            _,cohort=repair.eligible(root,[task])
            self.assertEqual(len(cohort),36)
            self.assertEqual(sum(row['selected'] for row in cohort),27)
            self.assertTrue(all(not row['selected'] for row in cohort if row['checkpoint']==2))


if __name__ == '__main__':
    unittest.main()
