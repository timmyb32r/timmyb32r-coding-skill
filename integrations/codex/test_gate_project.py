"""Independent callers of a library. Only the pinned, offline image executes client code."""
import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, patch

import test_gate_mcp
from gate import cases, go_cli, python_cli, runner
from gate.contracts import baseline_identity, canonical
from timmy_gate import permanent_cases

GO_IMAGE = os.environ.get("TIMMY_GATE_GO_IMAGE")
PYTHON_IMAGE = os.environ.get("TIMMY_GATE_PYTHON_IMAGE")
PROFILE = dict(adapter="project", fixture="project", transport="mcp", allowed_args=[],
               language="python", entry="route/price.py", image="sha256:" + "a" * 64,
               public_interface="route.price.total(value: int) -> int",
               required_tests=["test_total.Price.test_tax"])


def client(source, expected=9):
    return dict(case="tax", source="request#1", adapter="project", fixture="project",
                args=[source], reason="Calculate the total for a second amount.",
                expect={"exit": 0, "stdout": {"op": "json", "value": expected}})


PYTHON_CLIENT = client("from route.price import total\nprint(total(7))\n")
GO_CLIENT = client("""package main
import (
    "fmt"
    "example.org/rates/pkg/price"
)
func main() {
    fmt.Print(price.Total(7))
}
""")


class ProjectCases(unittest.TestCase):
    def test_extra_go_package_cache_requires_identical_input_and_environment(self):
        name = "example.org/shop/inventory:TestStock"
        profile = dict(PROFILE, language="go", entry="price", required_tests=[])
        original = {"id": "tests", "status": "PASS", "evidence": {"discovered": [name], "passed": [name]}}
        history = {}
        sandbox = Mock(large_go=False)
        with tempfile.TemporaryDirectory() as work, patch.object(runner, "_original_package",
                                                                   return_value=original) as execute:
            baseline = Path(work)
            directory = baseline / "inventory"

            def compare():
                evidence = {"package_dirs": {"example.org/shop/inventory": "inventory"}, "skipped": [name]}
                runner._compare_extra_packages(sandbox, profile, baseline, ["inventory"], evidence, history)
                return evidence

            self.assertEqual(compare()["package_baselines"]["inventory"], {"absence": "no_package"})
            directory.mkdir()
            (directory / "stock.go").write_text("package inventory\n")
            self.assertEqual(compare()["package_baselines"]["inventory"], {"absence": "no_tests"})
            execute.assert_not_called()
            (directory / "stock_test.go").write_text("package inventory\n")
            evidence = compare()
            self.assertEqual(evidence["test_comparison"], {name: "new_skip"})
            control = evidence["package_baselines"]["inventory"]
            history[control["key"]] = {"tests": control["result"]}
            self.assertEqual(compare(), evidence)
            execute.assert_called_once()
            profile["image"] = "sha256:" + "b" * 64
            compare()
            self.assertEqual(execute.call_count, 2)
            profile["image"] = PROFILE["image"]
            (directory / "stock.go").write_text("package inventory\nconst Stock = 7\n")
            compare()
            self.assertEqual(execute.call_count, 3)

    def test_go_diagnostic_comparison_requires_a_named_cause(self):
        name = "report:TestStock"
        events = [{"Package": "report", "Action": "start"},
                  {"Package": "report", "Action": "run", "Test": "TestStock"},
                  {"Package": "report", "Action": "fail", "Test": "TestStock"},
                  {"Package": "report", "Action": "fail"}]
        _, proof = go_cli.test_report(b"\n".join(map(canonical, events)), [])
        self.assertEqual(go_cli.compare_tests(proof, proof, "report"), {name: "unknown"})

    def test_go_logs_do_not_identify_a_failure(self):
        def report(child):
            events = [{"Package": "report", "Action": "start"}]
            for name in ("TestDirect", "TestParent"):
                events.extend([
                    {"Package": "report", "Action": "run", "Test": name},
                    {"Package": "report", "Action": "output", "Test": name, "Output": "    report_test.go:5: started\n"},
                ])
                if name == "TestParent":
                    events.extend([
                        {"Package": "report", "Action": "run", "Test": "TestParent/" + child},
                        {"Package": "report", "Action": "fail", "Test": "TestParent/" + child},
                    ])
                events.append({"Package": "report", "Action": "fail", "Test": name})
            events.append({"Package": "report", "Action": "fail"})
            return go_cli.test_report(b"\n".join(map(canonical, events)), [])[1]

        comparison = go_cli.compare_tests(report("west"), report("east"), "report")
        self.assertEqual(comparison, {"report:TestDirect": "unknown", "report:TestParent": "unknown",
                                      "report:TestParent/west": "new_test"})

    def test_go_client_import_error_requires_an_exclusive_local_diagnostic(self):
        source = GO_CLIENT["args"][0].replace("pkg/price", "pkg/prce")
        diagnostic = (b"/client/main.go:4:5: no required module provides package example.org/rates/pkg/prce; to add it:\n"
                      b"\tgo get example.org/rates/pkg/prce\n")
        module = CompletedProcess([], 0, b"example.org/rates\n", b"")

        def prepare(stderr, lookup=module):
            sandbox = Mock()
            sandbox.execute.side_effect = [CompletedProcess([], 1, b"", stderr), lookup]
            return go_cli.prepare_client(sandbox, "pkg/price", source)

        result = prepare(diagnostic)
        self.assertEqual(result["status"], "FAIL", result)
        self.assertIs(result["evidence"]["client_import_error"], True)
        for result in (
            prepare(diagnostic + b"go: no space left on device\n"),
            prepare(diagnostic.replace(b"/client/main.go", b"pkg/price/price.go")),
            prepare(diagnostic.replace(b"rates/", b"rates-extra/")),
            prepare(diagnostic, CompletedProcess([], 1, b"", b"module lookup disabled")),
        ):
            self.assertEqual(result["status"], "BLOCKED", result)
            self.assertNotIn("client_import_error", result["evidence"])

    def test_go_missing_checksum_for_direct_client_import_requests_a_new_probe(self):
        source = GO_CLIENT["args"][0].replace("example.org/rates/pkg/price", "external.org/missing")
        diagnostic = (
            b".timmy-client/main.go:4:5: missing go.sum entry for module providing package "
            b"external.org/missing (imported by example.org/rates/.timmy-client); to add:\n"
            b"\tgo get example.org/rates/.timmy-client\n"
        )
        for stderr, expected in (
            (diagnostic, "FAIL"),
            (diagnostic.replace(b".timmy-client/main.go", b"pkg/price/price.go"), "BLOCKED"),
            (diagnostic.replace(b"imported by example.org/rates/.timmy-client",
                                b"imported by example.org/rates/pkg/price"), "BLOCKED"),
            (diagnostic + b"go: no space left on device\n", "BLOCKED"),
        ):
            with self.subTest(stderr=stderr):
                sandbox = Mock()
                sandbox.execute.return_value = CompletedProcess([], 1, b"", stderr)
                result = go_cli.prepare_client(sandbox, "pkg/price", source)
                self.assertEqual(result["status"], expected)
                if expected == "FAIL":
                    self.assertIn("external.org/missing", result["evidence"]["reason"])
                    self.assertNotIn("missing_symbols", result["evidence"])

    def validate(self, case, profile=PROFILE):
        packet = dict(cases=[case], assignment="ticket", gaps=[], questions=[])
        requirements = [dict(source="request#1", proof="process")]
        return cases.validate(packet, "ticket", requirements, profile)

    def test_only_one_bounded_client_for_the_public_entry(self):
        self.assertEqual(self.validate(PYTHON_CLIENT), [PYTHON_CLIENT])
        for args in ([], "", [None], ["  "], ["print(9)"], ["import unrelated\nprint(9)"],
                     ["import route.price\n\0"], ["import route.price\n" + "#" * 4096],
                     [PYTHON_CLIENT["args"][0], "extra"]):
            with self.subTest(args=str(args)[:40]), self.assertRaises(ValueError):
                self.validate(dict(PYTHON_CLIENT, args=args))
        for invalid in (dict(fixture="ids"), dict(transport="cli"), dict(allowed_args=[["anything"]]),
                        dict(entry="../route/price.py"), dict(public_interface=""),
                        dict(required_tests=["x", "x"])):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.validate(PYTHON_CLIENT, dict(PROFILE, **invalid))
        with self.assertRaises(ValueError):
            self.validate(dict(PYTHON_CLIENT, expect={"exit": 125, "stdout": {"op": "empty"}}))

    def test_project_source_cannot_extend_the_report_allowlist(self):
        profile = dict(PROFILE, adapter="report", fixture="ids", allowed_args=[["export"]])
        with self.assertRaises(ValueError):
            self.validate(dict(PYTHON_CLIENT, adapter="report", fixture="ids"), profile)

    def test_python_script_client_must_call_the_approved_entry(self):
        profile = dict(PROFILE, entry="main.py")
        command = """import subprocess, sys
result = subprocess.run([sys.executable, "-B", "main.py", "7"], capture_output=True, check=True)
print(result.stdout.decode().strip())
"""
        self.assertEqual(self.validate(client(command), profile), [client(command)])
        with self.assertRaises(ValueError):
            self.validate(client(command.replace("main.py", "other.py")), profile)

    def test_previous_clients_are_revalidated_and_cannot_be_substituted(self):
        with tempfile.TemporaryDirectory() as work:
            before, after = Path(work) / "before", Path(work) / "after"
            for tree in (before, after):
                tree.mkdir()
                (tree / "timmy_regressions.json").write_bytes(canonical([PYTHON_CLIENT]))
            self.assertEqual(permanent_cases(before, after, [], PROFILE),
                             [dict(PYTHON_CLIENT, case="previous-0")])
            changed = dict(PYTHON_CLIENT, args=["print(9)"])
            (after / "timmy_regressions.json").write_bytes(canonical([changed]))
            with self.assertRaises(ValueError):
                permanent_cases(before, after, [], PROFILE)
            (before / "timmy_regressions.json").write_bytes(canonical([changed]))
            with self.assertRaises(ValueError):
                permanent_cases(before, after, [], PROFILE)

    def test_invalid_source_stops_before_starting_any_process(self):
        with tempfile.TemporaryDirectory() as work, patch("gate.runner._Sandbox") as sandbox:
            results = runner.run(Path(work), PROFILE, [dict(PYTHON_CLIENT, args=["print(9)"])])
            self.assertEqual([row["status"] for row in results], ["BLOCKED"] * 3)
            sandbox.assert_not_called()

    def test_only_large_go_projects_get_a_larger_build_budget(self):
        profile = dict(PROFILE, language="go", entry=".", required_tests=["example.org/rates:TestTotal"])
        for size, memory, scratch, budgets in ((1, "1g", "512m", [45, 45]),
                                                (10 * 1024 * 1024 + 1, "3g", "2g", [180, 300])):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as work, \
                    patch("gate.runner._control", return_value="exited 0 false ") as docker, \
                    patch("gate.runner._capture", return_value=CompletedProcess([], 0, b"", b"")) as capture:
                root = Path(work)
                with (root / "data").open("wb") as stream:
                    stream.truncate(size)
                runner.run(root, profile, [])
                options = docker.call_args_list[0].args
                self.assertIn(f"--memory={memory}", options)
                self.assertIn(f"--memory-swap={memory}", options)
                self.assertIn(f"--tmpfs=/scratch:rw,exec,nosuid,nodev,size={scratch}", options)
                self.assertIn("--network=none", options)
                self.assertIn("--read-only", options)
                self.assertCountEqual([call.kwargs["timeout_seconds"] for call in capture.call_args_list], budgets)

    def test_private_umask_keeps_container_project_traversable(self):
        copied = []

        def control(action, *args):
            if action == "cp" and args[-1].endswith(":/project"):
                project = Path(args[0])
                copied.extend(path.stat().st_mode & 0o777 for path in (
                    project, project / "internal", project / "internal/logger", project / "internal/logger/log.go",
                ))
            return "exited 0 false "

        profile = dict(PROFILE, language="go", entry="internal/logger", required_tests=[])
        with tempfile.TemporaryDirectory() as work, patch("gate.runner._control", side_effect=control), \
                patch("gate.runner._capture", return_value=CompletedProcess([], 0, b"", b"")):
            root = Path(work)
            package = root / "internal/logger"
            package.mkdir(parents=True, mode=0o700)
            (package / "log.go").write_text("package logger\n")
            previous = os.umask(0o077)
            try:
                runner.run(root, profile, [])
            finally:
                os.umask(previous)
            self.assertEqual(package.stat().st_mode & 0o777, 0o700)
        self.assertEqual(copied, [0o755, 0o755, 0o755, 0o444])

    def test_client_volumes_are_removed_before_the_next_case(self):
        started = set()
        removed = set()
        staged = []

        def control(action, *args):
            if action == "create":
                started.add(args[args.index("--name") + 1])
            elif action == "cp" and args[-1].endswith(":/client/main.py"):
                if staged:
                    self.assertIn(staged[-1], removed)
                staged.append(args[-1].partition(":")[0])
            elif action == "rm":
                removed.add(args[-1])
            elif action == "inspect":
                return "exited 0 false "

        output = CompletedProcess([], 0, b"9\n", b"")
        with tempfile.TemporaryDirectory() as work, patch("gate.runner._control", side_effect=control), \
                patch("gate.runner._capture", return_value=output):
            runner.run(Path(work), PROFILE, [PYTHON_CLIENT, dict(PYTHON_CLIENT, case="second")])
        self.assertEqual(len(staged), 2)
        self.assertEqual(started, removed)

    def test_go_compiler_cache_is_private_to_one_project_run(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", required_tests=[])
        clients = [GO_CLIENT, dict(GO_CLIENT, case="second")]
        caches = []
        commands = {}
        volumes = {}
        removed = set()

        def control(action, *args):
            if action == "create":
                name = args[args.index("--name") + 1]
                volumes[name] = {}
                for arg in args:
                    if arg.startswith("--volume="):
                        volumes[name][arg.split("=")[1]] = name
                    if arg.startswith("--volumes-from="):
                        source = arg.split("=")[1].split(":")[0]
                        volumes[name].update(volumes[source])
                commands[name] = args[args.index("--entrypoint") + 1:]
            elif action == "rm":
                removed.add(args[-1])
            elif action == "inspect":
                return "exited 0 false "

        def capture(argv, *, timeout_seconds):
            name = argv[-1]
            command = commands[name]
            if command[0] == "go" and command[2] == "build":
                self.assertIn("/go-cache", volumes[name])
                caches.append(volumes[name]["/go-cache"])
                self.assertNotIn(caches[-1], removed)
            else:
                self.assertNotIn("/go-cache", volumes[name])
            stdout = b"/project/pkg/price\tprice\texample.org/rates/pkg/price\n" if command[0] == "go" and command[2] == "list" else b"9"
            return CompletedProcess(argv, 0, stdout, b"")

        with tempfile.TemporaryDirectory() as work, patch("gate.runner._control", side_effect=control), \
                patch("gate.runner._capture", side_effect=capture):
            for run in range(2):
                rows = runner.run(Path(work), profile, clients)
                self.assertEqual([row["status"] for row in rows[2:]], ["PASS", "PASS"], rows)
                self.assertEqual(set(commands), removed)
                self.assertEqual(len(caches), 3 * (run + 1))
                self.assertEqual(len(set(caches[-3:])), 1)
        self.assertEqual(len(set(caches)), 2)

    def test_large_project_preview_uses_a_private_compiler_cache(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", required_tests=[])
        with tempfile.TemporaryDirectory() as work, patch("gate.runner._copy_project", return_value=True), \
                patch("gate.runner._control", return_value="exited 0 false "), \
                patch("gate.runner._capture", return_value=CompletedProcess([], 0, b"", b"")), \
                patch("gate.runner._Sandbox._create", side_effect=["source", "compiler", "build", "tests"]) as create, \
                patch("gate.runner._tests", return_value={"id": "tests", "status": "PASS", "evidence": {}}):
            rows = runner.run(Path(work), profile, [])
        self.assertEqual([row["status"] for row in rows], ["PASS", "PASS"])
        build, = [call for call in create.call_args_list if call.args[0][:2] == ["go", "build"]]
        self.assertIn("--volumes-from=compiler:rw", build.args[1])
        self.assertEqual(build.kwargs["cache"], "/go-cache/out")

    def test_large_go_tests_keep_compiler_cache_private_and_outside_scratch(self):
        from contextlib import ExitStack

        with tempfile.TemporaryDirectory() as work, ExitStack() as cleanup, \
                patch("gate.runner._control", return_value="exited 0 false "), \
                patch("gate.runner._capture", return_value=CompletedProcess([], 0, b"", b"")) as capture:
            sandbox = runner._Sandbox("image", Path(work) / "project", cleanup, large_go=True, source="source",
                                      go_cache="compiler")
            with patch.object(sandbox, "_output_volume", side_effect=["test-1", "test-2"]) as allocate, \
                    patch.object(sandbox, "_create", return_value="sandbox") as create:
                for number in (1, 2):
                    sandbox.execute(["go", "test", "./pkg"])
                    self.assertEqual(capture.call_args.kwargs["timeout_seconds"], 300)
                    mounts = create.call_args.args[1]
                    self.assertIn(f"--volumes-from=test-{number}:rw", mounts)
                    self.assertNotIn("--volumes-from=compiler:rw", mounts)
                    self.assertEqual(create.call_args.kwargs["cache"], "/go-test-cache/out")
                sandbox.execute(["go", "build", "./pkg"])
                self.assertEqual(capture.call_args.kwargs["timeout_seconds"], 180)
                self.assertIn("--volumes-from=compiler:rw", create.call_args.args[1])
                self.assertEqual(allocate.call_count, 2)

    def test_subtest_evidence_requires_the_complete_parent_and_outcomes(self):
        name, = PROFILE["required_tests"]
        report = dict(passed=[name], started=[name], failed=[], errors=0, skips=0, count=1,
                      subtests={name: ["pass", "pass"]})
        events = [{"start": name}, {"subpass": name}, {"subpass": name}]

        def parse(rows):
            return python_cli.test_report(b"\n".join(map(canonical, rows)), [name])

        status, evidence = parse([*events, report])
        self.assertEqual(status, "PASS")
        self.assertEqual(evidence["discovered"], [name])
        for rows in (events, [*events[1:], report], [*events[:-1], report],
                     [*events, dict(report, subtests=True)], [*events, dict(report, count=2)],
                     [events[0], {"subfail": name}, events[2], dict(report, subtests={name: ["fail", "pass"]})]):
            with self.subTest(rows=rows):
                status, evidence = parse(rows)
                self.assertEqual(status, "BLOCKED")
                self.assertIn(name, evidence["observed_tests"])


class ProjectIntegration(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.before = Path(work.name) / "before"
        self.after = Path(work.name) / "after"
        self.before.mkdir()
        self.after.mkdir()

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_stable_failure_reports_values_across_independent_processes(self):
        name = "example.org/dispatch:TestDelivery"
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[name])
        for root, quantity in ((self.before, 2), (self.after, 3)):
            (root / "go.mod").write_text("module example.org/dispatch\n\ngo 1.24\n")
            (root / "delivery.go").write_text(f"""package dispatch
type Parcel struct {{ Quantity int }}
func Delivery() *Parcel {{ return &Parcel{{Quantity: {quantity}}} }}
""")
        test = self.after / "delivery_test.go"
        test.write_text("""package dispatch
import "testing"
func TestDelivery(t *testing.T) {
    parcel := Delivery()
    if parcel == nil { t.Fatal("missing parcel") }
    if parcel.Quantity != 3 { t.Fatalf("quantity = %d, want 3", parcel.Quantity) }
}
""")

        def replay():
            _, tests = runner.run(self.after, profile, [], baseline=self.before, regressions=[name])
            self.assertEqual(tests["status"], "PASS", tests)
            original = tests["evidence"]["baseline_regression"]
            self.assertEqual(original["status"], "FAIL", original)
            self.assertEqual(original["evidence"]["failed"], [name])
            self.assertIn(name, original["evidence"]["diagnostics"])
            return baseline_identity(original)

        first = replay()
        self.assertEqual(first, replay())
        (self.before / "delivery.go").write_text("package dispatch\ntype Parcel struct { Quantity int }\n"
                                                "func Delivery() *Parcel { return &Parcel{Quantity: 1} }\n")
        self.assertNotEqual(first, replay())

    @unittest.skipUnless(PYTHON_IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_python_package_import_and_fresh_scratch_per_client(self):
        profile = dict(PROFILE, image=PYTHON_IMAGE)
        for tree, tax in ((self.before, 1), (self.after, 2)):
            package = tree / "route"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "tax.py").write_text(f"tax = {tax}\n")
            (package / "price.py").write_text("from .tax import tax\ndef total(value): return value + tax\n")
            (tree / "test_total.py").write_text("""import unittest
from route.price import total
class Price(unittest.TestCase):
    def test_tax(self):
        self.assertEqual(total(3), 5)
""")
        probe = client("""from pathlib import Path
from route.price import total
marker = Path("/scratch/seen")
assert not marker.exists()
marker.touch()
assert not Path("/project/route/price.py").stat().st_mode & 0o222
print(total(7))
""")
        checks = [probe, dict(probe, case="repeat")]
        results = runner.run(self.after, profile, checks, baseline=self.before, regressions=profile["required_tests"])
        self.assertEqual([row["status"] for row in results], ["PASS"] * 4, results)
        self.assertEqual(results[1]["evidence"]["baseline_regression"]["evidence"]["failed"],
                         profile["required_tests"])
        self.assertFalse((self.after / "seen").exists())

    @unittest.skipUnless(PYTHON_IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_python_import_inside_the_named_test_detects_an_absent_api(self):
        profile = dict(PROFILE, image=PYTHON_IMAGE, entry="price.py")
        (self.before / "price.py").write_text("tax = 2\n")
        (self.after / "price.py").write_text("tax = 2\ndef total(value): return value + tax\n")
        (self.after / "test_total.py").write_text("""import unittest
class Price(unittest.TestCase):
    def test_tax(self):
        from price import total
        self.assertEqual(total(3), 5)
""")
        check = client("from price import total\nprint(total(7))\n")
        before = runner.run(self.before, dict(profile, required_tests=[]), [check])
        self.assertEqual(before[-1]["evidence"]["missing_symbols"], ["total"])
        results = runner.run(self.after, profile, [check], baseline=self.before, regressions=profile["required_tests"])
        self.assertEqual([row["status"] for row in results], ["PASS"] * 3, results)
        proof = results[1]["evidence"]["baseline_regression"]["evidence"]
        self.assertEqual(proof["missing_declarations"], {profile["required_tests"][0]: ["total"]})

    @unittest.skipUnless(PYTHON_IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_python_subtests_pass_and_fail_as_one_named_regression(self):
        profile = dict(PROFILE, image=PYTHON_IMAGE, entry="price.py")
        name, = profile["required_tests"]
        (self.before / "price.py").write_text("def total(value): return value\n")
        (self.after / "price.py").write_text("def total(value): return value + 2\n")
        (self.after / "test_total.py").write_text("""import unittest
from price import total

class Price(unittest.TestCase):
    def test_tax(self):
        for amount in (0, 3, 7):
            with self.subTest(amount=amount):
                self.assertEqual(total(amount), amount + 2)
""")
        results = runner.run(self.after, profile, [], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in results], ["PASS", "PASS"], results)
        evidence = results[1]["evidence"]
        self.assertEqual(evidence["passed"], [name])
        self.assertEqual(evidence["count"], 1)
        self.assertEqual(evidence["subtests"], {name: ["pass"] * 3})
        replay = evidence["baseline_regression"]
        self.assertEqual(replay["status"], "FAIL")
        self.assertEqual(replay["evidence"]["failed"], [name])
        self.assertEqual(replay["evidence"]["failure_count"], 1)
        self.assertEqual(replay["evidence"]["subtests"], {name: ["fail"] * 3})

    @unittest.skipUnless(PYTHON_IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_python_subtest_skip_error_dependency_and_interruption_preserve_parent(self):
        profile = dict(PROFILE, image=PYTHON_IMAGE, entry="price.py")
        name, = profile["required_tests"]
        (self.after / "price.py").write_text("def total(value): return value + 2\n")
        for action, status, key in (
            ('self.skipTest("disabled")', "BLOCKED", "skipped"),
            ("raise ValueError", "FAIL", "errors"),
            ("import unavailable_dependency", "BLOCKED", "missing_dependencies"),
            ("os._exit(0)", "BLOCKED", "observed_tests"),
        ):
            with self.subTest(action=action):
                (self.after / "test_total.py").write_text(f"""import os
import unittest
from price import total

class Price(unittest.TestCase):
    def test_tax(self):
        with self.subTest(amount=0):
            self.assertEqual(total(0), 2)
        with self.subTest(amount=3):
            {action}
""")
                result = runner.run(self.after, profile, [])[1]
                self.assertEqual(result["status"], status, result)
                self.assertEqual(result["evidence"][key], [name])
                self.assertNotIn("failed", result["evidence"])

    @unittest.skipUnless(PYTHON_IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_python_baseline_exception_is_not_a_sensitive_assertion(self):
        profile = dict(PROFILE, image=PYTHON_IMAGE, entry="price.py")
        name, = profile["required_tests"]
        (self.before / "price.py").write_text("def total(value): raise NotImplementedError\n")
        (self.after / "price.py").write_text("def total(value): return value + 2\n")
        for body in ("self.assertEqual(price.total(3), 5)",
                     "with self.subTest(amount=3): self.assertEqual(price.total(3), 5)"):
            with self.subTest(body=body):
                (self.after / "test_total.py").write_text(f"""import unittest
import price

class Price(unittest.TestCase):
    def test_tax(self):
        {body}
""")
                result = runner.run(self.after, profile, [], baseline=self.before, regressions=[name])[1]
                self.assertEqual(result["status"], "BLOCKED", result)
                replay = result["evidence"]["baseline_regression"]
                self.assertEqual(replay["status"], "FAIL")
                self.assertEqual(replay["evidence"]["errors"], [name])
                self.assertNotIn("failed", replay["evidence"])
                self.assertNotIn("missing_declarations", replay["evidence"])

    @unittest.skipUnless(PYTHON_IMAGE, "requires TIMMY_GATE_PYTHON_IMAGE")
    def test_python_missing_api_cannot_hide_a_second_error_in_the_same_test(self):
        profile = dict(PROFILE, image=PYTHON_IMAGE, entry="price.py")
        name, = profile["required_tests"]
        (self.before / "price.py").write_text("def total(value): raise NotImplementedError\n")
        (self.after / "price.py").write_text("def total(value): return value + 2\ndef rebate(value): return value - 2\n")
        for methods in (("total", "rebate"), ("rebate", "total")):
            with self.subTest(methods=methods):
                (self.after / "test_total.py").write_text(f"""import unittest
import price

class Price(unittest.TestCase):
    def test_tax(self):
        for method in {methods!r}:
            with self.subTest(method=method):
                getattr(price, method)(3)
""")
                result = runner.run(self.after, profile, [], baseline=self.before, regressions=[name])[1]
                self.assertEqual(result["status"], "BLOCKED", result)
                proof = result["evidence"]["baseline_regression"]["evidence"]
                self.assertEqual(proof["errors"], [name])
                self.assertNotIn("missing_declarations", proof)
                self.assertNotIn("failed", proof)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_nested_call_uses_the_declaration_from_the_imported_package(self):
        target = "example.org/codec"
        name = f"{target}:TestRoundTrip"
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[name],
                       public_interface=f"{target}.Decode(value string) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text(f"module {target}\n\ngo 1.24\n")
            (tree / "wire").mkdir()
            (tree / "wire/wire.go").write_text("""package wire
func Read() (string, error) { return "", nil }
func Encode() string { return "7" }
""")
            (tree / "smoke_test.go").write_text('package codec\nimport "testing"\nfunc TestSmoke(t *testing.T) {}\n')
        (self.after / "wire/wire.go").write_text("""package wire
func Read() string { return "7" }
func Encode() string { return "7" }
""")
        (self.before / "codec.go").write_text("""package codec
func Decode() int { return 0 }
func Read() (string, error) { return "", nil }
func Encode() string { return "7" }
""")
        (self.after / "codec.go").write_text("""package codec
func Decode(value string) int { return len(value) }
func Read() string { return "7" }
func Encode() string { return "7" }
""")
        for argument, expected in (("lib.Read()", None), ("api.Read()", None),
                                   ("api.Encode()", "Decode"), ("lib.Encode()", "Decode"),
                                   ("\n    lib.Read(),\n", None), ("\n    api.Read(),\n", None)):
            with self.subTest(argument=argument):
                imports = f'import api "{target}"\n'
                if argument.strip().startswith("lib."):
                    imports += f'import lib "{target}/wire"\n'
                call = f"api.Decode({argument})"
                probe = client(f'package main\nimport "fmt"\n{imports}func main() {{ fmt.Print({call}) }}\n')
                before = runner.run(self.before, dict(profile, required_tests=[]), [probe])[-1]
                self.assertEqual(before["status"], "FAIL", before)
                (self.after / "codec_test.go").write_text(
                    f'package codec_test\nimport "testing"\n{imports}func TestRoundTrip(t *testing.T) {{\n'
                    f'    if {call} != 1 {{ t.Fatal("wrong size") }}\n}}\n')
                results = runner.run(self.after, profile, [], baseline=self.before, regressions=[name])
                proof = results[1]["evidence"]["baseline_regression"]["evidence"]
                with self.subTest(path="client"):
                    self.assertEqual(before["evidence"].get("missing_symbols"), [expected] if expected else None)
                if expected:
                    self.assertEqual(proof["missing_declarations"], {name: [expected]})
                    self.assertEqual(proof["declaration_keys"], {name: [f"{target}:{expected}"]})
                    self.assertEqual(before["evidence"]["declaration_keys"], [f"{target}:{expected}"])
                else:
                    self.assertEqual(results[1]["status"], "BLOCKED", results)
                    self.assertNotIn("missing_declarations", proof)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_changed_go_signature_is_observed_by_test_and_independent_client(self):
        name = "example.org/rates/pkg/price:TestTotal"
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates/pkg/price.Total(value int) (int, error)")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            (tree / "pkg/price").mkdir(parents=True)
            (tree / "pkg/price/tax.go").write_text("package price\nconst tax = 2\n")
            (tree / "pkg/price/smoke_test.go").write_text("""package price
import "testing"
func TestSmoke(t *testing.T) {
    if tax != 2 { t.Fatal(tax) }
}
""")
        (self.before / "pkg/price/price.go").write_text("package price\nfunc Total() int { return 0 }\n")
        (self.after / "pkg/price/price.go").write_text(
            "package price\nfunc Total(value int) (int, error) { return value + tax, nil }\n")
        (self.after / "pkg/price/price_test.go").write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    amount, err := Total(3)
    if err != nil || amount != 5 { t.Fatal("wrong total") }
}
""")
        probe = client(GO_CLIENT["args"][0].replace("fmt.Print(price.Total(7))",
                                                    "value, err := price.Total(7)\n    if err == nil { fmt.Print(value) }"))
        before = runner.run(self.before, dict(profile, required_tests=[]), [probe])
        self.assertEqual([row["status"] for row in before], ["PASS", "PASS", "FAIL"], before)
        self.assertEqual(set(before[-1]["evidence"]["missing_symbols"]), {"Total"})
        results = runner.run(self.after, profile, [probe], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in results], ["PASS"] * 3, results)
        proof = results[1]["evidence"]["baseline_regression"]["evidence"]
        self.assertEqual(set(proof["missing_declarations"][name]), {"Total"})

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_undefined_client_name_does_not_hide_an_existing_go_function(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[],
                       public_interface="example.org/rates/pkg/price.Total(value int) int")
        (self.before / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
        package = self.before / "pkg/price"
        package.mkdir(parents=True)
        (package / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
        (package / "price_test.go").write_text('package price\nimport "testing"\nfunc TestTotal(t *testing.T) {}\n')
        bad = client(GO_CLIENT["args"][0].replace("price.Total(7)", "price.Total(7), Total(7)"))
        aliased = dict(bad, case="alias", args=['''package main
import (
    price "fmt"
    real "example.org/rates/pkg/price"
)
func main() {
    price.Print(real.Total(7), price.Total(7))
}
'''])
        unqualified, foreign = runner.run(self.before, profile, [bad, aliased])[-2:]
        for row in (unqualified, foreign):
            self.assertEqual(row["status"], "FAIL", row)
            self.assertNotIn("absent_symbols", row["evidence"])
        self.assertEqual(unqualified["evidence"]["missing_symbols"], ["Total"])
        self.assertTrue(foreign["evidence"]["client_call_error"])
        self.assertIn("price.Total", foreign["evidence"]["reason"])
        self.assertNotIn("missing_symbols", foreign["evidence"])

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_build_checks_changed_production_callers_outside_entry(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE,
                       required_tests=["example.org/rates/pkg/price:TestTotal"])
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / "pkg/price"
            package.mkdir(parents=True)
            (package / "price.go").write_text("package price\nfunc Total(value int) int { return value+2 }\n")
            (package / "price_test.go").write_text(
                'package price\nimport "testing"\nfunc TestTotal(t *testing.T) { if Total(7)!=9 { t.Fatal() } }\n')
            (tree / "caller").mkdir()
            (tree / "unchanged").mkdir()
            (tree / "unchanged/unused.go").write_text("package unused\nvar _ = missing\n")
        call = self.after / "caller/quote.go"
        call.write_text('package caller\nimport "example.org/rates/pkg/price"\nvar _ = price.Total()\n')
        results = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before)
        self.assertEqual([row["status"] for row in results], ["FAIL", "PASS", "BLOCKED"], results)
        self.assertEqual(results[0]["evidence"]["build_locations"], ["caller/quote.go:3:9"])
        call.write_text(call.read_text().replace("Total()", "Total(7)"))
        results = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before)
        self.assertEqual([row["status"] for row in results], ["PASS"] * 3, results)
        self.assertIn("./caller", results[0]["evidence"]["command"])

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_public_regression_in_consumer_keeps_optional_provider_tests_intact(self):
        profile = dict(PROFILE, language="go", entry="checkout", image=GO_IMAGE,
                       required_tests=["example.org/shop/checkout:TestCart"])
        for root in (self.before, self.after):
            (root / "go.mod").write_text("module example.org/shop\n\ngo 1.24\n")
            (root / "checkout").mkdir()
            (root / "prices").mkdir()
            (root / "checkout/cart.go").write_text("""package checkout
import "example.org/shop/prices"
func Cart() int { return prices.Total(7) }
""")
            (root / "checkout/cart_test.go").write_text("""package checkout
import "testing"
func TestCart(t *testing.T) { if Cart() != 9 { t.Fatal("wrong total") } }
""")
            (root / "prices/total.go").write_text("package prices\nfunc Total(n int) int { return n+2 }\n")
            (root / "prices/live_test.go").write_text("""package prices
import (
    "os"
    "testing"
)
func TestLive(t *testing.T) {
    if os.Getenv("SHOP_ENDPOINT") == "" { t.SkipNow() }
}
""")
        contract = """package checkout_test
import (
    "testing"

    "example.org/shop/prices"
)
func TestQuote(t *testing.T) {
    if prices.Total(0) != 2 { t.Fatal("wrong quote") }
}
"""
        misplaced = self.after / "prices/quote_test.go"
        misplaced.write_text(contract.replace("checkout_test", "prices_test"))
        test = runner.run(self.after, profile, [], baseline=self.before)[1]
        self.assertEqual(test["status"], "BLOCKED", test)
        self.assertEqual(test["evidence"]["skipped"], ["example.org/shop/prices:TestLive"])
        misplaced.unlink()
        (self.after / "checkout/quote_test.go").write_text(contract)
        test = runner.run(self.after, profile, [], baseline=self.before)[1]
        self.assertEqual(test["status"], "PASS", test)
        self.assertIn("example.org/shop/checkout:TestQuote", test["evidence"]["passed"])
        self.assertEqual((self.after / "prices/live_test.go").read_bytes(),
                         (self.before / "prices/live_test.go").read_bytes())

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_preview_respects_module_language_version_in_test_files(self):
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[])
        for root in (self.before, self.after):
            (root / "go.mod").write_text("module example.org/dispatch\n\ngo 1.25\n")
            (root / "dispatch.go").write_text("package dispatch\n")
        path = self.after / "dispatch_test.go"

        def preview(literal):
            path.write_text(f"""package dispatch
import "testing"
type Count struct{{ Total int }}
type Report struct{{ Count }}
func TestReport(t *testing.T) {{
    report := {literal}
    if report.Total != 3 {{ t.Fatal(report) }}
}}
""")
            return runner.preview_go_test(self.after, profile, self.before, ".:TestReport")

        incompatible = preview("Report{Total: 3}")
        self.assertNotEqual(incompatible["status"], "PASS")
        locations = incompatible["evidence"]["build_locations"]
        self.assertTrue(any(line.startswith("dispatch_test.go:") for line in locations))
        clean = preview("Report{Count: Count{Total: 3}}")
        self.assertEqual(clean["status"], "PASS", clean)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_preview_checks_shutdown_with_abandoned_receiver(self):
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[])
        for root in (self.before, self.after):
            (root / "go.mod").write_text("module example.org/dispatch\n\ngo 1.25\n")
            (root / "dispatch.go").write_text("package dispatch\n")
        path = self.after / "dispatch_test.go"
        source = """package dispatch

import (
    "context"
    "testing"
    "time"
)

func TestShutdown(t *testing.T) {
    ctx, cancel := context.WithCancel(t.Context())
    defer cancel()
    started := make(chan struct{})
    done := make(chan struct{})
    replies := make(chan int)
    go func() {
        defer close(done)
        close(started)
        select {
        case replies <- 3:
        case <-ctx.Done():
        }
    }()
    <-started
    cancel()
    select {
    case <-done:
    case <-time.After(time.Second):
        t.Fatal("sender did not stop")
    }
}
"""

        def preview(code):
            path.write_text(code)
            return runner.preview_go_test(self.after, profile, self.before, ".:TestShutdown")

        blocked = preview(source.replace("case <-ctx.Done():", "case <-context.WithoutCancel(ctx).Done():"))
        self.assertEqual(blocked["status"], "FAIL", blocked)
        self.assertIn("example.org/dispatch:TestShutdown", blocked["evidence"]["failures"])
        clean = preview(source)
        self.assertEqual(clean["status"], "PASS", clean)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_preview_runs_an_exact_test_in_a_changed_go_package(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE,
                       required_tests=["example.org/rates/pkg/price:TestTotal"])
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            (tree / "caller").mkdir()
            (tree / "caller/quote.go").write_text("package caller\nconst price = 7\n")
            (tree / "caller/quote_test.go").write_text("""package caller
import "testing"
func TestQuote(t *testing.T) { if price != 9 { t.Fatal(price) } }
func TestPrice(t *testing.T) { if price < 1 { t.Fatal(price) } }
func TestQuoteLive(t *testing.T) { t.Fatal("requires a service") }
func TestSkipped(t *testing.T) { t.Skip("offline") }
""")

        def preview(name):
            return runner.preview_go_test(self.after, profile, self.before, name)

        with self.assertRaises(ValueError):
            preview("caller:TestQuote")
        (self.after / "caller/quote.go").write_text("package caller\nconst price = 8\n")
        for name in ("../caller:TestQuote", "caller:Test.*", "caller:TestQuote/part", "caller:TestQuote|TestSkipped"):
            with self.assertRaises(ValueError):
                preview(name)
        self.assertEqual(preview("caller:TestQuote")["status"], "FAIL")
        (self.after / "caller/quote.go").write_text("package caller\nconst price = 9\n")
        result = preview("caller:TestQuote")
        self.assertEqual(result["status"], "PASS", result)
        self.assertEqual(result["evidence"]["passed"], ["example.org/rates/caller:TestQuote"])
        self.assertEqual(preview("caller:TestMissing")["status"], "BLOCKED")
        self.assertEqual(preview("caller:TestSkipped")["status"], "BLOCKED")
        pair = preview("caller:TestQuote,TestPrice")
        self.assertEqual(pair["status"], "PASS", pair)
        self.assertEqual(pair["evidence"]["passed"], ["example.org/rates/caller:TestPrice",
                                                     "example.org/rates/caller:TestQuote"])
        self.assertEqual(preview("caller:TestQuote,TestMissing")["status"], "BLOCKED")
        self.assertEqual(preview("caller:TestQuote,TestSkipped")["status"], "BLOCKED")
        self.assertEqual(preview("caller:TestQuote,TestQuoteLive")["status"], "FAIL")
        for invalid in ("caller:TestQuote,", "caller:TestQuote,Test.*", "caller:TestQuote,TestQuote",
                        "caller:TestQuote,../other:TestPrice"):
            with self.assertRaises(ValueError):
                preview(invalid)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_extra_package_only_discounts_unconditionally_disabled_originals(self):
        required = "example.org/shop:TestCart"
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[required])
        for root in (self.before, self.after):
            (root / "go.mod").write_text("module example.org/shop\n\ngo 1.24\n")
            (root / "cart.go").write_text("package shop\n")
            (root / "cart_test.go").write_text('package shop\nimport "testing"\nfunc TestCart(t *testing.T) {}\n')
            (root / "stock").mkdir()
            (root / "stock/stock.go").write_text("package stock\n")
            (root / "stock/stock_test.go").write_text("""package stock
import "testing"
func TestArchive(test *testing.T) {
    // Requires an external service.
    test.Skip()
    test.Fatal("inactive")
}
func TestActive(t *testing.T) {}
""")
        added = self.after / "stock/local_test.go"

        def check(body):
            added.write_text('package stock\nimport "testing"\nfunc TestLocal(t *testing.T) {' + body + '}\n')
            return runner.run(self.after, profile, [], baseline=self.before)[1]

        result = check("")
        self.assertEqual(result["status"], "PASS", result)
        evidence = result["evidence"]
        self.assertEqual(evidence["inactive"], ["example.org/shop/stock:TestArchive"])
        self.assertCountEqual(evidence["passed"], [required, "example.org/shop/stock:TestActive",
                                                   "example.org/shop/stock:TestLocal"])
        self.assertEqual(check("t.Skip()")["status"], "BLOCKED")
        self.assertEqual(check('t.Fatal("broken")')["status"], "FAIL")
        for root in (self.before, self.after):
            path = root / "stock/stock_test.go"
            path.write_text(path.read_text().replace("test.Skip()", "if true { test.Skip() }"))
        self.assertEqual(check("")["status"], "BLOCKED")

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_extra_package_compares_original_tests_without_the_new_test(self):
        profile = dict(PROFILE, language="go", entry="price", image=GO_IMAGE,
                       required_tests=["example.org/shop/price:TestPrice"])
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/shop\n\ngo 1.24\n")
            (tree / "price").mkdir()
            (tree / "price/price_test.go").write_text(
                'package price\nimport "testing"\nfunc TestPrice(t *testing.T) {}\n')
            (tree / "inventory").mkdir()
            (tree / "inventory/stock.go").write_text('package inventory\nconst file = "stock.txt"\n')
            (tree / "inventory/stock_test.go").write_text("""package inventory
import ("os"; "testing")
func TestStock(t *testing.T) {
    t.Log("started")
    t.Run("read", func(t *testing.T) {
        data, err := os.ReadFile(file)
        if err != nil { t.Fatal(err) }
        if string(data) != "7" { t.Fatal("wrong quantity") }
    })
}
""")
        (self.after / "inventory/local_test.go").write_text(
            'package inventory\nimport "testing"\nfunc TestLocal(t *testing.T) {}\n')
        stock = "example.org/shop/inventory:TestStock/read"
        local = "example.org/shop/inventory:TestLocal"

        def check():
            return runner.run(self.after, profile, [], baseline=self.before)[1]

        report = check()
        self.assertEqual(report["status"], "FAIL", report)
        proof = report["evidence"]
        self.assertCountEqual(proof["observed_dirs"], ["price", "inventory"])
        self.assertIn(local, proof["passed"])
        original = proof["package_baselines"]["inventory"]["result"]
        self.assertEqual(original["status"], "FAIL")
        self.assertIn(stock, original["evidence"]["failures"])
        self.assertNotIn(local, original["evidence"]["discovered"])
        self.assertEqual(proof["test_comparison"][stock], "same_failure")

        (self.after / "inventory/stock.txt").write_text("8")
        proof = check()["evidence"]
        self.assertEqual(proof["test_comparison"][stock], "different_failure")
        self.assertEqual(proof["test_comparison"][stock.rpartition("/")[0]], "unknown")
        (self.before / "inventory/stock.txt").write_text("7")
        self.assertEqual(check()["evidence"]["test_comparison"][stock], "regression")
        (self.after / "inventory/stock.txt").write_text("7")
        report = check()
        self.assertEqual(report["status"], "PASS", report)
        self.assertIn(stock, report["evidence"]["passed"])
        self.assertNotIn("package_baselines", report["evidence"])

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_runs_new_tests_in_a_second_package(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE,
                       required_tests=["example.org/rates/pkg/price:TestTotal"])
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            (tree / "pkg/price").mkdir(parents=True)
            (tree / "pkg/price/price.go").write_text("package price\nfunc Total(value int) int { return value+2 }\n")
            (tree / "pkg/price/price_test.go").write_text(
                'package price\nimport "testing"\nfunc TestTotal(t *testing.T) { if Total(7)!=9 { t.Fatal() } }\n')
            (tree / "caller").mkdir()
            (tree / "caller/quote.go").write_text("package caller\n")
        test = self.after / "caller/quote_test.go"
        test.write_text('package caller\nimport "testing"\nfunc TestQuote(t *testing.T) { t.Fatal("wrong") }\n')
        report = runner.run(self.after, profile, [], baseline=self.before)[1]
        self.assertEqual(report["status"], "FAIL", report)
        self.assertEqual(report["evidence"]["failures"], ["example.org/rates/caller:TestQuote"])
        self.assertCountEqual(report["evidence"]["observed_dirs"], ["pkg/price", "caller"])
        test.write_text(test.read_text().replace('t.Fatal("wrong")', 't.Log("ok")'))
        report = runner.run(self.after, profile, [], baseline=self.before)[1]
        self.assertEqual(report["status"], "PASS", report)
        self.assertIn("example.org/rates/caller:TestQuote", report["evidence"]["passed"])
        test.write_text(test.read_text().replace('t.Log("ok")', 't.Skip("missing input")'))
        report = runner.run(self.after, profile, [], baseline=self.before)[1]
        self.assertEqual(report["status"], "BLOCKED", report)
        self.assertEqual(report["evidence"]["package_baselines"]["caller"], {"absence": "no_tests"})
        self.assertEqual(report["evidence"]["test_comparison"], {"example.org/rates/caller:TestQuote": "new_test"})

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_library_and_missing_declaration_on_original(self):
        name = "example.org/rates/pkg/price:TestTotal"
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates/pkg/price.Total(value int) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / "pkg/price"
            package.mkdir(parents=True)
            (package / "tax.go").write_text("package price\n\nconst tax = 2\n")
            (package / "tax_test.go").write_text("""package price
import "testing"
func TestTax(t *testing.T) {
    if tax != 2 { t.Fatal(tax) }
}
""")
        package = self.after / "pkg/price"
        (package / "price.go").write_text("package price\n\nfunc Total(value int) int { return value + tax }\n")
        (package / "price_test.go").write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    if Total(3) != 5 { t.Fatal("wrong total") }
}
""")
        before = runner.run(self.before, dict(profile, required_tests=[]), [GO_CLIENT])
        self.assertEqual([row["status"] for row in before], ["PASS", "PASS", "FAIL"], before)
        self.assertEqual(before[-1]["evidence"]["missing_symbols"], ["Total"])
        self.assertEqual(before[-1]["evidence"]["absent_symbols"], ["Total"])
        results = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in results], ["PASS"] * 3, results)
        proof = results[1]["evidence"]["baseline_regression"]["evidence"]
        self.assertEqual(proof["failed"], [name])
        self.assertEqual(proof["missing_declarations"], {name: ["Total"]})
        self.assertNotIn(GO_CLIENT["args"][0], canonical(results).decode())
        self.assertFalse((package / "main.go").exists())

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_regression_allows_more_tests_on_the_same_new_api(self):
        name = "example.org/rates/pkg/price:TestTotal"
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates/pkg/price.Total(value int) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / "pkg/price"
            package.mkdir(parents=True)
            (package / "price.go").write_text("package price\n")
        (package / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
        (package / "total_test.go").write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    if Total(7) != 9 { t.Fatal("wrong total") }
}
""")
        extra = package / "edge_test.go"
        extra.write_text("""package price
import "testing"
func TestZero(t *testing.T) {
    if Total(0) != 2 { t.Fatal("wrong zero") }
}
""")
        result = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in result], ["PASS"] * 3, result)
        evidence = result[1]["evidence"]
        self.assertIn("example.org/rates/pkg/price:TestZero", evidence["discovered"])
        replay = evidence["baseline_regression"]["evidence"]
        self.assertEqual(replay["failed"], [name])
        self.assertEqual(replay["missing_declarations"], {name: ["Total"]})
        self.assertEqual(replay["additional_references"], ["edge_test.go:4:8"])
        extra.write_text(extra.read_text().replace("!= 2", "!= 3"))
        failed = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual(failed[1]["status"], "FAIL")
        self.assertIn("example.org/rates/pkg/price:TestZero", failed[1]["evidence"]["failures"])

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_internal_go_package_is_callable_from_the_project_module(self):
        entry = "internal/price"
        profile = dict(PROFILE, language="go", entry=entry, image=GO_IMAGE, required_tests=[],
                       public_interface="example.org/rates/internal/price.Total(value int) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / entry
            package.mkdir(parents=True)
            (package / "tax.go").write_text("package price\n\nconst tax = 2\n")
            (package / "tax_test.go").write_text('package price\nimport "testing"\nfunc TestTax(t *testing.T) {}\n')
        (self.after / entry / "price.go").write_text("package price\nfunc Total(value int) int { return value + tax }\n")
        probe = client(GO_CLIENT["args"][0].replace("pkg/price", entry))
        before = runner.run(self.before, profile, [probe])
        self.assertEqual(before[-1]["evidence"].get("missing_symbols"), ["Total"], before)
        after = runner.run(self.after, profile, [probe])
        self.assertEqual([row["status"] for row in after], ["PASS"] * 3, after)
        self.assertFalse((self.after / ".timmy-client").exists())

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_client_can_use_a_second_declared_package_but_not_an_unlisted_one(self):
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[],
                       public_interface="example.org/rates/pkg/price and example.org/rates/pkg/tax",
                       client_entries=["pkg/tax"])
        (self.after / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
        for name in ("price", "tax", "private"):
            package = self.after / "pkg" / name
            package.mkdir(parents=True)
            (package / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
            (package / "price_test.go").write_text('package price\nimport "testing"\nfunc TestTotal(t *testing.T) {}\n')
        cases = [dict(GO_CLIENT, case=name, args=[GO_CLIENT["args"][0].replace("pkg/price", f"pkg/{name}")])
                 for name in ("price", "tax", "private")]
        results = runner.run(self.after, profile, cases)
        self.assertEqual([row["status"] for row in results], ["PASS", "PASS", "PASS", "PASS", "BLOCKED"], results)
        self.assertIn("does not import", results[-1]["evidence"]["reason"])
        invalid = dict(profile, client_entries=["../private"])
        self.assertEqual(runner.run(self.after, invalid, cases)[0]["status"], "BLOCKED")

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_client_import_typo_is_distinct_from_unavailable_dependencies(self):
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[],
                       public_interface="example.org/rates.Total(value int) int")
        (self.after / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
        (self.after / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
        (self.after / "price_test.go").write_text('package price\nimport "testing"\nfunc TestTotal(t *testing.T) {}\n')
        (self.after / "broken").mkdir()
        (self.after / "broken/price.go").write_text('package price\nimport _ "example.org/rates/pkg/prce"\n')
        imports = {"typo": "example.org/rates/pkg/prce", "external": "example.org/rates-extra/pkg/price",
                   "project": "example.org/rates/broken"}
        probes = [dict(GO_CLIENT, case=name, args=[GO_CLIENT["args"][0].replace("example.org/rates/pkg/price", path)])
                  for name, path in imports.items()]
        results = runner.run(self.after, profile, probes)
        self.assertEqual([row["status"] for row in results], ["PASS", "PASS", "FAIL", "BLOCKED", "BLOCKED"], results)
        evidence = results[2]["evidence"]
        self.assertIs(evidence["client_import_error"], True)
        self.assertNotIn("missing_symbols", evidence)
        self.assertNotIn("observed", evidence)
        for row in results[3:]:
            self.assertNotIn("client_import_error", row["evidence"])

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_go_client_must_import_the_configured_package(self):
        name = "example.org/rates:TestTotal"
        profile = dict(PROFILE, language="go", entry=".", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates.Total(value int) int")
        (self.after / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
        (self.after / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
        (self.after / "price_test.go").write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    if Total(3) != 5 { t.Fatal("wrong total") }
}
""")
        other = client('package main\nimport "fmt"\nfunc main(){ fmt.Print(9) }\n')
        results = runner.run(self.after, profile, [other])
        self.assertEqual([row["status"] for row in results], ["PASS", "PASS", "BLOCKED"], results)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_unattributed_go_errors_are_reported_before_pinning_an_unrun_test(self):
        name = "example.org/rates/pkg/price:TestTotal"
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates/pkg/price.Total(value int) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / "pkg/price"
            package.mkdir(parents=True)
            (package / "price.go").write_text("package price\ntype Config struct{}\n")
        (package / "price.go").write_text("package price\ntype Config struct{ Rate int }\n"
                                           "func Total(value int) int { return value + 2 }\n")
        test = package / "price_test.go"
        test.write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    if Total(7) != 9 { t.Fatal("wrong total") }
    _ = Config{Rate: 2}
}
""")
        result = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in result], ["PASS", "BLOCKED", "PASS"], result)
        evidence = result[1]["evidence"]
        self.assertFalse(evidence.get("discovered") or evidence.get("observed_tests"))
        self.assertEqual(evidence["baseline_regression"]["evidence"]["unattributed_build_errors"],
                         ["price_test.go:5:16"])
        test.write_text(test.read_text().replace("    _ = Config{Rate: 2}\n", ""))
        corrected = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in corrected], ["PASS"] * 3, corrected)
        self.assertEqual(corrected[1]["evidence"]["baseline_regression"]["evidence"]["failed"], [name])

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_two_go_test_packages_do_not_pin_the_uncompiled_integration_fixture(self):
        name = "example.org/rates/pkg/price:TestTotal"
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates/pkg/price.Total(value int) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / "pkg/price"
            package.mkdir(parents=True)
            delivery = tree / "pkg/delivery"
            delivery.mkdir()
            (delivery / "delivery.go").write_text("package delivery\nfunc Base() int { return 9 }\n")
            (package / "price.go").write_text("package price\n")
        (delivery / "delivery.go").write_text("package delivery\nfunc Base() int { return 9 }\n"
                                               "func Submit(int) int { return 9 }\n")
        (package / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
        (package / "price_test.go").write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    if Total(7) != 9 { t.Fatal("wrong total") }
}
""")
        integration = package / "integration_test.go"
        integration.write_text("""package price_test
import ("testing"; "example.org/rates/pkg/delivery")
func TestDelivery(t *testing.T) {
    if delivery.Submit(7) != 9 { t.Fatal("wrong delivery") }
}
""")
        result = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in result], ["PASS", "BLOCKED", "PASS"], result)
        proof = result[1]["evidence"]
        self.assertFalse(proof.get("discovered") or proof.get("observed_tests"))
        errors = proof["baseline_regression"]["evidence"]["unattributed_build_errors"]
        self.assertTrue(any(error.startswith("integration_test.go:4:") for error in errors))
        integration.write_text(integration.read_text().replace("delivery.Submit(7)", "delivery.Base()"))
        corrected = runner.run(self.after, profile, [GO_CLIENT], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in corrected], ["PASS"] * 3, corrected)

    @unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
    def test_compiler_failure_is_not_an_expected_exit_or_a_regression(self):
        name = "example.org/rates/pkg/price:TestTotal"
        profile = dict(PROFILE, language="go", entry="pkg/price", image=GO_IMAGE, required_tests=[name],
                       public_interface="example.org/rates/pkg/price.Total(value int) int")
        for tree in (self.before, self.after):
            (tree / "go.mod").write_text("module example.org/rates\n\ngo 1.24\n")
            package = tree / "pkg/price"
            package.mkdir(parents=True)
            (package / "price.go").write_text("package price\nfunc Total(value int) int { return value + 2 }\n")
        package = self.after / "pkg/price"
        (package / "helper.go").write_text("package price\nfunc helper() int { return 9 }\n")
        (package / "price_test.go").write_text("""package price
import "testing"
func TestTotal(t *testing.T) {
    if helper() != 9 { t.Fatal("wrong total") }
}
""")
        broken = client(GO_CLIENT["args"][0].replace("Total", "Unknown"))
        broken["expect"] = {"exit": 1, "stdout": {"op": "empty"}}
        results = runner.run(self.after, profile, [broken], baseline=self.before, regressions=[name])
        self.assertEqual([row["status"] for row in results], ["PASS", "BLOCKED", "FAIL"], results)


@unittest.skipUnless(GO_IMAGE, "requires TIMMY_GATE_GO_IMAGE")
class GoPackagePreview(unittest.TestCase):
    def setUp(self):
        self.gate = test_gate_mcp.GateMcpTests()
        self.addCleanup(self.gate.doCleanups)
        self.gate.setUp()
        self.root = self.gate.root
        self.courier = self.root / "courier"
        self.courier.mkdir()
        self.delivery = self.courier / "delivery.go"
        self.delivery.write_text("""package courier
import "io"

func Deliver(service io.WriteCloser, next func() bool) error {
    defer service.Close()
    _, err := service.Write([]byte("box"))
    if !next() {
        return nil
    }
    return err
}
""")
        self.live = self.courier / "live_test.go"
        self.live.write_text("""package courier
import (
    "net"
    "os"
    "testing"
)

func TestLive(t *testing.T) {
    address := os.Getenv("COURIER_ADDRESS")
    if address == "" {
        t.Skip("courier unavailable")
    }
    conn, err := net.Dial("tcp", address)
    if err != nil {
        t.Fatal(err)
    }
    if err := Deliver(conn, func() bool { return false }); err != nil {
        t.Fatal(err)
    }
}
""")
        self.rate = self.root / "price.go"

    def prepare_archive(self):
        self.archive = self.root / "archive"
        self.archive.mkdir()
        (self.archive / "archive.go").write_text('package archive\nconst Mode = ""\n')
        (self.archive / "archive_test.go").write_text("""package archive
import "testing"

func TestDisabled(t *testing.T) {
    t.Skip()
}

func TestActive(t *testing.T) {
    switch Mode {
    case "remove":
        return
    case "skip":
        t.Skip("missing archive")
    case "fail":
        t.Fatal("wrong archive")
    }
    t.Run("ready", func(t *testing.T) {})
}
""")

    def start_delivery_project(self):
        source = self.gate.setup_go_rates_project()
        self.gate.case["args"] = ["""package main
import ("fmt"; "example.org/rates")
func main() { fmt.Print(rates.Total(7)) }
"""]
        response = self.gate.invoke(self.gate.begin)
        self.assertEqual(response["status"], "PASS", response)
        response = self.gate.invoke(dict(action="freeze", run=self.gate.run_id, data={"save_cases": True}))
        self.assertEqual(response["status"], "PASS", response)
        with self.gate.project_edit():
            source.write_text("""package rates
import (
    "io"
    "example.org/rates/courier"
)

func Total(n int) int { return n + 2 }

func Dispatch(service io.WriteCloser, next func() bool) <-chan error {
    result := make(chan error, 1)
    go func() {
        defer close(result)
        result <- courier.Deliver(service, next)
    }()
    return result
}
""")
            (self.root / "total_test.go").write_text("""package rates
import "testing"
func TestTotal(t *testing.T) {
    if Total(7) == 0 {
        t.Skip("missing rate")
    }
    if Total(7) != 9 {
        t.Fatal("wrong total")
    }
}
""")
        self.check("PASS")

    def check(self, status):
        response = self.gate.invoke(dict(action="check", run=self.gate.run_id))
        self.assertEqual(response["status"], status, response)
        return response["results"][1]["evidence"]

    def preview(self, status):
        response = self.gate.invoke(dict(action="preview", run=self.gate.run_id))
        self.assertEqual(response["status"], status, response)
        self.assertEqual(response.get("scope"), "packages", response)
        build, tests = response["results"]
        self.assertEqual(build["status"], "PASS", response)
        self.assertEqual(tests["status"], status, response)
        return tests["evidence"]

    def add_provider_test(self):
        test = self.courier / "local_test.go"
        with self.gate.project_edit():
            test.write_text("""package courier
import ("io"; "testing")
func TestLocal(t *testing.T) {
    if err := Deliver(noopCloser{io.Discard}, func() bool { return false }); err != nil {
        t.Fatal(err)
    }
}
type noopCloser struct{ io.Writer }
func (noopCloser) Close() error { return nil }
""")
        return test

    def test_selected_delivery_passes_but_package_preview_and_check_show_live_skip(self):
        self.start_delivery_project()
        self.add_provider_test()
        selected = self.gate.invoke(dict(action="preview", run=self.gate.run_id, data={"go_test": "courier:TestLocal"}))
        self.assertEqual(selected["status"], "PASS", selected)
        self.assertEqual(selected["results"][0]["evidence"]["passed"], ["example.org/rates/courier:TestLocal"])
        before = self.gate.store.read(self.gate.run_id)
        draft = self.preview("BLOCKED")
        self.assertEqual(selected["scope"], "selected")
        self.assertEqual(self.gate.store.read(self.gate.run_id), before)
        checked = self.check("BLOCKED")
        live = "example.org/rates/courier:TestLive"
        for proof in (draft, checked):
            self.assertEqual(proof["reason"], "test skipped")
            self.assertEqual(proof["skipped"], [live])
            self.assertIn("example.org/rates/courier:TestLocal", proof["passed"])
            original = proof["package_baselines"]["courier"]["result"]
            self.assertEqual(original["status"], "BLOCKED")
            self.assertEqual(original["evidence"]["skipped"], [live])
            self.assertNotIn("example.org/rates/courier:TestLocal", original["evidence"]["discovered"])
            self.assertNotIn(live, proof.get("inactive", []))

    def test_delivery_refusal_survives_empty_input_through_consumer(self):
        self.start_delivery_project()
        original = self.live.read_bytes()
        draft = self.add_provider_test()
        self.assertIn("example.org/rates/courier:TestLive", self.preview("BLOCKED")["skipped"])
        with self.gate.project_edit():
            draft.unlink()
            test = self.root / "dispatch_test.go"
            test.write_text("""package rates_test
import (
    "errors"
    "testing"
    "time"

    "example.org/rates"
)

var refused = errors.New("courier refused delivery")

type courier struct{ closed bool }
func (c *courier) Write([]byte) (int, error) { return 0, refused }
func (c *courier) Close() error {
    c.closed = true
    return nil
}

func TestRefusal(t *testing.T) {
    service := &courier{}
    nextCalled := false
    result := rates.Dispatch(service, func() bool {
        nextCalled = true
        return false
    })
    select {
    case err := <-result:
        if !nextCalled || !service.closed {
            t.Fatal("input not read or service still open")
        }
        if !errors.Is(err, refused) {
            t.Fatal("lost courier error")
        }
    case <-time.After(2 * time.Second):
        t.Fatal("delivery did not finish")
    }
}
""")
        failure = self.preview("FAIL")
        self.assertEqual(failure["failures"], ["example.org/rates:TestRefusal"])
        lines = test.read_text().splitlines()
        lost_error = lines.index('            t.Fatal("lost courier error")') + 1
        self.assertEqual(failure["failure_locations"]["example.org/rates:TestRefusal"],
                         [f"dispatch_test.go:{lost_error}"])
        with self.gate.project_edit():
            self.delivery.write_text(self.delivery.read_text().replace("return nil", "return err"))
        for proof in (self.preview("PASS"), self.check("PASS")):
            self.assertIn("example.org/rates:TestRefusal", proof["passed"])
            self.assertIn("example.org/rates:TestTotal", proof["passed"])
        self.assertEqual(self.live.read_bytes(), original)

    def test_required_live_service_cannot_be_replaced_by_a_local_copy(self):
        self.start_delivery_project()
        with self.gate.project_edit():
            (self.courier / "contract_test.go").write_text("""package courier
import "testing"
func TestContract(t *testing.T) {
    TestLive(t)
}
""")
        proof = self.preview("BLOCKED")
        self.assertIn("example.org/rates/courier:TestContract", proof["skipped"])
        self.assertIn("example.org/rates/courier:TestLive", proof["skipped"])
        with self.gate.project_edit():
            (self.root / "copy_test.go").write_text("""package rates
import ("io"; "testing")
func TestCopy(t *testing.T) {
    _, err := io.Discard.Write([]byte("box"))
    if err != nil { t.Fatal(err) }
}
""")
        proof = self.check("BLOCKED")
        self.assertIn("example.org/rates:TestCopy", proof["passed"])
        self.assertIn("example.org/rates/courier:TestContract", proof["skipped"])

    def test_active_tests_and_required_tests_cannot_disappear_or_be_discounted(self):
        self.prepare_archive()
        self.start_delivery_project()
        local = self.archive / "local_test.go"
        with self.gate.project_edit():
            local.write_text('package archive\nimport "testing"\nfunc TestLocal(t *testing.T) {}\n')
        proof = self.preview("PASS")
        inactive = "example.org/rates/archive:TestDisabled"
        self.assertEqual(proof["inactive"], [inactive])
        self.assertNotIn(inactive, proof["passed"])
        active = "example.org/rates/archive:TestActive"
        for mode, status, outcome in (("skip", "BLOCKED", "skipped"), ("fail", "FAIL", "failures")):
            with self.subTest(mode=mode):
                with self.gate.project_edit():
                    (self.archive / "archive.go").write_text(f'package archive\nconst Mode = "{mode}"\n')
                proof = self.preview(status)
                self.assertIn(active, proof[outcome])
                self.assertIn(active, proof["package_baselines"]["archive"]["result"]["evidence"]["passed"])
        with self.gate.project_edit():
            (self.archive / "archive.go").write_text('package archive\nconst Mode = "remove"\n')
        proof = self.preview("BLOCKED")
        original = proof["package_baselines"]["archive"]["result"]["evidence"]
        self.assertIn(active + "/ready", original["passed"])
        self.assertNotIn(active + "/ready", proof["discovered"])
        with self.gate.project_edit():
            (self.archive / "archive.go").write_text('package archive\nconst Mode = ""\n')
            local.write_text('package archive\nimport "testing"\nfunc TestLocal(t *testing.T) { t.Skip() }\n')
        proof = self.preview("BLOCKED")
        self.assertIn("example.org/rates/archive:TestLocal", proof["skipped"])
        with self.gate.project_edit():
            local.unlink()
            self.rate.write_text(self.rate.read_text().replace("return n + 2", "return 0"))
        proof = self.preview("BLOCKED")
        self.assertIn("example.org/rates:TestTotal", proof["skipped"])
        with self.gate.project_edit():
            (self.root / "smoke_test.go").unlink()
        response = self.gate.invoke(dict(action="preview", run=self.gate.run_id))
        self.assertEqual(response["status"], "BLOCKED", response)
        self.assertIn("smoke_test.go", response["reason"])

    def test_unavailable_original_cannot_confirm_a_skip(self):
        self.prepare_archive()
        source = self.archive / "archive.go"
        source.write_text('package archive\nimport _ "example.org/missing"\nconst Mode = ""\n')
        self.start_delivery_project()
        with self.gate.project_edit():
            source.write_text('package archive\nconst Mode = ""\n')
            (self.archive / "local_test.go").write_text('package archive\nimport "testing"\nfunc TestLocal(t *testing.T) {}\n')
        proof = self.preview("BLOCKED")
        original = proof["package_baselines"]["archive"]["result"]
        self.assertEqual(original["status"], "BLOCKED")
        self.assertEqual(original["evidence"]["reason"], "Go dependency or resource unavailable")
        disabled = "example.org/rates/archive:TestDisabled"
        self.assertIn(disabled, proof["skipped"])
        self.assertEqual(proof["test_comparison"][disabled], "unknown")
        self.assertNotIn(disabled, proof.get("inactive", []))


if __name__ == "__main__":
    unittest.main()
