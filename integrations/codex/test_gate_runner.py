"""G01–G06. Set TIMMY_GATE_GO_IMAGE to run against a prepared local image."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gate import go_cli, runner

FIXTURE = Path(__file__).with_name("fixtures") / "report"
IMAGE = os.environ.get("TIMMY_GATE_GO_IMAGE")
PROFILE = {
    "language": "go",
    "entry": ".",
    "image": IMAGE,
    "required_tests": ["example.org/report:TestDefaultJSON", "example.org/report:TestInvalidFormat"],
}
CASES = [
    {"case": "default", "args": ["export", "--id", "7"],
     "expect": {"exit": 0, "stdout": {"op": "json", "value": {"id": 7}}}},
    {"case": "yaml", "args": ["export", "--id", "9", "--format", "yaml"],
     "expect": {"exit": 0, "stdout": {"op": "yaml", "value": {"id": 9}}}},
    {"case": "invalid", "args": ["export", "--id", "9", "--format", "csv"],
     "expect": {"exit": 2, "stdout": {"op": "empty"}}},
]


def _go_jsonl(events):
    rows = []
    for action, package, *test in events:
        event = {"Action": action, "Package": package}
        if test:
            event["Test"], = test
        rows.append(json.dumps(event).encode())
    return b"\n".join(rows)


class RunnerTests(unittest.TestCase):
    def test_exact_client_mismatch_locates_first_byte_without_echoing_output(self):
        case = {"case": "delivery", "adapter": "project", "args": ["client"],
                "expect": {"exit": 0, "stdout": {"op": "exact", "value": "да\ntrue true\n"}}}
        for raw, exit_code, location in (
            ("да\ntrue false\nprivate".encode(), 0, {"line": 2, "byte": 6}),
            ("да\ntrue".encode(), 0, {"line": 2, "byte": 5}),
            ("да\ntrue true\nprivate".encode(), 0, {"line": 3, "byte": 1}),
            ("да\ntrue true\n".encode(), 0, None),
            (b"private", 1, None),
        ):
            with self.subTest(raw=raw, exit_code=exit_code):
                output = SimpleNamespace(returncode=exit_code, stdout=raw, stderr=b"")
                sandbox = SimpleNamespace(execute=lambda *args, **kwargs: output)
                with patch.object(go_cli, "prepare_client", return_value=None):
                    result = runner._case(go_cli, sandbox, ".", case)
                self.assertEqual(result["evidence"].get("stdout_mismatch"), location)
                self.assertNotIn("private", str(result))
                self.assertEqual(result["status"], "PASS" if not location and not exit_code else "FAIL")

    def test_json_diagnostic_reports_the_first_difference_without_exposing_values(self):
        expected = {"items": [["one", 7], ["two", True]]}
        case = dict(case="list", adapter="project", args=["client"],
                    expect={"exit": 0, "stdout": {"op": "json", "value": expected}})
        for raw, path in (
            (b'{"items":[["one",7],["private",true]]}', ["items", 1, 0]),
            (b'{"items":[["one",7],["two",1]]}', ["items", 1, 1]),
            (b'{"items":[["one",7]]}', ["items", 1]),
            (b'{"items":[["one",7],["two",true]],"private":1}', []),
            (b'{"items":1,"items":2}', None),
            (b'{"items":[["one",7],["two",true]]}', None),
        ):
            with self.subTest(raw=raw):
                result = SimpleNamespace(returncode=0, stdout=raw, stderr=b"")
                sandbox = SimpleNamespace(execute=lambda *args, **kwargs: result)
                with patch.object(go_cli, "prepare_client", return_value=None):
                    outcome = runner._case(go_cli, sandbox, ".", case)
                self.assertEqual(outcome["evidence"].get("json_mismatch_path"), path)
                self.assertNotIn("private", str(outcome))
                self.assertEqual(outcome["status"], "PASS" if raw == b'{"items":[["one",7],["two",true]]}' else "FAIL")

    def test_json_client_reports_extra_stdout_without_accepting_the_last_line(self):
        case = dict(case="delivery", adapter="project", args=["client"],
                    expect={"exit": 0, "stdout": {"op": "json", "value": [True, 7]}})
        for raw, code, prefix in (
            (b"INFO private\nDEBUG private\n[true,7]\n", 0, 2),
            (b"INFO private\n[true,8]\n", 0, None),
            (b"INFO private\n[true,7]\n", 1, None),
            (b"[\n  true,\n  7\n]\n", 0, None),
        ):
            with self.subTest(raw=raw, code=code):
                result = SimpleNamespace(returncode=code, stdout=raw, stderr=b"")
                sandbox = SimpleNamespace(execute=lambda *args, **kwargs: result)
                with patch.object(go_cli, "prepare_client", return_value=None):
                    outcome = runner._case(go_cli, sandbox, ".", case)
                self.assertEqual(outcome["status"], "PASS" if raw.startswith(b"[") else "FAIL")
                self.assertEqual(outcome["evidence"].get("extra_stdout_lines"), prefix)
                self.assertNotIn("private", str(outcome))

    def test_complete_project_run_identifies_only_the_reader_package(self):
        entry = "pkg/providers/s3/reader"
        package = f"github.com/transferia/transferia/{entry}"
        events = [("start", package), ("run", package, "TestStage01"),
                  ("pass", package, "TestStage01"), ("pass", package)]
        tests = SimpleNamespace(returncode=0, stdout=_go_jsonl(events), stderr=b"")
        packages = SimpleNamespace(returncode=0, stdout=f"{package}\t/project/{entry}\n".encode())
        with patch.object(runner._Sandbox, "execute", side_effect=[tests, packages]):
            result = runner._tests(go_cli, object.__new__(runner._Sandbox), [f"{package}:TestStage01"], entry=entry)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["evidence"]["observed_dirs"], [entry])

    def test_capture_preserves_bounded_output_after_interruption(self):
        import sys

        for reason, source in (
            ("timeout", "import time; time.sleep(10)"),
            ("output limit", "print('x' * 4096)"),
        ):
            with self.subTest(reason=reason), patch.object(runner, "_TIMEOUT_SECONDS", 1), \
                    patch.object(runner, "_MAX_OUTPUT", 1024):
                program = "print('first', flush=True)\n" + source
                with self.assertRaisesRegex(runner.Blocked, reason) as caught:
                    runner._capture([sys.executable, "-I", "-B", "-c", program])
                self.assertTrue(caught.exception.stdout.startswith(b"first\n"))
                self.assertLessEqual(len(caught.exception.stdout), 1024)
                sandbox = object.__new__(runner._Sandbox)
                with patch.object(sandbox, "execute", side_effect=caught.exception):
                    reports = [runner._build(go_cli, sandbox, "."), runner._tests(go_cli, sandbox, [])]
                for result in reports:
                    self.assertEqual(result["status"], "BLOCKED")
                    self.assertEqual(result["evidence"].get("output_limit_exceeded", False), reason == "output limit")

    def test_interrupted_test_reports_keep_observations_without_credit(self):
        from gate import python_cli

        go_pass = (("start", "report"), ("run", "report", "TestOK"), ("pass", "report", "TestOK"))
        go_fail = (*go_pass, ("run", "report", "TestFail"), ("fail", "report", "TestFail"), ("fail", "report"))
        py_name = "test_report.Example.test_ok"
        py_rows = (
            {"start": py_name},
            {"passed": [py_name], "failed": [], "started": [py_name], "errors": 0, "skips": 0, "count": 1},
        )
        for adapter, raw, observed, failures in (
            (go_cli, _go_jsonl((*go_pass, ("pass", "report"))), ["report:TestOK"], []),
            (go_cli, _go_jsonl(go_fail), ["report:TestFail", "report:TestOK"], ["report:TestFail"]),
            (python_cli, "\n".join(map(json.dumps, py_rows)).encode(), [py_name], []),
        ):
            with self.subTest(adapter=adapter.__name__, failures=failures):
                required = failures or observed
                self.assertEqual(adapter.test_report(raw, required)[0], "FAIL" if failures else "PASS")
                blocked = runner.Blocked("process interrupted", stdout=raw, output_limit_exceeded=True)
                packages = SimpleNamespace(returncode=0, stdout=b"report\t/project\n")
                with patch.object(runner._Sandbox, "execute", side_effect=[blocked, packages]):
                    result = runner._tests(adapter, object.__new__(runner._Sandbox), required)
                self.assertEqual(result["status"], "BLOCKED")
                evidence = result["evidence"]
                self.assertEqual(evidence["observed_tests"], observed)
                self.assertEqual(evidence["failures"], failures)
                self.assertEqual(evidence["errors"], [])
                self.assertEqual(evidence["skipped"], [])
                self.assertEqual(evidence["reason"], "process interrupted")
                self.assertTrue(evidence["output_limit_exceeded"])
                self.assertTrue(evidence["incomplete_test_run"])
                if adapter is go_cli:
                    self.assertEqual(evidence["observed_dirs"], ["."])
                credit = {"passed", "discovered", "count", "failed", "failure_count", "unrelated_failures",
                          "required", "missing_declarations", "declaration_keys"}
                self.assertFalse(credit & evidence.keys())

    def test_parallel_failure_is_preserved_when_the_other_process_cannot_start(self):
        from gate.contracts import observation
        from gate.store import Store

        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "private")
            run = store.create("session", FIXTURE, "baseline")
            profile = {**PROFILE, "image": "sha256:" + "a" * 64}
            for failed, blocked in (("build", "tests"), ("tests", "build")):
                with self.subTest(failed=failed), patch("gate.runner._Sandbox"), \
                        patch.object(go_cli, failed, return_value=observation(failed, "FAIL", {"reason": "defect"})), \
                        patch.object(go_cli, blocked, side_effect=OSError("cannot launch")):
                    results = runner.run(FIXTURE, profile, [])
                    self.assertEqual({row["id"]: row["status"] for row in results},
                                     {failed: "FAIL", blocked: "BLOCKED"})
                    state = store.read(run)
                    attempt = store.begin(run, state["revision"], failed)
                    mixed = {"status": "BLOCKED", "results": results}
                    state = store.finish(run, attempt["revision"], attempt["attempt"], failed, mixed)
                    retry = store.begin(run, state["revision"], failed)
                    state = store.finish(run, retry["revision"], retry["attempt"], failed, {"status": "PASS"})
                    self.assertEqual(state["result"]["status"], "BLOCKED")
                    self.assertEqual(state["result"]["prior_failure"], mixed)

    def test_second_launch_error_keeps_first_defect(self):
        with patch("gate.runner._Sandbox"), patch("gate.runner._build", return_value={"id": "build", "status": "PASS"}), \
                patch("gate.runner._tests", return_value={"id": "tests", "status": "PASS"}), \
                patch("gate.runner._case", side_effect=[{"id": CASES[0]["case"], "status": "FAIL"}, OSError()]):
            result = runner.run(Path(__file__).parent / "fixtures" / "report", {
                **PROFILE, "image": "sha256:" + "a" * 64}, CASES[:2])
        self.assertEqual(result[-2]["candidate_status"], "FAIL")
        self.assertEqual(result[-1]["id"], CASES[1]["case"])
        self.assertEqual(result[-1]["status"], "BLOCKED")

    def test_cleanup_failure_keeps_observed_defect(self):
        with patch("gate.runner._Sandbox"), patch("gate.runner._build", return_value={"id": "build", "status": "PASS"}), \
                patch("gate.runner._tests", return_value={"id": "tests", "status": "PASS"}), \
                patch("gate.runner._case", return_value={"id": CASES[0]["case"], "status": "FAIL", "evidence": "wrong output"}), \
                patch("gate.runner.ExitStack.__exit__", side_effect=runner.Blocked("cleanup failed")):
            result = runner.run(Path(__file__).parent / "fixtures" / "report", {
                **PROFILE, "image": "sha256:" + "a" * 64}, CASES[:1])
        self.assertEqual(result[-1]["candidate_status"], "FAIL")
        self.assertEqual(result[-1]["cleanup_error"], "cleanup failed")
        self.assertEqual(result[-1]["status"], "BLOCKED")

    def test_go_failed_test_reports_only_its_source_locations(self):
        events = [
            {"Action": "start", "Package": "report"},
            {"Action": "run", "Package": "report", "Test": "TestTotal"},
            {"Action": "output", "Package": "report", "Test": "TestTotal",
             "Output": "    totals_test.go:27: expected 42, got private result\n"},
            {"Action": "output", "Package": "report", "Test": "TestTotal",
             "Output": "    /other/private_test.go:9: secret\n"},
            {"Action": "fail", "Package": "report", "Test": "TestTotal"},
            {"Action": "run", "Package": "report", "Test": "TestOther"},
            {"Action": "output", "Package": "report", "Test": "TestOther", "Output": "    other_test.go:2: ok\n"},
            {"Action": "pass", "Package": "report", "Test": "TestOther"},
            {"Action": "fail", "Package": "report"},
        ]
        raw = b"\n".join(json.dumps(event).encode() for event in events)
        status, evidence = go_cli.test_report(raw, ["report:TestTotal"])
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["failure_locations"], {"report:TestTotal": ["totals_test.go:27"]})
        self.assertNotIn("private", str(evidence))
        self.assertNotIn("secret", str(evidence))

        # A later test crashes without emitting a terminal event.
        events.insert(-1, {"Action": "run", "Package": "report", "Test": "TestCrash"})
        raw = b"\n".join(json.dumps(event).encode() for event in events)
        output = SimpleNamespace(returncode=1, stdout=raw, stderr=b"")
        result = go_cli.tests(SimpleNamespace(execute=lambda command: output), ["report:TestTotal"])
        self.assertEqual(result["status"], "FAIL")
        proof = result["evidence"]
        self.assertTrue(proof["incomplete_test_run"])
        self.assertEqual(proof["failure_locations"], {"report:TestTotal": ["totals_test.go:27"]})
        self.assertNotIn("discovered", proof)
        self.assertNotIn("private", str(proof))

    def test_incomplete_go_reports_cannot_pass(self):
        start = ("start", "report")
        run = ("run", "report", "TestExport")
        passed = ("pass", "report", "TestExport")
        end = ("pass", "report")
        complete = _go_jsonl((start, run, passed, end))
        required = ["report:TestExport"]
        for raw in (
            _go_jsonl((start, end)),
            _go_jsonl((start, run, end)),
            _go_jsonl((start, run, ("skip", "report", "TestExport"), end)),
            _go_jsonl((start, run, passed)),
            _go_jsonl((start, passed, end)),
            complete + b"\nPASS",
        ):
            with self.subTest(raw=raw):
                self.assertNotEqual(go_cli.test_report(raw, required)[0], "PASS")
        self.assertEqual(go_cli.test_report(complete, required)[0], "PASS")

        for name in ("TestExport", "other:TestExport"):
            with self.subTest(name=name):
                self.assertEqual(go_cli.test_report(complete, [name])[0], "BLOCKED")

    def test_invalid_go_package_cycles_cannot_pass(self):
        start = ("start", "report")
        run = ("run", "report", "TestExport")
        passed = ("pass", "report", "TestExport")
        end = ("pass", "report")
        complete = (start, run, passed, end)
        empty = (("start", "empty"), ("skip", "empty"))
        for case, events in (
            ("skip after passed test", (start, run, passed, ("skip", "report"))),
            ("skip without closing test", (start, run, ("skip", "report"))),
            ("restart with different test", (*complete, start, ("run", "report", "TestOther"),
                                             ("pass", "report", "TestOther"), end)),
            ("restart with no tests", (*complete, start, end)),
            ("restart of empty package", (*complete, *empty, *empty)),
            ("restart with running test", (start, run, end, start, passed, end)),
            ("pass without closing test", (*complete, ("start", "other"), ("run", "other", "TestExtra"),
                                           ("pass", "other"))),
            ("fail without failed test", (start, run, passed, ("fail", "report"))),
            ("pass with failed test", (start, run, ("fail", "report", "TestExport"), end)),
            ("duplicate start", (start, *complete)),
            ("duplicate terminal", (*complete, end)),
            ("only empty package", empty),
        ):
            with self.subTest(case=case):
                self.assert_incomplete_go_report(events)

    def test_invalid_go_report_names_cannot_pass(self):
        complete = (("start", "report"), ("run", "report", "TestExport"),
                    ("pass", "report", "TestExport"), ("pass", "report"))
        for name in ("", 0, False, None, [], {}, 1):
            with self.subTest(package=name):
                self.assert_incomplete_go_report((*complete, ("start", name), ("skip", name)))
            with self.subTest(test=name):
                self.assert_incomplete_go_report((*complete, ("start", "other", name), ("skip", "other")))

    def assert_incomplete_go_report(self, events):
        raw = _go_jsonl(events)
        status, evidence = go_cli.test_report(raw, [])
        output = SimpleNamespace(returncode=0, stdout=raw, stderr=b"")
        result = go_cli.tests(SimpleNamespace(execute=lambda command: output), [])
        for source, actual, proof in (("parser", status, evidence), ("command", result["status"], result["evidence"])):
            with self.subTest(source=source):
                self.assertEqual(actual, "BLOCKED")
                self.assertTrue(proof["incomplete_test_run"])

    def test_invalid_go_report_keeps_observations_without_proving_regression(self):
        broken = (("start", "broken"), ("run", "broken", "TestOther"), ("pass", "broken"),
                  ("start", "broken"), ("pass", "broken", "TestOther"), ("pass", "broken"))
        failed = (("start", "report"), ("run", "report", "TestExport"),
                  ("fail", "report", "TestExport"), ("fail", "report"))
        skipped = (("start", "skipped"), ("run", "skipped", "TestSkip"),
                   ("skip", "skipped", "TestSkip"), ("pass", "skipped"))
        required = ["report:TestExport"]
        for tail in ((), skipped):
            with self.subTest(with_skip=bool(tail)):
                raw = _go_jsonl((*broken, *failed, *tail))
                status, evidence = go_cli.test_report(raw, required)
                self.assertEqual(status, "BLOCKED")
                output = SimpleNamespace(returncode=1, stdout=raw, stderr=b"")
                sandbox = SimpleNamespace(execute=lambda command: output, project=FIXTURE)
                replay = go_cli.tests(sandbox, required, entry=".", replay=True)
                self.assertEqual(replay["status"], "FAIL")
                skipped_names = ["skipped:TestSkip"] if tail else []
                for proof in (evidence, replay["evidence"]):
                    self.assertTrue(proof["incomplete_test_run"])
                    self.assertEqual(proof["observed_tests"], ["broken:TestOther", "report:TestExport", *skipped_names])
                    self.assertEqual(proof["failures"], ["report:TestExport"])
                    self.assertEqual(proof["skipped"], skipped_names)
                    self.assertNotIn("failed", proof)
                    self.assertNotIn("unrelated_failures", proof)

    def test_go_replay_locates_the_unattributed_failure_without_accepting_it(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        build = f"{target} [{target}.test]"
        events = [
            {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
            {"Action": "build-output", "ImportPath": build, "Output": "sum_test.go:4:2: undefined: Total\n"},
            {"Action": "build-output", "ImportPath": build,
             "Output": "sum_test.go:5:13: unknown field Currency in struct literal of type report.Config\n"},
            {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
            {"Action": "fail", "Package": target, "FailedBuild": build},
        ]
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            (tree / "sum_test.go").write_text(
                'package report\nimport "testing"\nfunc TestTotal(t *testing.T) {\n\tTotal()\n\tConfig{Currency: "EUR"}\n}\n'
            )
            process = SimpleNamespace(returncode=1, stderr=b"",
                                      stdout=b"\n".join(json.dumps(event).encode() for event in events))
            sandbox = SimpleNamespace(project=tree, execute=lambda command: process)
            result = go_cli.tests(sandbox, required, entry=".", replay=True)
            evidence = result["evidence"]
            self.assertEqual(result["status"], "FAIL")
            self.assertFalse(runner._matches_regressions(go_cli, evidence, set(required)))
            self.assertEqual(evidence["unattributed_build_errors"], ["sum_test.go:5:13"])

    def test_go_replay_keeps_direct_evidence_when_helpers_repeat_known_types(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        build = f"{target}_test [{target}.test]"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for kind, allowed in (("price.Row", True), ("other.Row", False), ("price.Other", False)):
                with self.subTest(kind=kind):
                    source = ('package report_test\nimport "testing"\nimport price "example.org/report"\n'
                              'func TestTotal(t *testing.T) {\n\tcheck(price.Row{})\n}\n'
                              f'func check(row {kind}) {{}}\n')
                    (root / "sum_test.go").write_text(source)
                    events = [
                        {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
                        {"Action": "build-output", "ImportPath": build,
                         "Output": f"sum_test.go:7:16: undefined: {kind}\n"},
                        {"Action": "build-output", "ImportPath": build,
                         "Output": "sum_test.go:5:14: undefined: price.Row\n"},
                        {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
                        {"Action": "fail", "Package": target, "FailedBuild": build},
                    ]
                    raw = b"\n".join(json.dumps(event).encode() for event in events)
                    proof = go_cli._replay_build_evidence(raw, root, ".", required)
                    self.assertEqual(runner._matches_regressions(go_cli, proof, set(required)), allowed)
                    if allowed:
                        self.assertEqual(proof["missing_declarations"], {required[0]: ["Row"]})
                        self.assertEqual(proof["additional_references"], ["sum_test.go:7:16"])
                    else:
                        self.assertEqual(proof["unattributed_build_errors"], ["sum_test.go:7:16"])

    def test_go_helper_cannot_supply_a_new_type_or_a_missing_function_call(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        build = f"{target} [{target}.test]"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for helper, allowed in (("var _ = Row{}", True), ("var _ = map[Row]int{}", True),
                                    ("var _ = Other{}", False), ("Row()", False)):
                with self.subTest(helper=helper):
                    source = ('package report\nimport "testing"\nfunc TestTotal(t *testing.T) {\n'
                              '\t_ = Row{}\n}\nfunc check(rows map[Row]int) {\n\t' + helper + '\n}\n')
                    (root / "sum_test.go").write_text(source)
                    events = [{"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"}]
                    for line, name in ((4, "Row"), (6, "Row"), (7, "Other" if "Other" in helper else "Row")):
                        column = source.splitlines()[line - 1].index(name) + 1
                        events.append({"Action": "build-output", "ImportPath": build,
                                       "Output": f"sum_test.go:{line}:{column}: undefined: {name}\n"})
                    events.extend([{"Action": "build-fail", "ImportPath": build},
                                   {"Action": "start", "Package": target},
                                   {"Action": "fail", "Package": target, "FailedBuild": build}])
                    raw = b"\n".join(json.dumps(event).encode() for event in events)
                    proof = go_cli._replay_build_evidence(raw, root, ".", required)
                    self.assertEqual(runner._matches_regressions(go_cli, proof, set(required)), allowed)
                    if allowed:
                        self.assertEqual(proof["missing_declarations"], {required[0]: ["Row"]})
                        self.assertEqual(len(proof["additional_references"]), 2)

    def test_go_external_regression_accepts_another_test_only_for_the_same_import(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        build = f"{target}_test [{target}.test]"
        for path, alias, symbol, allowed in (
            (target, "report", "Total", True),
            (target, "subject", "Total", True),
            ("example.org/other", "report", "Total", False),
            (target, "report", "Tax", False),
        ):
            with self.subTest(path=path, alias=alias, symbol=symbol), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                (root / "sum_test.go").write_text(
                    'package report_test\nimport "testing"\nimport "example.org/report"\n'
                    'func TestTotal(t *testing.T) {\n\treport.Total()\n}\n')
                (root / "retry_test.go").write_text(
                    f'package report_test\nimport "testing"\nimport {alias} "{path}"\n'
                    f'func TestRetry(t *testing.T) {{\n\t{alias}.{symbol}()\n}}\n')
                events = [
                    {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
                    {"Action": "build-output", "ImportPath": build,
                     "Output": "sum_test.go:5:9: undefined: report.Total\n"},
                    {"Action": "build-output", "ImportPath": build,
                     "Output": f"retry_test.go:5:9: undefined: {alias}.{symbol}\n"},
                    {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
                    {"Action": "fail", "Package": target, "FailedBuild": build},
                ]
                raw = b"\n".join(json.dumps(event).encode() for event in events)
                proof = go_cli._replay_build_evidence(raw, root, ".", required)
                if allowed:
                    self.assertEqual(proof["failed"], required)
                    self.assertEqual(proof["missing_declarations"], {required[0]: ["Total"]})
                    self.assertEqual(proof["declaration_keys"], {required[0]: [f"{target}:Total"]})
                    self.assertEqual(proof["additional_references"], ["retry_test.go:5:9"])
                else:
                    self.assertEqual(proof, {"unattributed_build_errors": ["retry_test.go:5:9"]})

    def test_extra_go_test_cannot_supply_or_substitute_the_required_declaration(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        build = f"{target} [{target}.test]"
        for owner, missing in (("TestOther", "Tax"), ("TestOther", "other.Total"), ("helper", "Total")):
            with self.subTest(owner=owner, missing=missing), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                (root / "sum_test.go").write_text(
                    f'package report\nimport "testing"\nfunc TestTotal(t *testing.T) {{\n\tTotal()\n}}\n'
                    f'func {owner}(t *testing.T) {{\n\t{missing}()\n}}\n'
                )
                events = [
                    {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
                    {"Action": "build-output", "ImportPath": build, "Output": "sum_test.go:4:2: undefined: Total\n"},
                    {"Action": "build-output", "ImportPath": build, "Output": f"sum_test.go:7:2: undefined: {missing}\n"},
                    {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
                    {"Action": "fail", "Package": target, "FailedBuild": build},
                ]
                raw = b"\n".join(json.dumps(event).encode() for event in events)
                proof = go_cli._replay_build_evidence(raw, root, ".", required)
                self.assertEqual(proof, {"unattributed_build_errors": ["sum_test.go:7:2"]})
                self.assertFalse(runner._matches_regressions(go_cli, proof, set(required)))

    def test_go_vet_failure_in_another_package_reports_only_local_source_locations(self):
        events = [
            {"Action": "build-output", "Output": "caller/quote.go:5:4: invalid format private text\n"},
            {"Action": "build-output", "Output": "../outside.go:1:4: outside\n"},
            {"Action": "build-output", "Output": None},
            {"Action": "build-fail", "ImportPath": "caller"},
        ]
        process = SimpleNamespace(returncode=1, stderr=b"",
                                  stdout=b"\n".join(json.dumps(event).encode() for event in events))
        with tempfile.TemporaryDirectory() as work:
            project = Path(work)
            (project / "caller").mkdir()
            (project / "caller/quote.go").write_text("package caller\n")
            sandbox = SimpleNamespace(project=project, execute=lambda command: process)
            result = go_cli.tests(sandbox, [], entry="pkg", additional=["caller"])
            self.assertEqual(result["status"], "FAIL")
            self.assertEqual(result["evidence"]["build_locations"], ["caller/quote.go:5:4"])
            self.assertNotIn("private text", str(result))

    def test_project_build_identifies_local_errors_without_exposing_compiler_output(self):
        with tempfile.TemporaryDirectory() as work:
            project = Path(work)
            (project / "price.go").write_text("package price\n")
            failure = SimpleNamespace(returncode=1, stdout=b"", stderr=(
                b"./price.go:2:4: undefined: privateValue\n"
                b"/project/price.go:3:8: second error\n"
                b"../price.go:5:4: external\n"
                b"/client/main.go:4:1: unrelated\n"))
            sandbox = SimpleNamespace(project=project, execute=lambda command: failure)
            result = go_cli.build_project(sandbox, ".")
            self.assertEqual(result["status"], "FAIL")
            self.assertEqual(result["evidence"]["build_locations"], ["price.go:2:4", "price.go:3:8"])
            self.assertNotIn("privateValue", str(result))

    def test_missing_dependency_keeps_the_local_import_location_without_compiler_output(self):
        with tempfile.TemporaryDirectory() as work:
            project = Path(work)
            (project / "price.go").write_text("package price\n")
            failure = SimpleNamespace(returncode=1, stdout=b"", stderr=(
                b"price.go:4:2: no required module provides package example.org/private\n"
                b"/external/other.go:5:4: unrelated\n"))
            sandbox = SimpleNamespace(project=project, execute=lambda command: failure)
            result = go_cli.build_project(sandbox, ".")
            self.assertEqual(result["status"], "BLOCKED")
            self.assertEqual(result["evidence"]["build_locations"], ["price.go:4:2"])
            self.assertNotIn("private", str(result))

    def test_go_signature_requires_complete_diagnostic_from_client(self):
        diagnostic = (b"/client/main.go:4:2: not enough arguments in call to price.Total\n"
                      b"\thave (int)\n\twant (int, int)\n")
        source = 'package main\nimport "example.org/price"\nfunc main(){\n price.Total(1)\n price.New()\n}'
        self.assertEqual(go_cli._client_evidence(diagnostic,
                         {"price": "example.org/price"},
                         source=source),
                         {"missing_symbols": ["Total"],
                          "declaration_keys": ["example.org/price:Total"]})
        mixed = diagnostic + b"/client/main.go:5:2: undefined: price.New\n"
        self.assertEqual(go_cli._client_evidence(mixed,
                         {"price": "example.org/price"},
                         source=source),
                         {"missing_symbols": ["Total", "New"],
                          "declaration_keys": ["example.org/price:Total", "example.org/price:New"]})
        for invalid in (diagnostic.split(b"\twant")[0], diagnostic.replace(b"/client/", b"/project/"),
                        diagnostic + b"/client/main.go:5:2: invalid operation\n"):
            self.assertEqual(go_cli._client_evidence(invalid), {})

    def test_go_client_rejects_a_numeric_comparison_on_an_interface_value(self):
        error = (b"# example.org/.timmy-client\n"
                 b"/client/main.go:11:11: undefined: p.NewMeter\n"
                 b"/client/main.go:29:12: invalid operation: age > 0 (operator > not defined on interface)\n")
        proof = go_cli._client_evidence(error, {"p": "example.org/p"})
        self.assertTrue(proof["client_call_error"])
        self.assertIn("main.go:29:12", proof["reason"])
        self.assertIn("interface", proof["reason"])
        self.assertNotIn("missing_symbols", proof)
        self.assertNotIn("absent_symbols", proof)
        self.assertEqual(go_cli._client_evidence(error.replace(b"/client/main.go:29", b"report.go:29"),
                         {"p": "example.org/p"}), {})

    def test_go_client_number_mismatch_does_not_prove_a_missing_project_symbol(self):
        project = b"/client/main.go:5:10: undefined: sink.Read\n"
        mismatch = b"/client/main.go:10:202: cannot use n (variable of type int) as uint64 value in struct literal\n"
        for raw in (mismatch, project + mismatch):
            proof = go_cli._client_evidence(raw, {"sink": "example.org/sink"})
            self.assertTrue(proof["client_call_error"])
            self.assertNotIn("missing_symbols", proof)
            self.assertIn("10:202", proof["reason"])
            self.assertIn("int", proof["reason"])
            self.assertIn("uint64", proof["reason"])
        self.assertEqual(go_cli._client_evidence(mismatch.replace(b"/client/", b"/project/"),
                         {"sink": "example.org/sink"}), {})
        self.assertEqual(go_cli._client_evidence(mismatch.replace(b"uint64", b"private"),
                         {"sink": "example.org/sink"}), {})

    def test_go_client_local_helper_mismatch_identifies_the_call_without_proving_missing_api(self):
        project = b"/client/main.go:4:2: undefined: report.Read\n"
        mismatch = (b"/client/main.go:14:13: too many arguments in call to restore\n"
                    b"\thave ([]byte, error)\n\twant ([]byte)\n")
        for raw in (mismatch, project + mismatch):
            proof = go_cli._client_evidence(raw, {"report": "example.org/report"})
            self.assertTrue(proof["client_call_error"])
            self.assertIn("main.go:14:13", proof["reason"])
            self.assertIn("restore", proof["reason"])
            self.assertNotIn("missing_symbols", proof)
            self.assertNotIn("absent_symbols", proof)
        for invalid in (mismatch.replace(b"/client/", b"/project/"), mismatch.split(b"\twant")[0]):
            self.assertEqual(go_cli._client_evidence(invalid, {"report": "example.org/report"}), {})

    def test_go_missing_call_requires_the_actual_import_binding(self):
        source = 'package main\nimport (price "fmt"; real "example.org/price")\nfunc main() {}'
        names = go_cli._imports(source, {"example.org/price": "price"})
        self.assertEqual(names, {"real": "example.org/price"})
        error = b"/client/main.go:7:41: undefined: price.Total\n"
        self.assertEqual(go_cli._client_evidence(error, names), {})
        self.assertEqual(go_cli._client_evidence(error.replace(b"price.", b"real."), names),
                         {"missing_symbols": ["Total"], "absent_symbols": ["Total"],
                          "declaration_keys": ["example.org/price:Total"]})

    def test_unqualified_go_name_is_not_evidence_of_an_absent_public_call(self):
        error = b"/client/main.go:7:41: undefined: Total\n"
        self.assertEqual(go_cli._client_evidence(error), {"missing_symbols": ["Total"]})

    def test_go_client_can_report_an_undefined_symbol_without_a_column(self):
        error = b"/client/main.go:28: undefined: pkg.Upload\n"
        self.assertEqual(go_cli._client_evidence(error, {"pkg": "example.org/pkg"}),
                         {"missing_symbols": ["Upload"], "absent_symbols": ["Upload"],
                          "declaration_keys": ["example.org/pkg:Upload"]})
        self.assertEqual(go_cli._client_evidence(error, {"other": "example.org/other"}), {})
        self.assertEqual(go_cli._client_evidence(error.replace(b":28:", b":0:")), {})
        self.assertEqual(go_cli._client_evidence(error.replace(b":28:", b":28:0:")), {})

    def test_go_client_can_add_a_field_to_an_existing_configuration(self):
        source = 'package main\nimport "example.org/pkg/options"\nvar _ = options.Settings{Format: options.Format}\n'
        diagnostic = (b"/client/main.go:3: undefined: options.Format\n"
                      b"/client/main.go:3:26: unknown field Format in struct literal of type "
                      b'"example.org/pkg/options".Settings\n')
        self.assertEqual(go_cli._client_evidence(diagnostic, {"options": "example.org/pkg/options"}, source=source),
                         {"missing_symbols": ["Format", "Format"],
                          "declaration_keys": ["example.org/pkg/options:Format", "example.org/pkg/options:field:Settings.Format"]})
        for invalid in (diagnostic.replace(b"/client/", b"/project/"),
                        diagnostic.replace(b"unknown field Format", b"unknown field format"),
                        diagnostic.replace(b"literal of type", b"invalid assignment to")):
            self.assertEqual(go_cli._client_evidence(invalid, {"options": "example.org/pkg/options"}), {})

    def test_go_client_cannot_embed_a_field_and_override_it_with_a_method(self):
        diagnostic = (b"/client/main.go:10:11: field and method with the same name Logger\n"
                      b"\t/client/main.go:4:19: other declaration of Logger\n"
                      b"/client/main.go:13:139: undefined: report.New\n")
        evidence = go_cli._client_evidence(diagnostic, {"report": "example.org/report"})
        self.assertTrue(evidence["client_call_error"])
        self.assertIn("Logger", evidence["reason"])
        self.assertNotIn("missing_symbols", evidence)
        self.assertEqual(go_cli._client_evidence(diagnostic.replace(b"declaration of Logger", b"declaration of Log"),
                                                 {"report"}), {})

    def test_duplicated_embedded_type_in_go_client_is_a_probe_error(self):
        diagnostic = (b"/client/main.go:3:24: Conn redeclared\n"
                      b"\t/client/main.go:3:17: other declaration of Conn\n"
                      b"/client/main.go:9:42: undefined: report.New\n")
        evidence = go_cli._client_evidence(diagnostic, {"report": "example.org/report"})
        self.assertTrue(evidence["client_call_error"])
        self.assertIn("Conn", evidence["reason"])
        self.assertNotIn("missing_symbols", evidence)
        self.assertEqual(go_cli._client_evidence(diagnostic.replace(b"/client/", b"/project/"),
                         {"report": "example.org/report"}), {})
        self.assertEqual(go_cli._client_evidence(diagnostic.replace(b"declaration of Conn", b"declaration of Other"),
                                                 {"report"}), {})

    def test_external_package_type_is_not_a_missing_project_declaration(self):
        project = b"/client/main.go:4:2: undefined: report.Read\n"
        mismatch = b"/client/main.go:11:6: undefined: library.Options\n"
        for raw in (mismatch, project + mismatch):
            proof = go_cli._client_evidence(raw, {"report": "example.org/report"}, foreign={"library"})
            self.assertTrue(proof["client_call_error"])
            self.assertIn("library.Options", proof["reason"])
            self.assertNotIn("missing_symbols", proof)

    def test_go_too_many_arguments_at_first_literal_identifies_the_outer_call(self):
        source = "package main\nfunc main(){ price.Total(7) }"
        line = source.splitlines()[1]
        column = line.index("7") + 1
        error = (f"/client/main.go:2:{column}: too many arguments in call to price.Total\n"
                 "\thave (number)\n\twant ()\n").encode()
        self.assertEqual(go_cli._client_evidence(error,
                         {"price": "example.org/price"},
                         source=source),
                         {"missing_symbols": ["Total"],
                          "declaration_keys": ["example.org/price:Total"]})

    def test_go_nested_call_cannot_prove_which_package_changed(self):
        source = ('package main\nimport (api "example.org/price"; lib "example.org/tax")\n'
                  'func main() { lib.Decode(api.Read()) }')
        column = source.splitlines()[2].index("api.Read") + 1
        raw = (f"/client/main.go:3:{column}: too many arguments in call to lib.Decode\n"
               "\thave (string, error)\n\twant (string)\n").encode()
        packages = {"api": "example.org/price", "lib": "example.org/tax"}
        self.assertEqual(go_cli._client_evidence(raw, packages, source=source), {})

    def test_go_client_keys_distinguish_package_and_member(self):
        packages = {"first": "example.org/price", "second": "example.org/tax"}
        raw = (b"/client/main.go:4:2: undefined: first.Total\n"
               b"/client/main.go:5:2: undefined: second.Total\n"
               b"/client/main.go:6:2: row.Total undefined (type *first.Row has no field or method Total)\n")
        proof = go_cli._client_evidence(raw, packages)
        self.assertEqual(proof["declaration_keys"], ["example.org/price:Total", "example.org/tax:Total",
                                                    "example.org/price:method:Row.Total"])

    def test_go_nested_result_count_change_cannot_distinguish_the_two_calls(self):
        target = "example.org/clock"
        build = f"{target} [{target}.test]"
        diagnostic = "clock_test.go:4:19: too many arguments in call to Decode\n\thave (string, error)\n\twant (string)\n"
        events = [
            {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
            {"Action": "build-output", "ImportPath": build, "Output": diagnostic},
            {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
            {"Action": "fail", "Package": target, "FailedBuild": build},
        ]
        raw = b"\n".join(json.dumps(event).encode() for event in events)
        name = f"{target}:TestClock"
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = ('package clock\nimport "testing"\nfunc TestClock(t *testing.T){\n'
                      ' if err := Decode(Encode()); err != nil { t.Fatal(err) }\n}\n')
            for argument in ("Encode()", "encode()", "lib.Encode()"):
                test = source.replace("Encode()", argument)
                if argument.startswith("lib."):
                    test = test.replace('import "testing"', 'import ("testing"; lib "example.org/wire")')
                (root / "clock_test.go").write_text(test)
                proof = go_cli._replay_build_evidence(raw, root, ".", [name])
                self.assertEqual(proof["unattributed_build_errors"], ["clock_test.go:4:19"])

    def test_go_nested_call_with_a_comma_inside_one_type_is_ambiguous(self):
        source = "package main\nfunc main(){ price.Total(price.Read()) }"
        column = source.splitlines()[1].index("price.Read") + 1
        error = (f"/client/main.go:2:{column}: too many arguments in call to price.Total\n"
                 "\thave (func(int, int))\n\twant ()\n").encode()
        self.assertEqual(go_cli._client_evidence(error, {"price": "example.org/price"}, source=source), {})

    def test_go_nested_call_requires_a_known_owner(self):
        source = 'package main\nimport price "example.org/price"\nfunc main(){ price.Total(lib.Read()) }'
        column = source.splitlines()[2].index("lib.Read") + 1
        error = (f"/client/main.go:3:{column}: too many arguments in call to price.Total\n"
                 "\thave (int, error)\n\twant (int)\n").encode()
        self.assertEqual(go_cli._client_evidence(error, {"price": "example.org/price"}, source=source), {})
        commented = source.replace("Total(", "Total( // read\n            ")
        shifted = error.replace(f":3:{column}:".encode(), b":4:13:")
        self.assertEqual(go_cli._client_evidence(shifted, {"price": "example.org/price"}, source=commented), {})
        self.assertEqual(go_cli._client_evidence(error,
                         {"price": "example.org/price", "lib": "example.org/lib"},
                         source=source), {})
        single = error.replace(b"int, error", b"int").replace(b"want (int)", b"want ()")
        self.assertEqual(go_cli._client_evidence(single, {"price": "example.org/price"}, foreign={"lib"}, source=source),
                         {"missing_symbols": ["Total"], "declaration_keys": ["example.org/price:Total"]})

    def test_go_client_reports_mixed_signature_and_result_count_changes(self):
        diagnostic = (b"/client/main.go:9:46: too many arguments in call to window.New\n"
                      b"\thave (time.Duration, number)\n\twant (time.Duration)\n"
                      b"/client/main.go:13:14: multiple-value w.Encode() (value of type ([]byte, error)) "
                      b"in single-value context\n")
        source = "\n" * 8 + "window.New(d, 1)\n"
        self.assertEqual(go_cli._client_evidence(diagnostic, {"window": "example.org/window", "w": "example.org/w"},
                         source=source),
                         {"missing_symbols": ["New", "Encode"],
                          "declaration_keys": ["example.org/window:New", "example.org/w:Encode"]})
        for invalid in (diagnostic.replace(b"/client/", b"/project/"),
                        diagnostic.replace(b"w.Encode()", b"w.encode()"),
                        diagnostic.replace(b"single-value context", b"unrelated failure")):
            self.assertEqual(go_cli._client_evidence(invalid, {"window": "example.org/window"}), {})

    def test_go_diagnostics_keep_the_owner_of_each_declaration(self):
        target = "example.org/report"
        build = f"{target}_test [{target}.test]"
        name = f"{target}:TestRead"
        header = f'import (api "{target}"; lib "example.org/wire"; "testing")\n'
        cases = (
            ("_ = lib.Read()", "undefined: lib.Read", "Read"),
            ("_ = item.Read()", "item.Read undefined (type *lib.Item has no field or method Read)", "Read"),
            ("_ = lib.Read()", "assignment mismatch: 1 variable but lib.Read returns 2 values", "Read"),
            ("var _ func() string = lib.Read", "cannot use lib.Read (value of type func() (string, error)) "
             "as func() string value in variable declaration", "Read"),
            ("_ = lib.Config{Options: 1}", "unknown field Options in struct literal of type wire.Config", "Options"),
            ("_ = lib.Config{Options: 1}", 'unknown field Options in struct literal of type "example.org/wire".Config',
             "Options"),
        )
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for statement, error, symbol in cases:
                for owner in ("lib", "api", "other"):
                    with self.subTest(error=error, owner=owner):
                        code = statement.replace("lib.", owner + ".")
                        message = error.replace("lib.", owner + ".")
                        if owner != "lib":
                            message = message.replace("wire.Config", "report.Config").replace("example.org/wire", target)
                        column = code.index("Options" if symbol == "Options" else "item" if "item." in code else owner) + 2
                        source = f"package main\n{header}func main() {{\n {code}\n}}\n"
                        diagnostic = f"/client/main.go:4:{column}: {message}\n".encode()
                        project = b"/client/main.go:5:2: undefined: api.Read\n"
                        for raw in (diagnostic, project + diagnostic):
                            evidence = go_cli._client_evidence(raw, {"api": target}, foreign={"lib"}, source=source)
                            if owner == "lib":
                                self.assertTrue(evidence.get("client_call_error"))
                                self.assertNotIn("missing_symbols", evidence)
                            elif owner == "api":
                                expected = ["Read", symbol] if raw != diagnostic else [symbol]
                                self.assertEqual(evidence.get("missing_symbols"), expected)
                            else:
                                self.assertEqual(evidence, {})
                        test = f"package report_test\n{header}func TestRead(t *testing.T) {{\n {code}\n}}\n"
                        (root / "report_test.go").write_text(test)
                        events = [
                            {"Action": "build-output", "ImportPath": build,
                             "Output": f"report_test.go:4:{column}: {message}\n"},
                            {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
                            {"Action": "fail", "Package": target, "FailedBuild": build},
                        ]
                        raw = b"\n".join(json.dumps(event).encode() for event in events)
                        proof = go_cli._replay_build_evidence(raw, root, ".", [name])
                        if owner == "api":
                            self.assertEqual(proof["missing_declarations"], {name: [symbol]})
                            self.assertEqual(proof["declaration_keys"][name], evidence["declaration_keys"][-1:])
                        else:
                            self.assertEqual(proof["unattributed_build_errors"], [f"report_test.go:4:{column}"])

    def test_external_go_function_returns_multiple_values_to_the_client(self):
        project = b"/client/main.go:4:2: undefined: report.Read\n"
        mismatch = (b"/client/main.go:14:36: multiple-value types.Resolve(u) "
                    b"(value of type (abstract.Type, error)) in single-value context\n")
        for diagnostic in (mismatch, project + mismatch):
            evidence = go_cli._client_evidence(diagnostic, {"report": "example.org/report"}, foreign={"types"})
            self.assertTrue(evidence["client_call_error"])
            self.assertIn("types.Resolve", evidence["reason"])
            self.assertIn("main.go:14:36", evidence["reason"])
            self.assertNotIn("missing_symbols", evidence)
        local = mismatch.replace(b"types.", b"report.")
        self.assertEqual(go_cli._client_evidence(local,
                         {"report": "example.org/report"}),
                         {"missing_symbols": ["Resolve"],
                          "declaration_keys": ["example.org/report:Resolve"]})

    def test_foreign_go_receiver_cannot_hide_behind_a_missing_project_function(self):
        project = b"/client/main.go:4:2: undefined: report.Read\n"
        field = (b"/client/main.go:5:2: format.Rows undefined "
                 b"(type *sdk.Format has no field or method Rows)\n")
        for diagnostic in (field, project + field):
            evidence = go_cli._client_evidence(diagnostic, {"report": "example.org/report"}, foreign={"sdk"})
            self.assertTrue(evidence["client_call_error"])
            self.assertIn("sdk.Format.Rows", evidence["reason"])
            self.assertNotIn("missing_symbols", evidence)
        local = field.replace(b"sdk.", b"report.")
        self.assertEqual(go_cli._client_evidence(local, {"report": "example.org/report"}),
                         {"missing_symbols": ["Rows"], "absent_symbols": ["Rows"],
                          "declaration_keys": ["example.org/report:method:Format.Rows"]})
        self.assertEqual(go_cli._client_evidence(field.replace(b"/client/", b"/project/"),
                         {"report": "example.org/report"}), {})

    def test_go_client_pointer_call_cannot_hide_behind_missing_project_function(self):
        project = b"/client/main.go:4:2: undefined: report.Read\n"
        pointer = b"/client/main.go:7: cannot call pointer method Total on sdk.Row\n"
        for diagnostic in (pointer, project + pointer):
            evidence = go_cli._client_evidence(diagnostic, {"report": "example.org/report"})
            self.assertTrue(evidence["client_call_error"])
            self.assertIn("Total", evidence["reason"])
            self.assertNotIn("missing_symbols", evidence)
        self.assertEqual(go_cli._client_evidence(pointer.replace(b"/client/", b"/project/")), {})

    def test_go_function_assignment_identifies_the_public_signature(self):
        error = (b"/client/main.go:8:58: cannot use price.Total (value of type func(value int) int) "
                 b"as func(int, int) (int, error) value in variable declaration\n")
        self.assertEqual(go_cli._client_evidence(error,
                         {"price": "example.org/price"}),
                         {"missing_symbols": ["Total"],
                          "declaration_keys": ["example.org/price:Total"]})
        self.assertEqual(go_cli._client_evidence(error.replace(b"price.Total", b"price.total")), {})
        self.assertEqual(go_cli._client_evidence(error.replace(b"func(value int) int", b"string")), {})
        self.assertEqual(go_cli._client_evidence(error.replace(b"variable declaration", b"argument")), {})

    def test_go_replay_attributes_calls_after_multiline_literals_only_to_their_test(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        build = f"{target} [{target}.test]"
        for owner, attributed in (("TestTotal", True), ("helper", False)):
            with self.subTest(owner=owner), tempfile.TemporaryDirectory() as directory:
                project = Path(directory)
                source = (
                    'package report\nimport "testing"\nimport "fmt"\n'
                    f'func {owner}(t *testing.T) {{\n'
                    '\t_ = "escaped \\" and backtick `"\n'
                    '\t_ = fmt.Sprintf(`first %s\n'
                    'func TestTotal(t *testing.T) {\n'
                    '}`, "end")\n'
                    '\t/*\nfunc TestTotal(t *testing.T) {\n*/\n'
                    '\tTotal()\n}\n'
                )
                (project / "sum_test.go").write_text(source)
                line = source[:source.index("Total()")].count("\n") + 1
                events = [
                    {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
                    {"Action": "build-output", "ImportPath": build,
                     "Output": f"sum_test.go:{line}:2: undefined: Total\n"},
                    {"Action": "build-fail", "ImportPath": build}, {"Action": "start", "Package": target},
                    {"Action": "fail", "Package": target, "FailedBuild": build},
                ]
                process = SimpleNamespace(returncode=1, stderr=b"",
                                          stdout=b"\n".join(json.dumps(event).encode() for event in events))
                sandbox = SimpleNamespace(project=project, execute=lambda command: process)
                proof = go_cli.tests(sandbox, required, entry=".", replay=True)["evidence"]
                self.assertEqual(runner._matches_regressions(go_cli, proof, set(required)), attributed)

    def test_go_missing_declaration_requires_complete_build_failure(self):
        target = "example.org/report"
        required = [f"{target}:TestTotal"]
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory)
            for package in (target, f"{target}_test", f"{target}/other"):
                external = package == f"{target}_test"
                header = 'package report_test\nimport "example.org/report"\n' if external else 'package report\n'
                symbol = "report.Total" if external else "Total"
                (tree / "sum_test.go").write_text(
                    header + f'import "testing"\nfunc TestTotal(t *testing.T) {{\n\t{symbol}()\n}}\n')
                build = f"{package} [{target}.test]"
                diagnostics = (
                    {"Action": "build-output", "ImportPath": build, "Output": f"# {build}\n"},
                    {"Action": "build-output", "ImportPath": build,
                     "Output": f"./sum_test.go:{5 if external else 4}:2: undefined: {symbol}\n"},
                )
                build_fail = {"Action": "build-fail", "ImportPath": build}
                start = {"Action": "start", "Package": target}
                output = {"Action": "output", "Package": target, "Output": "FAIL [build failed]\n"}
                fail = {"Action": "fail", "Package": target, "FailedBuild": build}
                complete = (*diagnostics, build_fail, start, output, fail)
                allowed = package != f"{target}/other"
                cases = [("complete", complete, allowed), ("no package output", (*complete[:-2], fail), allowed)]
                for index in (2, 3, 5):
                    event = complete[index]
                    cases.append((f"omit {event['Action']}", (*complete[:index], *complete[index + 1:]), False))
                    cases.append((f"repeat {event['Action']}", (*complete[:index], event, *complete[index:]), False))
                cases.extend((
                    ("foreign diagnostic", ({**diagnostics[0], "ImportPath": "other"}, *complete[1:]), False),
                    ("foreign FailedBuild", (*complete[:-1], {**fail, "FailedBuild": "other"}), False),
                    ("non-string FailedBuild", (*complete[:-1], {**fail, "FailedBuild": []}), False),
                    ("Test on terminal", (*complete[:-1], {**fail, "Test": None}), False),
                    ("extra package", (*complete[:-1], {**output, "Package": "other"}, fail), False),
                ))
                for case, events, expected in cases:
                    with self.subTest(package=package, case=case):
                        process = SimpleNamespace(returncode=1, stderr=b"",
                                                  stdout=b"\n".join(json.dumps(event).encode() for event in events))
                        sandbox = SimpleNamespace(project=tree, execute=lambda command: process)
                        result = go_cli.tests(sandbox, required, entry=".", replay=True)
                        self.assertEqual(result["status"], "FAIL")
                        evidence = result["evidence"]
                        self.assertEqual(runner._matches_regressions(go_cli, evidence, set(required)), expected)
                        if expected:
                            self.assertEqual(evidence["missing_declarations"], {required[0]: ["Total"]})
                            self.assertEqual(evidence["declaration_keys"], {required[0]: [f"{target}:Total"]})
                            self.assertEqual(evidence["declaration_files"], {required[0]: ["sum_test.go"]})
                        else:
                            self.assertNotIn("failed", evidence)

    def test_go_complete_report_requires_consistent_exit(self):
        total = "report:TestTotal"
        for outcome, skip, required, status in (
            ("pass", False, [total], "PASS"),
            ("fail", False, [total], "FAIL"),
            ("pass", True, [total], "BLOCKED"),
            ("fail", True, [total], "FAIL"),
            ("pass", False, ["report:TestMissing"], "BLOCKED"),
        ):
            events = [("start", "report"), ("run", "report", "TestTotal"), (outcome, "report", "TestTotal")]
            if skip:
                events.extend((("run", "report", "TestDisabled"), ("skip", "report", "TestDisabled")))
            raw = _go_jsonl((*events, (outcome, "report")))
            failures = [total] if outcome == "fail" else []
            skipped = ["report:TestDisabled"] if skip else []
            observed = sorted([total, *skipped])
            for returncode in (0, 1, 2):
                with self.subTest(outcome=outcome, skip=skip, required=required, returncode=returncode):
                    process = SimpleNamespace(returncode=returncode, stdout=raw, stderr=b"")
                    result = go_cli.tests(SimpleNamespace(execute=lambda command: process), required)
                    evidence = result["evidence"]
                    consistent = returncode == int(bool(failures))
                    self.assertEqual(result["status"], status if consistent else "BLOCKED")
                    self.assertEqual(evidence["failures"], failures)
                    self.assertEqual(evidence["skipped"], skipped)
                    proves_regression = runner._matches_regressions(go_cli, evidence, set(required))
                    self.assertEqual(proves_regression, consistent and outcome == "fail" and not skip)
                    if consistent:
                        self.assertEqual(evidence["passed"], [total] if outcome == "pass" else [])
                        self.assertEqual(evidence["discovered"], observed)
                    else:
                        self.assertEqual(evidence["exit"], returncode)
                        self.assertEqual(evidence["observed_tests"], observed)
                        self.assertTrue(evidence["incomplete_test_run"])
                        credit = {"passed", "discovered", "count", "failed", "unrelated_failures", "failure_count"}
                        self.assertFalse(credit & evidence.keys())

    def test_go_build_failure_reference_invalidates_run_test_failure(self):
        required = ["report:TestTotal"]
        raw = _go_jsonl((("start", "report"), ("run", "report", "TestTotal"), ("fail", "report", "TestTotal")))
        terminal = {"Action": "fail", "Package": "report", "FailedBuild": "report [report.test]"}
        raw += b"\n" + json.dumps(terminal).encode()
        parsed, _ = go_cli.test_report(raw, required)
        self.assertEqual(parsed, "BLOCKED")
        process = SimpleNamespace(returncode=1, stdout=raw, stderr=b"")
        sandbox = SimpleNamespace(project=FIXTURE, execute=lambda command: process)
        result = go_cli.tests(sandbox, required, entry=".", replay=True)
        evidence = result["evidence"]
        self.assertEqual(evidence["observed_tests"], required)
        self.assertEqual(evidence["failures"], required)
        self.assertNotIn("failed", evidence)
        self.assertNotIn("unrelated_failures", evidence)
        self.assertNotIn("missing_declarations", evidence)

    def test_inspection_failure_keeps_the_native_report(self):
        from gate import python_cli

        result = b'{"start":"test_a.Example.test_ok"}\n{"start":"test_a.Example.test_skip"}\n' \
                 b'{"start":"test_a.Example.test_xfail"}\n{"start":"test_a.Example.test_xpass"}\n' \
                 b'{"start":"unittest.loader._FailedTest.test_b"}\n{"error":"unittest.loader._FailedTest.test_b"}\n' \
                 b'{"passed":["test_a.Example.test_ok"],"failed":[],"errors":1,"skips":1,' \
                 b'"started":["test_a.Example.test_ok","test_a.Example.test_skip","test_a.Example.test_xfail",' \
                 b'"test_a.Example.test_xpass","unittest.loader._FailedTest.test_b"],' \
                 b'"skipped":["test_a.Example.test_skip"],"expected_failures":["test_a.Example.test_xfail"],' \
                 b'"unexpected_successes":["test_a.Example.test_xpass"],"errored":["unittest.loader._FailedTest.test_b"],' \
                 b'"missing_dependencies":["unittest.loader._FailedTest.test_b"],"count":5,' \
                 b'"files":{"test_a.Example.test_ok":"test_a.py","test_a.Example.test_skip":"test_a.py",' \
                 b'"test_a.Example.test_xfail":"test_a.py","test_a.Example.test_xpass":"test_a.py"}}'
        with patch("gate.runner._Sandbox.execute", side_effect=runner.Blocked("inspect failed", stdout=result)):
            report = runner._tests(python_cli, object.__new__(runner._Sandbox), [])
        self.assertEqual(report["status"], "BLOCKED")
        evidence = report["evidence"]
        self.assertEqual(evidence["observed_files"], ["test_a.py"])
        self.assertEqual(evidence["skipped"], ["test_a.Example.test_skip"])
        self.assertEqual(evidence["expected_failures"], ["test_a.Example.test_xfail"])
        self.assertEqual(evidence["unexpected_successes"], ["test_a.Example.test_xpass"])

    def test_resource_failure_does_not_hide_a_named_failure(self):
        output = SimpleNamespace(
            stdout=b'{"Action":"start","Package":"report"}\n'
                   b'{"Action":"run","Package":"report","Test":"TestExtra"}\n'
                   b'{"Action":"fail","Package":"report","Test":"TestExtra"}\n'
                   b'{"Action":"run","Package":"report","Test":"TestSkip"}\n'
                   b'{"Action":"skip","Package":"report","Test":"TestSkip"}\n'
                   b'{"Action":"build-fail","ImportPath":"report/other"}\n',
            stderr=b"no space left", returncode=1)
        result = go_cli.tests(SimpleNamespace(execute=lambda command: output), [])
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(result["evidence"]["incomplete_test_run"])
        self.assertEqual(result["evidence"]["failures"], ["report:TestExtra"])
        self.assertEqual(result["evidence"]["skipped"], ["report:TestSkip"])

    def test_build_failure_preserves_tests_in_other_packages_in_either_order(self):
        broken = {"Action": "build-fail", "ImportPath": "report/broken"}
        events = [
            {"Action": "start", "Package": "report"},
            {"Action": "run", "Package": "report", "Test": "TestExtra"},
            {"Action": "fail", "Package": "report", "Test": "TestExtra"},
            {"Action": "fail", "Package": "report"},
        ]
        for sequence in ([broken, *events], [*events, broken], [*events[:1], broken, *events[1:]]):
            status, evidence = go_cli.test_report(b"\n".join(json.dumps(e).encode() for e in sequence), [])
            self.assertEqual(status, "BLOCKED")
            self.assertEqual(evidence["observed_tests"], ["report:TestExtra"])
            self.assertNotIn("discovered", evidence)

    def test_skip_preserves_successes_only_for_complete_report(self):
        events = (("start", "report"), ("run", "report", "TestDisabled"), ("skip", "report", "TestDisabled"),
                  ("run", "report", "TestExport"), ("pass", "report", "TestExport"), ("pass", "report"))
        required = ["report:TestExport"]
        status, evidence = go_cli.test_report(_go_jsonl(events), required)
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(evidence["passed"], ["report:TestExport"])
        self.assertEqual(evidence["discovered"], ["report:TestDisabled", "report:TestExport"])
        self.assertEqual(evidence["skipped"], ["report:TestDisabled"])
        self.assertEqual(evidence["failures"], [])
        self.assertEqual(evidence["errors"], [])
        status, evidence = go_cli.test_report(_go_jsonl(events[:-1]), required)
        self.assertEqual(status, "BLOCKED")
        self.assertNotIn("passed", evidence)
        self.assertNotIn("discovered", evidence)
        self.assertEqual(evidence["observed_tests"], ["report:TestDisabled", "report:TestExport"])

    def test_passed_includes_all_packages_and_subtests(self):
        raw = _go_jsonl((
            ("start", "report"), ("run", "report", "TestExport"), ("run", "report", "TestExport/json"),
            ("pause", "report", "TestExport/json"),
            ("start", "other"), ("run", "other", "TestExport"), ("run", "other", "TestExport/json"),
            ("pass", "other", "TestExport/json"), ("pass", "other", "TestExport"), ("pass", "other"),
            ("start", "no_tests"), ("skip", "no_tests"), ("start", "no_runs"), ("pass", "no_runs"),
            ("cont", "report", "TestExport/json"), ("pass", "report", "TestExport/json"),
            ("pass", "report", "TestExport"), ("pass", "report"),
        ))
        required = ["report:TestExport"]
        status, evidence = go_cli.test_report(raw, required)
        self.assertEqual(status, "PASS")
        self.assertEqual(evidence["passed"], [
            "other:TestExport", "other:TestExport/json", "report:TestExport", "report:TestExport/json",
        ])
        self.assertEqual(evidence["discovered"], evidence["passed"])
        result = SimpleNamespace(returncode=0, stdout=raw, stderr=b"")
        self.assertEqual(go_cli.tests(SimpleNamespace(execute=lambda command: result), required)["status"], "PASS")

    def test_unrelated_baseline_failure_prevents_pinning_a_new_candidate_test(self):
        required = ["report:TestExport"]
        replay = {"id": "tests", "status": "BLOCKED", "evidence": {
            "reason": "regression not demonstrated on baseline",
            "baseline_regression": {"id": "tests", "status": "FAIL", "evidence": {
                "failed": required, "unrelated_failures": ["report:TestExtra"],
            }},
        }}
        profile = {"entry": ".", "required_tests": required}
        with patch("gate.runner._build", return_value={"id": "build", "status": "PASS"}), \
                patch("gate.runner._sensitivity", return_value=replay), \
                patch("gate.runner._tests") as candidate:
            with tempfile.TemporaryDirectory() as work:
                tree = Path(work)
                results = runner._project_checks(SimpleNamespace(project=tree), go_cli, profile, ".", tree, required)
        self.assertEqual(results[1], replay)
        candidate.assert_not_called()

    def test_same_test_name_in_another_package_cannot_prove_sensitivity(self):
        events = []
        for package, outcome in (("report", "pass"), ("other", "fail")):
            for action, name in (("start", None), ("run", "TestExport"),
                                 (outcome, "TestExport"), (outcome, None)):
                event = {"Package": package, "Action": action}
                if name:
                    event["Test"] = name
                events.append(json.dumps(event).encode())
        status, evidence = go_cli.test_report(b"\n".join(events), ["report:TestExport"])
        self.assertEqual(status, "FAIL")
        self.assertEqual(evidence["failed"], [])
        self.assertEqual(evidence["unrelated_failures"], ["other:TestExport"])
        self.assertEqual(evidence["passed"], ["report:TestExport"])
        self.assertEqual(evidence["discovered"], ["other:TestExport", "report:TestExport"])

    def test_invalid_profiles_block_all_checks(self):
        for profile in (
            {**PROFILE, "image": "golang:latest"},
            {**PROFILE, "image": "sha256:" + "a" * 64, "required_tests": ["TestIsolation"]},
            {**PROFILE, "image": "sha256:" + "a" * 64, "entry": "../outside"},
        ):
            with self.subTest(profile=profile), patch("subprocess.Popen") as execute:
                results = runner.run(FIXTURE, profile, CASES)
                self.assertEqual([r["status"] for r in results], ["BLOCKED"] * 5)
                execute.assert_not_called()


@unittest.skipUnless(IMAGE, "requires TIMMY_GATE_GO_IMAGE")
class GoIntegrationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.tree = Path(workspace.name) / "report"
        shutil.copytree(FIXTURE, self.tree)

    def check(self, *statuses, cases=CASES, profile=PROFILE):
        results = runner.run(self.tree, profile, cases)
        self.assertEqual([r["id"] for r in results],
                         ["build", "tests", *(case["case"] for case in cases)])
        self.assertEqual([r["status"] for r in results], list(statuses), results)
        return {r["id"]: r["evidence"] for r in results}

    def test_regression_replay_includes_test_data(self):
        baseline = self.tree.parent / "baseline"
        shutil.copytree(self.tree, baseline)
        expected = self.tree / "testdata" / "yaml.txt"
        expected.parent.mkdir()
        expected.write_text("id: 7\n")
        tests = self.tree / "main_test.go"
        tests.write_text(tests.read_text().replace('"testing"', '"testing"\n"os"').replace(
            'if code := export([]string{"export", "--id", "7", "--format", "yaml"},',
            'expected, err := os.ReadFile("testdata/yaml.txt")\n'
            'if err != nil { t.Fatal(err) }\n'
            'if code := export([]string{"export", "--id", "7", "--format", "yaml"},'
        ).replace('out.String() != "id: 7\\n"', 'out.String() != string(expected)'))
        name = "example.org/report:TestYAML"
        profile = dict(PROFILE, required_tests=[name])
        def replay():
            return runner.run(self.tree, profile, [], baseline=baseline, regressions=[name])[1]

        result = replay()
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertEqual(result["evidence"]["baseline_regression"]["status"], "PASS")
        source = baseline / "main.go"
        source.write_text(source.read_text().replace("id: %d", "other: %d"))
        result = replay()
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["evidence"]["baseline_regression"]["evidence"]["failed"], [name])

    def test_partial_build_identifies_only_the_package_that_ran_tests(self):
        broken = self.tree / "broken"
        broken.mkdir()
        (broken / "new_test.go").write_text("package broken\nfunc invalid(")
        proof = self.check("PASS", "FAIL", cases=[])["tests"]
        self.assertIn("example.org/report:TestDefaultJSON", proof["observed_tests"])
        self.assertEqual(proof["observed_dirs"], ["."])

    def test_wrong_format_then_fix(self):
        source = self.tree / "main.go"
        correct = source.read_text()
        source.write_text(correct.replace('case "yaml":', r'''case "yaml":
        if *id == 9 {
            fmt.Fprintf(out, "{\"id\":%d}\n", *id)
            return 0
        }'''))
        evidence = self.check("PASS", "PASS", "PASS", "FAIL", "PASS")
        self.assertEqual(evidence["invalid"]["observed"]["stdout_bytes"], 0)
        source.write_text(correct)
        self.check("PASS", "PASS", "PASS", "PASS", "PASS")

    def test_regression_must_fail_on_baseline(self):
        baseline = self.tree.parent / "baseline"
        shutil.copytree(self.tree, baseline)
        source = baseline / "main.go"
        source.write_text(source.read_text().replace("id: %d", "other: %d"))
        tests = self.tree / "main_test.go"
        original = tests.read_text()
        (baseline / "main_test.go").unlink()
        name = "example.org/report:TestYAML"
        profile = {**PROFILE, "required_tests": [name]}
        for candidate, expected in (
            (original, "PASS"),
            ('package main\nimport "testing"\nfunc TestYAML(t *testing.T) {}\n', "BLOCKED"),
            (original.replace("func TestYAML(t *testing.T) {", "func TestYAML(t *testing.T) { newAPI();"), "BLOCKED"),
        ):
            with self.subTest(expected=expected):
                tests.write_text(candidate)
                if "newAPI" in candidate:
                    with (self.tree / "main.go").open("a") as stream:
                        stream.write("\nfunc newAPI() {}\n")
                result = runner.run(self.tree, profile, [], baseline=baseline, regressions=[name])
                self.assertEqual(result[1]["status"], expected, result)
                replay = result[1]["evidence"]["baseline_regression"]
                if expected == "PASS":
                    self.assertEqual(replay["evidence"]["failed"], [name])
                    self.assertEqual(replay["evidence"]["discovered"], sorted([*PROFILE["required_tests"], name]))
                elif "newAPI" in candidate:
                    self.assertNotIn("failed", replay["evidence"])
                    self.assertNotIn("discovered", replay["evidence"])
                else:
                    self.assertEqual(replay["status"], "PASS")
        self.assertNotIn("newAPI", source.read_text())

    def test_subtest_failure_proves_regression_but_neighbor_does_not(self):
        baseline = self.tree.parent / "baseline"
        shutil.copytree(self.tree, baseline)
        source = baseline / "main.go"
        source.write_text(source.read_text().replace("id: %d", "other: %d"))
        tests = self.tree / "main_test.go"
        tests.write_text(r'''
package main
import ("bytes"; "testing")
func TestYAML(t *testing.T) {
    t.Run("id7", func(t *testing.T) {
        var out bytes.Buffer
        export([]string{"export", "--id", "7", "--format", "yaml"}, &out)
        if out.String() != "id: 7\n" { t.Fatal("wrong output") }
    })
}
''')
        name = "example.org/report:TestYAML"
        profile = {**PROFILE, "required_tests": [name]}
        result = runner.run(self.tree, profile, [], baseline=baseline, regressions=[name])[1]
        self.assertEqual(result["status"], "PASS", result)
        proof = result["evidence"]["baseline_regression"]["evidence"]
        self.assertEqual(proof["failure_count"], 2)
        self.assertEqual(proof["unrelated_failures"], [])
        self.assertEqual(proof["discovered"], [name, name + "/id7"])
        with tests.open("a") as stream:
            stream.write(r'''
func TestYAMLNeighbor(t *testing.T) {
    var out bytes.Buffer
    export([]string{"export", "--id", "9", "--format", "yaml"}, &out)
    if out.String() != "id: 9\n" { t.Fatal("wrong output") }
}
''')
        result = runner.run(self.tree, profile, [], baseline=baseline, regressions=[name])[1]
        self.assertEqual(result["status"], "BLOCKED", result)
        proof = result["evidence"]["baseline_regression"]["evidence"]
        self.assertEqual(proof["failure_count"], 3)
        self.assertEqual(proof["unrelated_failures"], ["example.org/report:TestYAMLNeighbor"])

    def test_compile_error_blocks_cases(self):
        (self.tree / "main.go").write_text("package main\nfunc main() { unknown() }\n")
        evidence = self.check("FAIL", "FAIL", "BLOCKED", "BLOCKED", "BLOCKED")
        self.assertEqual(evidence["yaml"]["blocked_by"], "build")

    def test_missing_binary(self):
        (self.tree / "main.go").write_text("package report\n")
        (self.tree / "main_test.go").unlink()
        evidence = self.check("FAIL", "BLOCKED", "BLOCKED", cases=CASES[:1])
        self.assertEqual(evidence["default"]["blocked_by"], "build")

    def test_no_tests_missing_test_skip_and_fake_pass(self):
        test = self.tree / "main_test.go"
        for body in ("", "t.Skip(\"disabled\")", "t.Log(\"PASS\")"):
            with self.subTest(body=body):
                test.write_text('package main\nimport "testing"\n'
                                f'func TestDefaultJSON(t *testing.T) {{ {body} }}\n')
                self.check("PASS", "BLOCKED", cases=[])
        test.unlink()
        self.check("PASS", "BLOCKED", cases=[])

    def test_isolation_and_output_limit(self):
        (self.tree / "main.go").write_text("""
package main
import ("fmt"; "net"; "os"; "strings")
func main() {
    if os.Args[1] == "flood" {
        fmt.Print(strings.Repeat("x", 2 << 20))
        return
    }
    if _, err := os.ReadFile("/state/private"); !os.IsNotExist(err) { os.Exit(1) }
    if os.WriteFile("source", nil, 0600) == nil { os.Exit(1) }
    if os.WriteFile("/outside", nil, 0600) == nil { os.Exit(1) }
    target := net.TCPAddr{IP: net.IPv4(192, 0, 2, 1), Port: 80}
    if conn, err := net.Dial("tcp", target.String()); err == nil {
        conn.Close()
        os.Exit(1)
    }
}
""")
        (self.tree / "main_test.go").write_text(
            'package main\nimport "testing"\nfunc TestIsolation(t *testing.T) {}\n'
        )
        cases = [{**CASES[2], "case": command, "args": [command],
                  "expect": {"exit": 0, "stdout": {"op": "empty"}}}
                 for command in ["isolation", "flood"]]
        evidence = self.check("PASS", "PASS", "PASS", "BLOCKED", cases=cases,
                              profile={**PROFILE, "required_tests": ["example.org/report:TestIsolation"]})
        self.assertIn("output", evidence["flood"]["reason"])
        self.assertFalse((self.tree / "source").exists())


if __name__ == "__main__":
    unittest.main()
