"""Exercise the Transferia leaderboard with offline inputs and a real result directory."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from . import __main__, artifacts, author, catalog, diagnostics, judge, profiles, quota, records, run, runtime, workflow


def _prepare(task, number, project):
    if number == 1:
        project.mkdir()
        (project / "api.go").write_text("package api")
    return dict(prompt=task["id"], profile={})


@contextmanager
def _conversation(*args):
    receipt = dict(result={"status": "SUBMITTED"}, usage={}, phases=[])
    yield Mock(run=lambda *args, before_send: before_send() or receipt)


class TransferiaLeaderboardTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.local = Mock(python="python", docker="unix:///offline", identity=Mock(return_value={}))

        def stub(module, name, **options):
            return stack.enter_context(patch.object(module, name, **options))

        participants = ("timmy", "ousterhout", "vanilla", "api", "matt", "ecc")
        stub(profiles, "freeze", return_value={arm: dict(name=arm, sha256=arm) for arm in participants})
        stub(run, "_checkout", return_value={})
        stub(run, "_check_settings", return_value={})
        stub(run, "_check", return_value=dict(status="passed", summary="done", artifacts={}))
        stub(quota, "read_limits", return_value=[{"usedPercent": 1}])
        stub(runtime, "provision", return_value={})
        self.sessions = stub(runtime, "verify_session", return_value={})
        self.preflight = stub(catalog, "preflight", return_value={})
        stub(catalog, "prepare", side_effect=_prepare)
        stub(catalog, "image", return_value="offline")
        grade = dict(passed=True, own=True, cases={"accept": True}, details={})
        self.reference = stub(catalog, "reference", return_value=grade)
        stub(catalog, "grade", return_value=grade)
        self.chains = stub(run, "_run_chain", wraps=run._run_chain)
        self.authors = stub(author, "conversation", side_effect=_conversation)
        self.judge = stub(judge, "assess", return_value=dict(
            design=dict(score=3, reason="call", evidence="api.go"), usage={}))
        self.judge.side_effect = lambda *args, before_send: before_send() or self.judge.return_value
        self.archives = stub(diagnostics, "run", return_value={})
        stub(diagnostics, "pending", return_value={})
        stub(run, "print")
        stub(workflow, "print")

    def test_pause_drains_active_calls_and_resumes_without_duplicate_charges(self):
        tasks = [dict(id=f"P{n}", family="transferia", suite="go", language="go", stages=1)
                 for n in range(5)]
        for phase in ("author", "judge"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                self.authors.reset_mock()
                self.judge.reset_mock()
                original = self.judge.side_effect

                @contextmanager
                def conversation(*args):
                    with _conversation(*args) as session:
                        def submit(*args, before_send):
                            result = session.run(*args, before_send=before_send)
                            if phase == "author":
                                records.request_pause(root)
                            return result
                        yield Mock(run=submit)

                def assess(*args, before_send):
                    result = original(*args, before_send=before_send)
                    if phase == "judge":
                        records.request_pause(root)
                    return result

                self.authors.side_effect = conversation
                self.judge.side_effect = assess
                with patch.object(catalog, "tasks", return_value=tasks), patch.object(run, "_WORKERS", 1):
                    with records.locked(root, pausable=True):
                        self.assertEqual(run.evaluate(root, self.local, transferia=True, skills=["timmy"]), 2)
                    records.verify_submissions(root)
                    self.assertEqual(self.authors.call_count, 1)
                    self.assertEqual(self.judge.call_count, int(phase == "judge"))
                    self.assertFalse((root / "complete.json").exists())
                    self.assertFalse(artifacts.read_json(root / "summary.json")["complete"])
                    markdown = (root / "report.md").read_text()
                    self.assertIn("Получен", markdown)
                    self.assertIn("1/1", markdown)

                self.authors.side_effect = _conversation
                self.judge.side_effect = original
                with patch.object(catalog, "tasks", return_value=tasks), records.locked(root, pausable=True):
                    self.assertEqual(run.evaluate(root, self.local, transferia=True, skills=["timmy"]), 0)
                self.assertEqual(self.authors.call_count, len(tasks))
                self.assertEqual(self.judge.call_count, len(tasks))
                self.assertEqual(artifacts.read_json(root / "summary.json")["arms"]["timmy"]["passed"], len(tasks))

    def test_pair_resume_and_add_vanilla(self):
        pair = ["timmy", "ousterhout"]
        self.assertEqual(run.evaluate(self.output, self.local, transferia=True, skills=pair), 0)
        first = artifacts.read_json(self.output / "summary.json")
        self.assertEqual(first["ranking"], [sorted(pair)])
        self.assertEqual(set(first["families"]), {"transferia"})
        self.assertEqual(len(first["results"]), 31)
        for arm in pair:
            self.assertEqual(first["arms"][arm]["passed"], 31)
            self.assertEqual(first["arms"][arm]["by_status"], {"passed": 60})
        self.assertTrue((self.output / "complete.json").is_file())
        self.assertCountEqual([call.args[3] for call in self.sessions.call_args_list], pair)
        self.assertCountEqual([call.args[3] for call in self.chains.call_args_list], pair * 31)
        with self.assertRaises(ValueError):
            run.evaluate(self.output, self.local, transferia=True, skills=["unknown"])
        self.preflight.return_value = {"image": "changed"}
        with self.assertRaises(ValueError):
            run.evaluate(self.output, self.local, transferia=True, skills=["vanilla"])
        self.preflight.return_value = {}
        self.chains.reset_mock()
        self.assertEqual(run.evaluate(self.output, self.local, transferia=True), 0)
        self.chains.assert_not_called()
        self.assertEqual(artifacts.read_json(self.output / "summary.json"), first)
        self.assertCountEqual([call.args[4] for call in self.authors.call_args_list], pair * 31)
        self.assertEqual(self.judge.call_count, 120)

        self.assertEqual(run.evaluate(self.output, self.local, transferia=True, skills=["vanilla", "matt"]), 0)
        extended = artifacts.read_json(self.output / "summary.json")
        self.assertEqual(extended["ranking"], [sorted(pair + ["vanilla", "matt"])])
        self.assertEqual(extended["arms"]["vanilla"]["by_status"], {"passed": 60})
        for task, results in first["results"].items():
            for arm in pair:
                self.assertEqual(extended["results"][task][arm], results[arm])
        self.assertCountEqual([call.args[3] for call in self.chains.call_args_list], ["vanilla", "matt"] * 31)
        self.assertCountEqual([call.args[4] for call in self.authors.call_args_list], (pair + ["vanilla", "matt"]) * 31)
        self.assertEqual(self.judge.call_count, 240)
        self.assertEqual({call.args[3] for call in self.sessions.call_args_list}, set(pair + ["vanilla", "matt"]))
        self.preflight.assert_called_with(transferia_only=True)
        self.archives.assert_not_called()

    def test_reject_add_before_completion(self):
        for skills in ([], ["vanilla", "vanilla"], ["unknown"]):
            with self.assertRaises(ValueError):
                run.evaluate(self.output, self.local, transferia=True, skills=skills)
        self.reference.side_effect = catalog.Blocked("stand")
        self.assertEqual(run.evaluate(self.output, self.local, transferia=True), 2)
        with self.assertRaises(ValueError):
            run.evaluate(self.output, self.local, transferia=True, skills=["vanilla"])
        self.authors.assert_not_called()
        self.judge.assert_not_called()

    def test_single_profile_does_not_schedule_a_hidden_baseline(self):
        run.evaluate(self.output, self.local, transferia=True, skills=["ousterhout"])
        summary = artifacts.read_json(self.output / "summary.json")
        self.assertEqual(summary["ranking"], [["ousterhout"]])
        self.assertEqual(summary["comparisons"], {})
        self.assertEqual(self.authors.call_count, 31)


class TransferiaEntryTest(unittest.TestCase):
    def test_pause_command_only_targets_the_active_transferia_run(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, TIMMY_BENCHMARK_HOME=work):
            output = Path(work) / "leaderboard-transferia"
            command = ["make", "--no-print-directory", "pause-leaderboard-transferia", f"PYTHON={sys.executable}"]
            with records.locked(output, pausable=True):
                subprocess.run(command, cwd=runtime.REPO, check=True, capture_output=True)
                self.assertEqual((output / ".pause").read_bytes(), b"1")
            self.assertFalse((output / ".pause").exists())
            (output / ".pause").write_text("0")
            stopped = subprocess.run(command, cwd=runtime.REPO, capture_output=True)
            self.assertNotEqual(stopped.returncode, 0)
            self.assertEqual((output / ".pause").read_bytes(), b"0")
            with records.locked(output, pausable=True):
                self.assertEqual((output / ".pause").read_bytes(), b"0")

    def test_make_dispatches_to_a_separate_persistent_directory(self):
        local = Mock(docker="unix:///offline")
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, TIMMY_BENCHMARK_HOME=root), \
                patch.object(__main__, "print"), \
                patch.object(runtime.Runtime, "local", return_value=local), \
                patch.object(catalog.checks, "image_id", return_value="sha256:" + "a" * 64), \
                patch.object(run, "evaluate", return_value=0) as evaluate:
            for selection in ("timmy ousterhout", "vanilla matt"):
                command = subprocess.check_output(
                    ["make", "--no-print-directory", "-n", "leaderboard-transferia", f"SKILLS={selection}", "PYTHON=python3"],
                    cwd=runtime.REPO, text=True)
                argv = shlex.split(command.splitlines()[-1])
                self.assertEqual(argv[:4], ["python3", "-B", "-m", "benchmark.full"])
                self.assertEqual(argv[-2:], ["--skills", "$SKILLS"])
                argv[-1] = selection
                with patch.object(sys, "argv", argv[3:]):
                    self.assertEqual(__main__.main(), 0)
                self.assertEqual(os.environ["TIMMY_TRANSFERIA_GO_IMAGE"], "sha256:" + "a" * 64)
                evaluate.assert_called_with(Path(root) / "leaderboard-transferia", local,
                                            transferia=True, skills=selection.split())
