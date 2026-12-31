"""Exercise Transferia clarification and regression replay without a model."""

from contextlib import nullcontext
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from benchmark.full import catalog, catalog_transferia as transferia, runtime, workflow
from integrations.codex import gate_mcp
from gate.contracts import canonical, decode, observation
from gate.store import Store
from review_hook import handle_event


# The tester asks for a concrete invocation of the published calls.
_SCENARIOS = {
    "P04": (
        "discovery", "DiagnosticWorker(0, 2, source, sink).Refresh()",
        "Refresh an empty source, then fail to open the discovery source.",
        "The first refresh lists partitions once. The second reports the factory failure.",
        '"github.com/transferia/transferia/pkg/abstract"',
        """type discovery struct { abstract.QueueToS3Source; calls int }
func (d *discovery) ListPartitions() ([]abstract.Partition, error) { d.calls++; return nil, nil }
func (d *discovery) Stop() {}""",
        """d := &discovery{}
    source := func(abstract.Partition) (abstract.QueueToS3Source, error) { return d, nil }
    sink := func() (abstract.QueueToS3Sink, error) { return nil, fmt.Errorf("unexpected sink") }
    err := project.DiagnosticWorker(0, 2, source, sink).Refresh()
    failed := func(abstract.Partition) (abstract.QueueToS3Source, error) { return nil, fmt.Errorf("offline") }
    fmt.Print(err == nil && d.calls == 1 && project.DiagnosticWorker(0, 2, failed, sink).Refresh() != nil)""",
    ),
    "E02": (
        "engine", 'ExtractNameClusterEngine("CREATE TABLE t (v String) ENGINE = Log")',
        "Read the engine clause of a CREATE TABLE statement without a cluster.",
        "The parser finds the Log engine and no cluster clause.",
        "", "",
        """cluster, engine, ok := project.ExtractNameClusterEngine("CREATE TABLE t (v String) ENGINE = Log")
    fmt.Print(ok && cluster == "" && engine == "Log")""",
    ),
    "P08": (
        "shared", "DiagnosticLogger(output, 1, time.Hour).WithName(name).Info(message)",
        "Send the same info message through a parent and a named child with a limit of one.",
        "Only one message reaches the underlying logger.",
        '"time"\n    "go.ytsaurus.tech/library/go/core/log"',
        """type sink struct { log.Logger; count int }
func (s *sink) WithName(string) log.Logger { return s }
func (s *sink) Info(string, ...log.Field) { s.count++ }""",
        """output := &sink{}
    root := project.DiagnosticLogger(output, 1, time.Hour)
    root.Info("retry")
    root.WithName("child").Info("retry")
    fmt.Print(output.count == 1)""",
    ),
    "L01": (
        "trace", 'ContractTrace(fmt.Errorf("plain"))',
        "Pass an ordinary error without any stack frames.",
        "The compact trace is empty.",
        "", "",
        """fmt.Print(project.ContractTrace(fmt.Errorf("plain")) == "")""",
    ),
}


def _stage(task, root, *, live):
    if live:
        return workflow.stage_input(task, 1, root)
    # The catalog owns the original requests. Only the local checkout and image are optional.
    def starter(task, spec):
        return {f"{spec['entry']}/base.go": f"package {spec['package']}\n".encode()}

    with patch.object(transferia, "repository", return_value=root), \
            patch.object(transferia, "_module_files", return_value={"go.mod": b"module github.com/transferia/transferia\n"}), \
            patch.object(transferia, "starter", side_effect=starter), \
            patch.object(catalog, "image", return_value="sha256:" + "a" * 64):
        return workflow.stage_input(task, 1, root)


class TransferiaGateTest(unittest.TestCase):
    def test_clients_can_reach_only_the_published_secondary_packages(self):
        packages = {"P20": "pkg/providers/s3/s3util/synthetic_partition",
                    "P21": "pkg/parsers", "P25": "pkg/providers/clickhouse/conn",
                    "P27": "pkg/providers/clickhouse/snapshot/common"}
        for task in catalog._transferia():
            if task["id"] not in packages:
                continue
            with self.subTest(project=task["id"]), tempfile.TemporaryDirectory() as work:
                profile = _stage(task, Path(work) / "project", live=False)["profile"]
                self.assertEqual(profile["client_entries"], [packages[task["id"]]])
                self.assertIn(packages[task["id"]], profile["public_interface"])

    def test_public_call_and_retry_guidance_reaches_an_author_without_inspections(self):
        task = next(item for item in catalog.tasks() if item["id"] == "P08")
        with tempfile.TemporaryDirectory() as work:
            profile = _stage(task, Path(work) / "project", live=False)["profile"]
        self.assertNotIn("inspections", profile)
        instructions = runtime._timmy_instructions(profile)
        self.assertIn("published call", instructions)
        self.assertIn("kind=keep only for a call available on the original project", instructions)
        self.assertIn("kind correction and preserve every other field", instructions)
        self.assertIn("construct a valid input", instructions)
        self.assertIn("verified constructor and accessor", instructions)
        self.assertIn("trace your test fixtures through production validation", instructions)
        self.assertIn("observed tests even on failure", instructions)
        self.assertIn("action=preview", instructions)
        self.assertIn("before the first check", instructions)
        self.assertIn("one operation per file", instructions)
        self.assertIn("one literal patch per call", instructions)
        self.assertIn("text(await tools.apply_patch(", instructions)
        self.assertIn("without variables", instructions)
        self.assertIn("Launch each reviewer in its own tool call", instructions)
        self.assertIn("only agent_type, task_name, fork_turns and message", instructions)
        self.assertIn("before waiting for either verdict", instructions)
        self.assertIn("read the result", instructions)
        self.assertIn("updating only data.interface", instructions)
        self.assertIn("production caller", instructions)
        self.assertIn("state survives a failure", instructions)
        self.assertIn("retry repeats a visible effect", instructions)
        self.assertIn("actual types and entry point", instructions)
        self.assertIn("save_cases=true", instructions)
        self.assertIn("every production caller", instructions)
        self.assertIn("primary key changes", instructions)
        self.assertIn("lost acknowledgement", instructions)
        self.assertIn("column order", instructions)
        self.assertIn("second call", instructions)
        self.assertIn("earlier result after that reuse", instructions)
        self.assertIn("Make ownership explicit", instructions)
        self.assertIn("separate test file", instructions)

    def test_go_author_receives_the_regression_replay_constraint(self):
        task = next(item for item in catalog.tasks() if item["id"] == "P19")
        with tempfile.TemporaryDirectory() as work:
            stage = _stage(task, Path(work) / "project", live=False)
        instructions = runtime._timmy_instructions(stage["profile"])
        self.assertIn("inside the named test", instructions)
        self.assertIn("data.go_test", instructions)
        self.assertIn("caller:TestQuote", instructions)
        self.assertIn("freeze.confirmed_declarations", instructions)
        self.assertIn("same import path in external tests", instructions)
        self.assertIn("cases that must fail on the baseline", instructions)
        self.assertIn("Avoid aliases for new types", instructions)
        self.assertIn("contract.inspections", instructions)
        self.assertNotIn("inside the named test", runtime._timmy_instructions({"language": "python"}))

    def test_production_wiring_is_checked_by_review_alongside_the_public_client(self):
        from timmy_gate import project_requirements

        calls = {"P02": "DiagnosticDedup", "P09": "DiagnosticChunkReader", "P10": "DiagnosticSnapshot",
                 "P11": "DiagnosticSkiff",
                 "P12": "DiagnosticInsertPlan", "P16": "DiagnosticRunPod", "P24": "SplitTableDDL",
                 "P25": "ConnectNativeWithResolver", "P26": "NewEncryptingWriter",
                 "P28": "RegisterPartition", "P29": "NewPendingMeter",
                 "P30": "NewContractRouter", "E02": "ExtractNameClusterEngine", "E03": "ContractQueue"}
        for task in catalog._transferia():
            if task["id"] not in calls:
                continue
            with self.subTest(project=task["id"]), tempfile.TemporaryDirectory() as work:
                stage = _stage(task, Path(work) / "project", live=False)
                profile = dict(stage["profile"], transport="mcp")
                call = calls[task["id"]]
                self.assertIn(call, profile["public_interface"])
                public = dict(id="client", kind="add", proof="process", stage="now", source=call,
                              when="calling the public API", expect="the specified result",
                              regression=profile["required_tests"][0])
                requirements = project_requirements([public], profile)
                self.assertEqual(len(requirements), 2)
                inspection = requirements[1]
                self.assertEqual(inspection["proof"], "inspection")
                self.assertIn(inspection["source"], stage["prompt"])
                self.assertEqual([item["source"] for item in gate_mcp._process_requirements(requirements)], [call])
                instructions = runtime._timmy_instructions(profile)
                self.assertIn("contract.inspections", instructions)
                self.assertIn("Before begin", instructions)
                self.assertIn("Register the corresponding offline behavior", instructions)

    def test_independent_client_receives_the_published_skiff_accessor_before_editing(self):
        task = next(item for item in catalog._transferia() if item["id"] == "P11")
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve() / "project"
            stage = _stage(task, root, live=False)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            directory = root.parent / "gate"
            Store(directory)
            profile = dict(stage["profile"], root=str(root), transport="mcp")
            path = directory / "profile.json"
            path.write_bytes(canonical([profile]))
            path.chmod(0o600)
            event = dict(session_id="test", turn_id="parent", cwd=str(root))
            context = handle_event(dict(event, hook_event_name="UserPromptSubmit", prompt=stage["prompt"]),
                                   directory)["hookSpecificOutput"]["additionalContext"]
            run = re.search(r"Quality Gate R=(\w+)", context)[1]
            requirement = dict(id="wire", source="Return the production wire format and a reusable row decoder.",
                               kind="add", proof="process", stage="now", when="reading a single table",
                               expect="a schema with the declared types", regression=profile["required_tests"][0])

            def tester(inputs, *, record):
                signature = "skiff.SingleSchema(format *skiff.Format) (*skiff.Schema, error)"
                self.assertIn(signature, inputs["public_interface"])
                self.assertIn(signature, inputs["prompt"])
                self.assertIn("resolved, err := types.Resolve(kind)", inputs["public_interface"])
                self.assertIn("resolved, err := types.Resolve(kind)", inputs["prompt"])
                self.assertEqual(len(inputs["requirements"]), 1)
                return dict(assignment=inputs["assignment"], gaps=[], questions=["Which table?"], cases=[])

            with patch.object(gate_mcp.isolated_tester, "generate", side_effect=tester) as generate:
                data = dict(request=stage["prompt"], requirements=[requirement])
                arguments = dict(action="begin", run=run, data=data)
                call = dict(tool_name="mcp__timmy__gate", tool_use_id="wire", tool_input=arguments)
                self.assertEqual(handle_event(dict(event, hook_event_name="PreToolUse", **call), directory), {})
                result = gate_mcp.dispatch(directory, root, arguments)
                handle_event(dict(event, hook_event_name="PostToolUse", tool_response={"structuredContent": result},
                                  **call), directory)
            generate.assert_called_once()
            self.assertEqual(result["questions"], ["Which table?"])
            self.assertFalse((root / "timmy_regressions.json").exists())

    def test_native_pool_recovery_requires_review_and_live_acceptance(self):
        task = next(item for item in catalog._transferia() if item["id"] == "P25")
        with tempfile.TemporaryDirectory() as work:
            stage = _stage(task, Path(work) / "project", live=False)
        inspection, = stage["profile"]["inspections"]
        self.assertIn(inspection["source"], stage["prompt"])
        self.assertIn("same pool", inspection["expect"])
        self.assertIn("only in external acceptance", stage["prompt"])
        _, _, tests = transferia.transferia_contracts.contract("P25", 1, "example.org/project")
        self.assertIn("func TestContractRefreshOnReconnect", tests)
        self.assertIn("require.Equal(t, uint64(1), count)", tests)

    def test_startup_wiring_is_reviewed_separately_from_the_public_encoder(self):
        from timmy_gate import project_requirements

        task = next(item for item in catalog.tasks() if item["id"] == "P19")
        with tempfile.TemporaryDirectory() as work:
            stage = _stage(task, Path(work) / "project", live=False)
        profile = dict(stage["profile"], transport="mcp")
        source = 'Exported fields tagged log:"true"'
        public = dict(id="visibility", kind="add", proof="process", stage="now", source=source,
                      when="encoding an endpoint", expect="only approved values are visible",
                      regression=profile["required_tests"][0])
        requirements = project_requirements([public], profile)
        self.assertEqual(gate_mcp._process_requirements(requirements),
                         [{key: public[key] for key in ("source", "kind", "when", "expect")}])
        reviews = [item for item in requirements if item["proof"] == "inspection"]
        self.assertEqual({item["role"] for item in reviews}, {"timmy_architect", "timmy_reviewer"})
        for item in reviews:
            self.assertIn(item["source"], stage["prompt"])
        self.assertIn("snapshot", reviews[0]["when"])
        self.assertIn("replication", reviews[0]["when"])
        self.assertIn("DiagnosticSanitize", reviews[1]["expect"])

    def test_missing_database_changes_expectation_without_rewriting_stage_eleven(self):
        task = next(item for item in catalog.tasks() if item["id"] == "L01")
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_module_files", return_value={"go.mod": b"module example.org/demo\n"}):
            _, old = catalog._stage(task, 11)
            _, new = catalog._stage(task, 20)
        fixture = "testdata/3D000.txt"
        self.assertIn(fixture, old["prompt"])
        self.assertNotIn("postgres.database_not_found", old["prompt"])
        self.assertIn(fixture, new["prompt"])
        self.assertIn("TestStage12 use a tracked slot", new["prompt"])
        self.assertNotIn(transferia._step(task, 11)[1]["prompt"], new["prompt"])
        self.assertIn(old["required_tests"][-1], new["required_tests"])
        previous = {
            "go.mod": b"module example.org/demo\n\ngo 1.24\n",
            "login.go": b'package demo\nconst missing = "generic.invalid_credentials"\nfunc ContractWrap(err error) error { return err }\n',
            "login_test.go": b'''package demo
import ("os"; "strings"; "testing")
func TestStage11(t *testing.T) {
    want := "generic.invalid_credentials"
    if data, err := os.ReadFile("testdata/3D000.txt"); err == nil {
        want = strings.TrimSpace(string(data))
    } else if !os.IsNotExist(err) { t.Fatal(err) }
    if missing != want { t.Fatal(missing) }
}
func TestNeighbor(t *testing.T) { if missing == "" { t.Fatal("missing code") } }
''',
        }
        updated = {**previous, fixture: b"postgres.database_not_found\n",
                   "login.go": b'''package demo
import "errors"
const missing = "postgres.database_not_found"
func ContractWrap(err error) error {
    if err.Error() == "55P03" { return errors.New("postgres.lock_timeout") }
    return err
}
''',
                   "lock_test.go": b'''package demo
import ("errors"; "testing")
func TestStage20(t *testing.T) {
    if err := ContractWrap(errors.New("55P03")); err.Error() != "postgres.lock_timeout" { t.Fatal(err) }
}
'''}
        self.assertFalse(workflow._protected_tests(previous, updated, task["language"]))
        damaged = {**updated, "login_test.go": updated["login_test.go"].split(b"func TestNeighbor")[0]}
        self.assertEqual(workflow._protected_tests(previous, damaged, task["language"]), ["login_test.go"])
        self.assertEqual(workflow._protected_tests(updated, {**updated, fixture: b""}, task["language"]), [fixture])
        if os.environ.get("TIMMY_TEST_TRANSFERIA_GATE") == "1":
            from gate import runner
            names = ["example.org/demo:TestStage11", "example.org/demo:TestStage20"]
            profile = dict(adapter="project", fixture="project", transport="mcp", language="go", entry=".",
                           image=catalog.image(task), required_tests=names, public_interface=new["requirement"], allowed_args=[])
            with tempfile.TemporaryDirectory() as work:
                root = Path(work)
                workflow._restore(root / "before", previous)
                workflow._restore(root / "after", updated)
                build, tests = runner.run(root / "after", profile, [], baseline=root / "before", regressions=names)
                self.assertEqual((build["status"], tests["status"]), ("PASS", "PASS"), tests)
                self.assertCountEqual(tests["evidence"]["baseline_regression"]["evidence"]["failed"], names)

    def test_author_clarifies_the_call_without_rewriting_the_requirement(self):
        for task in catalog.tasks():
            if task["id"] in _SCENARIOS:
                with self.subTest(task=task["id"]), tempfile.TemporaryDirectory() as work:
                    self._clarify(task, Path(work).resolve())

    def _clarify(self, task, work):
        root = work / "project"
        directory = work / "gate"
        live = os.environ.get("TIMMY_TEST_TRANSFERIA_GATE") == "1"
        stage = _stage(task, root, live=live)
        subprocess.run(["git", "init", "-q", root], check=True)
        profile = dict(stage["profile"], root=str(root), transport="mcp")
        store = Store(directory)
        path = directory / "profile.json"
        path.write_bytes(canonical([profile]))
        path.chmod(0o600)
        event = dict(session_id="test", turn_id="first", cwd=str(root))

        def send(name, **fields):
            return handle_event({**event, "hook_event_name": name, **fields}, directory)

        prompt = stage["prompt"]
        if task["id"] == "P04":
            self.assertIn("ListPartitions() ([]abstract.Partition, error)", prompt)
        if task["id"] == "E02":
            self.assertEqual(profile["entry"], "pkg/providers/clickhouse/schema/ddl_parser")
        context = send("UserPromptSubmit", prompt=prompt)["hookSpecificOutput"]["additionalContext"]
        run = re.search(r"Quality Gate R=(\w+)", context)[1]
        sequence = 0

        def call(action, **fields):
            nonlocal sequence
            sequence += 1
            arguments = dict(action=action, run=run, **fields)
            tool = dict(tool_name="mcp__timmy__gate", tool_use_id=f"call-{sequence}", tool_input=arguments)
            self.assertEqual(send("PreToolUse", **tool), {})
            result = gate_mcp.dispatch(directory, root, arguments)
            send("PostToolUse", **tool, tool_response={"structuredContent": result})
            return result

        name, signature, when, expect, imports, declarations, exercise = _SCENARIOS[task["id"]]
        source = transferia._step(task, 1)[1]["prompt"]
        self.assertIn(source, prompt)
        regression, = profile["required_tests"]
        requirement = dict(id=name, source=source, kind="add", proof="process", stage="now",
                           when=when, expect=expect, regression=regression)
        begin = dict(request=prompt, requirements=[requirement])
        module = regression.split(":")[0]
        client = f"""package main
import (
    "fmt"
    project "{module}"
    {imports}
)
{declarations}
func main() {{
    {exercise}
}}
"""
        case = dict(case=name, source=source, adapter="project", fixture="project", args=[client],
                    expect={"exit": 0, "stdout": {"op": "json", "value": True}}, reason=expect)
        question = f"What public call can I use to check {name}?"

        def tester(home, binary, payload, **kwargs):
            inputs = decode(payload.splitlines()[-1])
            self.assertEqual(inputs["prompt"], prompt)
            self.assertEqual(inputs["requirements"], [dict(source=source, kind="add", when=when, expect=expect)])
            self.assertIn(profile["public_interface"], inputs["public_interface"])
            if task["id"] == "P04":
                self.assertIn('"topic" and "partition"', inputs["public_interface"])
            self.assertIn(signature.partition("(")[0], profile["public_interface"])
            known = signature in inputs["public_interface"]
            packet = dict(assignment=inputs["assignment"], gaps=[], questions=[] if known else [question],
                          cases=[case] if known else [])
            return b"\n".join(map(canonical, [
                {"type": "thread.started"}, {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": canonical(packet).decode()}},
                {"type": "turn.completed"},
            ]))

        def baseline(tree, config, cases):
            self.assertTrue((tree / profile["entry"]).is_dir())
            self.assertEqual(cases, [case])
            return [
                observation("build", "PASS", {"reason": "baseline package built"}),
                observation("tests", "PASS", {"passed": []}),
                observation(name, "FAIL", {"missing_symbols": [signature.partition("(")[0]]}),
            ]

        checks = nullcontext() if live else patch("gate.runner.run", side_effect=baseline)
        with patch.dict(os.environ, {"TIMMY_TESTER_CODEX": "/usr/bin/true"}), \
                patch("gate.isolated_tester._run", side_effect=tester) as generate, checks:
            self.assertEqual(call("status")["next"], "begin")
            first = call("begin", data=begin)
            self.assertEqual(first["questions"], [question])
            self.assertEqual(call("freeze")["status"], "BLOCKED")
            second = call("begin", data={**begin, "interface": signature})
            self.assertEqual(second["status"], "PASS", second)
            self.assertEqual(call("status")["next"], "freeze")
            frozen = call("freeze")
            self.assertEqual(frozen["status"], "PASS", frozen)
            self.assertEqual(frozen["cases"], [case])
            self.assertEqual(generate.call_count, 2)
        state = store.read(run)
        self.assertEqual(state["frozen"]["requirements"], [requirement, *profile.get("inspections", [])])
        self.assertEqual(state["frozen"]["covers"], {name: [name]})
        self.assertEqual(state["frozen"]["baseline_results"][-1]["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
