"""Offline contract checks for the full benchmark plan and evaluator."""

import ast
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from benchmark.full import catalog
from benchmark.full import catalog_checks as checks
from benchmark.full import catalog_transferia as transferia
from benchmark.full import records, report, workflow
from integrations.codex.gate import project


def _literal(path, name):
    source = (catalog.BENCHMARK / path).read_text()
    node = next(node for node in ast.parse(source).body
                if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == name)
    return ast.literal_eval(node.value)


class PlanTest(unittest.TestCase):
    def test_p25_and_p27_run_against_an_isolated_clickhouse(self):
        with patch.object(catalog, "image", return_value="go"), patch.object(checks, "clickhouse_image", return_value="db"):
            for task in catalog.tasks():
                if task["id"] in {"P24", "P25", "P27"}:
                    runtime, _, _ = catalog._inputs(task, 1, Path("project"), Path("reference"))
                    self.assertEqual(runtime.get("clickhouse"), None if task["id"] == "P24" else "db")

    def test_l01_keeps_the_database_from_the_first_slot_test(self):
        task = next(item for item in catalog.tasks() if item["id"] == "L01")
        runtime = {"TIMMY_FULL_POSTGRES_IMAGE": "postgres"}
        with patch.dict(os.environ, runtime), patch.object(catalog, "image", return_value="base"), \
                patch.object(checks, "image_id", side_effect=lambda name: name):
            stages = {}
            for number in range(1, task["stages"] + 1):
                images, _, _ = catalog._inputs(task, number, Path("project"), Path("reference"))
                stages[number] = images
            self.assertEqual([n for n, value in stages.items() if "postgres_image" in value], list(range(12, 22)))
            self.assertTrue(all(value["image"] == "base" for value in stages.values()))

    def test_complete_plan_and_reused_tasks(self):
        tasks = catalog.tasks()
        self.assertEqual(json.loads(json.dumps(tasks)), tasks)
        self.assertEqual(Counter(task["family"] for task in tasks), {
            "ex-go": 139, "ex-python": 130, "fx": 1, "slop": 36, "transferia": 31, "holdout": 24,
        })
        self.assertEqual(sum(task["stages"] for task in tasks), 561)
        self.assertEqual({task["id"]: task["aliases"] for task in tasks if task["aliases"]},
                         {"E01": ["P03"], "E02": ["P01"], "E03": ["P05"]})
        ids = {task["id"] for task in tasks}
        self.assertEqual(len(ids), 361)
        self.assertTrue({"fx-original", "scb-code-search", "scb-etl-pipeline"} <= ids)
        for language in ("GO", "PYTHON"):
            exercises = _literal("try05/holdout.py", language)
            self.assertTrue({f"ex-{language.lower()}-{slug}" for slug in exercises} <= ids)
        board = _literal("diagnostic/leaderboard.py", "BOARD")
        self.assertTrue({"scb-" + name.replace("_", "-") for name in board} <= ids)

    def test_aliases_are_checked_against_the_actual_first_change(self):
        cases = transferia.replay.catalog()
        cases["P01"]["prompt"] += " Different requirement."
        with patch.object(transferia.replay, "catalog", return_value=cases):
            with self.assertRaisesRegex(ValueError, "P01 and E02"):
                catalog.tasks()

    def test_module_export_deduplicates_and_keeps_only_manifests(self):
        cases = {
            name: dict(id=name, base="base", head="revision") for name in ("P01", "P03")
        }
        inputs = {
            "go.mod": b"module demo\nreplace local => ./vendor_patched/one\n",
            "go.sum": b"main", "vendor_patched/one/go.mod": b"module local",
            "vendor_patched/one/go.sum": b"local",
        }

        def git(repo, command, argument):
            self.assertEqual(command, "show")
            return inputs[argument.split(":", 1)[1]]

        with tempfile.TemporaryDirectory() as work, patch.object(transferia, "verify_history"), \
                patch.object(transferia, "repository", return_value=Path(work)), \
                patch.object(transferia.replay, "catalog", return_value=cases), \
                patch.object(transferia.replay, "git", side_effect=git):
            root = Path(work) / "modules"
            folders = transferia.modules(root)
            self.assertEqual(folders, [root / "P01"])
            self.assertEqual(checks.files(folders[0]), inputs)
            with self.assertRaisesRegex(ValueError, "empty"):
                transferia.modules(root)


class ProjectTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "author"
        self.reference = self.root / "oracle"
        self.output = self.root / "evaluation"
        self.task = next(task for task in catalog.tasks() if task["id"] == "quota-calendar")

    def test_first_stage_is_public_and_later_stages_keep_the_worktree(self):
        first = catalog.prepare(self.task, 1, self.project)
        self.assertEqual(set(first), {"profile", "prompt"})
        self.assertEqual(set(checks.files(self.project)), {"solution.py", "test_public.py"})
        self.assertNotIn("reschedule", str(first))
        self.assertNotIn("expect_error", str(first))
        (self.project / "solution.py").write_text("# participant")
        (self.project / "test_stage_01.py").write_text("# participant tests")
        before = checks.files(self.project)
        second = catalog.prepare(self.task, 2, self.project)
        self.assertEqual(checks.files(self.project), before)
        self.assertIn("reschedule", second["prompt"])
        self.assertIn("Calendar(capacity)", second["profile"]["public_interface"])
        self.assertEqual(second["profile"]["required_tests"], [
            "test_stage_01.StageTests.test_stage_01", "test_stage_02.StageTests.test_stage_02",
        ])
        project.validate_profile({**second["profile"], "transport": "mcp"})
        for bad in (0, 3, True):
            with self.assertRaises(ValueError):
                catalog.prepare(self.task, bad, self.project)
        with self.assertRaises(ValueError):
            catalog.prepare(self.task, 1, self.project)
        self.assertEqual(checks.files(self.project), before)

    def test_reference_and_submission_share_the_external_case_ids(self):
        calls = []

        def run(image, files, command):
            calls.append((sorted(files), command))
            stdout = b'CHECK={"pass":true}\n' * 8
            return subprocess.CompletedProcess(command, 0, stdout, b"")

        with patch.object(catalog, "image", return_value="sha256:" + "1" * 64), \
                patch.object(checks, "run", side_effect=run), \
                patch.object(checks, "python_tests", return_value=True) as own:
            catalog.prepare(self.task, 1, self.project)
            catalog.prepare(self.task, 2, self.project)
            with self.assertRaises(catalog.Blocked):
                catalog.grade(self.task, 2, self.project, self.output)
            reference = catalog.reference(self.task, 2, self.reference, self.output)
            self.assertTrue(reference["passed"])
            self.assertFalse(reference["own"])
            self.assertEqual(len(reference["cases"]), 8)
            self.assertEqual(catalog.reference(self.task, 2, self.reference, self.output), reference)
            self.assertEqual(len(calls), 1)
            cached = (self.output / "reference.json").read_bytes()
            self.assertNotIn(b"Calendar", cached)
            self.assertNotIn(b"expect_error", cached)

            (self.project / "solution.py").write_text("# candidate")
            result = catalog.grade(self.task, 2, self.project, self.output)
            self.assertTrue(result["passed"])
            self.assertFalse(result["own"])
            (self.project / "test_stage_01.py").write_text("# first tests")
            (self.project / "test_stage_02.py").write_text("# second tests")
            result = catalog.grade(self.task, 2, self.project, self.output)
            self.assertTrue(result["passed"] and result["own"])
            self.assertEqual(result["cases"], reference["cases"])
            own.assert_called_once()
            self.assertEqual([files for files, _ in calls], [["solution.py"]] * 3)
            self.assertEqual((self.output / "reference.json").read_bytes(), cached)

            (self.project / "test_public.py").write_text("changed")
            rejected = catalog.grade(self.task, 2, self.project, self.output)
            self.assertFalse(rejected["passed"] or rejected["own"])
            self.assertEqual(rejected["cases"], dict.fromkeys(reference["cases"], False))
            self.assertEqual(len(calls), 3)

            receipt = json.loads(cached)
            receipt["result"]["cases"].pop("02.04")
            (self.output / "reference.json").write_text(json.dumps(receipt))
            with self.assertRaises(catalog.Blocked):
                catalog.grade(self.task, 2, self.project, self.output)

    def test_report_explains_rejected_submissions_with_and_without_lost_tests(self):
        task = self.task
        plan = dict(tasks=[{**task, "stages": 1}], arms={
            "timmy": dict(name="Timmy", sha256="a"), "rival": dict(name="Rival", sha256="b"),
        })
        stage = catalog.prepare(task, 1, self.project)
        before = checks.files(self.project)
        design = {"score": 3, "reason": "call", "evidence": "solution.py"}
        complete = subprocess.CompletedProcess([], 0, b'CHECK={"pass":true}\n' * 4, b"")
        reference_dir = self.output / "references" / task["id"] / "1"

        def evaluate(arm, folder, after):
            receipt = dict(result={"status": "SUBMITTED"}, usage={}, phases=[])
            candidate = dict(receipt=receipt, snapshot=records.snapshot(self.output, after))
            return workflow._evaluate(self.output, task, arm, 1, self.output / folder, None, None,
                                      {"request": stage}, candidate, before, after)

        with patch.object(catalog, "image", return_value="offline"), \
                patch.object(checks, "run", return_value=complete), \
                patch.object(checks, "python_tests", return_value=True), \
                patch.object(workflow, "_judge", return_value={"design": design, "usage": {}}):
            reference = catalog.reference(task, 1, self.reference, reference_dir)
            rival = evaluate("rival", "rival", {**before, "solution.py": b"# valid",
                                                "test_stage_01.py": b"# own test"})
            for name, content, reason, lost in (
                ("solution.py", b"", "Empty or missing solution.py", False),
                ("test_public.py", b"# changed", "Protected starter files changed: test_public.py", True),
            ):
                with self.subTest(name=name):
                    rejected = evaluate("timmy", name, {**before, name: content})
                    summary = report.build(self.output, plan, [rejected, rival], {})
                    markdown = (self.output / "report.md").read_text()
                    line = next(line for line in markdown.splitlines() if line.startswith("| Timmy | 1 |"))
                    self.assertIn("Сдача отклонена · " + reason.replace("_", r"\_"), line)
                    self.assertIn("| неизвестно | Не зачтены | Получен |", line)
                    self.assertIn("| 3 |", line)
                    self.assertNotIn("собственные тесты упали", markdown)
                    self.assertNotIn("Повторите проверку", markdown)
                    for case in reference["cases"]:
                        self.assertNotIn(case, markdown)
                    self.assertEqual("Восстановите изменённые или удалённые файлы" in markdown, lost)
                    self.assertEqual("изменены или удалены файлы" in line, lost)
                    grade = rejected["grade"]
                    self.assertEqual(grade["details"]["invalid_candidate"], reason)
                    self.assertFalse(grade["passed"] or grade["own"])
                    self.assertEqual(grade["cases"], dict.fromkeys(reference["cases"], False))
                    self.assertEqual(summary["ranking"], [["rival"], ["timmy"]])

    def test_interrupted_checker_is_retryable_and_cannot_grade_the_candidate(self):
        catalog.prepare(self.task, 1, self.project)
        with patch.object(catalog, "image", return_value="sha256:" + "a" * 64), \
                patch.object(checks, "run", side_effect=catalog.Blocked("Docker unavailable")):
            with self.assertRaises(catalog.Blocked):
                catalog.reference(self.task, 1, self.reference, self.output)
            self.assertFalse((self.output / "reference.json").exists())
            self.assertFalse(self.reference.exists())
            with self.assertRaises(catalog.Blocked):
                catalog.grade(self.task, 1, self.project, self.output)
            with self.assertRaises(ValueError):
                catalog.reference(self.task, 1, self.project, self.project / "evaluation")
        complete = subprocess.CompletedProcess([], 0, b'CHECK={"pass":true}\n' * 4, b"")
        with patch.object(catalog, "image", return_value="sha256:" + "a" * 64), \
                patch.object(checks, "run", return_value=complete):
            self.assertTrue(catalog.reference(self.task, 1, self.reference, self.output)["passed"])

    def test_only_incomplete_references_can_be_rechecked_with_the_same_inputs(self):
        incomplete = dict(cases={"case": False}, own=False, details={"skipped": ["case"]})
        complete = dict(cases={"case": True}, own=False, details={})
        with patch.object(catalog, "image", return_value="sha256:" + "a" * 64), \
                patch.object(catalog.diagnostic, "accept", side_effect=[incomplete, complete]) as accept:
            args = (self.task, 1, self.reference, self.output)
            self.assertFalse(catalog.reference(*args)["passed"])
            self.assertFalse(catalog.reference(*args)["passed"])
            args = (self.task, 1, self.root / "fresh-oracle", self.output)
            self.assertTrue(catalog.reference(*args, retry=True)["passed"])
            self.assertTrue(catalog.reference(*args, retry=True)["passed"])
            self.assertEqual(accept.call_count, 2)
            with patch.object(catalog, "image", return_value="sha256:" + "b" * 64):
                with self.assertRaises(catalog.Blocked):
                    catalog.reference(*args, retry=True)

    def test_linked_inputs_are_not_read(self):
        catalog.prepare(self.task, 1, self.project)
        (self.root / "outside").write_text("private")
        (self.project / "linked.py").symlink_to(self.root / "outside")
        with self.assertRaises(checks.InvalidCandidate):
            checks.files(self.project)
        (self.project / "linked.py").unlink()
        (self.project / "nested/.git").mkdir(parents=True)
        with self.assertRaises(checks.InvalidCandidate):
            checks.files(self.project)


class EvidenceTest(unittest.TestCase):
    def test_l01_slot_probe_runs_in_the_private_database(self):
        from benchmark.full import postgres

        task = {"id": "L01"}
        entry = "pkg/errors"
        spec = {"entry": entry, "module": "demo"}
        solution = {f"{entry}/diagnostic_adapter.go": b"adapter"}
        report = {"cases": {"TestContractMissingSlot": True}, "skipped": [], "passed": True}
        with patch.object(transferia, "_submission", return_value=solution), \
                patch.object(postgres, "go_tests", return_value=report) as run:
            result = transferia.accept(task, 16, spec, {}, "go", reference=True, postgres_image="pinned")
        self.assertEqual(run.call_args.kwargs["postgres_image"], "pinned")
        probe = run.call_args.args[1][f"{entry}/independent_contract_test.go"]
        self.assertIn(b"postgres.NewSourceWrapper(", probe)
        self.assertIn(b"postgres.replication_slot_not_exist_no_tm_aux", probe)
        self.assertEqual(result["cases"], {f"{entry}:TestContractMissingSlot": True})

    def test_only_the_upstream_unconditional_skip_is_inactive(self):
        source = """func TestDisabled(t *testing.T) {
    t.Skip()
}
func TestConditional(t *testing.T) {
    if testing.Short() {
        t.Skip()
    }
}
func TestPassing(t *testing.T) {
    check(t)
}
"""
        disabled = transferia.go_suite.disabled_tests(source)
        report = {"cases": {"TestDisabled": False, "TestConditional": False, "TestPassing": True},
                  "skipped": ["TestDisabled", "TestConditional"]}
        details = {"skipped": []}
        cases = {}
        transferia._record_tests("pkg", report, disabled, cases, details)
        self.assertEqual(cases, {"pkg:TestConditional": False, "pkg:TestPassing": True})
        self.assertEqual(details["inactive"], {"pkg:TestDisabled": "disabled by the published suite"})
        self.assertEqual(details["skipped"], ["pkg:TestConditional"])
        failed = {"cases": dict.fromkeys(report["cases"], False), "skipped": []}
        failure_details = {"skipped": []}
        failures = {}
        transferia._record_tests("pkg", failed, disabled, failures, failure_details)
        self.assertEqual(failures.keys(), cases.keys())
        self.assertEqual(failure_details["inactive"], details["inactive"])

    def test_isolated_kubernetes_input_keeps_the_original_test(self):
        task = next(item for item in catalog.tasks() if item["id"] == "P16")
        entry = "pkg/container"
        path = f"{entry}/independent_contract_test.go"
        source = b"package container\nfunc TestIntegration_RunPod(t *testing.T) {}"
        project = {"go.mod": b"module demo", f"{entry}/pod.go": b"package container",
                   f"{entry}/public_test.go": b"public test"}
        submission = {**project, f"{entry}/pod.go": b"new implementation",
                      f"{entry}/diagnostic_test.go": b"participant tests",
                      f"{entry}/diagnostic_adapter.go": b"adapter"}
        with patch.object(transferia, "starter", return_value=project), \
                patch.object(transferia, "public", return_value={"entry": entry, "module": "demo"}), \
                patch.object(transferia.transferia_contracts, "contract", return_value=("calls", "adapter", source.decode())):
            exported = transferia.integration_inputs(task, submission)
            self.assertEqual(exported["case"], "pkg/container:TestIntegration_RunPod")
            self.assertEqual(exported["files"][path], source)
            self.assertNotIn(f"{entry}/diagnostic_test.go", exported["files"])
            self.assertNotIn("-short", exported["command"])
            self.assertEqual(exported["command"][-3:], ["-run", "^(TestIntegration_RunPod)$", "./pkg/container"])
            self.assertEqual(exported["env"]["TEST_KUBERNETES_INTEGRATION"], "1")
            self.assertNotIn("KUBECONFIG", exported["env"])
            submission["go.mod"] = b"another module"
            with self.assertRaises(checks.InvalidCandidate):
                transferia.integration_inputs(task, submission)

    def test_project_subtests_are_counted_once_and_require_every_outcome(self):
        test = "test_stage_01.StageTests.test_stage_01"
        files = {"test_stage_01.py": b"public test"}
        for outcome in ("pass", "fail", "skip", "error"):
            with self.subTest(outcome=outcome):
                report = dict(passed=[], failed=[], skipped=[], errored=[], errors=0, skips=0,
                              count=1, started=[test], subtests={test: ["pass", outcome]})
                report[{"pass": "passed", "fail": "failed", "skip": "skipped", "error": "errored"}[outcome]].append(test)
                report["errors"] = len(report["errored"])
                report["skips"] = len(report["skipped"])
                events = [{"start": test}, {"subpass": test}, {"sub" + outcome: test}]
                if outcome in ("fail", "error"):
                    events.append({outcome: test})
                raw = b"\n".join(json.dumps(row).encode() for row in [*events, report])
                process = subprocess.CompletedProcess([], int(outcome in ("fail", "error")), raw, b"")
                with patch.object(checks, "run", return_value=process) as run:
                    self.assertEqual(checks.python_tests("image", files, [test]), outcome == "pass")
                    run.assert_called_once_with("image", files, [
                        "python3", "-I", "-B", "-c", checks.python_cli._TESTS, "--project",
                    ])

    def test_nginx_probe_uses_the_package_api_even_if_the_source_file_moves(self):
        task = next(item for item in catalog.tasks() if item["id"] == "E01")
        _, step = transferia._step(task, 4)
        package = step["package"]
        spec = {"entry": package, "module": "demo"}
        for path in ("nginx_format.go", "reorganized.go"):
            files = {f"{package}/{path}": b"package reader"}
            suite, required = transferia._contract_tests(task, 4, spec, files)
            probe = suite[f"{package}/independent_contract_test.go"]
            self.assertIn(b'source "github.com/transferia/transferia/pkg/providers/s3"', probe)
            self.assertIn(b"reader.New(", probe)
            self.assertIn("TestContractLineBoundaries", required)
            self.assertNotIn(b"compileFormat(", probe)

    def test_go_build_failure_is_distinct_from_a_behavioral_failure(self):
        events = [
            dict(Action="build-output", ImportPath="module", Output="missing declaration"),
            dict(Action="build-fail", ImportPath="module"),
            dict(Action="start", Package="module"),
            dict(Action="fail", Package="module", FailedBuild="module"),
        ]
        process = subprocess.CompletedProcess([], 1, b"\n".join(json.dumps(row).encode() for row in events), b"")
        report = checks._go_result(process, {"TestAPI"})
        cases, details = {}, {"skipped": []}
        transferia._record_tests("pkg", report, set(), cases, details)
        self.assertEqual(details["build_failures"], ["pkg"])
        self.assertFalse(report["passed"])
        self.assertFalse(report["observed"])

    def test_setup_failure_is_not_a_behavioral_verdict(self):
        events = [
            dict(Action="start", Package="module"),
            dict(Action="output", Package="module", Output="FAIL\tmodule [setup failed]\n"),
            dict(Action="fail", Package="module"),
        ]
        process = subprocess.CompletedProcess([], 1, b"\n".join(json.dumps(row).encode() for row in events), b"")
        report = checks._go_result(process, {"TestAPI"})
        self.assertTrue(report["build_failed"])
        self.assertFalse(report["passed"])

    def test_go_package_failure_after_passing_tests_prevents_credit(self):
        events = [
            dict(Action="start", Package="module"),
            dict(Action="run", Package="module", Test="TestAPI"),
            dict(Action="pass", Package="module", Test="TestAPI"),
            dict(Action="fail", Package="module"),
        ]
        process = subprocess.CompletedProcess([], 1, b"\n".join(json.dumps(row).encode() for row in events), b"")
        report = checks._go_result(process, {"TestAPI"})
        self.assertFalse(report["passed"])
        cases, details = {}, {"skipped": []}
        transferia._record_tests("pkg", report, set(), cases, details)
        adapter = Mock()
        adapter.accept.return_value = dict(cases=cases, own=True, details=details)
        with patch.object(checks, "files", return_value={}):
            grade = catalog._accept(adapter, {"id": "sample"}, 1, {}, None, {})
        self.assertEqual(grade["cases"], {"pkg:TestAPI": True})
        self.assertFalse(grade["passed"])
        self.assertEqual(grade["details"]["failed_packages"], ["pkg"])
        self.assertNotIn("build_failures", grade["details"])

    def test_excessive_output_is_a_candidate_failure_not_a_stand_retry(self):
        with patch.object(checks.subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 15)), \
                self.assertRaises(checks.InvalidCandidate):
            checks._execute("sample", [sys.executable, "-I", "-B", "-c", "print('x' * 4096)"],
                            subprocess.DEVNULL, 30, output_limit=1024)

    def test_postgres_fallback_uses_public_sink_and_pinned_database(self):
        from benchmark.full import postgres

        task = next(item for item in catalog.tasks() if item["id"] == "P12")
        with patch.dict(os.environ, {"TIMMY_FULL_POSTGRES_IMAGE": "postgres"}), \
                patch.object(catalog, "image", return_value="go"), \
                patch.object(checks, "image_id", return_value="pinned"):
            images, _, _ = catalog._inputs(task, 1, Path("project"), Path("reference"))
        package = "pkg/providers/postgres"
        test = "TestContractStatementBudget"
        report = {"cases": {test: True}, "skipped": [], "passed": True}
        spec = {"entry": package, "module": "demo"}
        solution = {f"{package}/diagnostic_adapter.go": b"adapter"}
        with patch.object(transferia, "_submission", return_value=solution), \
                patch.object(postgres, "go_tests", return_value=report) as run:
            result = transferia.accept(task, 1, spec, {}, "go", reference=True,
                                       postgres_image=images["postgres_image"])
        self.assertEqual(run.call_args.kwargs["postgres_image"], "pinned")
        probe = run.call_args.args[1][f"{package}/independent_contract_test.go"]
        self.assertIn(b"package postgres_test", probe)
        self.assertIn(b"sink.Push(", probe)
        self.assertEqual(result["cases"], {f"{package}:{test}": True})

    def test_go_incomplete_and_skipped_runs_are_not_passes(self):
        def event(action, name=None):
            row = dict(Action=action, Package="module")
            if name:
                row["Test"] = name
            return json.dumps(row).encode() + b"\n"

        start = event("start") + event("run", "TestAPI")
        process = subprocess.CompletedProcess([], 0, start, b"")
        with self.assertRaises(catalog.Blocked):
            checks._go_result(process, {"TestAPI"})
        process.stdout = start + event("skip", "TestAPI") + event("pass")
        result = checks._go_result(process, {"TestAPI"})
        self.assertFalse(result["passed"])
        self.assertEqual(result["skipped"], ["TestAPI"])
        process.stdout = start + event("pass", "TestAPI") + event("pass")
        self.assertTrue(checks._go_result(process, {"TestAPI"})["passed"])


if __name__ == "__main__":
    unittest.main()
