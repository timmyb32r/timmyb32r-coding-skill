"""G01–G06. Set TIMMY_GATE_GO_IMAGE to run against a prepared local image."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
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


class RunnerTests(unittest.TestCase):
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

    def test_incomplete_go_reports_cannot_pass(self):
        def event(action, name=None):
            data = {"Action": action, "Package": "report"}
            if name:
                data["Test"] = name
            return json.dumps(data).encode()

        start = event("start")
        run = event("run", "TestExport")
        passed = event("pass", "TestExport")
        end = event("pass")
        for events in (
            [start, end],
            [start, run, end],
            [start, run, event("skip", "TestExport"), end],
            [start, run, passed],
            [start, passed, end],
            [start, run, passed, end, b"PASS"],
        ):
            with self.subTest(events=events):
                self.assertNotEqual(
                    go_cli.test_report(b"\n".join(events), ["report:TestExport"])[0], "PASS"
                )
        self.assertEqual(
            go_cli.test_report(b"\n".join([start, run, passed, end]), ["report:TestExport"])[0],
            "PASS",
        )

        for name in ("TestExport", "other:TestExport"):
            with self.subTest(name=name):
                self.assertEqual(go_cli.test_report(b"\n".join([start, run, passed, end]), [name])[0],
                                 "BLOCKED")

    def test_inspection_failure_keeps_the_native_report(self):
        from gate import python_cli

        result = b'{"passed":["test_a.Example.test_ok"],"failed":[],"errors":1,"skips":1,' \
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
        from types import SimpleNamespace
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
        events = []
        for action, name in (("start", None), ("run", "TestDisabled"), ("skip", "TestDisabled"),
                             ("run", "TestExport"), ("pass", "TestExport"), ("pass", None)):
            event = {"Package": "report", "Action": action}
            if name:
                event["Test"] = name
            events.append(json.dumps(event).encode())
        status, evidence = go_cli.test_report(b"\n".join(events), ["report:TestExport"])
        self.assertEqual(status, "BLOCKED")
        self.assertEqual(evidence["passed"], ["report:TestExport"])
        self.assertEqual(evidence["discovered"], ["report:TestDisabled", "report:TestExport"])
        status, evidence = go_cli.test_report(b"\n".join(events[:-1]), ["report:TestExport"])
        self.assertEqual(status, "BLOCKED")
        self.assertNotIn("passed", evidence)
        self.assertNotIn("discovered", evidence)
        self.assertEqual(evidence["observed_tests"], ["report:TestDisabled", "report:TestExport"])

    def test_passed_includes_all_packages_and_subtests(self):
        events = []
        for package in ("report", "other"):
            for action, name in (("start", None), ("run", "TestExport"),
                                 ("run", "TestExport/json"), ("pass", "TestExport/json"),
                                 ("pass", "TestExport"), ("pass", None)):
                event = {"Package": package, "Action": action}
                if name:
                    event["Test"] = name
                events.append(json.dumps(event).encode())
        status, evidence = go_cli.test_report(b"\n".join(events), ["report:TestExport"])
        self.assertEqual(status, "PASS")
        self.assertEqual(evidence["passed"], [
            "other:TestExport", "other:TestExport/json", "report:TestExport", "report:TestExport/json",
        ])
        self.assertEqual(evidence["discovered"], evidence["passed"])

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
