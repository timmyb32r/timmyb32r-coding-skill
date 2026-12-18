import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import compare_preflight


class PreflightComparisonTest(unittest.TestCase):
    def test_full_host_scope_and_catalog_identity(self):
        with TemporaryDirectory() as name:
            roots = {mode: Path(name) / mode for mode in compare_preflight.MODES}
            tasks = [{'id': 'host', 'group': 'ex-go', 'stages': 1},
                     {'id': 'slop', 'group': 'slop', 'stages': 3}]
            for mode, root in roots.items():
                root.mkdir()
                manifest = {'author_workflow': mode, 'tasks': tasks, 'scope': 'host', 'provenance': {}}
                if mode != 'direct':
                    manifest['provenance']['rule_catalog'] = 'same'
                (root / 'manifest.json').write_text(json.dumps(manifest))
            self.assertEqual(1, compare_preflight.summarize(roots)['selected'])
            path = roots['details'] / 'manifest.json'
            manifest = json.loads(path.read_text())
            manifest['provenance']['rule_catalog'] = 'different'
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'Different preflight rule catalog'):
                compare_preflight.summarize(roots)

    def test_requires_matching_planner_receipt(self):
        with TemporaryDirectory() as name:
            roots = {mode: Path(name)/mode for mode in compare_preflight.MODES}
            task = {'id': 'ex-go-example', 'stages': 1}
            for mode, root in roots.items():
                folder = root/'tasks'/'ex-go-example'/'1'
                folder.mkdir(parents=True)
                (root/'manifest.json').write_text(json.dumps({'author_workflow': mode,'tasks':[task],'task_filter':['ex-go-example'],'provenance':{}}))
                (folder/'grade.json').write_text(json.dumps({'status':'tested','passed':1,'total':1}))
                verdict = {'findings': [], 'strength': 'reviewed'}
                (folder/'result.json').write_text(json.dumps({
                    'identity':'alias','outcome':'tested','initial':verdict,'second':None}))
                (folder/'input.json').write_text(json.dumps({'requirement':'public task','files':{}}))
                (folder/'candidate.json').write_text(json.dumps({'files':{'main.py':'pass'},'invalid':None}))
                (root/'blind').mkdir()
                (root/'blind/alias.json').write_text(json.dumps({'answer':verdict}))
                if mode!='direct':
                    (folder/'preflight.json').write_text('{}')
                    (folder/'preflight_selection.json').write_text(json.dumps({'chosen':['D51'],'loaded':mode=='details'}))
            result = compare_preflight.summarize(roots)
            self.assertEqual(result['matched'],1)
            candidate = roots['direct']/'tasks/ex-go-example/1/candidate.json'
            original = candidate.read_bytes()
            candidate.unlink()
            with self.assertRaisesRegex(ValueError, 'Completed stage lacks candidate.json'):
                compare_preflight.summarize(roots)
            candidate.write_bytes(original)
            vote = roots['direct']/'blind/alias.json'
            original_vote = vote.read_bytes()
            vote.write_text(json.dumps({'answer': {'findings': ['changed']}}))
            with self.assertRaisesRegex(ValueError, 'Primary verdict differs'):
                compare_preflight.summarize(roots)
            vote.write_bytes(original_vote)
            requirement = roots['direct']/'tasks/ex-go-example/1/input.json'
            original_requirement = requirement.read_bytes()
            requirement.write_text(json.dumps({'requirement':'different task','files':{}}))
            with self.assertRaisesRegex(ValueError, 'Different public requirements'):
                compare_preflight.summarize(roots)
            requirement.write_bytes(original_requirement)
            self.assertEqual(result['selected_rule_counts'],{'D51':1})
            p=roots['details']/'tasks/ex-go-example/1/preflight.json'
            p.write_text('{"changed":true}')
            with self.assertRaisesRegex(ValueError,'reuse exactly'):
                compare_preflight.summarize(roots)


if __name__ == '__main__':
    unittest.main()
