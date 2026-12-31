"""Verify that the public handoff names and external checks stay in sync."""

from importlib import import_module
import re
import unittest

from benchmark.full import catalog_transferia as transferia
from benchmark.full.transferia_contracts import p14, p15, p24, p25, p27


class TransferiaGroupBTest(unittest.TestCase):
    def test_external_checks_call_only_declared_entry_points(self):
        for number in range(14, 23):
            task_id = f"P{number}"
            with self.subTest(task=task_id):
                module = import_module(f"benchmark.full.transferia_contracts.{task_id.lower()}")
                interface, adapter, tests = module.contract(1)
                _, step = transferia._step({"id": task_id}, 1)
                entry = step["package"].split("/")[-1]
                self.assertTrue(adapter.startswith(f"package {entry}\n"))
                self.assertTrue(tests.startswith(f"package {entry}_test\n"))
                alias, = re.findall(r'(?m)^\s*(\w+) "\$MODULE"$', tests)
                calls = re.findall(rf"\b{alias}\.(\w+)\(", tests)
                self.assertTrue(calls)
                for name in calls:
                    self.assertTrue(name[0].isupper())
                    self.assertIn(f"func {name}(", interface)
                    self.assertIn(f"func {name}(", adapter)
                checks = transferia.replay.test_names(tests)
                self.assertTrue(any(name.startswith("TestContract") for name in checks))
                self.assertEqual("TestIntegration_RunPod" in checks, task_id == "P16")

    def test_multipart_interface_matches_the_external_store(self):
        interface, adapter, tests = p14.contract(1)
        signatures = re.findall(r"func \(s \*store\) (.+) \{", tests)
        expected = [signature.replace("(in ", "(") for signature in signatures]
        self.assertEqual(len(expected), 8)
        self.assertIn("Upload(*s3manager.UploadInput) (*s3manager.UploadOutput, error)", expected)
        for source in (interface, adapter):
            declaration = re.search(r"type DiagnosticMultipart interface \{\n(.*?)\n\}", source, re.S)
            self.assertIsNotNone(declaration)
            self.assertCountEqual(expected, [line.strip() for line in declaration[1].splitlines()])

    def test_pod_integration_and_local_check_exercise_the_same_operation(self):
        from benchmark.full.transferia_contracts import p16

        _, _, tests = p16.contract(1)
        local, guest = tests.split("func TestIntegration_RunPod(")
        self.assertIn("httptest.NewServer", local)
        self.assertIn("container.DiagnosticRunPod(", local)
        self.assertIn("container.DiagnosticRunPod(", guest)
        self.assertIn("TEST_KUBERNETES_INTEGRATION", guest)
        self.assertIn('"kind", "create", "cluster"', guest)
        self.assertIn('"kind", "delete", "cluster"', guest)
        self.assertIn('"hello-pod\\n"', guest)

    def test_pod_status_response_preserves_the_created_identity(self):
        from benchmark.full.transferia_contracts import p16

        _, _, tests = p16.contract(1)
        create, status = tests.split('case r.Method == "GET" && r.URL.Path == "/api/v1/namespaces/default/pods/worker":')
        status = status.split('case r.Method == "GET"', 1)[0]
        self.assertIn('pod.UID = "created-pod"', create)
        self.assertIn("created.Store(&pod)", create)
        self.assertIn("pod := created.Load()", status)
        self.assertIn("pod.Status.Phase = phase", status)
        self.assertIn("Encode(pod)", status)

    def test_docker_cancellation_follows_start_in_either_attachment_order(self):
        _, _, tests = p15.contract(1)
        start = tests.split("func (d *daemon) ContainerStart(", 1)[1].split("\n}", 1)[0]
        attach = tests.split("func (d *daemon) ContainerAttach(", 1)[1].split("\n}", 1)[0]
        self.assertIn("d.cancel()", start)
        self.assertNotIn("d.cancel()", attach)
        self.assertIn("require.ElementsMatch", tests)
        self.assertNotIn('"create", "start id", "attach id"', tests)

    def test_index_check_accepts_both_statement_forms(self):
        _, _, tests = p24.contract(1)
        self.assertIn("case *ast.AlterTableStmt:", tests)
        self.assertIn("case *ast.CreateIndexStmt:", tests)
        self.assertNotIn('"ALTER TABLE"', tests)

    def test_discovery_responds_to_endpoint_changes_independently_of_pool_startup(self):
        _, _, tests = p25.contract(1)
        self.assertNotIn("calls", tests)
        self.assertIn("pool.SetMaxIdleConns(0)", tests)
        self.assertIn("RECIPE_CLICKHOUSE_NATIVE_PORT", tests)
        self.assertIn("INSERT INTO", tests)
        self.assertIn("SELECT", tests)

    def test_shard_recovery_is_required_in_addition_to_pool_reconnects(self):
        interface, adapter, _ = p25.contract(1)
        self.assertIn("func NewDiagnosticShard(", interface)
        self.assertIn("table is not ready", interface)
        self.assertIn("plain error after rollback", interface)
        self.assertIn("commit outcome is uncertain", interface)
        package = "pkg/providers/clickhouse"
        files, required = transferia._contract_tests(
            {"id": "P25"}, 1, {"entry": package, "module": "demo"},
            {f"{package}/diagnostic_adapter.go": adapter.encode()})
        client = files[f"{package}/independent_contract_test.go"]
        self.assertIn(b"sink.NewDiagnosticShard(", client)
        self.assertIn(b"shard.Push(", client)
        self.assertLessEqual({
            "TestContractRefreshOnReconnect", "TestContractCancelDiscovery",
            "TestContractShardReplacement", "TestContractShardBackpressure",
            "TestContractShardFatalInsert", "TestContractShardFatalDiscovery",
        }, required)

    def test_replica_metadata_reads_do_not_consume_write_expectations(self):
        interface, _, tests = p25.contract(1)
        self.assertIn("queries are optional", interface)
        fixture = tests.split("type replica struct", 1)[1].split("func pushShard(", 1)[0]
        self.assertNotIn("ExpectQuery(", fixture)
        for table in ("system.tables", "system.columns"):
            self.assertIn(table, fixture)
        for operation in ("ExpectExec", "ExpectCommit", "ExpectRollback", "ExpectClose"):
            self.assertIn(operation + "(", fixture)

    def test_snapshot_operations_and_replay_are_part_of_the_public_contract(self):
        interface, adapter, tests = p27.contract(1)
        self.assertIn("logical identifiers", interface)
        self.assertIn("share one server", interface)
        for method in ("WaitForStagingDDL", "PrepareLoadingTables", "RenamePartTable", "PartTableIdentityHostName"):
            self.assertIn(method + "(", interface)
            self.assertIn(method + "(", tests)
        for name in re.findall(r"func (\w+)\(", adapter):
            self.assertIn(name + "(", interface)
            self.assertIn("upload." + name + "(", tests)
        self.assertIn("TestContractTwoShards", tests)
        self.assertIn("TestContractLostReply", tests)
        self.assertIn("RENAME TABLE", tests)
        self.assertIn("SELECT count()", tests)

    def test_lost_reply_counts_rows_even_in_unpublished_tables(self):
        interface, _, tests = p27.contract(1)
        self.assertIn("never published", interface)
        self.assertIn("sum(written_rows) FROM system.query_log", tests)
        self.assertIn("SYSTEM FLUSH LOGS", tests)
        replay = tests.split("func TestContractLostReply(", 1)[1]
        _, after_rename, after_replay = replay.split('stage.deliver(t, "retry", "green")')
        for phase in (after_rename, after_replay):
            self.assertIn("require.Equal(t, uint64(1), stage.insertedRows(t))", phase)


if __name__ == "__main__":
    unittest.main()
