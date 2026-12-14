"""Public installation paths, using a fresh home and the system shell."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ("timmy-code-style", "timmy-posd", "timmy-ui")


def contents(directory):
    return {
        path.relative_to(directory): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file()
    }


class InstallTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.home = self.root / "user home"
        self.home.mkdir()
        self.target = self.home / ".agents/skills"
        self.project = self.root / "new checkout"
        self.project.mkdir()
        shutil.copytree(ROOT / "skills", self.project / "skills")
        for name in ("Makefile", "guide.html", "install.sh"):
            shutil.copyfile(ROOT / name, self.project / name)
        self.env = {
            "PATH": os.defpath,
            "HOME": str(self.home),
            "TMPDIR": str(self.root),
            "PYTHON": "python-is-not-installed",
        }

    def invoke(self, *args, success=True):
        result = subprocess.run(
            args,
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def install(self, *args, success=True):
        return self.invoke("sh", self.project / "install.sh", *args, success=success)

    def test_default_make_checks_package_without_installing(self):
        before = contents(self.project)
        self.invoke("make", "-C", self.project)
        self.assertEqual(before, contents(self.project))
        self.assertEqual(list(self.home.iterdir()), [])
        (self.project / "guide.html").unlink()
        self.invoke("make", "-C", self.project, success=False)

    def test_shell_then_make_install_again(self):
        self.install()
        self.invoke("make", "-C", self.project, "install")
        self.assertEqual(contents(self.target), contents(ROOT / "skills"))
        for name in SKILLS:
            self.assertTrue((self.target / name / "SKILL.md").is_file())
        self.assertFalse(any(path.is_symlink() for path in self.target.rglob("*")))
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".agents/AGENTS.md").exists())

    def test_local_changes_in_last_skill_block_all_copies(self):
        last = self.target / SKILLS[-1]
        last.mkdir(parents=True)
        (last / "SKILL.md").write_text("my version")
        before = contents(self.home)
        result = self.install(success=False)
        self.assertIn(str(last), result.stderr)
        self.assertEqual(contents(self.home), before)

    def test_rejects_dangling_link(self):
        self.target.mkdir(parents=True)
        link = self.target / SKILLS[-1]
        link.symlink_to(self.root / "missing")
        self.install(success=False)
        self.assertTrue(link.is_symlink())
        self.assertEqual(list(self.target.iterdir()), [link])

    def test_existing_codex_copy_prevents_duplicate(self):
        for custom in (False, True):
            with self.subTest(custom=custom):
                directory = self.home / ("custom" if custom else ".codex")
                if custom:
                    self.env["CODEX_HOME"] = str(directory)
                old = directory / "skills" / SKILLS[-1]
                old.mkdir(parents=True)
                result = self.install(success=False)
                self.assertIn(str(old), result.stderr)
                self.assertFalse(self.target.exists())

    def test_failed_copy_removes_only_new_skills(self):
        preserved = SKILLS[0]
        self.target.mkdir(parents=True)
        shutil.copytree(ROOT / "skills" / preserved, self.target / preserved)
        (self.target / "other").mkdir()
        (self.target / "other" / "note").write_text("unchanged")
        previous = contents(self.target)
        # Fail after one successful copy and creation of the last directory.
        copy = self.root / "cp"
        copy.write_text(
            '#!/bin/sh\ncase "$2" in */timmy-ui/.) exit 1 ;; esac\nexec /bin/cp "$@"\n'
        )
        copy.chmod(0o700)
        self.env["PATH"] = str(self.root) + os.pathsep + os.defpath
        self.install(success=False)
        self.assertEqual(contents(self.target), previous)
        self.assertEqual({p.name for p in self.target.iterdir()}, {preserved, "other"})

    def test_incomplete_checkout(self):
        (self.project / "skills" / SKILLS[-1] / "SKILL.md").unlink()
        result = self.install(success=False)
        self.assertIn(SKILLS[-1], result.stderr)
        self.assertFalse(self.target.exists())
        self.invoke("make", "-C", self.project, success=False)

    def test_can_install_in_one_existing_project(self):
        client = self.root / "project with spaces"
        self.install(client, success=False)
        self.assertFalse(client.exists())
        client.mkdir()
        self.install(client)
        self.assertEqual(contents(client / ".agents/skills"), contents(ROOT / "skills"))
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
