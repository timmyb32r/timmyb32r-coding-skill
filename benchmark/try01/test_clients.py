"""Offline tests for client selection and the deepclaude path. No model calls."""

import importlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import model

PAYLOAD = (
    '{"type":"result","subtype":"success","is_error":false,'
    '"result":"{\\"answer\\":\\"ok\\",\\"n\\":42}",'
    '"structured_output":{"answer":"ok","n":42},'
    '"usage":{"input_tokens":10,"output_tokens":3},"total_cost_usd":0.001}'
)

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
printf '%s\\n' '{payload}'
"""


def fake_cli(bin_dir, payload, script_text=None):
    script = Path(bin_dir) / "claude"
    script.write_text(
        script_text or FAKE_CLAUDE.replace("{payload}", payload), encoding="utf-8"
    )
    script.chmod(0o755)
    return script


def captured(bin_dir):
    text = (Path(bin_dir) / "capture.txt").read_text(encoding="utf-8")
    env = {}
    args = []
    for line in text.splitlines():
        if line.startswith("arg") and "=" in line:
            args.append(line.split("=", 1)[1])
        elif "=" in line:
            key, _, value = line.partition("=")
            env[key] = value
    return args, env


class ClientSelectionTests(unittest.TestCase):
    def test_import_validates_client_and_picks_deepclaude_defaults(self):
        ambient = {"TIMMY_CLIENT": os.environ.get("TIMMY_CLIENT", ""),
                   "TIMMY_MODEL": os.environ.get("TIMMY_MODEL", "")}
        try:
            with patch.dict(os.environ, {"TIMMY_CLIENT": "deepclaude", "TIMMY_MODEL": ""}):
                importlib.reload(model)
                self.assertEqual(model.CLIENT, "deepclaude")
                self.assertEqual(model.MODEL, "deepseek-v4-pro")
                self.assertFalse(model.quota_managed())
            with patch.dict(os.environ, {"TIMMY_CLIENT": "bogus"}):
                with self.assertRaises(ValueError):
                    importlib.reload(model)
            with patch.dict(os.environ, {"TIMMY_CLIENT": "codex", "TIMMY_MODEL": ""}):
                importlib.reload(model)
                self.assertEqual(model.MODEL, "gpt-6.2-sol")
                self.assertTrue(model.quota_managed())
        finally:
            restore = {key: value for key, value in ambient.items() if value}
            with patch.dict(os.environ, restore):
                importlib.reload(model)


class FrozenRunnerTests(unittest.TestCase):
    def test_codex_only_error_follows_the_client(self):
        with patch.object(model, "CLIENT", "codex"):
            self.assertIsNone(model.codex_only_error("frozen"))
        with patch.object(model, "CLIENT", "deepclaude"):
            self.assertIn("TIMMY_CLIENT", model.codex_only_error("frozen"))

    def test_unknown_client_is_rejected_explicitly(self):
        with patch.object(model, "CLIENT", "third"):
            with self.assertRaisesRegex(RuntimeError, "unsupported client"):
                model.isolated_call("prompt", {"type": "object"})
            with self.assertRaisesRegex(RuntimeError, "unsupported client"):
                model.version_command()
            with self.assertRaisesRegex(RuntimeError, "unsupported client"):
                model.quota_managed()
            with self.assertRaisesRegex(RuntimeError, "unsupported client"):
                model.client_label()


class DeepclaudeCallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def environment(self, extra=None):
        env = {
            "PATH": str(self.bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "DEEPSEEK_API_KEY": "key-123",
            "ANTHROPIC_AUTH_TOKEN": "",
            "ANTHROPIC_BASE_URL": "",
        }
        env.update(extra or {})
        return env

    @contextmanager
    def deepclaude(self, extra=None):
        with patch.dict(os.environ, self.environment(extra), clear=False), \
                patch.object(model, "CLIENT", "deepclaude"), \
                patch.object(model, "MODEL", "deepseek-v4-pro"):
            yield

    def call(self, prompt="prompt", schema=None, timeout=30):
        return model.isolated_call(prompt, schema or {"type": "object"}, timeout=timeout)

    def test_deepclaude_runs_tool_free_headless_claude_and_parses_answer(self):
        fake_cli(self.bin_dir, PAYLOAD)
        schema = {"type": "object", "properties": {"answer": {"type": "string"}, "n": {"type": "integer"}},
                  "required": ["answer", "n"], "additionalProperties": False}
        with self.deepclaude():
            record = self.call("prompt text", schema)
        self.assertEqual(record["answer"], {"answer": "ok", "n": 42})
        self.assertEqual(record["usage"]["output_tokens"], 3)
        self.assertEqual(record["prompt_sha256"], model.digest("prompt text"))
        self.assertEqual(record["total_cost_usd"], 0.001)
        args, env = captured(self.bin_dir)
        self.assertEqual(args[0].rsplit("/", 1)[-1], "claude")
        self.assertEqual(
            args[1:],
            ["-p", "--output-format", "json",
             "--json-schema", json.dumps(schema),
             "--model", "deepseek-v4-pro", "--effort", "low",
             "--no-session-persistence", "--permission-prompts", "none",
             "--tools", ""],
        )
        self.assertNotEqual(env["HOME"], os.environ.get("HOME", ""))
        self.assertTrue(env["HOME"].startswith(env["TMPDIR"]))
        self.assertTrue(env["HOME"].endswith("/home"))
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], env["HOME"] + "/.claude")
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://api.deepseek.com/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "key-123")
        self.assertEqual(env["ANTHROPIC_DEFAULT_OPUS_MODEL"], "deepseek-v4-pro")
        self.assertEqual(env["ANTHROPIC_DEFAULT_SONNET_MODEL"], "deepseek-v4-pro")
        self.assertEqual(env["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "deepseek-v4-flash")
        self.assertEqual(env["CLAUDE_CODE_SUBAGENT_MODEL"], "deepseek-v4-flash")
        self.assertNotIn("CODEX_HOME", env)
        self.assertEqual((self.bin_dir / "stdin.txt").read_text(encoding="utf-8"), "prompt text")

    def test_deepclaude_prefers_explicit_endpoint_and_token(self):
        fake_cli(self.bin_dir, PAYLOAD)
        extra = {
            "ANTHROPIC_BASE_URL": "https://example.test/anthropic",
            "ANTHROPIC_AUTH_TOKEN": "token-x",
        }
        with self.deepclaude(extra):
            self.call()
        _, env = captured(self.bin_dir)
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://example.test/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "token-x")

    def test_deepclaude_env_takes_the_session_model(self):
        with self.deepclaude():
            env = model.deepclaude_env(Path("/somewhere/home"), "/somewhere", "custom-main")
        self.assertEqual(env["ANTHROPIC_DEFAULT_OPUS_MODEL"], "custom-main")
        self.assertEqual(env["ANTHROPIC_DEFAULT_SONNET_MODEL"], "custom-main")
        self.assertEqual(env["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "deepseek-v4-flash")

    def test_deepclaude_requires_credentials_and_cli(self):
        fake_cli(self.bin_dir, PAYLOAD)
        with self.deepclaude({"DEEPSEEK_API_KEY": ""}):
            with self.assertRaises(RuntimeError):
                self.call()
        with self.deepclaude(), patch("shutil.which", return_value=None):
            with self.assertRaises(RuntimeError):
                self.call()

    def test_deepclaude_rejects_unreadable_or_failed_answers(self):
        usage = '"usage":{"input_tokens":1,"output_tokens":1},'
        for payload in ("not json", "", '{"type":"result","is_error":true,"subtype":"error_max_turns"}',
                        '{"type":"result",' + usage + '"result":"1"}',
                        '{"type":"result",' + usage + '"is_error":false,"result":"not json"}',
                        '{"type":"result",' + usage + '"result":null}',
                        '{"type":"result",' + usage + '"result":123}',
                        '{"type":"result",' + usage + '"result":{"a":1}}',
                        '[]'):
            fake_cli(self.bin_dir, payload)
            with self.subTest(payload=payload), self.deepclaude():
                with self.assertRaises(RuntimeError):
                    self.call()

    def test_deepclaude_preserves_the_provider_error_text(self):
        payload = '{"type":"result","is_error":true,"subtype":"error_max_turns","error":"context overflow"}'
        fake_cli(self.bin_dir, payload)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "context overflow"):
                self.call()

    def test_deepclaude_preserves_result_text_when_subtype_is_success(self):
        payload = ('{"type":"result","subtype":"success","is_error":true,'
                   '"result":"API Error: 400 rate limit exceeded"}')
        fake_cli(self.bin_dir, payload)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "API Error: 400 rate limit exceeded"):
                self.call()

    def test_deepclaude_preserves_the_cli_stderr_on_failure(self):
        script = "#!/bin/sh\ncat > /dev/null\necho 'boom: 429 rate limit' >&2\nexit 3\n"
        fake_cli(self.bin_dir, "", script_text=script)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "boom: 429 rate limit"):
                self.call()

    def test_deepclaude_reads_errors_list_on_failure(self):
        payload = '{"type":"result","is_error":true,"subtype":"error_during_execution","errors":["HTTP 429 rate limit"]}'
        fake_cli(self.bin_dir, payload)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "HTTP 429 rate limit"):
                self.call()

    def test_deepclaude_falls_back_to_stderr_when_payload_has_no_text(self):
        script = ("#!/bin/sh\ncat > /dev/null\n"
                  "printf '%s\\n' '{\"type\":\"result\",\"subtype\":\"error_during_execution\"}'\n"
                  "echo '429 rate limit from stderr' >&2\nexit 1\n")
        fake_cli(self.bin_dir, "", script_text=script)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "429 rate limit from stderr"):
                self.call()

    def test_deepclaude_parses_error_payload_on_nonzero_exit(self):
        script = ("#!/bin/sh\ncat > /dev/null\n"
                  "printf '%s\\n' '{\"type\":\"result\",\"subtype\":\"success\",\"is_error\":true,"
                  "\"result\":\"API Error: 429 rate limit\"}'\n"
                  "echo 'claude-code:unrecognized_model' >&2\nexit 1\n")
        fake_cli(self.bin_dir, "", script_text=script)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "API Error: 429 rate limit"):
                self.call()

    def test_deepclaude_timeout_propagates_like_codex(self):
        script = "#!/bin/sh\nsleep 5\n"
        fake_cli(self.bin_dir, "", script_text=script)
        with self.deepclaude():
            with self.assertRaises(subprocess.TimeoutExpired):
                self.call(timeout=1)

    def test_deepclaude_session_sink_marks_timeout(self):
        script = "#!/bin/sh\nsleep 5\n"
        fake_cli(self.bin_dir, "", script_text=script)
        collected = []
        with self.deepclaude():
            with self.assertRaises(subprocess.TimeoutExpired):
                model.deepclaude_session("prompt", "deepseek-v4-pro", timeout=1,
                                         sink=lambda out, err: collected.append((out, err)))
        self.assertIn("timeout after 1s", collected[0][1])

    def test_invalid_structured_answers_do_not_poison_cached_samples(self):
        path = self.root / "receipt.json"
        schema = model.shape(answer="string", n="integer")
        for malformed in ({"result": "{}"}, {"structured_output": {}},
                          {"structured_output": {"answer": "ok", "n": 42, "extra": True}}):
            payload = {"type": "result", "usage": {"input_tokens": 1, "output_tokens": 1}, **malformed}
            fake_cli(self.bin_dir, json.dumps(payload))
            with self.subTest(payload=payload), self.deepclaude():
                with self.assertRaises(RuntimeError):
                    model.sample(path, "prompt", schema)
                self.assertFalse(path.exists())
        fake_cli(self.bin_dir, PAYLOAD)
        with self.deepclaude():
            receipt = model.sample(path, "prompt", schema)
        self.assertEqual(receipt["answer"], {"answer": "ok", "n": 42})

    def test_deepclaude_rejects_answers_without_usage_accounting(self):
        payload = '{"type":"result","structured_output":{"files": {}}}'
        fake_cli(self.bin_dir, payload)
        with self.deepclaude():
            with self.assertRaisesRegex(RuntimeError, "usage accounting"):
                self.call()

    def test_deepclaude_rejects_unusable_usage_shapes(self):
        for usage in ('"output_tokens"', '["output_tokens"]', '3', '{"output_tokens": "3"}', '{"output_tokens": 3.0}'):
            payload = ('{"type":"result","structured_output":{"files": {}},"usage":' + usage + '}')
            fake_cli(self.bin_dir, payload)
            with self.subTest(usage=usage), self.deepclaude():
                with self.assertRaisesRegex(RuntimeError, "usage accounting"):
                    self.call()

    def test_cache_usage_is_normalized_before_publication(self):
        payload = json.loads(PAYLOAD)
        payload["usage"] = {"input_tokens": 10, "output_tokens": 3,
                            "cache_read_input_tokens": 20, "cache_creation_input_tokens": 5}
        fake_cli(self.bin_dir, json.dumps(payload))
        with self.deepclaude():
            record = self.call()
        self.assertEqual(record["usage"], {"input_tokens": 35, "output_tokens": 3,
                                          "cached_input_tokens": 20, "cache_write_input_tokens": 5})

    def test_malformed_input_or_cache_count_does_not_save_receipt(self):
        path = self.root / "receipt.json"
        payload = json.loads(PAYLOAD)
        for usage in ({"output_tokens": 3}, {"input_tokens": -1, "output_tokens": 3},
                      {"input_tokens": 10, "output_tokens": 3, "cache_read_input_tokens": True}):
            payload["usage"] = usage
            fake_cli(self.bin_dir, json.dumps(payload))
            with self.subTest(usage=usage), self.deepclaude():
                with self.assertRaisesRegex(RuntimeError, "usage accounting"):
                    model.sample(path, "prompt", {"type": "object"})
                self.assertFalse(path.exists())

    def test_codex_client_still_requires_codex_cli(self):
        with self.deepclaude(), \
                patch.object(model, "CLIENT", "codex"), \
                patch("shutil.which", return_value=None):
            with self.assertRaises(RuntimeError):
                self.call()


if __name__ == "__main__":
    unittest.main()
