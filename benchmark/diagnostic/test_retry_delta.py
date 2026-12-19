import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import retry_delta


class DeltaTest(unittest.TestCase):
    def test_quota_allows_managed_and_manual_clients(self):
        with patch.object(retry_delta.diagnostic.model, 'quota_managed', return_value=False), \
                patch.object(retry_delta.diagnostic, 'weekly_usage', side_effect=AssertionError):
            self.assertTrue(retry_delta.quota_allows())
        for used, allowed in ((None, False), (100, False), (50, True)):
            with self.subTest(used=used), \
                    patch.object(retry_delta.diagnostic.model, 'quota_managed', return_value=True), \
                    patch.object(retry_delta.diagnostic, 'weekly_usage', return_value=used):
                self.assertEqual(allowed, retry_delta.quota_allows())

    def test_recover_run_rejects_another_client_or_endpoint(self):
        import json
        with TemporaryDirectory() as name:
            root = Path(name)
            (root / 'manifest.json').write_text(json.dumps({
                'arm': 'vanilla', 'model': 'm', 'effort': 'low', 'skill_sha': 'none',
                'skill_digest': 'd', 'client': 'deepclaude',
                'provenance': {'endpoint': 'https://a.test/anthropic'}, 'tasks': []}))
            args = SimpleNamespace(skill_root=retry_delta.diagnostic.REPO, run=root,
                                   task='scb-code-search', checkpoint=1)
            with patch.object(retry_delta.diagnostic, 'private_output', return_value=root), \
                    patch.object(retry_delta.diagnostic, 'freeze_skill'), \
                    patch.object(retry_delta.diagnostic, 'skill_digest', return_value='d'), \
                    patch.object(retry_delta.diagnostic.model, 'MODEL', 'm'), \
                    patch.object(retry_delta.diagnostic.model, 'EFFORT', 'low'), \
                    patch.object(retry_delta.slop, 'verify_source'):
                with patch.object(retry_delta.diagnostic.model, 'CLIENT', 'codex'):
                    with self.assertRaisesRegex(ValueError, 'client'):
                        retry_delta.recover_run(args)
                with patch.object(retry_delta.diagnostic.model, 'CLIENT', 'deepclaude'), \
                        patch.object(retry_delta.diagnostic.model, 'deepclaude_endpoint',
                                     return_value='https://b.test/anthropic'):
                    with self.assertRaisesRegex(ValueError, 'endpoint'):
                        retry_delta.recover_run(args)

    def test_recover_run_treats_legacy_manifests_as_codex(self):
        import json
        with TemporaryDirectory() as name:
            root = Path(name)
            (root / 'manifest.json').write_text(json.dumps({
                'arm': 'vanilla', 'model': 'm', 'effort': 'low', 'skill_sha': 'none',
                'skill_digest': 'd', 'provenance': {'author_protocol': 'old'}, 'tasks': []}))
            args = SimpleNamespace(skill_root=retry_delta.diagnostic.REPO, run=root,
                                   task='scb-code-search', checkpoint=1)
            with patch.object(retry_delta.diagnostic, 'private_output', return_value=root), \
                    patch.object(retry_delta.diagnostic, 'freeze_skill'), \
                    patch.object(retry_delta.diagnostic, 'skill_digest', return_value='d'), \
                    patch.object(retry_delta.diagnostic.model, 'MODEL', 'm'), \
                    patch.object(retry_delta.diagnostic.model, 'EFFORT', 'low'), \
                    patch.object(retry_delta.slop, 'verify_source'), \
                    patch.object(retry_delta.diagnostic.model, 'CLIENT', 'codex'), \
                    patch.object(retry_delta, 'verify_recovery_protocol',
                                 side_effect=ValueError('author protocol differs')):
                with self.assertRaisesRegex(ValueError, 'author protocol'):
                    retry_delta.recover_run(args)

    def test_change_only_named_files(self):
        initial = {'one.py': 'old', 'keep.py': 'same', 'remove.py': 'old'}
        delta = {'remove': ['remove.py'], 'edits': [{'path': 'one.py', 'old': 'old', 'new': 'new'}], 'files': [{'path': 'add.py', 'contents': 'added'}]}
        self.assertEqual(retry_delta.apply_delta(initial, delta), {'one.py': 'new', 'keep.py': 'same', 'add.py': 'added'})
        self.assertEqual(initial['one.py'], 'old')

    def test_ambiguous_and_unsafe_deltas_rejected(self):
        for path, old in [('one.py', 'aa'), ('one.py', 'missing'), ('../escape', 'old')]:
            with self.subTest(path=path, old=old), self.assertRaises(ValueError):
                retry_delta.apply_delta({'one.py': 'aaa'}, {'remove': [], 'edits': [{'path': path, 'old': old, 'new': 'new'}], 'files': []})
        with self.assertRaises(ValueError):
            retry_delta.apply_delta({}, {'remove': [], 'edits': [], 'files': [{'path': '../escape', 'contents': 'x'}]})


    def test_recovery_rejects_different_or_unrecorded_author_protocol(self):
        with patch.object(retry_delta.diagnostic, 'author_protocol', return_value='same'):
            retry_delta.verify_recovery_protocol({'provenance': {'author_protocol': 'same'}})
            for manifest in ({}, {'provenance': {'author_protocol': 'different'}}):
                with self.subTest(manifest=manifest), self.assertRaisesRegex(ValueError, 'author protocol'):
                    retry_delta.verify_recovery_protocol(manifest)


    def test_locked_run_cannot_recover(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            args = SimpleNamespace(run=root, skill_root=retry_delta.diagnostic.REPO, task='chain', checkpoint=1)
            with retry_delta.diagnostic.acquire_output_lock(root), \
                    patch.object(retry_delta.diagnostic, 'SKILL_ROOT', retry_delta.diagnostic.REPO), \
                    patch.object(retry_delta, 'recover') as recover:
                with self.assertRaisesRegex(ValueError, 'already writing'):
                    retry_delta.recover_run(args)
                recover.assert_not_called()

    def test_delta_scope_and_strict_source_binding(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            task = {'id': 'chain', 'group': 'slop', 'stages': 2}
            manifest = {'scope': 'slop', 'tasks': [task]}
            binding = {'authors': {'directory': 'source', 'manifest_sha256': 'hash'},
                       'allow_missing': False, 'preflight': None}
            for path in (root / 'author_reuse.json', root / 'tasks/chain/author_reuse.json'):
                retry_delta.diagnostic.record(path, binding)
            with self.assertRaisesRegex(ValueError, 'Strict author reuse'):
                retry_delta.recovery_target(root, manifest, 'chain', 2)
            with self.assertRaisesRegex(ValueError, 'outside the declared run scope'):
                retry_delta.recovery_target(root, manifest | {'task_filter': ['other']}, 'chain', 1)
            with self.assertRaisesRegex(ValueError, 'direct SlopCodeBench'):
                retry_delta.recovery_target(root, manifest | {'author_workflow': 'details'}, 'chain', 1)

    def test_timeouts_are_limited_to_full_snapshots_of_current_checkpoint(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            first, second = root / '1', root / '2'
            for directory in (first, second):
                directory.mkdir()
            for number in (1, 2):
                retry_delta.diagnostic.record(first / f'writer-timeout-{number}.json', {'phase': 'full_snapshot'})
            retry_delta.diagnostic.record(second / 'writer-timeout-1.json', {'phase': 'detail'})
            retry_delta.diagnostic.record(second / 'writer-timeout-2.json', {'phase': 'full_snapshot'})
            retry_delta.require_snapshot_timeouts(first)
            with self.assertRaisesRegex(ValueError, 'at this checkpoint'):
                retry_delta.require_snapshot_timeouts(second)
            retry_delta.diagnostic.record(second / 'writer-timeout-3.json', {'phase': 'full_snapshot'})
            retry_delta.require_snapshot_timeouts(second)


if __name__ == '__main__':
    unittest.main()
