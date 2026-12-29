"""The contract of each stage includes the still-active checks of its predecessors."""

import json
import re
import unittest

from benchmark.full import catalog_transferia as transferia
from benchmark.full import transferia_contracts


class TransferiaChainsTest(unittest.TestCase):
    def test_fatal_logging_can_be_configured_separately_from_stage_six(self):
        for number in range(5, 22):
            with self.subTest(number=number):
                call, adapter, tests = transferia_contracts.contract("L01", number, "example.org/project")
                for source in (call, adapter, tests):
                    self.assertEqual("ContractSetFatalLogger(" in source, number >= 6)
                self.assertEqual("TestContractFatalRouting" in tests, number >= 6)
                if number >= 6:
                    self.assertIn("logger.Log.Error(", tests)
                    self.assertIn("subject.ContractSetFatalLogger(nil)", tests)
                    self.assertIn("subject.ContractFatal(", tests)

    def test_error_clients_publish_new_calls_at_their_first_use(self):
        steps = transferia.replay.catalog()["L01"]["steps"]
        added = {
            8: ("coded.RegisterShortDescription", "coded.RegisterLinkWithText",
                "coded.GetShortDescription", "coded.GetLinks", "coded.LinkData"),
            10: ("subject.ContractIsPgError", "subject.ContractAnyErrHasCode"),
            11: ("pgha.NewFromHosts",),
            13: ("coded.New",),
            17: ("worker.SetErr", "json.Marshal", "json.Unmarshal", "model.AggregateWorkerErrors"),
            19: ("providers.Source", "providers.Activator", "provider.Activate", "callbacks.Upload", "subject.ContractWrap"),
        }
        for number in range(1, len(steps) + 1):
            with self.subTest(number=number):
                call, _, tests = transferia_contracts.contract("L01", number, "example.org/project")
                selectors = set(re.findall(r"\b\w+\.[A-Z]\w+", tests))
                for first, names in added.items():
                    for name in names:
                        self.assertEqual(name in selectors, number >= first, name)
                        if name in selectors:
                            self.assertIn(name.split(".")[1], call)
                if number >= 8:
                    self.assertIn("github.com/transferia/transferia/pkg/errors/coded", call)
                    self.assertIn("LinkData struct { Text string; URL string }", call)
                self.assertNotIn("pkg/providers/postgres/pgerrors", tests)
                if number >= 18:
                    self.assertIn('postgres.ApplyCommands(commands, *transfer, registry, "TABLE")', call)
                    self.assertIn("postgres.ApplyCommands(commands, *transfer, solomon.NewRegistry(", tests)

    def test_worker_status_uses_the_received_state(self):
        for number in range(17, 22):
            with self.subTest(number=number):
                _, _, tests = transferia_contracts.contract("L01", number, "example.org/project")
                self.assertIn("json.Marshal(worker)", tests)
                self.assertIn("json.Unmarshal(payload, &received)", tests)
                self.assertIn("model.AggregateWorkerErrors([]*model.OperationWorker{&received}", tests)
                self.assertIn("legacy error", tests)

    def test_snapshot_hint_associates_each_number_with_its_label(self):
        examples = {
            "role connection limit is 5, transfer parallelism is 6 (2 workers x 3 threads)": True,
            "role limit 5, worker count 2, threads per worker 3": True,
            "Requested 2 workers × 3 threads per worker. Maximum connections for this role: 5.": True,
            "Requested 3 workers × 2 threads per worker. Maximum connections for this role: 5.": False,
            "role limit 5, worker count 3, threads per worker 2": False,
            "role limit 2, worker count 5, threads per worker 3": False,
            "role limit 5, threads per worker 3": False,
            "role limit 5, worker count 2": False,
            "2 workers × 3 threads per worker": False,
        }
        for number in range(19, 22):
            call, _, tests = transferia_contracts.contract("L01", number, "example.org/project")
            for label in ("maximum connections for this role", "worker count", "threads per worker"):
                self.assertIn(label, call)
            literals = re.findall(r'require\.Regexp\(t, ("[^"]+"), status\.Message\)', tests)
            patterns = [re.compile(json.loads(literal)) for literal in literals]
            self.assertEqual(len(patterns), 3)
            for message, expected in examples.items():
                with self.subTest(number=number, message=message):
                    self.assertEqual(all(pattern.search(message) for pattern in patterns), expected)

    def test_postgres_code_ids_are_public_at_the_step_that_requires_them(self):
        steps = transferia.replay.catalog()["L01"]["steps"]
        added = {
            12: {"postgres.replication_slot_not_exist", "postgres.replication_slot_permission_denied",
                 "postgres.replication_slot_create_failed"},
            16: {"postgres.replication_slot_not_exist_no_tm_aux"},
            18: {"postgres.ddl_permission_denied", "postgres.ddl_undefined_object", "postgres.ddl_lock_timeout"},
            19: {"postgres.connection_limit_too_low"},
            20: {"postgres.database_not_found", "postgres.lock_timeout"},
        }
        for number in range(1, len(steps) + 1):
            with self.subTest(number=number):
                call, _, tests = transferia_contracts.contract("L01", number, "example.org/project")
                prompt = "\n".join(step["prompt"] for step in steps[:number]) + "\n" + call
                codes = set(re.findall(r'"((?:postgres|generic)\.[a-z_]+)"', tests))
                for first, names in added.items():
                    self.assertEqual(codes & names, names if number >= first else set())
                for code in codes:
                    self.assertIn(code, prompt)

    def test_queue_acknowledgement_uses_the_sink_result_without_row_metadata(self):
        public, _, tests = transferia_contracts.contract("E03", 1, "example.org/project")
        self.assertIn("without QueueMessageMeta", public)
        self.assertIn("independently of the submitted IDs", public)
        self.assertIn("deliver(t, results, 105)", tests)
        self.assertIn("[]uint64{105}, <-acked", tests)

    def test_queue_stages_extend_the_same_client(self):
        constructors = (
            "ContractQueue",
            "ContractQueueWithErrors",
            "ContractOrdinaryQueue",
            "ContractRotatingQueue",
        )
        signatures = {}
        for number, name in enumerate(constructors, 1):
            with self.subTest(number=number):
                call, adapter, tests = transferia_contracts.contract("E03", number, "example.org/project")
                declarations = dict(re.findall(r"func (Contract\w+)(\([^{}]+?\) ContractQueueHandle)", adapter))
                self.assertEqual(set(declarations), {*signatures, name})
                for previous in signatures:
                    self.assertEqual(signatures[previous], declarations[previous])
                for constructor, signature in declarations.items():
                    self.assertIn(" ".join((constructor + signature).split()), " ".join(call.split()))
                    self.assertRegex(tests, rf"\bsubject\.{constructor}\b")
                self.assertIn("parse func(int) []abstract.ChangeItem", declarations["ContractQueue"])
                self.assertEqual("Done() <-chan struct{}" in call, number >= 3)
                self.assertIn("Wait blocks", call)
                self.assertEqual("Wait returns immediately" in call, number == 4)
                self.assertIn("checkWait(subject.ContractQueue(", tests)
                self.assertEqual("checkWait(subject.ContractQueueWithErrors(" in tests, number >= 2)
                self.assertEqual("TestContractS3AckFailure" in tests, number >= 3)
                self.assertEqual("TestContractOrdinaryAckFailure" in tests, number >= 3)
                self.assertEqual("TestContractRotatingAckFailure" in tests, number == 4)
                self.assertIn("checkFailure(t, q, failure)", tests.split("func TestContractTerminalSinkError", 1)[1].split("\n}", 1)[0])
                signatures = declarations

    def test_explicit_schema_can_rename_a_field_by_position_from_stage_one(self):
        public, _, tests = transferia_contracts.contract("E01", 1, "example.org/project")
        self.assertIn("numeric ColSchema.Path", public)
        self.assertIn("zero-based position", public)
        self.assertIn("supplied column name and type", public)
        self.assertIn('col.Path = "1"', tests)
        self.assertIn('[]string{"alias"}, rows[0].ColumnNames', tests)

    def test_quoted_newline_changes_meaning_at_stage_four(self):
        for number in range(1, 5):
            with self.subTest(number=number):
                call, _, tests = transferia_contracts.contract("E01", number, "example.org/project")
                self.assertIn('source "github.com/transferia/transferia/pkg/providers/s3"', tests)
                self.assertIn("TestContractQuotedNewline", tests)
                self.assertIn(r'200 \"GET /ab\nbroken\"\n201 \"GET /ok\"\n', tests)
                self.assertIn('[]any{int64(201), "GET /ok"}', tests)
                self.assertEqual(r'[]any{int64(200), "GET /ab\nbroken"}' in tests, number < 4)
                self.assertEqual("UnparsedPolicyContinue" in call, number == 4)
                self.assertEqual("source.UnparsedPolicyContinue" in tests, number == 4)

    def test_repeated_match_can_start_and_end_inside_the_input(self):
        public, _, tests = transferia_contracts.contract("E02", 3, "example.org/project")
        self.assertIn("anywhere in text", public)
        self.assertIn("whitespace between repetitions", public)
        self.assertIn("before start item  item end after", tests)
        self.assertIn('require.Equal(t, "item  item", capture)', tests)

    def test_all_stages_keep_their_public_checks(self):
        for key in ("E01", "E02", "E03", "L01"):
            previous = set()
            chain = transferia.replay.catalog()[key]
            for number in range(1, len(chain["steps"]) + 1):
                with self.subTest(key=key, number=number):
                    call, adapter, tests = transferia_contracts.contract(key, number, "example.org/project")
                    cases = transferia.replay.test_names(tests)
                    self.assertTrue(cases)
                    self.assertTrue(previous <= cases, previous - cases)
                    self.assertIn("_test\n", tests.split("import (")[0])
                    self.assertNotRegex(tests + adapter, r"\$MODULE|@[A-Z_]+@")
                    imports = re.findall(r'(?m)^\s*(?:\w+ )?"([^"]+)"$', tests.split(")\n", 1)[0])
                    self.assertEqual(len(imports), len(set(imports)))
                    for name in re.findall(r"func (Contract\w+)\(", adapter):
                        self.assertIn(name, call)
                        self.assertIn(name, tests)
                    previous = cases

    def test_later_stages_replace_only_the_changed_behavior(self):
        module = "example.org/project"
        call, adapter, tests = transferia_contracts.contract("L01", 19, module)
        self.assertIn("ContractWrap(err error) error", call)
        self.assertIn("func ContractWrap(err error) error { return err }", adapter)
        self.assertIn("require.Same(t, err, subject.ContractWrap(err))", tests)
        self.assertNotIn("postgres.lock_timeout", call + adapter + tests)
        for number in range(11, 22):
            with self.subTest(number=number):
                _, _, tests = transferia_contracts.contract("L01", number, module)
                expected = "generic.invalid_credentials" if number < 20 else "postgres.database_not_found"
                self.assertIn(f'const missingCode = "{expected}"', tests)
                self.assertIn('missingCode, subject.ToTransferStatusMessage(loginFailure(t, "3D000"', tests)
                self.assertIn('missingCode, subject.ToTransferStatusMessage(err).Code.ID()', tests)
                self.assertIn('{"3D000", "3D000"}', tests)
                self.assertIn('{"", "3D000"}', tests)
                for pair in ('{"3D000", "28P01"}', '{"28P01", "3D000"}'):
                    self.assertEqual(pair in tests, number >= 20)
                for pair in ('{"42501", "28P01"}', '{"28P01", "42501"}'):
                    self.assertEqual(pair in tests, number == 21)
                self.assertIn('"generic.invalid_credentials"', tests)

        _, _, first = transferia_contracts.contract("E03", 3, module)
        _, _, last = transferia_contracts.contract("E03", 4, module)
        self.assertIn("receive(t, q.Done())", first)
        self.assertNotIn("TestContractWaitPolicy", first)
        self.assertIn("TestContractWaitPolicy", last)
        self.assertIn("requireWaiting(t, ordinary.Wait)", last)
        self.assertIn("q.Wait()", last)
        rotation = last.split("func TestContractWaitPolicy", 1)[1]
        self.assertIn("q.Add(5)", rotation)
        self.assertIn("q.Add(8)", rotation)
        self.assertLess(rotation.index("receive(t, done)"), rotation.index("deliver(t, results, 105, 108)"))
        self.assertIn("[]uint64{105, 108}, receive(t, acked)", rotation)

    def test_earlier_tasks_do_not_require_future_operations(self):
        for key, step, future in (("E01", 3, "UnexpectedFieldBehavior"), ("E02", 2, "ContractRepeated"),
                                  ("E03", 1, "TestContractParseError"), ("L01", 20, "generic.database_access_denied")):
            with self.subTest(key=key):
                early = transferia_contracts.contract(key, step, "example.org/project")
                late = transferia_contracts.contract(key, step + 1, "example.org/project")
                self.assertNotIn(future, "".join(early))
                self.assertIn(future, "".join(late))


if __name__ == "__main__":
    unittest.main()
