"""Offline checks plus optional CLI tests with TRY01_TEST_SCB=/path/to/cache."""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import scb


class PromptTests(unittest.TestCase):
    def test_prepare_rejects_bad_download_and_recovers(self):
        name = "code_search/checkpoint_1.md"
        source = b"%%%ENTRYPOINT:entry_file%%%\n%%%ENTRYPOINT:entry_command%%%\n"
        manifest = {name: hashlib.sha256(source).hexdigest()}
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(scb, "_SHA256", manifest),
        ):
            cache = Path(folder)
            with patch("subprocess.check_output", return_value=b"broken"):
                with self.assertRaises(ValueError):
                    scb.prepare(cache)
            self.assertFalse((cache / name).exists())

            with (
                patch("subprocess.check_output", return_value=source),
                patch("subprocess.run"),
            ):
                scb.prepare(cache)
            self.assertEqual(scb.prompt(cache, "A", 1), "main.py\npython3 main.py\n")

            (cache / name).write_bytes(b"edited")
            with self.assertRaises(ValueError):
                scb.prompt(cache, "A", 1)

    def test_modified_tests_never_run(self):
        with tempfile.TemporaryDirectory() as folder:
            cache = Path(folder)
            tests = cache / "etl_pipeline/tests"
            tests.mkdir(parents=True)
            (tests / "conftest.py").write_text("raise AssertionError()")
            with self.assertRaises(ValueError):
                scb.grade(cache, "B", 1, cache)


@unittest.skipUnless(
    os.environ.get("TRY01_TEST_SCB"),
    "needs the prepared cache and sandbox-exec or Bubblewrap",
)
class GradingTests(unittest.TestCase):
    def test_official_suites_and_new_requirements(self):
        cache = Path(os.environ["TRY01_TEST_SCB"])
        with tempfile.TemporaryDirectory() as folder:
            solution = Path(folder)
            (solution / "main.py").write_text("raise SystemExit(1)")
            for task, counts in [("A", (13, 10)), ("B", (41, 31))]:
                for phase, count in enumerate(counts, start=1):
                    with self.subTest(task=task, phase=phase):
                        self.assertNotIn(
                            "%%%ENTRYPOINT", scb.prompt(cache, task, phase)
                        )
                        results = scb.grade(cache, task, phase, solution)
                        self.assertEqual(len(results), count)
                        self.assertFalse(any(results.values()))

    def test_own_tests_need_a_passing_case_and_can_run_the_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            solution = Path(folder) / "submission"
            solution.mkdir()
            (solution.parent / "private").write_text("hidden")
            (solution / "main.py").write_text("print('done')")
            tests = solution / "test_main.py"
            self.assertFalse(scb.selftest(solution))
            tests.write_text("")
            self.assertFalse(scb.selftest(solution))
            tests.write_text("""
import errno
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

class CliTest(unittest.TestCase):
    def test_cli(self):
        with self.assertRaises((PermissionError, FileNotFoundError)):
            Path("../private").read_text()
        with self.assertRaises(OSError) as failure:
            Path("unwanted").touch()
        self.assertIn(failure.exception.errno, (errno.EACCES, errno.EPERM, errno.EROFS))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "input").write_text("data")
            result = subprocess.check_output([sys.executable, "main.py"])
            self.assertEqual(result.strip(), b"done")
""")
            self.assertTrue(scb.selftest(solution))
            self.assertFalse((solution / "unwanted").exists())
            passing = tests.read_text()
            tests.write_text(passing.replace('b"done"', 'b"wrong"'))
            self.assertFalse(scb.selftest(solution))
            tests.write_text(
                passing.replace(
                    "class CliTest", '@unittest.skip("skip")\nclass CliTest'
                )
            )
            self.assertFalse(scb.selftest(solution))


if __name__ == "__main__":
    unittest.main()
