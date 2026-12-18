import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import merge_shards


class ShardMergeTest(unittest.TestCase):
    def setup_run(self, root, selected=None, scope='slop'):
        root.mkdir(mode=0o700)
        manifest={'arm':'current','scope':scope,'tasks':[{'id':'one','group':'slop','stages':3},{'id':'two','group':'slop','stages':3}],'provenance':{'image':'same'}}
        if selected:
            manifest['task_filter']=selected
        (root/'manifest.json').write_text(json.dumps(manifest))

    def test_initialize_then_merge_disjoint_shards(self):
        with TemporaryDirectory() as folder:
            target, first, second = (Path(folder) / name for name in ('target', 'first', 'second'))
            self.setup_run(first, ['one'])
            self.setup_run(second, ['two'])
            for shard, task in ((first, 'one'), (second, 'two')):
                manifest = json.loads((shard / 'manifest.json').read_text())
                manifest['selected_ids'] = [task]
                manifest['extra_provenance'] = {'custom': 'value'}
                (shard / 'manifest.json').write_text(json.dumps(manifest))
                (shard / f'tasks/{task}/1').mkdir(parents=True)
                (shard / f'tasks/{task}/1/candidate.json').write_text('{}')
            original = {shard: merge_shards.files_under(shard) for shard in (first, second)}
            with patch('sys.argv', ['merge_shards.py', '--initialize', str(target), str(first), str(second)]):
                merge_shards.main()
                merge_shards.main()
            expected = merge_shards.full_manifest(json.loads((first / 'manifest.json').read_text()))
            self.assertEqual(json.loads((target / 'manifest.json').read_text()), expected)
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            for shard, task in ((first, 'one'), (second, 'two')):
                self.assertTrue((target / f'tasks/{task}/1/candidate.json').is_file())
                after = merge_shards.files_under(shard)
                after.pop(Path('.run.lock'), None)
                self.assertEqual(after, original[shard])

    def test_initialize_accepts_empty_private_directory(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            target.mkdir(mode=0o700)
            self.setup_run(shard, ['one'])
            merge_shards.initialize(target, shard)
            self.assertTrue((target / 'manifest.json').is_file())

    def test_initialize_can_retry_lock_only_target(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            target.mkdir(mode=0o700)
            (target / '.run.lock').touch()
            self.setup_run(shard, ['one'])
            merge_shards.initialize(target, shard)
            self.assertTrue((target / 'manifest.json').is_file())

    def test_initialize_rejects_nonempty_without_manifest(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            target.mkdir(mode=0o700)
            sentinel = target / 'keep'
            sentinel.write_text('existing evidence')
            self.setup_run(shard, ['one'])
            original = merge_shards.files_under(shard)
            with self.assertRaisesRegex(ValueError, 'nonempty directory'):
                merge_shards.initialize(target, shard)
            self.assertEqual({child for child in target.iterdir() if child.name != ".run.lock"}, {sentinel})
            observed = merge_shards.files_under(shard)
            observed.pop(Path(".run.lock"), None)
            self.assertEqual(observed, original)

    def test_initialize_rejects_incompatible_existing_manifest(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            self.setup_run(target, scope='host')
            self.setup_run(shard, ['one'])
            original = (target / 'manifest.json').read_bytes()
            with self.assertRaisesRegex(ValueError, 'Different benchmark manifest'):
                merge_shards.initialize(target, shard)
            self.assertEqual((target / 'manifest.json').read_bytes(), original)

    def test_initialize_rejects_contained_path_without_creating_it(self):
        with TemporaryDirectory() as folder:
            shard = Path(folder) / 'shard'
            self.setup_run(shard, ['one'])
            target = shard / 'contained'
            with self.assertRaisesRegex(ValueError, 'disjoint'):
                merge_shards.initialize(target, shard)
            self.assertFalse(target.exists())

    def test_initialize_requires_a_declared_shard(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            self.setup_run(shard)
            with self.assertRaisesRegex(ValueError, 'valid disjoint task subset'):
                merge_shards.initialize(target, shard)
            self.assertFalse((target / 'manifest.json').exists())

    def stage(self, root, number):
        folder = root / "tasks" / "two" / str(number)
        alias = f"receipt-{number}"
        verdict = {"findings": [], "strength": "Clear contract"}
        merge_shards.record(folder / "input.json", {"requirement": "public task", "files": {"main.py": str(number - 1)}})
        merge_shards.record(folder / "candidate.json", {"files": {"main.py": str(number)}, "invalid": None})
        merge_shards.record(folder / "grade.json", {"status": "tested", "passed": 1, "total": 1})
        merge_shards.record(folder / "result.json", {"identity": alias, "outcome": "tested",
                                                    "initial": verdict, "second": None})
        merge_shards.record(root / "blind" / f"{alias}.json", {"answer": verdict})

    def test_merge_rejects_stages_outside_declared_task_bounds(self):
        for append_recovery in (False, True):
            with self.subTest(append_recovery=append_recovery), TemporaryDirectory() as name:
                target, shard = Path(name) / "target", Path(name) / "shard"
                self.setup_run(target)
                self.setup_run(shard, ["two"])
                for number in range(1, 5):
                    self.stage(shard, number)
                with self.assertRaisesRegex(ValueError, "outside declared task bounds"):
                    merge_shards.merge(target, shard, append_recovery=append_recovery)
                self.assertFalse((target / "tasks").exists())
                self.assertFalse((target / "blind").exists())

    def test_disjoint_merge_rejects_missing_blind_receipt_before_copy(self):
        for append_recovery in (False, True):
            with self.subTest(append_recovery=append_recovery), TemporaryDirectory() as name:
                target, shard = Path(name) / "target", Path(name) / "shard"
                self.setup_run(target)
                self.setup_run(shard, ["two"])
                self.stage(shard, 1)
                self.stage(shard, 2)
                (shard / "blind/receipt-2.json").unlink()
                with self.assertRaisesRegex(ValueError, "invalid completed result receipt"):
                    merge_shards.merge(target, shard, append_recovery=append_recovery)
                self.assertFalse((target / "tasks").exists())
                self.assertFalse((target / "blind").exists())
                self.assertFalse((target / "merged-shards").exists())

    def test_disjoint_merge_accepts_completed_and_candidate_only_stages(self):
        with TemporaryDirectory() as name:
            target, shard = Path(name) / "target", Path(name) / "shard"
            self.setup_run(target)
            self.setup_run(shard, ["two"])
            self.stage(shard, 1)
            merge_shards.record(shard / "tasks/two/2/candidate.json", {"files": {"main.py": "2"}})
            merge_shards.merge(target, shard)
            self.assertEqual(merge_shards.files_under(target / "tasks/two"),
                             merge_shards.files_under(shard / "tasks/two"))
            self.assertTrue((target / "blind/receipt-1.json").is_file())

    def test_append_recovery_preserves_prefix_and_publishes_marker_last(self):
        with TemporaryDirectory() as name:
            target, shard = Path(name) / "target", Path(name) / "shard"
            self.setup_run(target)
            self.setup_run(shard, ["two"])
            self.stage(target, 1)
            self.stage(shard, 1)
            self.stage(shard, 2)
            prefix = merge_shards.files_under(target / "tasks/two")
            with self.assertRaisesRegex(ValueError, "Overlapping"):
                merge_shards.merge(target, shard)
            published = []
            original_copy = merge_shards.copy_receipt

            def copy(source, destination, scratch):
                if destination.name == "result.json":
                    self.assertTrue((destination.parent / "grade.json").is_file())
                    self.assertTrue((destination.parent / "candidate.json").is_file())
                    self.assertTrue((target / "blind/receipt-2.json").is_file())
                original_copy(source, destination, scratch)
                published.append(destination)

            with patch.object(merge_shards, "copy_receipt", side_effect=copy):
                merge_shards.merge(target, shard, append_recovery=True)
            self.assertEqual(published[-1], (target / "tasks/two/2/result.json").resolve())
            merged = merge_shards.files_under(target / "tasks/two")
            self.assertEqual(merged, merge_shards.files_under(shard / "tasks/two"))
            self.assertEqual({path: merged[path] for path in prefix}, prefix)
            merge_shards.merge(target, shard, append_recovery=True)
            self.assertEqual(len(list((target / "merged-shards").glob("*.json"))), 1)

    def test_append_recovery_rejects_changed_or_missing_prefix_before_copy(self):
        for mutation in ("change", "delete"):
            with self.subTest(mutation=mutation), TemporaryDirectory() as name:
                target, shard = Path(name) / "target", Path(name) / "shard"
                self.setup_run(target)
                self.setup_run(shard, ["two"])
                self.stage(target, 1)
                self.stage(shard, 1)
                self.stage(shard, 2)
                candidate = shard / "tasks/two/1/candidate.json"
                if mutation == "change":
                    candidate.write_text('{"files":{"main.py":"changed"}}')
                else:
                    candidate.unlink()
                before = merge_shards.files_under(target / "tasks/two")
                with self.assertRaisesRegex(ValueError, "changed or omitted"):
                    merge_shards.merge(target, shard, append_recovery=True)
                self.assertEqual(merge_shards.files_under(target / "tasks/two"), before)
                self.assertFalse((target / "blind/receipt-2.json").exists())

    def test_append_recovery_rejects_missing_blind_receipt(self):
        with TemporaryDirectory() as name:
            target, shard = Path(name) / "target", Path(name) / "shard"
            self.setup_run(target)
            self.setup_run(shard, ["two"])
            self.stage(target, 1)
            self.stage(shard, 1)
            self.stage(shard, 2)
            (shard / "blind/receipt-1.json").unlink()
            with self.assertRaisesRegex(ValueError, "invalid completed result receipt"):
                merge_shards.merge(target, shard, append_recovery=True)
            self.assertFalse((target / "blind/receipt-2.json").exists())
            self.assertFalse((target / "tasks/two/2").exists())

    def test_append_recovery_resumes_partial_append_then_later_snapshot(self):
        with TemporaryDirectory() as name:
            target, shard = Path(name) / "target", Path(name) / "shard"
            self.setup_run(target)
            self.setup_run(shard, ["two"])
            self.stage(target, 1)
            self.stage(shard, 1)
            self.stage(shard, 2)
            original_copy = merge_shards.copy_receipt

            def interrupt(source, destination, scratch):
                if destination == (target / "tasks/two/2/result.json").resolve():
                    raise RuntimeError("interrupted before result publication")
                original_copy(source, destination, scratch)

            with patch.object(merge_shards, "copy_receipt", side_effect=interrupt):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    merge_shards.merge(target, shard, append_recovery=True)
            self.assertTrue((target / "tasks/two/2/candidate.json").exists())
            self.assertFalse((target / "tasks/two/2/result.json").exists())
            merge_shards.merge(target, shard, append_recovery=True)
            self.stage(shard, 3)
            merge_shards.merge(target, shard, append_recovery=True)
            merge_shards.merge(target, shard, append_recovery=True)
            self.assertEqual(merge_shards.files_under(target / "tasks/two"),
                             merge_shards.files_under(shard / "tasks/two"))
            self.assertEqual(len(list((target / "merged-shards").glob("*.json"))), 2)

    def test_append_recovery_rejects_entire_omitted_selected_task(self):
        with TemporaryDirectory() as name:
            target, shard = Path(name) / "target", Path(name) / "shard"
            self.setup_run(target)
            self.setup_run(shard, ["two"])
            self.stage(target, 1)
            with self.assertRaisesRegex(ValueError, "omitted an existing selected task"):
                merge_shards.merge(target, shard, append_recovery=True)

    def test_merge_and_repeat_are_safe(self):
        with TemporaryDirectory() as folder:
            target,shard=Path(folder)/'target',Path(folder)/'shard'
            self.setup_run(target); self.setup_run(shard,['two'])
            stage=shard/'tasks/two/1'; stage.mkdir(parents=True)
            (stage/'candidate.json').write_text('{"files": {}}')
            (shard/'blind').mkdir(); (shard/'blind/alias.json').write_text('{}')
            merge_shards.merge(target,shard)
            merge_shards.merge(target,shard)
            self.assertTrue((target/'tasks/two/1/candidate.json').is_file())
            self.assertTrue((target/'blind/alias.json').is_file())
            (stage/'candidate.json').write_text('{"files": {"x":"changed"}}')
            with self.assertRaisesRegex(ValueError,'Overlapping'):
                merge_shards.merge(target,shard)

    def test_default_scope_accepts_disjoint_task_filter(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            self.setup_run(target, scope=None)
            self.setup_run(shard, ['two'], scope=None)
            stage = shard / 'tasks/two/1'
            stage.mkdir(parents=True)
            (stage / 'candidate.json').write_text('{}')
            merge_shards.merge(target, shard)
            self.assertTrue((target / 'tasks/two/1/candidate.json').is_file())

    def test_target_or_source_receipt_directory_cannot_escape_root(self):
        for name in ('blind', 'tasks', 'merged-shards'):
            for escaped_root in ('target', 'shard'):
                with self.subTest(name=name, escaped_root=escaped_root), TemporaryDirectory() as folder:
                    target, shard, outside = (Path(folder) / entry for entry in ('target', 'shard', 'outside'))
                    self.setup_run(target)
                    self.setup_run(shard, ['two'])
                    outside.mkdir()
                    root = target if escaped_root == 'target' else shard
                    (root / name).symlink_to(outside, target_is_directory=True)
                    with self.assertRaisesRegex(ValueError, 'Unsafe receipt directory'):
                        merge_shards.merge(target, shard)
                    self.assertEqual(list(outside.iterdir()), [])

    def test_dangling_destination_symlink_is_rejected(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            self.setup_run(target)
            self.setup_run(shard, ['two'])
            (target / 'blind').mkdir()
            (shard / 'blind').mkdir()
            outside = Path(folder) / 'outside.json'
            (target / 'blind/alias.json').symlink_to(outside)
            (shard / 'blind/alias.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'Conflicting or unsafe'):
                merge_shards.merge(target, shard)
            self.assertFalse(outside.exists())

    def test_private_receipts_and_exact_bytes(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            self.setup_run(target)
            self.setup_run(shard, ['two'])
            (shard / 'blind').mkdir()
            content = '{\n    "answer": {}\n}\n'
            (shard / 'blind/alias.json').write_text(content)
            target.chmod(0o755)
            with self.assertRaisesRegex(ValueError, 'private permissions'):
                merge_shards.merge(target, shard)
            target.chmod(0o700)
            merge_shards.merge(target, shard)
            merge_shards.merge(target, shard)
            self.assertEqual((target / 'blind/alias.json').read_text(), content)

    def test_shard_profiles_and_filters_intersect(self):
        with TemporaryDirectory() as folder:
            target, shard = Path(folder) / 'target', Path(folder) / 'shard'
            self.setup_run(target)
            self.setup_run(shard, ['one', 'two'])
            manifest = json.loads((shard / 'manifest.json').read_text())
            manifest['selected_ids'] = ['two']
            (shard / 'manifest.json').write_text(json.dumps(manifest))
            (shard / 'tasks/one/1').mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'Unexpected shard task'):
                merge_shards.merge(target, shard)

    def test_manifest_mismatch_cannot_copy_receipts(self):
        with TemporaryDirectory() as folder:
            target,shard=Path(folder)/'target',Path(folder)/'shard'
            self.setup_run(target); self.setup_run(shard,['two'])
            manifest=json.loads((shard/'manifest.json').read_text()); manifest['provenance']['image']='different'
            (shard/'manifest.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError,'manifest'):
                merge_shards.merge(target,shard)
            self.assertFalse((target/'tasks').exists())


if __name__=='__main__':
    unittest.main()
