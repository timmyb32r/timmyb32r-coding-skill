"""Exercise the gate against a real, disposable Git worktree."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gate import snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve() / "project"
        self.root.mkdir()
        self.copy = self.root.with_name("copy")
        self.git("init", "-q")
        self.file = self.root / "app"
        self.file.write_bytes(b"base")
        self.git("add", "app")
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=fixture@localhost",
                        "-c", "commit.gpgsign=false", *args], cwd=self.root, check=True)

    def commit(self):
        self.git("commit", "-qm", "test")

    def test_baseline_keeps_staged_worktree_and_untracked_changes(self):
        self.file.write_bytes(b"staged")
        self.git("add", "app")
        self.file.write_bytes(b"edited")
        (self.root / "new").write_bytes(b"\x00\xff")
        baseline = snapshot.fingerprint(self.root)
        self.assertEqual(snapshot.capture(self.root, self.copy), baseline)
        self.assertEqual((self.copy / "app").read_bytes(), b"edited")
        self.assertEqual((self.copy / "new").read_bytes(), b"\x00\xff")
        self.assertFalse((self.copy / ".git").exists())
        self.assertEqual(snapshot.fingerprint(self.root), baseline)
        self.file.write_bytes(b"updated")
        candidate = self.copy.with_name("candidate")
        self.assertNotEqual(snapshot.capture(self.root, candidate), baseline)
        self.assertEqual(snapshot.changed_paths(self.copy, candidate), ["app"])

    def test_index_and_head_change_without_worktree_changes(self):
        self.file.write_bytes(b"new")
        before = snapshot.fingerprint(self.root)
        self.git("add", "app")
        staged = snapshot.fingerprint(self.root)
        self.assertNotEqual(staged, before)
        self.commit()
        self.assertNotEqual(snapshot.fingerprint(self.root), staged)

    def test_unborn_head_allows_initial_capture(self):
        self.git("update-ref", "-d", "HEAD")
        self.assertEqual(snapshot.fingerprint(self.root), snapshot.capture(self.root, self.copy))

    def test_conflict_and_submodule_even_without_worktree_file(self):
        self.file.unlink()
        oid = subprocess.check_output(["git", "rev-parse", "HEAD:app"], cwd=self.root).strip()
        self.git("rm", "--cached", "-q", "app")
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.root, check=True,
                       input=b"100644 " + oid + b" 1\tapp\n")
        with self.assertRaisesRegex(ValueError, "conflict"):
            snapshot.fingerprint(self.root)
        self.git("update-index", "--force-remove", "app")
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root).strip()
        self.git("update-index", "--add", "--cacheinfo", "160000", commit.decode(), "module")
        with self.assertRaisesRegex(ValueError, "unsupported Git entry"):
            snapshot.fingerprint(self.root)

    def test_secrets_and_repository_boundaries(self):
        for name in (".env", ".arc", "nested/.git"):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(exist_ok=True)
                path.touch()
                with self.assertRaises(ValueError):
                    snapshot.capture(self.root, self.copy)
                self.assertFalse(self.copy.exists())
                path.unlink()

    def test_ignored_input_and_empty_directory_are_part_of_copy(self):
        (self.root / ".gitignore").write_text("config\n")
        (self.root / "config").write_text("version=1")
        (self.root / "empty").mkdir()
        before = snapshot.capture(self.root, self.copy)
        self.assertTrue((self.copy / "empty").is_dir())
        self.assertEqual((self.copy / "config").read_text(), "version=1")
        (self.root / "config").write_text("version=2")
        self.assertNotEqual(snapshot.fingerprint(self.root), before)

    def test_symlink_to_project_cannot_redirect_destination(self):
        alias = self.root.with_name("alias")
        alias.symlink_to(self.root)
        with self.assertRaises(ValueError):
            snapshot.capture(self.root, alias / "inside")
        self.assertFalse((self.root / "inside").exists())

    def test_changes_preserving_size_and_mtime_mode_rename_and_deletion(self):
        before = snapshot.fingerprint(self.root)
        original = self.file.stat()
        self.file.write_bytes(b"edit")
        os.utime(self.file, ns=(original.st_atime_ns, original.st_mtime_ns))
        edited = snapshot.fingerprint(self.root)
        self.assertNotEqual(edited, before)
        self.file.chmod(0o755)
        executable = snapshot.capture(self.root, self.copy)
        self.assertNotEqual(executable, edited)
        self.assertEqual((self.copy / "app").stat().st_mode & 0o777, 0o700)
        self.file.rename(self.root / "moved")
        renamed = snapshot.fingerprint(self.root)
        self.assertNotEqual(renamed, executable)
        (self.root / "moved").unlink()
        self.assertNotEqual(snapshot.fingerprint(self.root), renamed)

    def test_bad_inputs_block_capture_without_partial_output(self):
        bad = self.root / "bad"
        for create in (lambda: bad.symlink_to(self.root.parent), lambda: os.mkfifo(bad),
                       lambda: bad.touch(mode=0o000)):
            with self.subTest(create=create):
                create()
                with self.assertRaises((ValueError, OSError)):
                    snapshot.capture(self.root, self.copy)
                self.assertFalse(self.copy.exists())
                bad.unlink()

    def test_file_count_and_size_limits(self):
        for number in range(999):
            (self.root / str(number)).touch()
        snapshot.fingerprint(self.root)
        extra = self.root / "extra"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "1000"):
            snapshot.fingerprint(self.root)
        extra.unlink()
        with self.file.open("wb") as stream:
            stream.truncate(10 * 1024 * 1024)
        snapshot.fingerprint(self.root)
        with self.file.open("ab") as stream:
            stream.write(b"x")
        with self.assertRaisesRegex(ValueError, "10 MiB"):
            snapshot.fingerprint(self.root)

    def test_existing_or_internal_destination_is_untouched(self):
        for target in (self.root / "inside", self.file, self.root.parent):
            with self.subTest(target=target), self.assertRaises((ValueError, OSError)):
                snapshot.capture(self.root, target)
        self.assertFalse((self.root / "inside").exists())
        self.assertEqual(self.file.read_bytes(), b"base")

    def test_external_edit_during_capture_discards_copy(self):
        fingerprint = snapshot.fingerprint

        def edit_and_recheck(root):
            self.file.write_bytes(b"external")
            return fingerprint(root)

        with patch.object(snapshot, "fingerprint", side_effect=edit_and_recheck):
            with self.assertRaisesRegex(ValueError, "changed"):
                snapshot.capture(self.root, self.copy)
        self.assertFalse(self.copy.exists())
        self.assertEqual(self.file.read_bytes(), b"external")
        self.assertEqual(snapshot.capture(self.root, self.copy), fingerprint(self.root))
