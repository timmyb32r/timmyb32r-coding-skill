"""Verify that the public baseline and the external checks stay separate."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from benchmark.full import catalog, public_tests, transferia_contracts
from benchmark.full import catalog_transferia as transferia
from benchmark.full import catalog_checks as checks


class TransferiaCompatibilityTest(unittest.TestCase):
    def test_all_transferia_stages_share_one_image_without_changing_other_go_projects(self):
        variables = {"TIMMY_FULL_GO_IMAGE": "ordinary", "TIMMY_TRANSFERIA_GO_IMAGE": "with-broker"}
        with patch.dict(os.environ, variables), patch.object(checks, "image_id", side_effect=lambda name: name):
            tasks = [task for task in catalog.tasks() if task["family"] == "transferia"]
            self.assertEqual(len(tasks), 31)
            self.assertEqual({catalog.image(task) for task in tasks}, {"with-broker"})
            self.assertEqual(catalog.image({"family": "diagnostic", "language": "go"}), "ordinary")

    @unittest.skipUnless(all(os.environ.get(key) for key in (
        "TIMMY_TRANSFERIA_GO_IMAGE", "TIMMY_TRANSFERIA_SOURCE", "TIMMY_GATE_GO_IMAGE",
    )), "requires Transferia source, broker image and plain Go image")
    def test_broker_is_isolated_across_gate_and_public_tests_and_required_at_preflight(self):
        files = transferia.broker_probe()
        module = files["go.mod"].splitlines()[0].split()[1].decode()
        required = module + ":TestBroker"
        image = transferia.image()
        profile = dict(adapter="project", fixture="project", transport="mcp", language="go",
                       entry=".", image=image, required_tests=[required], allowed_args=[],
                       public_interface="Read a receipt from the local message broker.")
        with tempfile.TemporaryDirectory() as work, ThreadPoolExecutor(max_workers=2) as pool:
            root = Path(work)
            for name, content in files.items():
                (root / name).write_bytes(content)
            (root / "broker.go").write_text("package broker\n")
            gate = pool.submit(checks.runner.run, root, profile, [])
            public = public_tests.ProjectTests(root, profile)
            reply = public({"tool": "run_project_tests", "arguments": {}})
            self.assertTrue(reply["success"], reply)
            self.assertIn("PASS: TestBroker", reply["contentItems"][0]["text"])
            build, tests = gate.result()
            self.assertEqual(build["status"], "PASS", build)
            self.assertEqual(tests["status"], "PASS", tests)
            self.assertIn(required, tests["evidence"]["passed"])
        transferia.probe_broker(image)
        with self.assertRaisesRegex(checks.Blocked, "Kafka round trip"):
            catalog._probe_images({"transferia-go": os.environ["TIMMY_GATE_GO_IMAGE"]})
        with self.assertRaisesRegex(checks.Blocked, "exit 125"):
            checks.run(image, files, ["go", "test", "."], env={"TMPDIR": "/no-write-access"})

    def test_storage_requires_an_installed_recipe_and_preserves_original_tests(self):
        source = {
            "go.mod": b"module example.org/project\n",
            "uploads/upload_test.go": b"""package uploads_test
import recipe "example.org/project/pkg/providers/s3/v1/recipe"
func TestUpload(t *testing.T) { recipe.PrepareS3(t, "data", nil) }
""",
            "parser/parser_test.go": b"package parser\nfunc TestParser(t *testing.T) {}\n",
        }
        with self.assertRaisesRegex(checks.Blocked, "Missing offline storage recipe"):
            transferia._add_offline_storage(source)
        source["pkg/providers/s3/v1/recipe/recipe.go"] = b"""package recipe
import "os"
func PrepareS3() string { return os.Getenv("S3MDS_PORT") }
"""
        files = source.copy()
        transferia._add_offline_storage(files)
        self.assertEqual({name: files[name] for name in source}, source)
        self.assertEqual(set(files) - set(source), {"uploads/offline_storage_test.go"})
        self.assertTrue(files["uploads/offline_storage_test.go"].startswith(b"package uploads\n"))
        with self.assertRaisesRegex(checks.Blocked, "Duplicate storage fixture"):
            transferia._add_offline_storage(files)

    def test_original_resource_failure_or_skip_blocks_preparation(self):
        with patch.object(checks, "go_tests") as execute:
            for outcome in ("fail", "skip"):
                execute.return_value = {"passed": False, "observed": {"TestRead": outcome}}
                with self.assertRaisesRegex(checks.Blocked, "inventory: TestRead"):
                    transferia.check_starter({}, "inventory", "image")
            execute.return_value = {"passed": True, "observed": {"TestRead": "pass"}}
            transferia.check_starter({}, "inventory", "image")
            execute.assert_called_with("image", {}, "inventory", set(), short=False, timeout=180)

    @unittest.skipUnless(os.environ.get("TIMMY_GATE_GO_IMAGE"), "requires TIMMY_GATE_GO_IMAGE")
    def test_offline_storage_round_trip_isolated_and_loss_detected(self):
        image = os.environ["TIMMY_GATE_GO_IMAGE"]
        server, probe = transferia.STORAGE_FILES
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(checks.probe_storage, image, server, probe) for _ in range(2)]
            for job in jobs:
                job.result()
        with tempfile.TemporaryDirectory() as work:
            mutant = Path(work) / "server.go"
            mutant.write_bytes(server.read_bytes().replace(b"objects[key] = data", b"objects[key] = data[:0]"))
            with self.assertRaisesRegex(checks.Blocked, "failed the independent round trip"):
                checks.probe_storage(image, mutant, probe)
            checks.probe_storage(image, server, probe)

    def test_build_inputs_use_upstream_archive_replacement_for_the_incompatible_pair(self):
        docker = b"replace github.com/docker/docker => github.com/docker/docker v28.2.2+incompatible\n"
        archive = b"require github.com/moby/go-archive v0.2.0\n"
        fix = b"replace github.com/moby/go-archive => github.com/moby/go-archive v0.1.0\n"
        checksums = b"github.com/moby/go-archive v0.1.0 h1:one\ngithub.com/moby/go-archive v0.1.0/go.mod h1:two\n"
        source = {
            "head:go.mod": b"module demo\n" + docker + archive,
            "head:go.sum": b"other v1.0.0 h1:old\n",
            transferia.replay.BUILD_FIX + ":go.mod": docker + archive + fix,
            transferia.replay.BUILD_FIX + ":go.sum": checksums + b"other v2.0.0 h1:new\n",
        }
        case = {"id": "demo", "base": "base", "head": "head"}
        with patch.object(transferia.replay, "git", side_effect=lambda repo, action, key: source[key]):
            files = transferia._module_files(Path("."), case)
            self.assertEqual(files["go.mod"].splitlines(), (source["head:go.mod"] + fix).splitlines())
            self.assertEqual(files["go.sum"].splitlines(), (source["head:go.sum"] + checksums).splitlines())
            for existing in (files["go.mod"], docker, archive, docker + archive + fix.replace(b"v0.1.0", b"v0.1.1")):
                source["head:go.mod"] = existing
                self.assertEqual(transferia._module_files(Path("."), case),
                                 {"go.mod": existing, "go.sum": source["head:go.sum"]})

    def test_build_inputs_use_upstream_log_object_support_only_when_needed(self):
        module = b"go.ytsaurus.tech/library/go/core/log"
        manifest = b"module demo\nrequire " + module + b" v0.0.4\n"
        checksums = module + b" v0.0.5 h1:one\n" + module + b" v0.0.5/go.mod h1:two\n"
        source = {
            "head:go.mod": manifest,
            "head:go.sum": b"other v1.0.0 h1:old\n",
            transferia.replay.BUILD_FIX + ":go.sum": checksums + b"other v2.0.0 h1:new\n",
        }
        case = {"id": "demo", "base": "base", "head": "head"}
        with patch.object(transferia.replay, "git", side_effect=lambda repo, action, key: source[key]):
            path = "base:pkg/worker/tasks/task_visitor.go"
            source[path] = b"log.Any(\"transfer\", value)"
            self.assertEqual(transferia._module_files(Path("."), case),
                             {"go.mod": manifest, "go.sum": source["head:go.sum"]})
            source[path] = b"log.Object(\"transfer\", value)"
            files = transferia._module_files(Path("."), case)
            self.assertEqual(files["go.mod"], manifest.replace(b"v0.0.4", b"v0.0.5"))
            self.assertEqual(files["go.sum"].splitlines(), (source["head:go.sum"] + checksums).splitlines())
            source["head:go.mod"] = files["go.mod"]
            source["head:go.sum"] = files["go.sum"]
            self.assertEqual(transferia._module_files(Path("."), case), files)

    def test_author_tests_run_without_short_mode_and_skips_still_block(self):
        task = {"id": "demo"}
        spec = {"entry": "pkg", "test_files": ["pkg/price_test.go"], "required_tests": ["demo/pkg:TestPrice"]}
        files = {"pkg/price.go": b"package price", "pkg/price_test.go": b"package price"}

        def execute(image, source, command, **options):
            events = [dict(Action="start", Package="demo/pkg")]
            for name in ("TestPrice", "TestRoundTrip"):
                events.append(dict(Action="run", Package="demo/pkg", Test=name))
                outcome = "skip" if name == "TestRoundTrip" and ("-short" in command or skipped) else "pass"
                events.append(dict(Action=outcome, Package="demo/pkg", Test=name))
            events.append(dict(Action="pass", Package="demo/pkg"))
            return subprocess.CompletedProcess(command, 0, b"\n".join(json.dumps(e).encode() for e in events), b"")

        with patch.object(transferia, "starter", return_value={}), \
                patch.object(transferia, "_contract_tests", return_value=(files, {"TestPrice"})), \
                patch.object(checks, "run", side_effect=execute):
            for skipped in (False, True):
                result = transferia.accept(task, 1, spec, files, "image", reference=False)
                self.assertEqual(result["own"], not skipped)
                self.assertTrue(result["cases"]["pkg:TestPrice"])
                if skipped:
                    self.assertEqual(result["details"]["own_skipped"], ["TestRoundTrip"])

    def test_new_public_packages_are_importable_in_the_original_project(self):
        task = {"id": "P20"}
        existing = "pkg/providers/s3/s3util/file/file.go"
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value={existing: b"package file\n"}):
            starter = transferia.starter(task, {"entry": "pkg/providers/s3/s3util/ordered_multimap"})
        self.assertEqual(starter[existing], b"package file\n")
        self.assertNotIn("pkg/providers/s3/s3util/file/doc.go", starter)
        self.assertEqual(starter["pkg/providers/s3/s3util/synthetic_partition/doc.go"],
                         b"package synthetic_partition\n")

    def test_clickhouse_snapshot_client_can_import_the_new_common_package(self):
        task = {"id": "P27"}
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value={}):
            starter = transferia.starter(task, {"entry": "pkg/providers/clickhouse/snapshot/part_uploader"})
        self.assertEqual(starter, {"pkg/providers/clickhouse/snapshot/common/doc.go": b"package common\n"})

    def test_engine_client_distinguishes_implicit_and_explicit_coordination(self):
        public, _, tests = transferia_contracts.contract("P18", 1, "example.org/project")
        self.assertIn("supersede the old expectations", public)
        self.assertIn("keep empty parentheses", public)
        self.assertIn("let the server choose", public)
        self.assertIn("retain the replica argument", public)
        self.assertIn('{"MergeTree()", true, "ReplicatedMergeTree()"}', tests)
        self.assertIn('{"ReplicatedMergeTree()', tests)

    def test_oplog_client_knows_when_the_lower_bound_can_advance(self):
        public, _, tests = transferia_contracts.contract("P13", 1, "example.org/project")
        self.assertIn("earliest preceding timestamp", public)
        self.assertIn("still-open transaction", public)
        self.assertIn("after every commit or abort", public)
        self.assertIn("require.Equal(t, first, hold)", tests)
        self.assertIn("require.False(t, held)", tests)

    def test_router_client_knows_when_an_update_has_no_previous_identity(self):
        public, _, tests = transferia_contracts.contract("P30", 1, "example.org/project")
        self.assertIn("previous primary key", public)
        self.assertIn("return an error", public)
        self.assertIn("row.OldKeys = abstract.EmptyOldKeys()", tests)
        self.assertIn("require.Error(t, err)", tests)

    def test_skiff_client_knows_which_wire_types_preserve_the_schema(self):
        public, _, tests = transferia_contracts.contract("P11", 1, "example.org/project")
        self.assertIn("skiff.Format value", public)
        self.assertIn("metadata requests", public)
        for wire_type in ("TypeUint8", "TypeVariant8", "TypeRepeatedVariant8"):
            self.assertIn(f"skiff.{wire_type}", public)
            self.assertIn(f"skiff.{wire_type}", tests)
        self.assertIn("declared column order", public)

    def test_logger_client_knows_what_resets_after_a_summary(self):
        public, _, tests = transferia_contracts.contract("P08", 1, "example.org/project")
        self.assertIn("does not restore the message budget", public)
        self.assertIn("Any()", public)
        self.assertIn("field.Any()", tests)
        self.assertIn("requireSummary(t, sink.info, 2)", tests)

    def test_stream_client_can_predict_a_short_read_and_the_next_buffer(self):
        public, _, tests = transferia_contracts.contract("P09", 1, "example.org/project")
        self.assertIn("fill the requested chunk", public)
        self.assertIn("all unconsumed bytes", public)
        self.assertIn("bytes returned with io.EOF", public)
        self.assertIn('require.Equal(t, "abcd", string(reader.Data()))', tests)
        self.assertIn('require.Equal(t, "abcde", string(reader.Data()))', tests)

    def test_reader_client_distinguishes_reporting_from_skipping_an_error(self):
        public, _, tests = transferia_contracts.contract("P22", 1, "example.org/project")
        self.assertIn("Return a data error", public)
        self.assertIn("An empty listing also returns", public)
        self.assertIn("only a bad data sample", public)
        self.assertIn('kind == "data", reader.DiagnosticNextSample', tests)
        self.assertIn("require.Error(t, err)", tests)

    def test_stream_interoperability_client_knows_the_installed_template(self):
        public, _, tests = transferia_contracts.contract("P26", 1, "example.org/project")
        for call in ("github.com/tink-crypto/tink-go/v2/streamingaead", "AES256GCMHKDF1MBKeyTemplate()"):
            self.assertIn(call, public)
            self.assertIn(call, tests)
        self.assertIn("empty associated data", public)

    def test_partition_client_can_compare_serialized_assignments(self):
        public, _, tests = transferia_contracts.contract("P04", 1, "example.org/project")
        self.assertIn('Topic string and Partition uint32', public)
        self.assertIn('"topic" and "partition"', public)
        self.assertIn("abstract.Partition", tests)
        self.assertIn('{"topic":"a","partition":10}', tests)

    def test_metrics_clients_know_how_to_collect_a_registry_snapshot(self):
        for task in ("P28", "P29"):
            with self.subTest(task=task):
                public, _, tests = transferia_contracts.contract(task, 1, "example.org/project")
                for call in ("library/go/core/metrics", "solomon.NewRegistry(nil)", "registry.Gather()", "List()"):
                    self.assertIn(call, public)
                    self.assertIn(call, tests)

    def test_every_stage_publishes_the_calls_used_by_its_external_client(self):
        projects = [task for task in catalog.tasks() if task["family"] == "transferia"]
        self.assertEqual(len(projects), 31)
        self.assertEqual(sum(task["stages"] for task in projects), 60)
        for task in projects:
            for number in range(1, task["stages"] + 1):
                with self.subTest(project=task["id"], stage=number):
                    self._check_public_client(task, number)

    def _check_public_client(self, task, number):
        _, step = transferia._step(task, number)
        entry = {
            "E02": "pkg/providers/clickhouse/schema/ddl_parser",
            "P25": "pkg/providers/clickhouse",
        }.get(task["id"], step["package"])
        module = "example.org/project"
        manifest = {"go.mod": f"module {module}\n".encode()}
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_module_files", return_value=manifest), \
                patch.object(transferia.replay, "git", side_effect=AssertionError("historical tests required")):
            _, spec = catalog._stage(task, number)
        self.assertEqual(spec["entry"], entry)
        self.assertIn("offline without external services or skipped cases", spec["prompt"])
        description, adapter, tests = transferia_contracts.contract(task["id"], number, f"{module}/{entry}")
        self.assertIn(description, spec["prompt"])
        self.assertIn(description, spec["requirement"])
        self.assertIn(step["prompt"], spec["prompt"])
        if task["id"] == "P06":
            self.assertIn("uint32 or uint64 offsets", description)
        if task["id"] == "P10":
            self.assertIn("<layout>/<schema>/<table>/", description)
        if task["id"] == "E01":
            self.assertIn("testdata/quoted-newline.txt", spec["prompt"])
            self.assertIn("TestStage01", spec["prompt"])
            self.assertEqual("multiline entries" in spec["prompt"], number < 4)
            self.assertEqual("TestStage04 use UnparsedPolicyContinue" in spec["prompt"], number == 4)
        if task["id"] == "E02":
            self.assertIn("ExtractNameClusterEngine(sql string) (onClusterClause, engineStr string, found bool)", description)
            self.assertIn(f"Go package parser, import '{module}/{entry}'", spec["prompt"])
            self.assertIn("ddl.ExtractNameClusterEngine(", tests)
        self.assertIn(f'"{module}/{entry}"', tests)
        self.assertTrue(tests.startswith(f"package {spec['package']}_test\n"))
        solution = {**manifest, spec["test_file"]: b"participant", f"{entry}/public_test.go": b"smoke"}
        if adapter:
            path = f"{entry}/diagnostic_adapter.go"
            self.assertIn(path, spec["prompt"])
            with self.assertRaises(checks.InvalidCandidate):
                transferia._contract_tests(task, number, spec, solution)
            solution[path] = b"participant adapter"
        files, required = transferia._contract_tests(task, number, spec, solution)
        self.assertEqual(files[f"{entry}/independent_contract_test.go"], tests.encode())
        self.assertTrue(required)
        self.assertEqual(required, transferia.replay.test_names(tests))
        self.assertFalse(set(step["tests"]) & files.keys())
        self.assertNotIn(spec["test_file"], files)
        self.assertNotIn(f"{entry}/public_test.go", files)
        if adapter:
            self.assertEqual(files[path], solution[path])

    def test_only_the_conflicting_pre_change_tests_leave_the_starter(self):
        exclusions = {
            "P07": {"parser_test.go", "utils_json_test.go"},
            "P10": {"snapshot_gzip_test.go", "snapshot_sink_test.go", "util_test.go", "replication_sink_test.go"},
            "P11": {"discovery_test.go"},
            "P13": {"sharding_storage_test.go"},
            "P18": {"build_ddl_for_sink_utils_test.go"},
            "P23": {"l_window_test.go"},
        }
        for task_id, excluded in exclusions.items():
            with self.subTest(task=task_id):
                task = {"id": task_id}
                _, step = transferia._step(task, 1)
                package = step["package"]
                starter = {"go.mod": b"module demo", f"{package}/public_test.go": b"smoke"}
                original = {**starter, **{f"{package}/{name}": b"old" for name in excluded}}
                with patch.object(transferia, "repository", return_value=Path(".")), \
                        patch.object(transferia, "_source", return_value=original.copy()):
                    visible = transferia.starter(task, {"entry": package})
                    self.assertEqual(visible, starter)
                    self.assertFalse(visible.keys() & set(step["tests"]))
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value=original.copy()):
            self.assertEqual(transferia.starter({"id": "P16"}, {"entry": package}), original)

    def test_external_clients_cover_split_offsets_and_nested_frames(self):
        cases = {
            "P02": {"TestContractIndexedRecovery", "TestContractSavedIndexZero", "TestContractSinkFailure"},
            "P07": {"TestContractProtobufIndex", "TestContractProtobufPaths", "TestContractJSONNaming"},
        }
        for task_id, expected in cases.items():
            with self.subTest(task=task_id):
                task = {"id": task_id}
                package = transferia._step(task, 1)[1]["package"]
                _, required = transferia._contract_tests(
                    task, 1, {"entry": package, "module": "demo"}, {f"{package}/diagnostic_adapter.go": b"bridge"})
                self.assertLessEqual(expected, required)

    def test_indexed_recovery_publishes_the_grouped_item_acknowledgements(self):
        description, _, tests = transferia_contracts.contract("P02", 1, "demo")
        self.assertIn("one entry per input item", description)
        self.assertIn("including skipped items", description)
        self.assertIn("together in one", description)
        self.assertIn("[42, 42, 42, 42]", description)
        for group in ("10, 10, 10", "11, 11"):
            self.assertIn(f"[]uint64{{{group}}}", tests)
            self.assertNotIn(f"[{group}]", description)
        for mode in ("mixed", "split"):
            self.assertIn(f't.Run("{mode}"', tests)

    def test_p12_keeps_active_connection_checks_in_the_starter(self):
        task = {"id": "P12"}
        _, step = transferia._step(task, 1)
        package = step["package"]
        path = f"{package}/client_test.go"
        original = b"".join(f"func {name}(t *testing.T) {{\n\tt.Skip()\n}}\n".encode()
                            for name in ("TestStorage", "TestSink", "TestWithConnectionRealCluster"))
        original += b"func TestWithConnection(t *testing.T) {}\nfunc TestNewPgConnPoolConfig_DNSError(t *testing.T) {}\n"
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value={path: original}), \
                patch.object(transferia.replay, "git", return_value=original):
            starter = transferia.starter(task, {"entry": package})
            selected, _ = transferia._contract_tests(task, 1, {"entry": package, "module": "demo"},
                                                   {**starter, f"{package}/diagnostic_adapter.go": b"bridge"})
        self.assertEqual(transferia.replay.test_names(starter[path].decode()),
                         {"TestWithConnection", "TestNewPgConnPoolConfig_DNSError"})
        self.assertNotIn(path, selected)
        self.assertIn(b"TestContractStatementBudget", selected[f"{package}/independent_contract_test.go"])
        public, adapter, tests = transferia_contracts.contract("P12", 1, "example.org/project")
        for text in (public, adapter, tests):
            self.assertIn("DiagnosticInsertPlan(", text)
        self.assertIn("require.Len(t, planned, statements)", tests)
        self.assertIn("TestContractStatementBudget", tests)
        self.assertIn("CREATE TRIGGER count_insert", tests)

    def test_clickhouse_starter_keeps_offline_checks_and_excludes_only_live_calls(self):
        task = {"id": "P25"}
        entry = "pkg/providers/clickhouse"
        live = {
            "a2_data_provider_test.go": ["TestClickhouseProvider", "TestSwappedPortsConnectionClickhouseProvider",
                                         "TestConnectionClickhouseProvider",
                                         "TestProviderTargetKeepsHomogeneousHTTPWithExactlyOnceFlag"],
            "a2_target_test.go": ["TestTargetPush"],
            "snapshot_adapter_test.go": ["TestSnapshotAdapterUploadCleanupWithoutSchema",
                                         "TestSnapshotAdapterNativeReplacing",
                                         "TestSnapshotAdapterRejectsNormalizedAlternativeNameCollision"],
        }
        files = {
            f"{entry}/{name}": "".join(f"func {test}(t *testing.T) {{}}\n" for test in tests).encode()
            + b"func TestOffline(t *testing.T) {}\n"
            for name, tests in live.items()
        }
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value=files.copy()):
            starter = transferia.starter(task, {"entry": entry})
        for name in live:
            path = f"{entry}/{name}"
            self.assertEqual(transferia.replay.test_names(starter[path].decode()), {"TestOffline"})
        _, required = transferia._contract_tests(task, 1, {"entry": entry, "module": "demo"},
                                                  {**starter, f"{entry}/diagnostic_adapter.go": b"bridge"})
        self.assertIn("TestContractRefreshOnReconnect", required)
        self.assertIn("TestContractShardReplacement", required)

    def test_only_live_s3_calls_are_excluded_from_the_public_baseline(self):
        task = {"id": "P14"}
        _, step = transferia._step(task, 1)
        package = step["package"]
        path = f"{package}/snapshot_sink_test.go"
        original = (b'func TestS3Sink(t *testing.T) {\n'
                    b'\tt.Run("testS3SinkUploadTable", testS3SinkUploadTable)\n'
                    b'\tt.Run("testS3SinkUploadTableGzip", testS3SinkUploadTableGzip)\n'
                    b'\tt.Run("testJsonSnapshot", testJsonSnapshot)\n'
                    b'\tt.Run("testRotationParquet", testRotationParquet)\n}\n'
                    b'func TestSnapshotSink_DropTable(t *testing.T) {}\n')
        with patch.object(transferia, "repository", return_value=Path(".")), \
                patch.object(transferia, "_source", return_value={path: original}):
            visible = transferia.starter(task, {"entry": package})
        self.assertEqual(visible[path], b'func TestS3Sink(t *testing.T) {\n'
                         b'\tt.Run("testRotationParquet", testRotationParquet)\n}\n'
                         b'func TestSnapshotSink_DropTable(t *testing.T) {}\n')

    def test_replace_checks_each_upload_and_both_pages_of_parts(self):
        _, _, tests = transferia_contracts.contract("P14", 1, "demo")
        for operation in ("ListParts", "CompleteMultipartUpload"):
            method = tests.split(f"func (s *store) {operation}(", 1)[1].split("\n}", 1)[0]
            self.assertIn("in.Key", method)
            self.assertIn("in.UploadId", method)
        for upload in ("one", "two"):
            for number in (1, 2):
                self.assertIn(f'"{upload}-{number}"', tests)

    def test_reader_at_covers_full_and_short_final_ranges(self):
        _, _, tests = transferia_contracts.contract("P26", 1, "demo")
        self.assertIn("len(payload) - 1024", tests)
        self.assertIn("len(payload) - 512", tests)
        self.assertIn("end == len(payload) && err == io.EOF", tests)
        self.assertIn("require.Error(t, err)", tests)
        self.assertIn("part[:n]", tests)

    def test_metric_clients_know_the_registry_value_type(self):
        for task in ("P28", "P29"):
            with self.subTest(task=task):
                description, _, tests = transferia_contracts.contract(task, 1, "demo")
                self.assertIn("Value() returns any", description)
                self.assertIn("Value().(", tests)
        description, _, tests = transferia_contracts.contract("P29", 1, "demo")
        self.assertIn("replication.oldest_pending_age_sec", description)
        self.assertIn("float64 gauge in seconds", description)
        self.assertIn("metric.Value().(float64)", tests)

    def test_assignment_check_selects_the_published_metric_and_partition(self):
        description, _, tests = transferia_contracts.contract("P28", 1, "demo")
        for name in ("replication.source_checked_at", "topic", "partition"):
            self.assertIn(name, description)
            self.assertIn(f'"{name}"', tests)
        self.assertIn('registry.Gauge("unrelated")', tests)
        self.assertNotIn("snapshot.List()[0]", tests)
        self.assertIn("require.Len(t, matches, 1)", tests)
        self.assertIn("require.Equal(t, stamp, value)", tests)
        self.assertIn("require.Equal(t, float64(stamp), value)", tests)
        self.assertIn("unexpected timestamp type", tests)

    def test_unchanged_requirements_still_count_and_candidate_tests_cannot_replace_them(self):
        task = {"id": "P07", "aliases": []}
        _, step = transferia._step(task, 1)
        package = step["package"]
        spec = {"entry": package, "module": "demo", "test_files": [f"{package}/diagnostic_test.go"]}
        starter = {"go.mod": b"module demo", f"{package}/public_test.go": b"smoke",
                   f"{package}/parser.go": b"initial"}
        submitted = {**starter, f"{package}/parser.go": b"candidate",
                     f"{package}/diagnostic_adapter.go": b"adapter",
                     f"{package}/parser_test.go": b"participant tests"}
        original = submitted.copy()

        def evaluate(image, files, entry, required, **options):
            self.assertEqual(entry, package)
            self.assertTrue(options["selected"])
            self.assertNotIn(f"{package}/parser_test.go", files)
            self.assertNotIn(f"{package}/public_test.go", files)
            self.assertIn(b"demo/" + package.encode(), files[f"{package}/independent_contract_test.go"])
            return {"cases": {name: name != "TestContractJSONNaming" for name in required}, "skipped": []}

        with patch.object(transferia, "starter", return_value=starter), \
                patch.object(transferia.replay, "git", side_effect=AssertionError("historical test fetched")), \
                patch.object(checks, "go_tests", side_effect=evaluate):
            result = transferia.accept(task, 1, spec, submitted, "image", reference=False)
            self.assertEqual(submitted, original)
            self.assertFalse(result["cases"][f"{package}:TestContractJSONNaming"])
            self.assertTrue(result["cases"][f"{package}:TestContractProtobufIndex"])
            submitted[f"{package}/public_test.go"] = b"changed"
            with self.assertRaises(checks.InvalidCandidate):
                transferia.accept(task, 1, spec, submitted, "image", reference=False)

    def test_only_the_local_s3_subtest_is_selected(self):
        task = {"id": "P10"}
        description, _, _ = transferia_contracts.contract("P10", 1, "demo")
        self.assertIn("ChangeItem.Size.Read (uint64)", description)
        self.assertIn("abstract.RawEventSize(readBytes uint64)", description)
        _, step = transferia._step(task, 1)
        package = step["package"]
        files, required = transferia._contract_tests(
            task, 1, {"entry": package, "module": "demo"}, {f"{package}/diagnostic_adapter.go": b"bridge"})
        self.assertIn("TestContractRotation", required)
        self.assertNotIn("TestS3Sink", required)
        self.assertNotIn(f"{package}/snapshot_sink_test.go", files)


if __name__ == "__main__":
    unittest.main()
