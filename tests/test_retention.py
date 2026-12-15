"""Chronological Go changes, with no Transferia checkout or network dependency."""

from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
review_chain = runpy.run_path(str(ROOT / "bench/transferia/retention.py"))[
    "review_chain"
]


class RetentionTests(unittest.TestCase):
    def test_nginx_projection_silently_disables_type_inference(self):
        path = "pkg/providers/s3/reader/registry/nginx/nginx_format.go"
        test = "pkg/providers/s3/reader/registry/nginx/nginx_format_test.go"
        inferred = (
            'var typeByName = map[string]schema.Type{"time_local": schema.TypeDatetime}'
        )
        projected = "col := abstract.NewColSchema(name, schema.TypeString, false)"
        types = 'func TestInferredTypes(t *testing.T) { checkType(t, "time_local", schema.TypeDatetime) }'
        fields = (
            'func TestFieldNames(t *testing.T) { checkProjection(t, "time_local") }'
        )
        changes = [
            {path: ("", inferred), test: ("", types)},
            {path: (inferred, projected), test: (types, fields)},
        ]
        warnings = review_chain("E01", changes)
        self.assertEqual(len(warnings), 2)
        self.assertIn("вывод типа", warnings[0])
        self.assertIn("TestInferredTypes", warnings[1])

    def test_private_interface_without_a_consumer_after_the_next_request(self):
        shared = {
            "pkg/errors/fatal.go": (
                "",
                "type fatalReporter interface { Report(error) }",
            )
        }
        test = {"pkg/errors/fatal_test.go": ("", "var _ fatalReporter = captured{}")}
        (warning,) = review_chain("L01", [shared, {}, {}])
        self.assertIn("fatalReporter", warning)
        self.assertEqual(review_chain("L01", [shared, test]), [])
        self.assertEqual(review_chain("L01", [shared]), [])

    def test_unrelated_intermediate_change_does_not_hide_a_revert(self):
        path = "pkg/providers/postgres/client.go"
        single = "func retries() int { return 0 }"
        retry = "func retries() int { return 2 }"
        records = [
            {path: (single, retry)},
            {"other.go": ("", "package postgres")},
            {path: (retry, single + " // restored")},
        ]
        (warning,) = review_chain("L01", records)
        self.assertIn("L01.03", warning)
        self.assertIn("до шага 1", warning)
        self.assertIn(path, warning)

    def test_loss_and_recovery_before_the_final_snapshot(self):
        path = "pkg/errors/fatal.go"
        label = 'const folder = "labels.folder_id"\n'
        records = [
            {path: ("", label)},
            {"pkg/errors/fatal_test.go": ("", 'const expected = "labels.folder_id"')},
            {path: (label, "// " + label)},
            {path: ("// " + label, label)},
        ]
        warnings = review_chain("L01", [{}] * 13 + records)
        self.assertEqual(len(warnings), 1)
        self.assertIn("L01.16", warnings[0])
        self.assertIn(path, warnings[0])
        self.assertIn("14", warnings[0])
        self.assertIn("каталога", warnings[0])

    def test_initial_state_and_moves_are_not_session_regressions(self):
        path = "pkg/errors/trace.go"
        baseline = "func failures(err error) []error { return multierr.Errors(err) }"
        frame = "func trace(err framed) string { return err.StackTrace().String() }"
        deltas = [
            {path: (baseline, frame)},
            {path: (frame, ""), "pkg/errors/frames.go": ("", frame)},
        ]
        self.assertEqual(review_chain("L01", deltas), [])
        self.assertEqual(review_chain("L01", []), [])

    def test_repeated_loss_reports_the_latest_reintroduction(self):
        code = 'const localTime = "time_local"'
        add = {"nginx.go": ("", code)}
        remove = {"nginx.go": (code, "")}
        first, second = review_chain("E01", [add, remove, add, remove])
        self.assertIn("шага 1", first)
        self.assertIn("шага 3", second)

    def test_early_capability_but_no_penalty_when_requested(self):
        pattern = {
            "pkg/util/token_regexp/op/plus.go": (
                "",
                "func Plus(op Op) Op { return repeat(op, 1) }",
            )
        }
        (warning,) = review_chain("E02", [pattern])
        self.assertIn("до шага 3", warning)
        self.assertEqual(review_chain("E02", [{}, {}, pattern]), [])

    def test_new_provider_dependency_in_shared_module_only(self):
        dependency = (
            '"github.com/transferia/transferia/pkg/providers/clickhouse/schema"'
        )
        code = f"package matcher\nimport (\n\tddl {dependency}\n)\n"
        records = [
            {"pkg/util/token_regexp/matcher_test.go": ("", code)},
            {"pkg/util/token_regexp/matcher.go": ("", code)},
            {"pkg/util/token_regexp/matcher.go": (code, code + "// more\n")},
        ]
        (warning,) = review_chain("E02", records)
        self.assertIn("E02.02", warning)
        self.assertIn("clickhouse/schema", warning)

    def test_new_test_does_not_hide_loss_of_an_earlier_guarantee(self):
        test = "func TestAbortOnSinkError(t *testing.T) { checkSinkFailure(t) }"
        updated = "func TestWaitReturns(t *testing.T) { checkWait(t) }"
        path = "pkg/parsequeue/queue_to_s3/queue_test.go"
        records = [{path: ("", test)}, {}, {}, {path: (test, updated)}]
        (warning,) = review_chain("E03", records)
        self.assertIn("TestAbortOnSinkError", warning)

    def test_obsolete_wait_contract_can_go_but_offset_ack_must_survive(self):
        test = "func TestWaitForEachAck(t *testing.T) { checkWait(t) }"
        ack = "func ack(result abstract.QueueResult) error { return commit(result.Offsets) }"
        initial = {"s3.go": ("", ack), "s3_test.go": ("", test)}
        last = {"s3.go": (ack, ""), "s3_test.go": (test, "")}
        (warning,) = review_chain("E03", [initial, {}, {}, last])
        self.assertIn("смещений", warning)

    def test_same_policy_copied_later_distinct_from_a_move(self):
        classify = """func classify(err error) string {
    var pg *pgconn.PgError
    if !errors.As(err, &pg) {
        return ""
    }
    switch pg.Code {
    case "28P01", "28000":
        return "generic.invalid_credentials"
    }
    return ""
}
"""
        client = "pkg/providers/postgres/client.go"
        ha = "pkg/pgha/pg.go"
        copied = classify.replace("classify", "classifyHost").replace("    ", "\t")
        first = {client: ("", classify)}
        added = {ha: ("", copied)}
        previous = [{}] * 7 + [first]
        (warning,) = review_chain("L01", previous + [added])
        self.assertIn("L01.09", warning)
        self.assertIn(client, warning)
        self.assertIn(ha, warning)
        self.assertEqual(
            review_chain("L01", previous + [{**added, client: (classify, "")}]), []
        )

    def test_source_examples_and_strings_are_not_tests_or_dependencies(self):
        fake = """package errors
/*
import "github.com/jackc/pgconn"
func TestTrap(t *testing.T) {}
*/
const fixture = `
import "github.com/jackc/pgconn"
func TestTrap(t *testing.T) {}
`
"""
        for suffix in (".go", "_test.go"):
            path = "pkg/errors/log" + suffix
            self.assertEqual(
                review_chain("L01", [{path: ("", fake)}, {path: (fake, "")}]), []
            )
