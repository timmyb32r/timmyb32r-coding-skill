"""Offline contracts for the official DSH CLI adapter and provider selection."""

import importlib
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import model


FAKE_DSH = '''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
root = Path(__file__).parent
args = sys.argv[1:]
if args == ["--version"]:
    print("0.3.0-rc.4")
    sys.exit(0)
settings = json.loads((root / "reply.json").read_text())
(root / "capture.json").write_text(json.dumps({
    "args": args, "env": dict(os.environ), "cwd": os.getcwd(),
    "patch": json.loads(Path(args[args.index("--patch") + 1]).read_text()),
    "stdin": sys.stdin.read(),
}))
time.sleep(settings.get("sleep", 0))
print(settings["stdout"], end="")
print(settings.get("stderr", ""), file=sys.stderr, end="")
sys.exit(settings.get("returncode", 0))
'''


def events(answer='{"answer":"ok","n":42}', usage=None):
    if usage is None:
        usage = {"inputTokens": 10, "outputTokens": 3, "cacheReadTokens": 20, "cacheWriteTokens": 5}
    return [
        {"type": "session", "sessionId": "sample"},
        {"type": "status", "phase": "step_end", "usage": usage},
        {"type": "status", "phase": "turn_end", "reason": {"kind": "completed"}},
        {"type": "final", "sessionId": "sample", "reason": {"kind": "completed"}, "text": answer},
    ]


class SelectionTests(unittest.TestCase):
    def test_defaults_and_retired_clients(self):
        try:
            for name, expected in (("codex", "gpt-6.2-sol"), ("dsh", "deepseek-v4-pro")):
                with patch.dict(os.environ, {"TIMMY_CLIENT": name, "TIMMY_MODEL": ""}):
                    importlib.reload(model)
                    self.assertEqual(expected, model.MODEL)
                    self.assertEqual(name == "codex", model.quota_managed())
            for name in ("deepclaude", "deepseek", "unknown"):
                with patch.dict(os.environ, {"TIMMY_CLIENT": name}), self.assertRaises(ValueError):
                    importlib.reload(model)
        finally:
            importlib.reload(model)

    def test_effort_resolves_to_actual_provider_setting(self):
        with patch.object(model, "CLIENT", "dsh"), patch.object(model, "EFFORT", "low"):
            model.set_effort("medium")
            self.assertEqual("high", model.EFFORT)
            self.assertEqual(["dsh", "--version"], model.version_command())
            self.assertIn("TIMMY_CLIENT", model.codex_only_error("frozen"))
        with patch.object(model, "CLIENT", "codex"), patch.object(model, "EFFORT", "low"):
            model.set_effort("medium")
            self.assertEqual("medium", model.EFFORT)
            self.assertIsNone(model.codex_only_error("frozen"))

    def test_unknown_client_is_not_a_fallback(self):
        with patch.object(model, "CLIENT", "third"):
            for fn in (model.quota_managed, model.version_command, model.client_label):
                with self.assertRaises(RuntimeError):
                    fn()
            with self.assertRaises(RuntimeError):
                model.isolated_call("prompt", model.shape(answer="string"))


class DshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        cli = self.root / "dsh"
        cli.write_text(FAKE_DSH)
        cli.chmod(0o755)
        self.schema = model.shape(answer="string", n="integer")

    def reply(self, records=None, **extra):
        stdout = "\n".join(json.dumps(record) for record in (events() if records is None else records)) + "\n"
        (self.root / "reply.json").write_text(json.dumps({"stdout": stdout, **extra}))

    @contextmanager
    def client(self, **extra):
        env = {"PATH": str(self.root) + os.pathsep + os.environ.get("PATH", ""),
               "DEEPSEEK_API_KEY": "fake-dsh-key", "DEEPSEEK_BASE_URL": "",
               "ANTHROPIC_AUTH_TOKEN": "must-not-pass", "OPENAI_API_KEY": "must-not-pass", **extra}
        with patch.dict(os.environ, env), patch.object(model, "CLIENT", "dsh"), \
                patch.object(model, "MODEL", "deepseek-v4-pro"), patch.object(model, "EFFORT", "low"):
            yield

    def test_headless_profile_isolated_model_effort_tools_and_usage(self):
        self.reply()
        path = self.root / "receipt.json"
        with self.client():
            record = model.sample(path, "prompt", self.schema)
        self.assertEqual({"answer": "ok", "n": 42}, record["answer"])
        self.assertEqual(model.digest("prompt"), record["prompt_sha256"])
        self.assertEqual({"input_tokens": 35, "output_tokens": 3, "cached_input_tokens": 20,
                          "cache_write_input_tokens": 5}, record["usage"])
        captured = json.loads((self.root / "capture.json").read_text())
        args, env = captured["args"], captured["env"]
        self.assertEqual(["--profile", "headless"], args[:2])
        self.assertIn("--json", args)
        self.assertIn("read-only", args)
        self.assertIn("never", args)
        self.assertEqual("-", args[-1])
        self.assertEqual("DISABLED", env["DSH_TELEMETRY_MODE"])
        self.assertEqual("fake-dsh-key", env["DEEPSEEK_API_KEY"])
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotEqual(captured["cwd"], str(Path.cwd()))
        self.assertNotEqual(env["DSH_HOME"], str(Path.home() / ".dsh"))
        self.assertFalse(Path(env["DSH_HOME"]).parent.exists())
        config = {row["id"]: row for row in captured["patch"]}
        self.assertEqual({"provider": "deepseek-official", "model": "deepseek-v4-pro", "reasoningEffort": "low"},
                         config["agent-default-model"]["config"])
        self.assertEqual(model.DSH_ENDPOINT, config["llm-deepseek"]["config"]["baseURL"])
        for plugin in ("tool-bash", "tool-fs", "tool-web", "tool-subagent", "tool-skill", "agent-instructions", "session-title-llm"):
            self.assertTrue(config[plugin]["disabled"])
        self.assertIn(json.dumps(self.schema), captured["stdin"])
        self.assertTrue(path.is_file())

    def test_fresh_profile_and_explicit_endpoint(self):
        self.reply()
        with self.client(DEEPSEEK_BASE_URL="https://example.test/anthropic"):
            model.dsh_call("prompt", self.schema)
            first = json.loads((self.root / "capture.json").read_text())
            model.dsh_call("prompt", self.schema)
            second = json.loads((self.root / "capture.json").read_text())
        self.assertNotEqual(first["env"]["DSH_HOME"], second["env"]["DSH_HOME"])
        self.assertEqual("https://example.test/anthropic", second["patch"][1]["config"]["baseURL"])

    def test_invalid_structured_answers_never_poison_receipts(self):
        path = self.root / "receipt.json"
        for answer in ('{}', '{"answer":"ok","n":true}', '{"answer":"ok","n":42,"extra":1}', 'not json'):
            self.reply(events(answer))
            with self.subTest(answer=answer), self.client(), self.assertRaises(RuntimeError):
                model.sample(path, "prompt", self.schema)
            self.assertFalse(path.exists())
        self.reply()
        with self.client():
            self.assertEqual("ok", model.sample(path, "prompt", self.schema)["answer"]["answer"])

    def test_json_code_fence_preserves_structured_answer(self):
        self.reply(events('```json\n{"answer":"ok","n":42}\n```'))
        with self.client():
            self.assertEqual("ok", model.dsh_call("prompt", self.schema)["answer"]["answer"])

    def test_unverified_cli_version_is_refused_before_model_call(self):
        self.reply()
        cli = self.root / "dsh"
        cli.write_text(FAKE_DSH.replace('print("0.3.0-rc.4")', 'print("0.4.0")'))
        with self.client(), self.assertRaisesRegex(RuntimeError, "Expected DSH"):
            model.dsh_call("prompt", self.schema)
        self.assertFalse((self.root / "capture.json").exists())

    def test_nested_schema_is_checked(self):
        schema = model.shape(rows={"type": "array", "items": model.shape(state={"type": "string", "enum": ["ready"]})})
        self.reply(events('{"rows":[{"state":"wrong"}]}'))
        with self.client(), self.assertRaises(RuntimeError):
            model.dsh_call("prompt", schema)

    def test_incomplete_or_tool_using_runs_are_rejected(self):
        no_final = events()[:-1]
        wrong_reason = events()
        wrong_reason[-1]["reason"] = {"kind": "max-tokens"}
        for records in (no_final, wrong_reason, events()[:2] + [{"type": "tool_call"}] + events()[2:], events(""), []):
            self.reply(records)
            with self.subTest(records=records), self.client(), self.assertRaises(RuntimeError):
                model.dsh_call("prompt", self.schema)

    def test_completed_invalid_answers_can_be_recorded_with_usage(self):
        for index, text in enumerate(("", "not JSON", '{"answer": "wrong"}')):
            self.reply(events(text))
            path = self.root / f"invalid-{index}.json"
            with self.subTest(text=text), self.client():
                record = model.sample(path, "prompt", self.schema, allow_invalid=True)
                self.assertIsNone(record["answer"])
                self.assertTrue(record["invalid"])
                self.assertEqual(record["usage"]["output_tokens"], 3)
                with patch.object(model, "isolated_call") as call:
                    self.assertEqual(record, model.sample(path, "prompt", self.schema, allow_invalid=True))
                    call.assert_not_called()
                with self.assertRaises(RuntimeError):
                    model.sample(path, "prompt", self.schema)

    def test_usage_must_be_present_and_nonnegative(self):
        for usage in ({}, {"inputTokens": True, "outputTokens": 1}, {"inputTokens": 2, "outputTokens": -1}):
            self.reply(events(usage=usage))
            with self.subTest(usage=usage), self.client(), self.assertRaisesRegex(RuntimeError, "usage accounting"):
                model.dsh_call("prompt", self.schema)
        records = events()
        records.insert(2, records[1])
        self.reply(records)
        with self.client():
            self.assertEqual(70, model.dsh_call("prompt", self.schema)["usage"]["input_tokens"])

    def test_cli_errors_and_timeouts_keep_diagnostics(self):
        self.reply([], returncode=1, stderr="HTTP_429: rate limit fake-dsh-key")
        logged = []
        with self.client(), self.assertRaisesRegex(RuntimeError, "HTTP_429"):
            model.dsh_session("prompt", "deepseek-v4-pro", sink=lambda out, err: logged.append(err))
        self.assertNotIn("fake-dsh-key", logged[-1])
        self.reply(sleep=3)
        with self.client(), self.assertRaises(subprocess.TimeoutExpired):
            model.dsh_session("prompt", "deepseek-v4-pro", timeout=0.1, sink=lambda out, err: logged.append(err))
        self.assertIn("timeout", logged[-1])

    def test_missing_credential_and_cli_fail_without_call(self):
        with self.client(DEEPSEEK_API_KEY=""), self.assertRaisesRegex(RuntimeError, "DEEPSEEK_API_KEY"):
            model.dsh_call("prompt", self.schema)
        with self.client(), patch.object(model.shutil, "which", return_value=None), self.assertRaisesRegex(RuntimeError, "Install DeepSeek Harness"):
            model.dsh_call("prompt", self.schema)


if __name__ == "__main__":
    unittest.main()
