"""Install the Codex gate and its skill protocol in a disposable profile."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


class SkillInstallationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.base = Path(workspace.name).resolve()
        self.home = self.base / "new home"
        self.home.mkdir(mode=0o700)
        self.codex = self.base / "codex profile"
        self.skills = self.home / ".agents/skills"
        self.env = {"PATH": os.defpath, "HOME": str(self.home), "CODEX_HOME": str(self.codex),
                    "SKILL_MODEL": "deepseek"}

    def invoke(self, *args, data=b"", check=True):
        return subprocess.run(args, cwd=self.base, env=self.env, input=data,
                              capture_output=True, check=check, timeout=15)

    def install(self, *, check=True):
        return self.invoke(sys.executable, "-I", "-B", HERE / "install_gate.py", check=check)

    def test_prepare_installs_codex_skills_and_pins_protocol(self):
        result = self.invoke(sys.executable, "-B", HERE / "e01.py", "prepare",
                             "--root", self.base / "report", "--image", "golang@sha256:" + "a" * 64)
        self.assertEqual(result.stdout, b"")
        self.invoke("diff", "-qr", ROOT / "skills", self.skills)
        self.assertFalse((self.home / ".claude").exists())
        self.assertEqual({p.name for p in self.codex.iterdir()}, {"agents", "hooks.json"})

        manifest = json.loads((self.home / ".cache/timmy-review/installation.json").read_bytes())
        for name in ("timmy-code-style/SKILL.md", "timmy-posd/SKILL.md", "timmy-ui/SKILL.md",
                     "timmy-code-style/references/gate.md", "timmy-code-style/references/review.md",
                     "timmy-code-style/references/architecture-review.md"):
            expected = hashlib.sha256((ROOT / "skills" / name).read_bytes()).hexdigest()
            self.assertEqual(manifest["files"][str(self.skills / name)], expected)

        (self.skills / "timmy-code-style/references/gate.md").write_text("changed")
        result = self.invoke(self.home / ".local/bin/timmy-gate", "client", "--codex", self.base / "absent",
                             data=b"check", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout),
                         {"status": "BLOCKED", "reason": "Изменён установленный комплект Quality Gate"})

    def test_shell_install_before_and_after_gate_preserves_existing_files(self):
        self.env["SKILL_MODEL"] = "codex"
        self.invoke("sh", ROOT / "install.sh")
        skill = self.skills / "timmy-code-style/SKILL.md"
        before = skill.stat()
        self.codex.mkdir()
        config = self.codex / "config.toml"
        config.write_text("# existing settings")
        self.install()
        self.assertTrue((self.codex / "hooks.json").is_file())
        self.invoke("sh", ROOT / "install.sh")
        self.assertEqual(skill.stat().st_ino, before.st_ino)
        self.assertEqual(skill.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(config.read_text(), "# existing settings")

    def test_duplicate_or_modified_skill_blocks_entire_installation(self):
        for directory in (self.codex / "skills", self.skills):
            with self.subTest(directory=directory):
                last = directory / "timmy-ui"
                last.mkdir(parents=True)
                local = last / "SKILL.md"
                local.write_text("local copy")
                before = set(self.base.rglob("*"))
                result = self.install(check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(str(last), result.stderr.decode())
                self.assertEqual(set(self.base.rglob("*")), before)
                self.assertEqual(local.read_text(), "local copy")
                local.unlink()
                last.rmdir()
        self.install()
        self.assertTrue((self.skills / "timmy-ui/SKILL.md").is_file())

    def test_refused_hook_does_not_install_skills(self):
        self.codex.mkdir()
        hooks = self.codex / "hooks.json"
        hooks.write_text("{}")
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(hooks.read_text(), "{}")
        self.assertFalse(self.skills.exists())

    def test_refuses_linked_skill_parent(self):
        other = self.base / "other"
        other.mkdir()
        (self.home / ".agents").symlink_to(other)
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(list(other.iterdir()), [])
        self.assertFalse(self.codex.exists())

    def test_failed_last_copy_removes_only_new_files(self):
        copy = self.base / "cp"
        copy.write_text('#!/bin/sh\ncase "$2" in */timmy-ui/.) exit 1 ;; esac\nexec /bin/cp "$@"\n')
        copy.chmod(0o700)
        self.env["PATH"] = str(self.base) + os.pathsep + os.defpath
        unrelated = self.skills / "local"
        unrelated.mkdir(parents=True)
        before = set(self.base.rglob("*"))
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(set(self.base.rglob("*")), before)
        self.env["PATH"] = os.defpath
        self.install()
        self.assertTrue((self.skills / "timmy-ui/SKILL.md").is_file())
        self.assertTrue(unrelated.is_dir())


if __name__ == "__main__":
    unittest.main()
