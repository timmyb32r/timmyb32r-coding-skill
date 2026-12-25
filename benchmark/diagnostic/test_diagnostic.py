"""Offline checks for submission validation, isolation and resuming a task."""
from contextlib import ExitStack
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import diagnostic
import exercises


class DiagnosticTest(unittest.TestCase):
    def test_candidate_paths_are_relative_and_unique(self):
        for path in ('../escape', '/escape', 'a//b', '.git/config', 'AGENTS.md', '.codex/settings'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                diagnostic.safe_files([{'path': path, 'contents': ''}])
        file = {'path': 'src/main.py', 'contents': 'return 1'}
        self.assertEqual({'src/main.py': 'return 1'}, diagnostic.safe_files([file]))
        with self.assertRaises(ValueError):
            diagnostic.safe_files([file, file])

    def test_private_output_rejects_checkout_and_public_existing_directory(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            repo = base / "repo"
            repo.mkdir()
            with patch.object(diagnostic, "REPO", repo), patch.object(diagnostic, "SKILL_ROOT", repo):
                with self.assertRaisesRegex(ValueError, "outside"):
                    diagnostic.private_output(repo / "output")
                public = base / "public"
                public.mkdir()
                public.chmod(0o755)
                with self.assertRaisesRegex(ValueError, "private permissions"):
                    diagnostic.private_output(public)
                private = diagnostic.private_output(base / "private")
                self.assertEqual(0o700, private.stat().st_mode & 0o777)
                with diagnostic.acquire_output_lock(private):
                    with self.assertRaisesRegex(ValueError, "already writing"):
                        diagnostic.acquire_output_lock(private)
                with diagnostic.acquire_output_lock(private):
                    pass

    def test_completed_checkpoints_resume_with_their_exact_candidate(self):
        calls = []
        task = {'id': 'example', 'lang': 'python', 'stages': 2}

        def write(_, __, material):
            calls.append(material['files'].get('main.py'))
            return {'main.py': str(len(calls))}, None

        def grade(_, number, __):
            if number == 2 and len(calls) == 2 and not ready:
                raise RuntimeError('runner temporarily unavailable')
            return {'passed': 1, 'total': 1, 'log': ''}

        adapter = SimpleNamespace(
            stage=lambda _, number: {'requirement': str(number), 'files': {'main.py': '0'}},
            grade=grade,
        )
        with TemporaryDirectory() as root:
            with patch.object(diagnostic, 'write', side_effect=write):
                with patch.object(diagnostic, 'review', return_value={'findings': [], 'strength': ''}):
                    ready = False
                    with self.assertRaises(RuntimeError):
                        diagnostic.run_task(adapter, Path(root), task)
                    ready = True
                    diagnostic.run_task(adapter, Path(root), task)
                    diagnostic.run_task(adapter, Path(root), task)
        self.assertEqual(['0', '1'], calls)

    def test_grading_can_wait_for_a_saved_writer_without_generating(self):
        task = {"id": "test-stage", "lang": "python", "stages": 1}
        adapter = SimpleNamespace(
            stage=lambda *_: {"requirement": "return 1"},
            grade=lambda *_: {"passed": 1, "total": 1, "log": ""},
        )
        with TemporaryDirectory() as root:
            authors = Path(root) / "authors"
            diagnostic.record(authors / "manifest.json", {"test": True})
            graders = Path(root) / "graders"
            with patch.object(diagnostic, "write", return_value=({"main.py": "return 1"}, None)) as writer:
                diagnostic.run_task(adapter, authors, task, authors_only=True)
                with patch.object(diagnostic, "review", return_value={"findings": [], "strength": ""}):
                    diagnostic.run_task(adapter, graders, task, previous_run=authors, wait_authors=True)
                self.assertEqual(1, writer.call_count)
            self.assertTrue((graders / "tasks/test-stage/1/result.json").exists())

    def test_strict_reuse_never_generates_missing_or_incompatible_candidates(self):
        task = {"id": "test-stage", "lang": "python", "stages": 1}
        adapter = SimpleNamespace(stage=lambda *_: {"requirement": "return 1"})
        with TemporaryDirectory() as root:
            authors = Path(root) / "authors"
            origin = authors / "tasks/test-stage/1"
            diagnostic.record(authors / "manifest.json", {"test": True})
            for mismatch in (False, True):
                with self.subTest(mismatch=mismatch):
                    if mismatch:
                        diagnostic.record(origin / "input.json", {"requirement": "different", "files": {}})
                        diagnostic.record(origin / "candidate.json", {"files": {}, "invalid": None})
                    with patch.object(diagnostic, "write") as writer:
                        with self.assertRaises((RuntimeError, ValueError)):
                            diagnostic.run_task(adapter, Path(root) / str(mismatch), task,
                                                previous_run=authors)
                        writer.assert_not_called()

    def test_only_explicit_authors_continuation_can_generate_missing_receipts(self):
        task = {"id": "chain", "lang": "python", "stages": 1}
        adapter = SimpleNamespace(stage=lambda *_: {"requirement": "return 1"})
        with TemporaryDirectory() as root:
            authors = Path(root) / "authors"
            diagnostic.record(authors / "manifest.json", {"test": True})
            with patch.object(diagnostic, "write", return_value=({"main.py": "return 1"}, None)) as writer:
                diagnostic.run_task(adapter, Path(root) / "continued", task, previous_run=authors,
                                    authors_only=True, allow_missing_authors=True)
                self.assertEqual(writer.call_count, 1)
                with self.assertRaises(RuntimeError):
                    diagnostic.run_task(adapter, Path(root) / "grade", task, previous_run=authors,
                                        allow_missing_authors=True)
                self.assertEqual(writer.call_count, 1)

    def test_reuse_resume_cannot_switch_source_with_same_manifest(self):
        task = {"id": "chain", "lang": "python", "stages": 1}
        adapter = SimpleNamespace(stage=lambda *_: {"requirement": "return 1"})
        with TemporaryDirectory() as root:
            output = Path(root) / "out"
            first, second = (Path(root) / name for name in ("first", "second"))
            for source in (first, second):
                diagnostic.record(source / "manifest.json", {"same": True})
            with self.assertRaises(RuntimeError):
                diagnostic.run_task(adapter, output, task, previous_run=first)
            with self.assertRaisesRegex(ValueError, "author_reuse.json"):
                diagnostic.run_task(adapter, output, task, previous_run=second)

    def test_author_protocol_detects_changed_prompt_but_allows_grader_changes(self):
        def changed_writer(folder, task, material):
            return "a different author prompt"

        base = {"skill_sha": "sha", "skill_digest": "digest", "arm": "current",
                "model": "model", "effort": "medium", "tasks": [], "client": "codex",
                "provenance": {"author_protocol": diagnostic.author_protocol(), "grader": "old"}}
        diagnostic.validate_author_source(base, base | {
            "provenance": base["provenance"] | {"grader": "new"}})
        with patch.object(diagnostic, "write", changed_writer):
            changed = diagnostic.author_protocol()
        self.assertNotEqual(base["provenance"]["author_protocol"], changed)
        with self.assertRaisesRegex(ValueError, "author protocol"):
            diagnostic.validate_author_source(base, base | {"provenance": {"author_protocol": changed}})
        with self.assertRaisesRegex(ValueError, "author protocol"):
            diagnostic.validate_author_source(base | {"provenance": {}}, base)

    def test_grading_dependencies_are_pinned_independently_of_author_protocol(self):
        original = Path.read_text
        with patch.object(diagnostic.subprocess, "check_output", return_value="fixed-version"):
            baseline = diagnostic.provenance("slop")
            for name in ("compare_full.py", "grade_result.py", "slop_clarifications.py"):
                with self.subTest(name=name):
                    def edited(path, *args, **kwargs):
                        content = original(path, *args, **kwargs)
                        return content + "\n# changed grading dependency" if path == diagnostic.ROOT / name else content

                    with patch.object(Path, "read_text", edited):
                        changed = diagnostic.provenance("slop")
                    self.assertNotEqual(baseline["local_runner"][name], changed["local_runner"][name])
                    self.assertEqual(baseline["author_protocol"], changed["author_protocol"])

    def test_only_initial_full_snapshot_timeout_creates_delta_evidence(self):
        task = {"id": "test-stage", "lang": "python"}
        material = {"requirement": "return 1", "files": {}}
        answer = {"answer": {"files": [], "requested_rules": ["D"]}}
        timeout = subprocess.TimeoutExpired("writer", 420)
        with TemporaryDirectory() as root:
            folder = Path(root)
            with patch.multiple(diagnostic, SKILL_PROFILES={"python": "profile"},
                                RULES={"D": {"A": "detail"}}, SKILL_MODE="current",
                                AUTHOR_WORKFLOW="direct"):
                with patch.object(diagnostic, "model_sample", side_effect=timeout):
                    for _ in range(2):
                        with self.assertRaises(subprocess.TimeoutExpired):
                            diagnostic.write(folder, task, material)
                evidence = set(folder.glob("writer-timeout-*.json"))
                self.assertEqual(len(evidence), 2)
                self.assertTrue(all(diagnostic.read(path) == {"phase": "full_snapshot"} for path in evidence))
                with patch.object(diagnostic, "model_sample", side_effect=[answer, timeout]):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        diagnostic.write(folder, task, material)
                self.assertEqual(evidence, set(folder.glob("writer-timeout-*.json")))
                with patch.object(diagnostic, "AUTHOR_WORKFLOW", "details"), \
                        patch.object(diagnostic, "prepare_author", side_effect=timeout):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        diagnostic.write(folder, task, material)
                self.assertEqual(evidence, set(folder.glob("writer-timeout-*.json")))

    def test_grader_timeout_does_not_create_delta_evidence(self):
        task = {"id": "test-stage", "lang": "python", "stages": 1}
        def grade(*_):
            raise subprocess.TimeoutExpired("grader", 420)

        adapter = SimpleNamespace(stage=lambda *_: {"requirement": "return 1"}, grade=grade)
        with TemporaryDirectory() as root:
            output = Path(root)
            with patch.object(diagnostic, "write", return_value=({"main.py": "return 1"}, None)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    diagnostic.run_task(adapter, output, task)
            self.assertFalse(list(output.rglob("writer-timeout-*.json")))

    def test_explicit_task_outside_group_does_not_publish_manifest(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            for flags in (["--task", "slop-a"], ["--task", "host-a", "--task", "slop-a"]):
                with self.subTest(flags=flags), self.assertRaises(SystemExit) as stopped:
                    self.host_cli(output, flags, lambda *_args, **_kwargs: self.fail("Nothing should dispatch"))
                self.assertEqual(stopped.exception.code, 2)
                self.assertFalse((output / "manifest.json").exists())
            self.host_cli(output, ["--task", "host-a"], lambda *_args, **_kwargs: 0)
            self.assertEqual(diagnostic.read(output / "manifest.json")["task_filter"], ["host-a"])

    def test_explicit_task_outside_slop_profile_does_not_publish_manifest(self):
        task = {"id": "slop-a", "group": "slop", "lang": "python", "stages": 1, "name": "unknown"}
        host = SimpleNamespace(load_tasks=lambda: [])
        slop = SimpleNamespace(load_tasks=lambda: [task], verify_source=lambda: "sha",
                               pin_images=lambda *_args, **_kwargs: {})
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            command = ["diagnostic.py", "all", "--arm", "vanilla", "--group", "slop",
                       "--slop-profile", "slim", "--task", "slop-a", "--output", str(output)]
            with ExitStack() as stack:
                stack.enter_context(patch.dict(sys.modules, {"exercises": host, "slop": slop}))
                stack.enter_context(patch.object(sys, "argv", command))
                stack.enter_context(patch.object(diagnostic, "provenance", return_value={}))
                stack.enter_context(patch.object(diagnostic.subprocess, "check_output", return_value="8 1024"))
                stack.enter_context(patch.object(diagnostic, "schedule", side_effect=AssertionError("Nothing should dispatch")))
                with self.assertRaises(SystemExit) as stopped:
                    diagnostic.main()
                self.assertEqual(stopped.exception.code, 2)
            self.assertFalse((output / "manifest.json").exists())

    def host_cli(self, output, flags, schedule, mode="all", host_tasks=None):
        host = SimpleNamespace(load_tasks=lambda: host_tasks if host_tasks is not None else [
            {"id": "host-a", "group": "ex-go", "lang": "go", "stages": 1},
            {"id": "host-b", "group": "ex-python", "lang": "python", "stages": 1},
        ])
        slop = SimpleNamespace(load_tasks=lambda: [
            {"id": "slop-a", "group": "slop", "lang": "python", "stages": 2}
        ])
        command = ["diagnostic.py", mode, "--arm", "vanilla", "--group", "host",
                   "--output", str(output), *flags]
        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules, {"exercises": host, "slop": slop}))
            stack.enter_context(patch.object(sys, "argv", command))
            stack.enter_context(patch.object(diagnostic, "provenance", return_value={"runner": "same", "author_protocol": "test-protocol"}))
            stack.enter_context(patch.object(diagnostic, "schedule", side_effect=schedule))
            stack.enter_context(patch.object(diagnostic, "SKILL_MODE", diagnostic.SKILL_MODE))
            stack.enter_context(patch.object(diagnostic, "SKILL_PROFILES", {}))
            stack.enter_context(patch.object(diagnostic, "RULES", None))
            stack.enter_context(patch.object(diagnostic, "AUTHOR_WORKFLOW", diagnostic.AUTHOR_WORKFLOW))
            stack.enter_context(patch.object(diagnostic, "PREFLIGHT_SOURCE", diagnostic.PREFLIGHT_SOURCE))
            return diagnostic.main()

    def test_resume_cannot_switch_author_source_for_undispatched_tasks(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            first, second = (Path(root) / name for name in ("first", "second"))
            self.host_cli(first, [], lambda *_args, **_kwargs: 1)
            diagnostic.record(second / "manifest.json", diagnostic.read(first / "manifest.json"))

            def finish_first(queue, *_args, **_kwargs):
                self.assertEqual(["host-a", "host-b"], [task["id"] for _, task in queue])
                folder = output / "tasks/host-a/1"
                diagnostic.record(folder / "result.json", {"outcome": "tested"})
                return 1

            self.host_cli(output, ["--reuse-authors", str(first)], finish_first)
            for flags in (["--reuse-authors", str(second)], []):
                with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, "author_reuse.json"):
                    self.host_cli(output, flags, lambda *_args, **_kwargs: self.fail("Changed source dispatched"))

    def test_merged_task_sources_prevent_mixed_source_resume(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "merged"
            first, second = (Path(root) / name for name in ("first", "second"))
            for source in (first, second):
                diagnostic.record(source / "manifest.json", {"same": True})
            for task, source in (("a", first), ("b", second)):
                diagnostic.record(output / "tasks" / task / "author_reuse.json",
                                  diagnostic.author_reuse_identity(source, False))
            with self.assertRaisesRegex(ValueError, "Existing task author source differs"):
                diagnostic.bind_author_run(output, first, False)
            self.assertFalse((output / "author_reuse.json").exists())

    def test_reused_preflight_retry_survives_interrupted_publication(self):
        task = {"id": "example", "lang": "python"}
        material = {"requirement": "test", "files": {}}
        with TemporaryDirectory() as root:
            source = Path(root) / "source"
            previous = source / "tasks/example/1"
            target = Path(root) / "target/tasks/example/1"
            marker = {"reason": "Unexpected tool use"}
            diagnostic.record(previous / "input.json", material)
            diagnostic.record(previous / "preflight.tool-retry", marker)
            plan = {"answer": {"checks": [], "requested_rules": []}}
            diagnostic.record(previous / "preflight.json", plan)
            original_record = diagnostic.record

            def interrupted_record(path, value):
                if path == target / "preflight.json":
                    raise RuntimeError("interrupted")
                return original_record(path, value)

            def cached_sample(path, prompt, schema, timeout):
                self.assertIn("Text-only benchmark.", prompt)
                self.assertEqual(plan, diagnostic.read(path))
                return plan

            with patch.object(diagnostic, "PREFLIGHT_SOURCE", source), \
                    patch.object(diagnostic, "RULES", {}), \
                    patch.object(diagnostic.model, "sample", side_effect=cached_sample):
                with patch.object(diagnostic, "record", side_effect=interrupted_record):
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        diagnostic.prepare_author(target, task, material, "", "prompt")
                self.assertEqual(marker, diagnostic.read(target / "preflight.tool-retry"))
                self.assertFalse((target / "preflight.json").exists())
                diagnostic.prepare_author(target, task, material, "", "prompt")
                self.assertEqual(marker, diagnostic.read(target / "preflight.tool-retry"))
                self.assertEqual(plan, diagnostic.read(target / "preflight.json"))

    def test_details_resume_cannot_change_or_remove_preflight_source(self):
        with TemporaryDirectory() as root:
            output, first, second = (Path(root) / name for name in ("run", "first", "second"))
            self.host_cli(first, ["--preflight", "plan"], lambda *_args, **_kwargs: 1)
            diagnostic.record(second / "manifest.json", diagnostic.read(first / "manifest.json"))

            def finish_first(queue, *_args, **_kwargs):
                self.assertEqual(["host-a", "host-b"], [task["id"] for _, task in queue])
                folder = output / "tasks/host-a/1"
                diagnostic.record(folder / "result.json", {"outcome": "tested"})
                return 1

            self.host_cli(output, ["--preflight", "details", "--preflight-source", str(first)], finish_first)
            for flags in ([], ["--preflight-source", str(second)]):
                with self.subTest(flags=flags), self.assertRaisesRegex(ValueError, "author_reuse.json"):
                    self.host_cli(output, ["--preflight", "details", *flags],
                                  lambda *_args, **_kwargs: self.fail("Changed preflight source dispatched"))

    def test_run_binding_prevents_changing_fallback_policy(self):
        with TemporaryDirectory() as root:
            output, source = (Path(root) / name for name in ("out", "authors"))
            diagnostic.record(source / "manifest.json", {"same": True})
            diagnostic.bind_author_run(output, source, False)
            with self.assertRaisesRegex(ValueError, "author_reuse.json"):
                diagnostic.bind_author_run(output, source, True)

    def test_ordinary_resume_reports_missing_evidence_instead_of_success(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            self.host_cli(output, ["--task", "host-a"], lambda *_args, **_kwargs: 1)
            diagnostic.record(output / "tasks/host-a/1/result.json", {"outcome": "tested"})

            def do_not_regenerate(queue, *_args, **_kwargs):
                self.assertEqual([], queue)
                return 0

            self.assertEqual(1, self.host_cli(output, ["--task", "host-a"], do_not_regenerate))

    def test_pilot_manifest_records_only_scheduled_tasks(self):
        import compare_preflight

        tasks = [{"id": task, "group": group, "lang": language, "stages": 1}
                 for task, group, language in (("ex-go-leap", "ex-go", "go"),
                                               ("ex-python-leap", "ex-python", "python"),
                                               ("fx-original", "fx", "go"),
                                               ("host-other", "ex-go", "go"))]
        expected = ["ex-go-leap", "ex-python-leap", "fx-original"]
        with TemporaryDirectory() as root:
            roots = {mode: Path(root) / mode for mode in compare_preflight.MODES}
            for mode, output in roots.items():
                flags = [] if mode == "direct" else ["--preflight", mode]
                self.host_cli(output, flags, lambda *_args, **_kwargs: 1,
                              mode="pilot", host_tasks=tasks)
                self.assertEqual(expected, diagnostic.read(output / "manifest.json")["selected_ids"])
            self.assertEqual(3, compare_preflight.summarize(roots)["selected"])
            with self.assertRaisesRegex(ValueError, "Existing receipt conflicts"):
                self.host_cli(roots["direct"], [], lambda *_args, **_kwargs: self.fail("Full run dispatched"),
                              host_tasks=tasks)

    def test_resume_only_requires_existing_manifest_without_creating_output(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "missing"
            with patch.object(sys, "argv", ["diagnostic.py", "all", "--output", str(output),
                                            "--resume-only", "host-a"]):
                with self.assertRaises(SystemExit) as stopped:
                    diagnostic.main()
            self.assertEqual(stopped.exception.code, 2)
            self.assertFalse(output.exists())

    def test_resume_only_reuses_frozen_filter_and_schedules_only_requested(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            calls = []

            def incomplete(queue, *_args, **_kwargs):
                calls.append([task["id"] for _, task in queue])
                return 1

            self.host_cli(output, ["--task", "host-a", "--task", "host-b"], incomplete)
            manifest_before = (output / "manifest.json").read_bytes()

            def finish(queue, *_args, **_kwargs):
                calls.append([task["id"] for _, task in queue])
                for _, task in queue:
                    folder = output / "tasks" / task["id"] / "1"
                    diagnostic.record(folder / "input.json", {"requirement": "test", "files": {}})
                    diagnostic.record(folder / "candidate.json", {"files": {}, "invalid": None})
                    diagnostic.record(folder / "grade.json", {"status": "tested", "passed": 1, "total": 1})
                    verdict = {"findings": [], "strength": "reviewed"}
                    diagnostic.record(folder / "result.json", {"outcome": "tested", "identity": task["id"],
                                                                "initial": verdict, "second": None})
                    diagnostic.record(output / "blind" / f"{task['id']}.json", {"answer": verdict})
                return 0

            status = self.host_cli(output, ["--resume-only", "host-b"], finish)
            self.assertEqual(status, 0)
            self.assertEqual(calls, [["host-a", "host-b"], ["host-b"]])
            self.assertEqual((output / "manifest.json").read_bytes(), manifest_before)
            self.assertFalse((output / "tasks/host-a").exists())
            self.host_cli(output, ["--resume-only", "host-b"], finish)
            self.assertEqual(calls[-1], [])

    def test_resume_only_rejects_ids_outside_frozen_task_filter_or_group(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            self.host_cli(output, ["--task", "host-a"], lambda *_args, **_kwargs: 1)
            before = (output / "manifest.json").read_bytes()
            for task in ("host-b", "slop-a", "unknown"):
                with self.subTest(task=task), self.assertRaises(SystemExit) as stopped:
                    self.host_cli(output, ["--resume-only", task],
                                  lambda *_args, **_kwargs: self.fail("Out-of-scope task dispatched"))
                self.assertEqual(stopped.exception.code, 2)
            self.assertEqual((output / "manifest.json").read_bytes(), before)

    def test_resume_only_rejects_changed_run_filter_and_unselected_group(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            self.host_cli(output, [], lambda *_args, **_kwargs: 1)
            before = (output / "manifest.json").read_bytes()
            with self.assertRaises(SystemExit):
                self.host_cli(output, ["--resume-only", "slop-a"],
                              lambda *_args, **_kwargs: self.fail("Slop task dispatched in a host run"))
            with self.assertRaisesRegex(ValueError, "Existing receipt conflicts"):
                self.host_cli(output, ["--task", "host-a", "--resume-only", "host-a"],
                              lambda *_args, **_kwargs: self.fail("Changed manifest accepted"))
            self.assertEqual((output / "manifest.json").read_bytes(), before)

    def test_resume_only_does_not_report_success_without_all_requested_receipts(self):
        with TemporaryDirectory() as root:
            output = Path(root) / "run"
            self.host_cli(output, [], lambda *_args, **_kwargs: 1)
            status = self.host_cli(output, ["--resume-only", "host-a", "--resume-only", "host-b"],
                                   lambda *_args, **_kwargs: 0)
            self.assertEqual(status, 1)
            diagnostic.record(output / "tasks/host-a/1/result.json", {})
            self.assertEqual(self.host_cli(output, ["--resume-only", "host-a"],
                                           lambda *_args, **_kwargs: 0), 1)

    def test_ordinary_authors_mode_requires_candidate_and_input_at_every_checkpoint(self):
        task = {"id": "chain", "group": "slop", "stages": 2}
        args = SimpleNamespace(mode="authors", jobs=1, reuse_authors=None, wait_authors=False,
                               resume_only=[])
        with TemporaryDirectory() as root:
            output = Path(root)
            diagnostic.record(output / "tasks/chain/1/input.json", {"requirement": "test", "files": {}})
            diagnostic.record(output / "tasks/chain/1/candidate.json", {"files": {"main.py": "one"}, "invalid": None})
            with patch.object(diagnostic, "schedule", return_value=0):
                self.assertEqual(diagnostic.schedule_selected([(None, task)], output, args), 1)
                diagnostic.record(output / "tasks/chain/2/candidate.json", {"files": {"main.py": "two"}, "invalid": None})
                self.assertEqual(diagnostic.schedule_selected([(None, task)], output, args), 1)
                diagnostic.record(output / "tasks/chain/2/input.json", {"requirement": "test", "files": {"main.py": "one"}})
                self.assertEqual(diagnostic.schedule_selected([(None, task)], output, args), 0)

    def test_all_mode_rejects_missing_required_corroboration(self):
        task = {"id": "chain", "group": "slop", "stages": 1}
        verdict = {"findings": [{"severity": "critical", "category": "contract", "location": "main.py",
                                "scenario": "input", "consequence": "wrong", "minimal_change": "fix"}],
                   "strength": "reviewed"}
        for resume_only in ([], ["chain"]):
            args = SimpleNamespace(mode="all", jobs=1, reuse_authors=None, wait_authors=False,
                                   resume_only=resume_only)
            with self.subTest(resume_only=resume_only), TemporaryDirectory() as root:
                output = Path(root)
                folder = output / "tasks/chain/1"
                diagnostic.record(folder / "input.json", {"requirement": "test", "files": {}})
                diagnostic.record(folder / "candidate.json", {"files": {"main.py": "pass"}, "invalid": None})
                diagnostic.record(folder / "grade.json", {"status": "tested", "passed": 1, "total": 1})
                diagnostic.record(folder / "result.json", {"outcome": "tested", "identity": "alias", "initial": verdict, "second": None})
                diagnostic.record(output / "blind/alias.json", {"answer": verdict})
                with patch.object(diagnostic, "schedule", return_value=0):
                    self.assertEqual(diagnostic.schedule_selected([(None, task)], output, args), 1)

    def test_authors_mode_rejects_malformed_receipt_schema(self):
        task = {"id": "chain", "group": "slop", "stages": 1}
        valid_input = {"requirement": "test", "files": {}}
        valid_candidate = {"files": {"main.py": "pass"}, "invalid": None}
        cases = [
            ({"files": {}}, valid_candidate),
            (valid_input | {"requirement": 1}, valid_candidate),
            (valid_input | {"files": {"main.py": 1}}, valid_candidate),
            (valid_input, {"files": {}}),
            (valid_input, valid_candidate | {"invalid": 5}),
            (valid_input, valid_candidate | {"files": {"main.py": []}}),
        ]
        for material, submission in cases:
            with self.subTest(material=material, submission=submission), TemporaryDirectory() as root:
                output = Path(root)
                diagnostic.record(output / "tasks/chain/1/input.json", material)
                diagnostic.record(output / "tasks/chain/1/candidate.json", submission)
                self.assertFalse(diagnostic.requested_complete(output, task, authors_only=True))

    def test_pinned_exercism_checkout_and_optional_case_table_reject_untracked_files(self):
        def git(repo, *args):
            return subprocess.check_output(
                ["git", "-c", "user.name=Fixture Author",
                 "-c", "user.email=fixture" + "@" + "example.test",
                 "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                 "-C", str(repo), *args], text=True, stderr=subprocess.DEVNULL,
            ).strip()

        with TemporaryDirectory() as name:
            root = Path(name)
            repo = root / "extgo"
            repo.mkdir()
            git(repo, "init", "-q")
            exercise = repo / "exercises/practice/example"
            exercise.mkdir(parents=True)
            (repo / "config.json").write_text(json.dumps({"exercises": {"practice": [{"slug": "example"}]}}))
            (exercise / "example_test.go").write_text("package example\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "pinned fixture")
            revision = git(repo, "rev-parse", "HEAD")
            metadata = {"test": ["example_test.go"]}
            with patch.object(exercises, "LOCAL_SOURCES", root), \
                    patch.object(exercises, "TRACKS", {"ex-go": ("go", "extgo", revision, 1)}):
                self.assertEqual(exercises.load_tasks()[0]["id"], "ex-go-example")
                self.assertEqual(exercises._go_official_names(exercise, metadata), ["example_test.go"])
                (exercise / "cases_test.go").write_text("package example\n")
                with self.assertRaisesRegex(RuntimeError, "checkout has changed"):
                    exercises.load_tasks()
                with self.assertRaisesRegex(RuntimeError, "Unpinned Go test case table"):
                    exercises._go_official_names(exercise, metadata)
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "tracked case table")
            self.assertEqual(exercises._go_official_names(exercise, metadata),
                             ["example_test.go", "cases_test.go"])

    def test_blind_packet_omits_provenance(self):
        material = {'requirement': 'Find leap years', 'files': {}, 'id': 'experiment-group'}
        packet = diagnostic.packet(material, {'leap.py': '# timmy-code-style'}, {'passed': 1})
        self.assertNotIn('id', packet)
        self.assertEqual([{"path": "leap.py", "contents": "# [source]"}], packet["submission"])
        packet = diagnostic.packet(material, {"timmy-posd.py": ""}, {"log": "timmy-code-style"})
        self.assertEqual("[source].py", packet["submission"][0]["path"])
        self.assertEqual("[source]", packet["checks"]["log"])

    def test_candidate_cannot_be_both_file_and_directory(self):
        files = [{"path": name, "contents": ""} for name in ("a", "a/b")]
        with self.assertRaises(ValueError):
            diagnostic.safe_files(files)

    def test_exhausted_quota_reports_incomplete_without_dispatching(self):
        task = {"id": "never-dispatched"}
        with patch.object(diagnostic.model, "quota_managed", return_value=True), \
                patch.object(diagnostic, "weekly_usage", return_value=100):
            self.assertEqual(2, diagnostic.schedule([(None, task)], Path("/"), 2))

    def test_mix_host_and_container_jobs(self):
        tasks = [(None, {"group": group}) for group in ("slop", "slop", "fx", "ex-go")]
        order = [task["group"] for _, task in diagnostic.interleave(tasks)]
        self.assertEqual(["slop", "fx", "slop", "ex-go"], order)


class ClientGateTest(unittest.TestCase):
    def test_quota_state_follows_managed_clients(self):
        with patch.object(diagnostic.model, "quota_managed", return_value=True):
            self.assertTrue(diagnostic.quota_state(None))
            self.assertTrue(diagnostic.quota_state(100))
            self.assertFalse(diagnostic.quota_state(50))
        with patch.object(diagnostic.model, "quota_managed", return_value=False):
            self.assertFalse(diagnostic.quota_state(None))
            self.assertFalse(diagnostic.quota_state(100))
            self.assertFalse(diagnostic.quota_state(50))

    def test_dsh_run_does_not_read_codex_quota(self):
        task = {"id": "only-dispatch"}
        with patch.object(diagnostic.model, "quota_managed", return_value=False), \
                patch.object(diagnostic, "weekly_usage", side_effect=AssertionError), \
                patch.object(diagnostic, "run_task", return_value=None) as dispatched:
            status = diagnostic.schedule([(None, task)], Path("/"), 2)
        self.assertEqual(0, status)
        dispatched.assert_called_once()

    def test_provenance_records_client_and_tool_version(self):
        with patch.object(diagnostic.model, "CLIENT", "dsh"), \
                patch.dict("os.environ", {"DEEPSEEK_BASE_URL": "https://api.deepseek.com/anthropic"}), \
                patch("subprocess.check_output", side_effect=[
                    "0.3.0-rc.4", "Linux 6.8 x86_64",
                ]):
            provenance = diagnostic.provenance("slop")
        self.assertEqual(provenance["client"], "dsh")
        self.assertEqual(provenance["tool_versions"]["dsh"], "0.3.0-rc.4")
        self.assertNotIn("codex", provenance["tool_versions"])
        self.assertEqual(provenance["endpoint"], "https://api.deepseek.com/anthropic")

    def test_author_source_rejects_different_client(self):
        base = {"skill_sha": "s", "skill_digest": "d", "arm": "current", "model": "m",
                "effort": "low", "tasks": [], "client": "codex",
                "provenance": {"author_protocol": "p", "rule_catalog": "c"}}
        with self.assertRaises(ValueError):
            diagnostic.validate_author_source({**base, "client": "dsh"}, base)
        diagnostic.validate_author_source(base, base)

    def test_author_source_requires_client(self):
        destination = {"skill_sha": "s", "skill_digest": "d", "arm": "current", "model": "m",
                       "effort": "low", "tasks": [], "client": "codex",
                       "provenance": {"author_protocol": "p", "rule_catalog": "c"}}
        source = {key: value for key, value in destination.items() if key != "client"}
        with self.assertRaisesRegex(ValueError, "client"):
            diagnostic.validate_author_source(source, destination)

    def test_author_source_rejects_different_endpoint(self):
        base = {"skill_sha": "s", "skill_digest": "d", "arm": "current", "model": "deepseek-v4-pro",
                "effort": "medium", "tasks": [], "client": "dsh",
                "provenance": {"author_protocol": "p", "rule_catalog": "c",
                               "endpoint": "https://a.test/anthropic"}}
        diagnostic.validate_author_source(base, base)
        other = {**base, "provenance": {**base["provenance"], "endpoint": "https://b.test/anthropic"}}
        with self.assertRaises(ValueError):
            diagnostic.validate_author_source(other, base)

    def test_preflight_source_rejects_different_client_and_endpoint(self):
        manifest = {"skill_sha": "s", "skill_digest": "d", "arm": "current",
                    "model": "deepseek-v4-pro", "effort": "medium", "tasks": [],
                    "client": "dsh"}
        environment = {"author_protocol": "p", "rule_catalog": "c",
                       "endpoint": "https://a.test/anthropic"}
        prior = {"author_workflow": "plan",
                 "provenance": {"author_protocol": "p", "rule_catalog": "c",
                                "endpoint": "https://a.test/anthropic"},
                 **manifest}
        self.assertIsNone(diagnostic.preflight_source_error(prior, manifest, environment))
        self.assertIsNotNone(diagnostic.preflight_source_error(
            {**prior, "client": "codex"}, manifest, environment))
        self.assertIsNotNone(diagnostic.preflight_source_error(
            {**prior, "provenance": {**prior["provenance"], "endpoint": "https://b.test/anthropic"}},
            manifest, environment))

    def test_preflight_source_requires_client(self):
        manifest = {"skill_sha": "s", "skill_digest": "d", "arm": "current",
                    "model": "m", "effort": "low", "tasks": [], "client": "codex"}
        environment = {"author_protocol": "p", "rule_catalog": "c"}
        prior = {"author_workflow": "plan",
                 "provenance": {"author_protocol": "p", "rule_catalog": "c"},
                 **{key: value for key, value in manifest.items() if key != "client"}}
        self.assertIsNotNone(diagnostic.preflight_source_error(prior, manifest, environment))

    def test_rate_limit_stops_only_manual_clients(self):
        task = {"id": "failing"}
        for managed, expected in ((True, 1), (False, 2)):
            if managed:
                quota = patch.object(diagnostic, "weekly_usage", return_value=50)
            else:
                quota = patch.object(diagnostic, "weekly_usage", side_effect=AssertionError)
            with self.subTest(managed=managed), \
                    patch.object(diagnostic, "run_task", side_effect=RuntimeError("HTTP 429 rate limit exceeded")), \
                    patch.object(diagnostic, "record", return_value=None), \
                    patch.object(diagnostic.model, "quota_managed", return_value=managed), \
                    quota:
                status = diagnostic.schedule([(None, task)], Path("/"), 2)
            self.assertEqual(expected, status)

    def test_pilot_manifest_records_the_client_cli(self):
        import pilot_manifest
        with patch.object(diagnostic.model, "CLIENT", "dsh"), \
                patch("subprocess.check_output", side_effect=[
                    "go version go1.26.4 linux/amd64", "ruff 0.15.20", "0.3.0-rc.4",
                ]):
            versions = pilot_manifest.tool_versions()
        self.assertIn("dsh", versions)
        self.assertNotIn("codex", versions)
        self.assertEqual(versions["dsh"], "0.3.0-rc.4")
        self.assertEqual(versions["ruff"], "ruff 0.15.20")


if __name__ == '__main__':
    unittest.main()
