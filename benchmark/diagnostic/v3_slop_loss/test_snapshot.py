import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from snapshot import snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.shards = {'v3': ('new',), 'v2': ('previous',), 'baseline': ('old',)}
        override = patch('snapshot.SHARDS', self.shards)
        self.addCleanup(override.stop)
        override.start()
        for name, shards in self.shards.items():
            for shard in shards:
                directory = self.root / shard
                directory.mkdir()
                self.write_json(directory / 'manifest.json', {
                    'model': 'model', 'effort': 'medium', 'skill_digest': name,
                    'tasks': [{'id': 'case', 'group': 'slop', 'stages': 3}],
                    'provenance': {'slop_archive_sha256': 'corpus', 'slop_image_ids': {'default': 'image'}},
                })

    def write_json(self, path, content):
        path.write_text(json.dumps(content))

    def grade(self, shard, checkpoint, passed, total, status='tested'):
        directory = self.root / shard / 'tasks' / 'case' / str(checkpoint)
        directory.mkdir(parents=True)
        self.write_json(directory / 'candidate.json', {'files': {}})
        self.write_json(directory / 'grade.json', {
            'status': status, 'passed': passed, 'total': total, 'log': 'FAILED test_case - assertion\n',
        })

    def test_only_matched_equal_denominator_losses(self):
        self.grade('new', 1, 2, 4)
        self.grade('previous', 1, 3, 4)
        self.grade('old', 1, 5, 6)
        self.grade('new', 2, 3, 4)
        self.grade('previous', 2, 2, 4)
        self.grade('new', 3, 0, 0, 'unavailable')
        result = snapshot(self.root, {'case': {'status': 'confirmed'}})
        self.assertEqual(len(result['losses']), 1)
        self.assertEqual(result['losses'][0]['checkpoint'], 1)
        self.assertEqual(set(result['losses'][0]['higher_scoring_arms']), {'v2'})
        self.assertEqual(result['excluded_different_denominators']['baseline'], 1)
        self.assertEqual(result['completed_by_arm']['v3'], 2)
        self.assertEqual(result['expected_stage_count'], 3)
        self.assertEqual(result['missing_by_arm']['v3'], [['case', 3]])

    def test_recovery_receipt_must_be_identical(self):
        self.grade('previous', 1, 3, 4)
        shutil.copytree(self.root / 'previous', self.root / 'recovery')
        self.shards['v2'] = ('previous', 'recovery')
        self.assertEqual(snapshot(self.root, {})['completed_by_arm']['v2'], 1)
        path = self.root / 'recovery' / 'tasks' / 'case' / '1' / 'grade.json'
        changed = json.loads(path.read_text())
        changed['passed'] = 1
        self.write_json(path, changed)
        with self.assertRaisesRegex(ValueError, 'Conflicting shard receipt'):
            snapshot(self.root, {})

    def test_mismatched_environment_is_rejected(self):
        manifest_path = self.root / 'old' / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['provenance']['slop_image_ids']['default'] = 'other-image'
        self.write_json(manifest_path, manifest)
        with self.assertRaisesRegex(ValueError, 'Incomparable grader provenance'):
            snapshot(self.root, {})


if __name__ == '__main__':
    unittest.main()
