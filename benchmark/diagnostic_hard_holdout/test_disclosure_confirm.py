import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'diagnostic'), *sys.path]):
    import disclosure_confirm as confirm


class ConfirmationTest(unittest.TestCase):
    def test_selects_verified_winner_and_rejects_tampered_summary(self):
        task = {'id': 'independent-test', 'stages': [{'requirement': 'first stage'}]}
        checks = {'public': ['public'], 'holdout': ['hidden']}
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(confirm.pilot.fixtures, 'TASKS', (task,)), \
             patch.object(confirm.pilot.fixtures, 'task_cases', return_value=checks):
            root = Path(temp)
            d, run, pilot = confirm.d, confirm.run, confirm.pilot
            guidance = 'D03'
            catalog = {'D03': 'detail'}
            rows = []
            for repeat in pilot.REPEATS:
                for arm in pilot.ARMS:
                    stage = {'first_passed': int(arm == 'A'), 'final_passed': int(arm == 'A'), 'total': 1,
                             'tokens': 0, 'lookups': 0, 'calls': 1, 'loaded_ids': [], 'repairs': 0, 'repair_accepted': False}
                    row = {'domain': task['id'], 'repeat': repeat, 'arm': arm, 'stages': [stage]}
                    folder = root/'chains'/task['id']/str(repeat)/arm
                    d.record(folder/'1'/'result.json', stage)
                    d.record(folder/'chain.json', row)
                    rows.append(row)
            d.record(root/'manifest.json', {
                'tasks': [task], 'arms': list(pilot.ARMS), 'repeats': list(pilot.REPEATS),
                'model': d.model.MODEL, 'effort': d.model.EFFORT, 'client': d.model.CLIENT,
                'runner_sha': run.digest(Path(pilot.__file__).read_text()), 'sources': pilot.source_hashes(),
                'guidance_sha': run.digest(guidance), 'catalog_sha': run.digest(catalog),
                'banks': {f"{task['id']}/{r}/1": run.digest(checks) for r in pilot.REPEATS}})
            d.record(root/'guidance.json', {'guidance': guidance})
            d.record(root/'catalog.json', catalog)
            summary = pilot.summarize(rows)
            d.record(root/'summary.json', summary)
            winner, arms, *_ = confirm.select(root)
            self.assertEqual((winner, arms), ('A', ['A', 'B', 'C']))
            manifest_path = root/'manifest.json'
            manifest = d.read(manifest_path)
            original = manifest_path.read_text()
            manifest['sources']['run.py'] = 'tampered'
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'registration'):
                confirm.select(root)
            manifest_path.write_text(original)
            summary['winner'] = 'G'
            (root/'summary.json').write_text(json.dumps(summary))
            with self.assertRaisesRegex(ValueError, 'summary'):
                confirm.select(root)


if __name__ == '__main__':
    unittest.main()
