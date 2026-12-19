"""Recover accepted benchmark stages and retry interrupted work without network I/O."""

import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try01"))
from benchmark_checkpoint import resume_stage, write_json_exclusive
import evaluate
import model
import revise


class BenchmarkCheckpointTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)

    def test_completed_comparison_needs_no_diagnostics_or_new_model_call(self):
        summary = self.root / "summary.json"
        drafts = [{"name": "A", "code": "return 2"}, {"name": "B", "code": "return 3"}]
        accepted = {"choice": "A", "tested": True}
        resume_stage(summary, drafts, lambda: accepted)

        with patch.object(model, "isolated_call", side_effect=AssertionError):
            self.assertEqual(resume_stage(summary, drafts, Mock(side_effect=AssertionError)), accepted)
            with self.assertRaisesRegex(ValueError, "stage inputs changed"):
                resume_stage(summary, list(reversed(drafts)), Mock(side_effect=AssertionError))

    def test_interrupted_revision_reuses_diagnostic_and_completed_answer(self):
        run = self.root / "run"
        draft_path = self.root / "draft.json"
        task_path = self.root / "task.txt"
        diagnostic_path = self.root / "diagnostic.txt"
        draft = {"implementation": "return 2", "tests": "assert result == 3"}
        first_diagnostic = f"{self.root / 'first' / 'test.py'}: expected 3, got 2"
        draft_path.write_text(json.dumps(draft), encoding="utf-8")
        task_path.write_text("Return 3", encoding="utf-8")
        diagnostic_path.write_text(first_diagnostic, encoding="utf-8")
        arguments = list(map(str, (run, draft_path, task_path, diagnostic_path)))

        with patch.object(revise.model, "CLIENT", "codex"), \
                patch.object(model, "isolated_call", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                revise.main(arguments)

        self.assertTrue((run / "diagnostic.json").is_file())
        self.assertFalse((run / "revision.json").exists())
        diagnostic_path.write_text("New path from rerun", encoding="utf-8")
        accepted = {"implementation": "return 3", "tests": draft["tests"]}

        def finish(prompt, schema, _timeout):
            self.assertIn(first_diagnostic, prompt)
            self.assertNotIn("New path from rerun", prompt)
            self.assertEqual(schema, model.shape(implementation="string", tests="string"))
            return {"prompt_sha256": model.digest(prompt), "answer": accepted}

        with patch.object(revise.model, "CLIENT", "codex"), \
                patch.object(model, "isolated_call", side_effect=finish) as call:
            self.assertEqual(revise.main(arguments), run.resolve() / "revision.json")
            call.assert_called_once()

        diagnostic_path.unlink()
        with patch.object(revise.model, "CLIENT", "codex"), \
                patch.object(model, "isolated_call", side_effect=AssertionError):
            self.assertEqual(revise.main(arguments), run.resolve() / "revision.json")
            task_path.write_text("Return 4", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stage inputs changed"):
                revise.main(arguments)
            task_path.write_text("Return 3", encoding="utf-8")
            draft_path.write_text(json.dumps(draft | {"tests": "assert result == 4"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "stage inputs changed"):
                revise.main(arguments)

        record = json.loads((run / "revision.json").read_text(encoding="utf-8"))
        self.assertEqual(record["answer"], accepted)

    def test_revision_requires_a_run_directory_outside_checkout(self):
        inside_checkout = revise.HERE / "unused-run"
        with (
            patch.object(model, "isolated_call", side_effect=AssertionError),
            redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as failure,
        ):
            revise.main([str(inside_checkout), "draft.json", "task.txt", "diagnostic.txt"])
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("outside the checkout", stderr.getvalue())

    def test_green_diagnostics_are_frozen_too(self):
        snapshot = self.root / "diagnostic.json"
        self.assertEqual(resume_stage(snapshot, {"suite": "smoke"}, lambda: ""), "")
        self.assertEqual(
            resume_stage(snapshot, {"suite": "smoke"}, Mock(side_effect=AssertionError)), ""
        )

    def test_model_interrupt_during_receipt_write_leaves_retryable_stage(self):
        path = self.root / "received.json"
        answer = {"prompt_sha256": model.digest("prompt"), "answer": {"value": "тест"}}

        def interrupt_during_write(_value, stream, **_kwargs):
            stream.write("{")
            raise KeyboardInterrupt

        with patch.object(model, "isolated_call", return_value=answer) as call:
            with patch.object(json, "dump", side_effect=interrupt_during_write):
                with self.assertRaises(KeyboardInterrupt):
                    model.sample(path, "prompt", {})
            self.assertEqual(list(self.root.iterdir()), [])
            self.assertEqual(model.sample(path, "prompt", {}), answer)
            self.assertEqual(call.call_count, 2)

    def test_interrupted_grade_is_not_visible_as_completed(self):
        path = self.root / "grade.json"
        grade = {"passed": 3, "total": 3}

        def interrupt_during_write(_value, stream, **_kwargs):
            stream.write("{")
            raise KeyboardInterrupt

        with patch.object(json, "dump", side_effect=interrupt_during_write):
            with self.assertRaises(KeyboardInterrupt):
                evaluate.store(path, grade)
        self.assertFalse(path.exists())

        evaluate.store(path, grade)
        self.assertEqual(evaluate.read(path), grade)

    def test_accepted_receipt_is_not_replaced(self):
        path = self.root / "receipt.json"
        write_json_exclusive(path, {"answer": "original"})
        with self.assertRaises(FileExistsError):
            write_json_exclusive(path, {"answer": "replacement"})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"answer": "original"})
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_changed_receipt_prompt_is_rejected_without_retry(self):
        path = self.root / "receipt.json"
        prompt = "original diagnostic"
        record = {"prompt_sha256": model.digest(prompt), "answer": "saved"}
        write_json_exclusive(path, record)
        with patch.object(model, "isolated_call", side_effect=AssertionError):
            self.assertEqual(model.sample(path, prompt, {}), record)
            with self.assertRaisesRegex(ValueError, "input changed"):
                model.sample(path, "new diagnostic", {})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), record)

    def test_utf8_receipts_and_grades_resume_under_ascii_locale(self):
        run = self.root / "run"
        path = run / "first" / "sample.json"
        record = {"prompt_sha256": model.digest("draft"),
                  "answer": {"implementation": "Данные", "tests": "assert True"}}
        write_json_exclusive(path, record)
        evaluate.store(run / "grade.json", {"summary": "Проверено"})
        script = """
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
import evaluate
import experiment
import model

run, check = Path(sys.argv[2]), sys.argv[3]
assert not sys.flags.utf8_mode
if check == "accepted response":
    with patch.object(model, "isolated_call", side_effect=AssertionError):
        record = model.sample(run / "first" / "sample.json", "draft", {})
    assert record["answer"]["implementation"].startswith(chr(0x414))
elif check == "saved grade":
    assert evaluate.read(run / "grade.json")["summary"].startswith(chr(0x41F))
else:
    def finish(_path, prompt, _schema, **_kwargs):
        prior = json.loads(prompt.split("<existing>")[1].split("</existing>")[0])
        assert prior["implementation"].startswith(chr(0x414))
        return {"usage": {"output_tokens": 0}, "seconds": 0}

    with (
        patch.object(experiment, "requirement", return_value="Public contract"),
        patch.object(model, "sample", side_effect=finish),
    ):
        experiment.generate(run, "A", "timmy", "sample", "handoff")
"""
        for check in ("accepted response", "saved grade", "handoff"):
            with self.subTest(check=check):
                result = subprocess.run(
                    [sys.executable, "-IB", "-X", "utf8=0", "-c", script,
                     str(Path(model.__file__).parent), str(run), check],
                    env=os.environ | {"LC_ALL": "C"},
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_revision_pipe_round_trips_utf8_under_ascii_locale(self):
        run = self.root / "результат"
        draft, task, diagnostic = (self.root / name for name in ("draft.json", "task.txt", "log.txt"))
        draft.write_text(json.dumps({"implementation": "Данные", "tests": "assert True"}), encoding="utf-8")
        task.write_text("Верни результат", encoding="utf-8")
        diagnostic.write_text("Проверка не прошла", encoding="utf-8")
        account = self.root / "account"
        account.mkdir()
        (account / "auth.json").write_text("{}", encoding="utf-8")
        fake_codex = self.root / "codex"
        transport = """
import json
import sys
prompt = sys.stdin.buffer.read().decode("utf-8")
assert "Верни результат" in prompt
assert "Проверка не прошла" in prompt
assert "Данные" in prompt
answer = json.dumps({"implementation": "Исправлено" + chr(0x2028) + chr(0x2029) + chr(0x85), "tests": "assert True"}, ensure_ascii=False)
for event in ({"type": "item.completed", "item": {"type": "agent_message", "text": answer}},
              {"type": "turn.completed", "usage": {}}):
    sys.stdout.buffer.write((json.dumps(event, ensure_ascii=False) + chr(10)).encode("utf-8"))
"""
        fake_codex.write_text(
            "#!/bin/sh\nexec " + shlex.join([sys.executable, "-IB", "-c", transport]) + "\n",
            encoding="utf-8",
        )
        fake_codex.chmod(0o700)
        command = [sys.executable, "-IB", "-X", "utf8=0", str(revise.HERE / "revise.py"),
                   *map(str, (run, draft, task, diagnostic))]
        environment = os.environ | {
            "LC_ALL": "C", "CODEX_HOME": str(account), "TIMMY_CLIENT": "codex",
            "PATH": str(self.root) + os.pathsep + os.defpath,
        }
        for completed in (False, True):
            with self.subTest(completed=completed):
                result = subprocess.run(command, env=environment, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
                self.assertEqual(result.stdout, os.fsencode(run.resolve() / "revision.json") + b"\n")
                saved = json.loads((run / "revision.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["answer"]["implementation"], "Исправлено\u2028\u2029\u0085")
                if not completed:
                    fake_codex.unlink()
                    diagnostic.unlink()

    def test_revise_rejects_deepclaude_client_before_any_model_call(self):
        with patch.object(revise.model, "CLIENT", "deepclaude"), \
                patch("sys.argv", ["revise.py", str(self.root), "draft", "task", "log"]), \
                patch.object(revise, "revise", side_effect=AssertionError), \
                self.assertRaises(SystemExit) as caught:
            revise.main()
        self.assertEqual(caught.exception.code, 2)

    def test_tool_use_does_not_publish_an_answer(self):
        path = self.root / "receipt.json"
        account = self.root / ".codex"
        account.mkdir()
        (account / "auth.json").write_text("{}", encoding="utf-8")
        events = [
            {"type": "item.completed", "item": {"type": "command_execution"}},
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"value": "answer"}'},
            },
            {"type": "turn.completed", "usage": {}},
        ]
        cli_result = subprocess.CompletedProcess(
            [], 0, stdout="\n".join(map(json.dumps, events)), stderr=""
        )
        with (
            patch.object(model.os, "environ", {}),
            patch.object(model, "CLIENT", "codex"),
            patch.object(model.Path, "home", return_value=self.root),
            patch.object(model.shutil, "which", return_value="codex"),
            patch.object(model.subprocess, "run", return_value=cli_result) as call,
            self.assertRaisesRegex(RuntimeError, "Unexpected tool use"),
        ):
            model.sample(path, "prompt", model.shape(value="string"))
        call.assert_called_once()
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
