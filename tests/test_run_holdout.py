"""Offline tests for the holdout runner client selection. No model calls."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bench"))

import run_holdout  # noqa: E402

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
                ("dsh", "deepseek-v4-pro", "https://a.test/anthropic"),
            ):
                directory = root / f"run-{client}"
                with self.subTest(client=client), \
                        patch.object(run_holdout.model, "CLIENT", client), \
                        patch.object(run_holdout.model, "dsh_endpoint", return_value=endpoint), \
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
        with patch.object(run_holdout.model, "CLIENT", "dsh"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(self.metadata(), "gpt-6.2-sol"))
        with patch.object(run_holdout.model, "CLIENT", "codex"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(
                self.metadata(client="dsh", model="deepseek-v4-pro"), "deepseek-v4-pro"))

    def test_judge_only_rejects_a_different_endpoint(self):
        with patch.object(run_holdout.model, "CLIENT", "dsh"), \
                patch.object(run_holdout.model, "dsh_endpoint", return_value="https://a.test/anthropic"):
            self.assertIsNone(run_holdout.judge_reuse_error(
                {**self.metadata(client="dsh", model="deepseek-v4-pro", endpoint="https://a.test/anthropic"), "effort": "low"},
                "deepseek-v4-pro"))
            self.assertIsNotNone(run_holdout.judge_reuse_error(
                {**self.metadata(client="dsh", model="deepseek-v4-pro", endpoint="https://b.test/anthropic"), "effort": "low"},
                "deepseek-v4-pro"))

    def test_judge_only_keeps_the_model_check(self):
        with patch.object(run_holdout.model, "CLIENT", "codex"):
            self.assertIsNotNone(run_holdout.judge_reuse_error(self.metadata(model="gpt-6.2-sol"), "other"))

    def test_judge_only_checks_effort_only_for_dsh(self):
        metadata = self.metadata(client="dsh", model="deepseek-v4-pro",
                                  endpoint="https://a.test/anthropic")
        with patch.object(run_holdout.model, "CLIENT", "dsh"), \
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


class DshReviewTest(unittest.TestCase):
    def test_run_review_uses_dsh_and_publishes_answer_and_log(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            def run(prompt, model_name, *, timeout, sink):
                self.assertEqual("review this", prompt)
                self.assertEqual("deepseek-v4-pro", model_name)
                self.assertEqual(180, timeout)
                sink('{"type":"final"}\n', 'diagnostic\n')
                return "found defect D1", {"output_tokens": 7}, 1.0

            with patch.object(run_holdout.model, "CLIENT", "dsh"), \
                    patch.object(run_holdout.model, "dsh_session", side_effect=run):
                run_holdout.run_review(directory, "b01", "review this", "deepseek-v4-pro")
            self.assertEqual("found defect D1", (directory / "b01.answer.txt").read_text())
            self.assertEqual("review this", (directory / "b01.prompt.txt").read_text())
            self.assertIn("diagnostic", (directory / "b01.log").read_text())

    def test_failed_dsh_review_keeps_log_without_answer(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            def run(prompt, model_name, *, timeout, sink):
                sink("", "HTTP_429: Too Many Requests")
                raise RuntimeError("DSH did not complete")

            with patch.object(run_holdout.model, "CLIENT", "dsh"), \
                    patch.object(run_holdout.model, "dsh_session", side_effect=run):
                with self.assertRaises(ValueError):
                    run_holdout.run_review(directory, "b01", "review this", "deepseek-v4-pro")
            self.assertFalse((directory / "b01.answer.txt").exists())
            self.assertIn("HTTP_429", (directory / "b01.log").read_text())

    def test_historical_deepclaude_review_cannot_resume_with_dsh(self):
        with patch.object(run_holdout.model, "CLIENT", "dsh"):
            error = run_holdout.judge_reuse_error({"model": "deepseek-v4-pro", "client": "deepclaude"}, "deepseek-v4-pro")
        self.assertIn("deepclaude", error)


if __name__ == "__main__":
    unittest.main()
