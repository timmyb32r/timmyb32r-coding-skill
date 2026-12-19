"""Offline tests for the holdout runner client selection. No model calls."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))

import run_holdout  # noqa: E402

FAKE_CLAUDE = """#!/bin/sh
{
  printf 'arg0=%s\\n' "$0"
  i=1
  for arg in "$@"; do
    printf 'arg%s=%s\\n' "$i" "$arg"
    i=$((i + 1))
  done
  env | sort
} > "$(dirname "$0")/capture.txt"
cat > "$(dirname "$0")/stdin.txt"
printf '%s\\n' '{"type":"result","subtype":"success","is_error":false,"result":"found defect D1","usage":{"output_tokens":7}}'
"""


def captured(bin_dir):
    text = (Path(bin_dir) / "capture.txt").read_text(encoding="utf-8")
    args, env = [], {}
    for line in text.splitlines():
        if line.startswith("arg") and "=" in line:
            args.append(line.split("=", 1)[1])
        elif "=" in line:
            key, _, value = line.partition("=")
            env[key] = value
    return args, env


class ReviewArgsTest(unittest.TestCase):
    def test_codex_client_keeps_original_flags(self):
        args = run_holdout.codex_review_args(Path("run"), "gpt-6.2-sol", Path("run/a.txt"))
        self.assertEqual(args[:2], ["codex", "exec"])
        self.assertIn("--ignore-user-config", args)
        self.assertIn("--ephemeral", args)
        self.assertEqual(args[-5:-2], ["-m", "gpt-6.2-sol", "-o"])
        self.assertEqual(args[-1], "-")


class CollectReviewsTest(unittest.TestCase):
    def test_collect_reviews_writes_client_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cases = root / "cases.json"
            cases.write_text(json.dumps({
                "c1": {"task": "task one", "defects": {"d1": "a defect"}},
                "c2": {"task": "task two", "defects": {}},
            }))
            for client, model_name, endpoint in (
                ("codex", "gpt-6.2-sol", None),
                ("deepclaude", "deepseek-v4-pro", "https://a.test/anthropic"),
            ):
                directory = root / f"run-{client}"
                with self.subTest(client=client), \
                        patch.object(run_holdout.model, "CLIENT", client), \
                        patch.object(run_holdout.model, "deepclaude_endpoint", return_value=endpoint), \
                        patch.object(run_holdout, "skills_text", return_value="SKILL"), \
                        patch.object(run_holdout, "run_review",
                                     side_effect=lambda d, b, p, m: (d / f"{b}.answer.txt").write_text("ok")):
                    run_holdout.collect_reviews(directory, "working", 2, cases, model_name)
                metadata = json.loads((directory / "inputs.json").read_text())
                self.assertEqual(metadata["client"], client)
                self.assertEqual(metadata["model"], model_name)
                self.assertEqual(metadata.get("endpoint"), endpoint)
                if endpoint:
                    self.assertEqual(metadata.get("effort"), "low")
                else:
                    self.assertNotIn("effort", metadata)


class JudgeReuseTest(unittest.TestCase):
    def metadata(self, client="codex", model="gpt-6.2-sol", endpoint=None):
        result = {"client": client, "model": model}
        if endpoint:
            result["endpoint"] = endpoint
        return result

    def test_legacy_codex_metadata_reuses_with_codex_client(self):
        with patch.object(run_holdout.model, "CLIENT", "codex"):
            self.assertIsNone(run_holdout.judge_reuse_error({"model": "gpt-6.2-sol"}, "gpt-6.2-sol"))

    def test_judge_only_rejects_a_different_client(self):
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(self.metadata(), "gpt-6.2-sol"))
        with patch.object(run_holdout.model, "CLIENT", "codex"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(
                self.metadata(client="deepclaude", model="deepseek-v4-pro"), "deepseek-v4-pro"))

    def test_judge_only_rejects_a_different_endpoint(self):
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"), \
                patch.object(run_holdout.model, "deepclaude_endpoint", return_value="https://a.test/anthropic"):
            self.assertIsNone(run_holdout.judge_reuse_error(
                {**self.metadata(client="deepclaude", model="deepseek-v4-pro", endpoint="https://a.test/anthropic"), "effort": "low"},
                "deepseek-v4-pro"))
            self.assertIsNotNone(run_holdout.judge_reuse_error(
                {**self.metadata(client="deepclaude", model="deepseek-v4-pro", endpoint="https://b.test/anthropic"), "effort": "low"},
                "deepseek-v4-pro"))

    def test_judge_only_keeps_the_model_check(self):
        with patch.object(run_holdout.model, "CLIENT", "codex"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(self.metadata(model="gpt-6.2-sol"), "other"))

    def test_judge_only_checks_effort_only_for_deepclaude(self):
        metadata = self.metadata(client="deepclaude", model="deepseek-v4-pro",
                                  endpoint="https://a.test/anthropic")
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"), \
                patch.object(run_holdout.model, "client_endpoint", return_value="https://a.test/anthropic"), \
                patch.object(run_holdout.model, "EFFORT", "low"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(metadata, "deepseek-v4-pro"))
            metadata["effort"] = "high"
            self.assertIsNotNone(run_holdout.judge_reuse_error(metadata, "deepseek-v4-pro"))
            metadata["effort"] = "low"
            self.assertIsNone(run_holdout.judge_reuse_error(metadata, "deepseek-v4-pro"))
        # Codex runs carry no effort; the check must not apply to them.
        with patch.object(run_holdout.model, "CLIENT", "codex"), \
                patch.object(run_holdout.model, "client_endpoint", return_value=None), \
                patch.object(run_holdout.model, "EFFORT", "high"):
            self.assertIsNone(run_holdout.judge_reuse_error(self.metadata(model="gpt-6.2-sol"), "gpt-6.2-sol"))


class DeepclaudeReviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.directory = self.root / "run"
        (self.directory / "empty").mkdir(parents=True)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.script = self.bin_dir / "claude"
        self.script.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.script.chmod(0o755)

    def tearDown(self):
        self.temp.cleanup()

    def environment(self):
        return {
            "PATH": str(self.bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "DEEPSEEK_API_KEY": "key-123",
            "ANTHROPIC_AUTH_TOKEN": "",
            "ANTHROPIC_BASE_URL": "",
        }

    def test_run_review_writes_answer_from_deepclaude_result(self):
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"), \
                patch.dict(os.environ, self.environment(), clear=False):
            run_holdout.run_review(self.directory, "b01", "review this", "deepseek-v4-pro")
        answer = self.directory / "b01.answer.txt"
        self.assertEqual(answer.read_text(encoding="utf-8"), "found defect D1")
        self.assertEqual((self.directory / "b01.prompt.txt").read_text(encoding="utf-8"),
                         "review this")
        self.assertEqual((self.bin_dir / "stdin.txt").read_text(encoding="utf-8"), "review this")
        args, env = captured(self.bin_dir)
        self.assertIn("--tools", args)
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertIn("--model", args)
        self.assertEqual(args[args.index("--model") + 1], "deepseek-v4-pro")
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://api.deepseek.com/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "key-123")
        self.assertEqual(env["ANTHROPIC_DEFAULT_OPUS_MODEL"], "deepseek-v4-pro")
        self.assertIn("CLAUDE_CONFIG_DIR", env)
        self.assertTrue(env["HOME"].endswith("/home"))

    def test_run_review_rejects_failed_deepclaude_answer(self):
        self.script.write_text(
            '#!/bin/sh\ncat > /dev/null\nprintf \'%s\\n\' \'{"type":"result","is_error":true,"subtype":"error_max_turns"}\'\n'
        )
        self.script.chmod(0o755)
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"), \
                patch.dict(os.environ, self.environment(), clear=False):
            with self.assertRaises(ValueError):
                run_holdout.run_review(self.directory, "b01", "review this", "deepseek-v4-pro")

    def test_run_review_rejects_nonzero_exit_and_logs_stderr(self):
        self.script.write_text('#!/bin/sh\ncat > /dev/null\necho boom >&2\nexit 5\n')
        self.script.chmod(0o755)
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"), \
                patch.dict(os.environ, self.environment(), clear=False):
            with self.assertRaises(ValueError):
                run_holdout.run_review(self.directory, "b01", "review this", "deepseek-v4-pro")
        self.assertIn("boom", (self.directory / "b01.log").read_text())

    def test_run_review_rejects_non_object_payload(self):
        self.script.write_text('#!/bin/sh\ncat > /dev/null\nprintf \'%s\\n\' \'[]\'\n')
        self.script.chmod(0o755)
        with patch.object(run_holdout.model, "CLIENT", "deepclaude"), \
                patch.dict(os.environ, self.environment(), clear=False):
            with self.assertRaises(ValueError):
                run_holdout.run_review(self.directory, "b01", "review this", "deepseek-v4-pro")


if __name__ == "__main__":
    unittest.main()
