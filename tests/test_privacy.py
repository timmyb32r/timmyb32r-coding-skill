"""Synthetic fixtures only. No user Git settings, scanners or external services needed."""

import gzip
import ipaddress
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "privacy.py"


class PrivacyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.root = self.work / "draft"
        self.root.mkdir()
        self.doc = self.root / "README.md"
        self.doc.write_text("A short note.\n", encoding="utf-8")

    def check(self, *args, failure=None):
        result = subprocess.run(
            [sys.executable, "-I", "-B", SCRIPT, "--root", self.root, *args],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, int(failure is not None), result.stderr)
        if failure is not None:
            self.assertIn(failure, result.stderr)
            self.assertNotIn(str(self.work), result.stderr)
            self.assertEqual(result.stdout, "")
        return result.stdout + result.stderr

    def test_public_examples_and_ignored_files(self):
        self.doc.write_text(
            "timmy-code-style https://example.org/help\n", encoding="utf-8"
        )
        (self.root / ".gitignore").write_text("*.zip\n", encoding="utf-8")
        self.check()
        (self.root / "discard.zip").touch()
        self.check(failure="file-type")

    def test_dockerfile_is_scanned_like_other_text(self):
        dockerfile = self.root / "Dockerfile"
        dockerfile.write_text("FROM python:3.12\n", encoding="utf-8")
        self.check()
        dockerfile.write_text("COPY /" + "Users/fiction/private /app\n", encoding="utf-8")
        self.check(failure="local-path")

    def test_names_and_data_are_not_logged(self):
        self.doc.rename(self.root / "snow-moon.md")
        deny = self.work / "filter"
        deny.write_text("SnowMoon\n", encoding="utf-8")
        output = self.check("--deny", deny, failure="private-term")
        self.assertNotIn("snow", output.lower())

    def test_redaction_and_signals(self):
        for text, reason in (
            ("/" + "Users" + "/fiction/diary", "local-path"),
            ("file" + "://device", "local-path"),
            ("~" + "/draft", "local-path"),
            ("artist" + "@" + "example.org", "mail"),
            ("token" + " = " + "x" * 25, "credential"),
            ("a" + chr(0) + "b", "control"),
        ):
            with self.subTest(reason=reason):
                self.doc.write_text("title\n" + text, encoding="utf-8")
                output = self.check(failure=reason)
                self.assertIn("item=1 line=2", output)
                self.assertNotIn(text, output)

    def test_nonmatching_words_and_later_match(self):
        deny = self.work / "words"
        deny.write_text("mint garden\nblue lake\n", encoding="utf-8")
        self.check("--deny", deny)
        self.doc.write_text("ok\nblue-lake\n", encoding="utf-8")
        output = self.check("--deny", deny, failure="private-term")
        self.assertIn("item=1 line=2", output)

    def test_replay_exceptions_are_bound_to_approved_bytes(self):
        source = SCRIPT.parents[1] / "benchmark/diagnostic/public189"
        subset = self.root / "benchmark/diagnostic/public189"
        subset.mkdir(parents=True)
        for name in ("manifest.json", "bank.json"):
            shutil.copyfile(source / name, subset / name)
        self.check()
        (subset / "bank.json").write_bytes((source / "bank.json").read_bytes() + b" ")
        self.check(failure="local-path")
        (subset / "bank.json").unlink()
        self.doc.write_text(str(ipaddress.IPv4Address(0x7F000001)))
        self.check(failure="network")

    def test_dictionary_after_json_decoding(self):
        self.doc.with_suffix(".json").write_text(
            r'{"field": "lav\u0065nder coast"}', encoding="utf-8"
        )
        deny = self.work / "words"
        deny.write_text("LavenderCoast\n", encoding="utf-8")
        self.check("--deny", deny, failure="private-term")

    def test_private_inputs_must_be_external_and_nonempty(self):
        self.check("--deny", self.doc, failure="external-input-required")
        words = self.work / "words"
        words.touch()
        self.check("--deny", words, failure="empty-list-or-item")
        words.write_text(str(self.doc), encoding="utf-8")
        self.check("--sources", words, failure="external-input-required")
        self.check("--scanner", self.doc, failure="external-input-required")

    def test_large_guide_scanned_through_final_byte(self):
        guide = self.root / "guide.html"
        deny = self.work / "words"
        deny.write_text("LavenderCoast", encoding="utf-8")
        guide.write_bytes(b" " * (4 << 20) + b"LavenderCoast")
        self.check("--deny", deny, failure="private-term")
        guide.write_bytes(b" " * ((5 << 20) + 1))
        self.check(failure="special-or-large-file")

    def test_hidden_and_special_files(self):
        folder = self.root / ".venv"
        folder.mkdir()
        self.check(failure="unexpected-name")
        folder.rmdir()
        os.link(self.doc, self.work / "outside")
        self.check(failure="special-or-large-file")

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_local_ide_exception_requires_git_ignore_and_empty_index(self):
        def git(*args):
            subprocess.run(
                ["git", "-C", self.root, *args],
                check=True,
                capture_output=True,
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": str(self.work),
                    "GIT_CONFIG_NOSYSTEM": "1",
                },
            )

        git("init")
        for name in (".idea", ".omc"):
            with self.subTest(name=name):
                folder = self.root / name
                folder.mkdir()
                (folder / "local.xml").write_text("private", encoding="utf-8")
                self.check("--local-ide", failure="publishable-ide-files")
                ignore = self.root / ".gitignore"
                ignore.write_text(f"/{name}/\n", encoding="utf-8")
                self.check(failure="unexpected-name")
                self.check("--local-ide")
                git("add", "-f", f"{name}/local.xml")
                self.check("--local-ide", failure="publishable-ide-files")
                git("rm", "--cached", "-f", f"{name}/local.xml")
                (folder / "local.xml").unlink()
                folder.rmdir()
                ignore.unlink()

    def test_no_following_symlinks(self):
        (self.root / "alias.md").symlink_to(self.doc)
        self.check(failure="symlink")

    def test_scanner_errors_stop_the_check_and_hide_logs(self):
        scanner = self.work / "scanner"
        scanner.write_text(
            "#!/bin/sh\necho unfiltered >&2\nexit 19\n", encoding="utf-8"
        )
        scanner.chmod(0o700)
        output = self.check("--scanner", scanner, failure="gitleaks-match")
        self.assertNotIn("unfiltered", output)

    @unittest.skipUnless(shutil.which("rg"), "requires ripgrep")
    def test_overlap_spans_reads_and_respects_boundaries(self):
        secret = self.work / "archive.gz"
        paths = self.work / "inputs"
        paths.write_text(str(secret), encoding="utf-8")
        sample = "Слива" * 14
        self.doc.write_text("head\n" + sample, encoding="utf-8")
        with gzip.open(secret, "wb") as stream:
            stream.write(b"x" * ((1 << 20) - 17) + (" ".join(sample)).encode())
        output = self.check("--sources", paths, failure="source-overlap")
        self.assertIn("item=1 line=2", output)
        self.assertNotIn("Слива", output)
        self.doc.write_text("abc" * 36, encoding="utf-8")
        self.check("--sources", paths)
        secret.write_bytes(b"bad")
        self.check("--sources", paths, failure="incomplete")

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_other_branch_cannot_hide_a_deleted_file(self):
        def git(*args):
            subprocess.run(
                ["git", "-C", self.root, *args],
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": str(self.work),
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Example",
                    "GIT_COMMITTER_NAME": "Example",
                    "GIT_AUTHOR_EMAIL": "sample",
                    "GIT_COMMITTER_EMAIL": "sample",
                },
                check=True,
                capture_output=True,
            )

        git("init", "-b", "base")
        git("add", "README.md")
        git("commit", "-m", "start")
        deny = self.work / "words"
        deny.write_text("snowball\n", encoding="utf-8")
        self.check("--history", "--deny", deny)
        git("switch", "-c", "retired")
        self.doc.write_text("artist" + "@" + "example.org", encoding="utf-8")
        git("commit", "-am", "sample")
        git("switch", "base")
        self.check()
        self.check("--history", failure="mail")


if __name__ == "__main__":
    unittest.main()
