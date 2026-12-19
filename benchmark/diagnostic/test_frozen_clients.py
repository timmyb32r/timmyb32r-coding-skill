"""Every frozen runner rejects TIMMY_CLIENT=deepclaude before touching inputs or models."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import diagnostic
import design_compare
import host_audit.replay as replay
import review_eval
import witness_repair

ROOT = Path(__file__).resolve().parent.parent.parent


class InProcessGatesTest(unittest.TestCase):
    def test_importable_frozen_runners_reject_deepclaude(self):
        cases = (
            (design_compare, [str(ROOT / "unused"),
                              *(flag for arm in review_eval.ARMS for flag in (f"--{arm}", "h", "s"))]),
            (review_eval, [str(ROOT / "unused"), "--baseline", "b"]),
            (witness_repair, ["--run", "r", "--skill-root", "s", "--output", "o", "--scratch", "x"]),
            (replay, ["--run", "r"]),
        )
        for module, argv in cases:
            with self.subTest(module=module.__name__), \
                    patch.object(diagnostic.model, "CLIENT", "deepclaude"), \
                    patch.object(sys, "argv", [module.__file__, *argv]), \
                    self.assertRaises(SystemExit) as caught:
                module.main()
            self.assertEqual(caught.exception.code, 2)

    def test_replay_guard_fires_before_creating_scratch(self):
        with tempfile.TemporaryDirectory() as folder:
            scratch = Path(folder) / "scratch"
            with patch.object(diagnostic.model, "CLIENT", "deepclaude"), \
                    patch.object(sys, "argv", [replay.__file__, "--run", "r", "--scratch", str(scratch)]), \
                    self.assertRaises(SystemExit):
                replay.main()
            self.assertFalse(scratch.exists())


class SubprocessGatesTest(unittest.TestCase):
    SCRIPTS = (
        ("benchmark/diagnostic_holdout/run.py", []),
        ("benchmark/diagnostic_hard_holdout/run.py", []),
        ("benchmark/diagnostic_preflight/run.py", []),
        ("benchmark/diagnostic_independent/run.py", ["--tasks", "t", "--profiles", "p", "--output", "o"]),
    )

    def test_cli_frozen_runners_reject_deepclaude_before_work(self):
        environment = {**os.environ, "TIMMY_CLIENT": "deepclaude"}
        for script, arguments in self.SCRIPTS:
            with self.subTest(script=script):
                result = subprocess.run(
                    [sys.executable, "-IB", str(ROOT / script), *arguments],
                    env=environment, capture_output=True, text=True, timeout=120,
                )
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("frozen to the Codex client", result.stderr)


if __name__ == "__main__":
    unittest.main()
