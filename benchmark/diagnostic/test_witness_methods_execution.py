from copy import deepcopy
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import witness_methods_driver as driver
import witness_methods_execution as execution
import witness_methods_bank as bank
from diagnostic import read, record


class DriverTests(unittest.TestCase):
    def scenario(self, program, code, timeout=30):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "main.py").write_text(program, encoding="utf-8")
            scenario = execution.SCENARIO.read_text(encoding="utf-8")
            return driver.run_witness(workspace, code, scenario, timeout=timeout)

    def test_incorrect_result_at_successful_exit(self):
        verdict = self.scenario("print(9)", 'observe("value", 7, int(run_cli("query").stdout))')
        self.assertEqual(verdict["status"], "semantic")
        self.assertEqual(verdict["observations"], [
            {"kind": "operation", "step": 1, "label": "CLI",
             "input": {"argv": ["query"], "stdin": None, "expected_returncode": 0}},
            {"kind": "comparison", "step": 1, "label": "value",
             "expected": 7, "observed": 9, "matched": False},
        ])

    def test_explicit_entry_point_is_equivalent_to_arguments(self):
        program = "import sys; print(sys.argv[1])"
        for code in ('run_cli("7")', 'run_cli("python3", "main.py", "7")',
                     'run_cli("python", "./main.py", "7")'):
            with self.subTest(code=code):
                result = self.scenario(program, f'observe("value", "7", {code}.stdout.strip())')
                self.assertEqual(result["status"], "passed")
                self.assertEqual(result["observations"][0]["input"]["argv"], ["7"])

    def test_arguments_and_stdin_remain_distinct(self):
        result = self.scenario("import sys; print(sys.argv[1])",
                               'observe("value", "7", run_cli("python", "main.py", input="7").stdout)')
        self.assertEqual(result["status"], "execution")

    def test_successful_comparison(self):
        verdict = self.scenario("print(7)", 'observe("value", 7, int(run_cli().stdout))')
        self.assertEqual(verdict["status"], "passed")

    def test_invalid_observation_keeps_previous_trace_and_does_not_break_next_cell(self):
        program = "import json; print(json.dumps({'v': [chr(0xd800)]}))"
        checks = ("observe(('bill', 'total'), 7, 7)",
                  "observe('value', {'v':[7]}, json.loads(reply.stdout))",
                  "raise ValueError(chr(0xd800))")
        for check in checks:
            with self.subTest(check=check), tempfile.TemporaryDirectory() as folder:
                code = "import json\nreply = run_cli()\n" + check
                result = self.scenario(program, code)
                self.assertEqual(result["status"], "inconclusive")
                self.assertEqual([x["kind"] for x in result["observations"]], ["operation"])
                path = Path(folder) / "cell.json"
                record(path, result)
                self.assertEqual(result, read(path))
        following = self.scenario("print(7)", 'observe("total", 7, int(run_cli().stdout))')
        self.assertEqual(following["status"], "passed")

    def test_numeric_value_does_not_depend_on_json_spelling(self):
        code = """
import json
observe("total", {"values": [1434, 0]}, json.loads(run_cli().stdout))
"""
        for values, expected in (("[1434.0, -0.0]", "passed"), ("[1434.25, 0]", "semantic"),
                                 ('["1434", 0]', "semantic"), ("[1434, false]", "semantic")):
            with self.subTest(values=values):
                verdict = self.scenario('print(\'{"values": ' + values + '}\')', code)
                self.assertEqual(expected, verdict["status"])

    def test_exact_json_types_and_immutable_trace(self):
        for expected, actual in (("0", "False"), ('{"v":[1]}', '{"v":[True]}')):
            verdict = self.scenario("print(7)", f'run_cli(); observe("v", {expected}, {actual})')
            self.assertEqual(verdict["status"], "semantic")
        verdict = self.scenario("print(7)", """
data = {"n": [1]}
operation("request", data)
observe("n", [1], data["n"])
data["n"][0] = 2
operation("request", data)
observe("n", [2], data["n"])
""")
        self.assertEqual(verdict["observations"][0]["input"], {"n": [1]})
        self.assertEqual(verdict["observations"][1]["observed"], [1])

    def test_process_failure_before_comparison(self):
        verdict = self.scenario('raise RuntimeError("broken")', 'run_cli()')
        self.assertEqual(verdict["status"], "execution")
        self.assertEqual(verdict["observations"][-1]["observed"]["returncode"], 1)
        self.assertIn("RuntimeError: broken", verdict["evidence"])

    def test_documented_refusal(self):
        verdict = self.scenario('print("invalid"); raise SystemExit(2)', """
result = run_cli("invalid", expected_returncode=2)
observe("message", "invalid", result.stdout.strip())
""")
        self.assertEqual(verdict["status"], "passed")

    def test_unexpected_acceptance_is_semantic(self):
        verdict = self.scenario("print(7)", 'run_cli("invalid", expected_returncode=2)')
        self.assertEqual(verdict["status"], "semantic")
        self.assertEqual(verdict["observations"][-1]["observed"], 0)

    def test_exception_in_scenario_is_inconclusive(self):
        verdict = self.scenario("print(7)", """
observe("value", 7, int(run_cli().stdout))
raise RuntimeError("scenario bug")
""")
        self.assertEqual(verdict["status"], "inconclusive")
        self.assertEqual(verdict["observations"][-1]["matched"], True)

    def test_timeout_preserves_trace(self):
        verdict = self.scenario("print(7)", """
import time
observe("value", 7, int(run_cli().stdout))
time.sleep(10)
""", timeout=1)
        self.assertEqual(verdict["status"], "timeout")
        self.assertEqual(verdict["observations"][-1]["matched"], True)

    def test_comparison_without_operation(self):
        verdict = self.scenario("print(7)", 'observe("constant", 7, 7)')
        self.assertEqual(verdict["status"], "inconclusive")
        self.assertEqual(verdict["observations"], [])

    def test_budget(self):
        verdict = self.scenario("print(7)", "for _ in range(9): run_cli()")
        self.assertEqual(verdict["status"], "inconclusive")
        self.assertEqual(len(verdict["observations"]), 8)

    def test_suppressed_failure(self):
        verdict = self.scenario("print(7)", """
try:
    observe("value", 8, int(run_cli().stdout))
except Exception:
    pass
""")
        self.assertEqual(verdict["status"], "inconclusive")

    def test_step_association(self):
        verdict = self.scenario("print(7)", """
first = run_cli()
second = run_cli()
observe("first", 7, int(first.stdout), operation=1)
observe("second", 7, int(second.stdout), operation=2)
""")
        self.assertEqual(verdict["status"], "passed")
        self.assertEqual([x["step"] for x in verdict["observations"]], [1, 2, 1, 2])


class ReplayTests(unittest.TestCase):
    def test_reference_resume_reuses_first_attempt(self):
        accepted = {"method": "M01", "status": "ready", "prompt_sha256": "hash",
                    "witness": {"method_data": {"roles": {"result": [1]}}}}
        first = self.verdict("passed", 7)
        first["observations"].insert(0, {"kind": "operation", "input": "1", "step": 1})
        second = {**first, "seconds": 2.0}
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(execution, "execute_once", side_effect=[first, RuntimeError("Docker"), second]) as execute):
            path = Path(folder)
            with self.assertRaisesRegex(RuntimeError, "Docker"):
                execution.screen_reference(path, accepted, {}, {})
            self.assertFalse((path / "reference.json").exists())
            with self.assertRaises(ValueError):
                execution.screen_reference(path, {**accepted, "prompt_sha256": "different"}, {}, {})
            self.assertEqual(2, execute.call_count)
            result = execution.screen_reference(path, accepted, {}, {})
            self.assertEqual("ready", result["status"])
            self.assertEqual([first, second], result["references"])
            self.assertEqual(result, execution.screen_reference(path, accepted, {}, {}))
            self.assertEqual(3, execute.call_count)

    def test_numeric_spellings_in_repeated_failure_and_reference(self):
        first = self.verdict("semantic", 9)
        second = self.verdict("semantic", 9.0)
        with patch.object(execution, "execute_once", side_effect=[first, second]):
            self.assertEqual("semantic", execution.evaluate({}, {}, {"code": "scenario"})["status"])
        accepted = {"method": "M01", "status": "ready", "prompt_sha256": "hash",
                    "witness": {"method_data": {"roles": {"result": [1]}}}}
        attempts = [self.verdict("passed", v) for v in (7, 7.0)]
        for attempt in attempts:
            attempt["observations"].insert(0, {"kind": "operation", "input": "1", "step": 1})
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(execution, "execute_once", side_effect=attempts)):
            result = execution.screen_reference(Path(folder), accepted, {}, {})
            self.assertEqual("ready", result["status"])

    def verdict(self, status, value):
        return {"status": status, "evidence": "detail", "seconds": 1.0,
                "observations": [{"kind": "comparison", "step": 1, "label": "value",
                                  "expected": 7, "observed": value, "matched": value == 7}]}

    def test_repeat_failure_and_retain_attempts(self):
        first = self.verdict("semantic", 9)
        with patch.object(execution, "execute_once", side_effect=[first, first]) as execute:
            verdict = execution.evaluate({}, {}, {"code": "scenario"})
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(verdict["status"], "semantic")
        self.assertEqual(verdict["seconds"], 2)
        self.assertEqual(verdict["attempts"], [first, first])

    def test_unstable(self):
        first = self.verdict("semantic", 9)
        second = self.verdict("semantic", 8)
        with patch.object(execution, "execute_once", side_effect=[first, second]):
            verdict = execution.evaluate({}, {}, {"code": "scenario"})
        self.assertEqual(verdict["status"], "unstable")
        self.assertEqual(verdict["attempts"], [first, second])

    def test_infrastructure_failure_propagates(self):
        first = self.verdict("semantic", 9)
        with patch.object(execution, "execute_once", side_effect=[first, RuntimeError("Docker")]):
            with self.assertRaisesRegex(RuntimeError, "Docker"):
                execution.evaluate({}, {}, {"code": "scenario"})

    def test_different_json_types_are_unstable(self):
        first = self.verdict("semantic", {"n": [False]})
        second = self.verdict("semantic", {"n": [0]})
        with patch.object(execution, "execute_once", side_effect=[first, second]):
            self.assertEqual(execution.evaluate({}, {}, {"code": "scenario"})["status"], "unstable")


class ObservationPolicyTests(unittest.TestCase):
    # Fictional public store: previous history is preserved, new entries from
    # the same operation share a timestamp, and times strictly increase.
    old = "2001-01-01T10:00:00"
    quote = "Create a timestamp shared by both new histories, preserving the old history."
    witness = {"id": "M01", "code": "example scenario",
               "method_data": {"roles": {"example": [1, 2]}}}

    def policy(self):
        return {
            "version": execution.COMPARISON_VERSION,
            "method": "M01", "code_sha256": bank.digest(self.witness["code"]),
            "public_sha256": bank.digest([self.quote]), "requirement_stage": 1,
            "requirement": self.quote,
            "timestamps": {"old": {"type": "iso8601", "existing": self.old},
                           "new": {"type": "iso8601"}},
            "strictly_before": [["old", "new"]],
            "trace": [
                {"kind": "operation", "step": 1, "label": "write", "input": {"value": 7}},
                {"kind": "comparison", "step": 1, "label": "histories",
                 "expected": "updated", "matched": "*",
                 "observed": {"title": {"$history": [["old", "earlier"], ["new", "later"]]},
                              "removed": {"$history": [["old", True], ["new", False]]}}},
                {"kind": "operation", "step": 2, "label": "read", "input": {"id": 9}},
                {"kind": "comparison", "step": 2, "label": "latest",
                 "expected": "latest", "observed": "$time:new", "matched": "*"},
            ],
        }

    def receipt(self, created):
        return {
            "status": "passed", "evidence": "detail", "seconds": 0.1,
            "observations": [
                {"kind": "operation", "step": 1, "label": "write", "input": {"value": 7}},
                {"kind": "comparison", "step": 1, "label": "histories",
                 "expected": "updated", "matched": True,
                 "observed": {"title": {self.old: "earlier", created: "later"},
                              "removed": {self.old: True, created: False}}},
                {"kind": "operation", "step": 2, "label": "read", "input": {"id": 9}},
                {"kind": "comparison", "step": 2, "label": "latest",
                 "expected": "latest", "observed": created, "matched": True},
            ],
        }

    def test_compare_pair_without_removing_raw_observations(self):
        first = self.receipt("2001-01-01T10:00:01")
        second = self.receipt("2001-01-01T10:00:02")
        original = deepcopy([first, second])
        self.assertEqual("different", execution.compare_receipts(first, second)["contract"])
        policy = execution.policy_for(self.witness, [self.quote], policy=self.policy())
        self.assertEqual(
            {"strict": "different", "contract": "equal", "reason": "",
             "version": execution.COMPARISON_VERSION},
            execution.compare_receipts(first, second, policy=policy))
        self.assertEqual(original, [first, second])

    def test_literal_observation_preserves_structure_and_rejects_truncation(self):
        policy = self.policy()
        shape = policy["trace"][1]["observed"]
        policy["trace"][1]["observed"] = {"$literal": [shape]}
        first = self.receipt("2001-01-01T10:00:01")
        second = self.receipt("2001-01-01T10:00:02")
        for receipt in (first, second):
            entry = receipt["observations"][1]
            entry["observed"] = repr([entry["observed"]])
        registered = execution.policy_for(self.witness, [self.quote], policy=policy)
        self.assertEqual("equal", execution.compare_receipts(first, second, policy=registered)["contract"])
        for value in (second["observations"][1]["observed"][:-1],
                      second["observations"][1]["observed"].replace("False", "True"),
                      "x" * 1000):
            changed = deepcopy(second)
            changed["observations"][1]["observed"] = value
            self.assertNotEqual("equal", execution.compare_receipts(first, changed, policy=registered)["contract"])

    def test_changes_that_must_not_be_normalized(self):
        created = "2001-01-01T10:00:02"
        first = self.receipt("2001-01-01T10:00:01")
        missing_event = self.receipt(created)
        del missing_event["observations"][1]["observed"]["title"][created]
        reordered = self.receipt(created)
        reordered["observations"][1:3] = reversed(reordered["observations"][1:3])
        wrong_flag = self.receipt(created)
        wrong_flag["observations"][1]["observed"]["removed"][created] = True
        inconsistent = self.receipt(created)
        inconsistent["observations"][-1]["observed"] = "2001-01-01T10:00:03"
        changed_old = self.receipt(created)
        title = changed_old["observations"][1]["observed"]["title"]
        title["2001-01-01T09:00:00"] = title.pop(self.old)
        missing_comparison = self.receipt(created)
        missing_comparison["observations"].pop()
        unknown_field = self.receipt(created)
        unknown_field["observations"][1]["observed"]["unregistered"] = 0
        for name, receipt, outcome in (
            ("event", missing_event, "different"), ("order", reordered, "different"),
            ("flag", wrong_flag, "different"), ("related time", inconsistent, "different"),
            ("old time", changed_old, "different"), ("label", missing_comparison, "different"),
            ("time order", self.receipt("2001-01-01T09:59:59"), "different"),
            ("invalid time", self.receipt("unknown"), "different"),
            ("field", unknown_field, "indeterminate"),
        ):
            with self.subTest(name=name):
                result = execution.compare_receipts(first, receipt, policy=self.policy())
                self.assertEqual(outcome, result["contract"], result)

    def test_repeated_terminal_shape_violation_remains_a_stable_failure(self):
        operation = {"kind": "operation", "step": 1, "label": "read", "input": {"id": 9}}
        comparison = {"kind": "comparison", "step": 1, "label": "items",
                      "expected": [1, 2], "observed": [1, 2], "matched": "*"}
        policy = {**self.policy(), "trace": [operation, comparison], "timestamps": {}, "strictly_before": []}
        receipt = {"status": "semantic", "evidence": "lost row", "seconds": 0.1,
                   "observations": [operation, {**comparison, "observed": [1], "matched": False}]}
        result = execution.evaluate({}, {}, self.witness, run_attempt=lambda _: receipt, comparison_policy=policy)
        self.assertEqual(result["status"], "semantic")
        self.assertEqual(result["comparison"]["contract"], "equal")
        bad = deepcopy(receipt)
        bad["observations"][-1]["observed"] = [2]
        self.assertEqual(execution.compare_receipts(receipt, bad, policy=policy)["contract"], "different")

    def test_registration_is_pinned_and_unknown_fields_are_never_ignored(self):
        self.assertIsNone(execution.policy_for(self.witness, [self.quote]))
        for witness, requirements in (
            ({**self.witness, "code": "changed"}, [self.quote]),
            (self.witness, [self.quote, "changed"]),
            ({**self.witness, "id": "M02"}, [self.quote]),
        ):
            with self.subTest(witness=witness, requirements=requirements), self.assertRaises(ValueError):
                execution.policy_for(witness, requirements, policy=self.policy())
        receipt = self.receipt("2001-01-01T10:00:02")
        receipt["observations"][1]["observed"]["other"] = None
        self.assertEqual("indeterminate",
                         execution.compare_receipts(receipt, receipt, policy=self.policy())["contract"])

    def test_screening_uses_same_two_receipts_and_freezes_registration(self):
        generation = {"method": "M01", "status": "ready", "prompt_sha256": "hash",
                      "witness": self.witness}
        attempts = [self.receipt("2001-01-01T10:00:01"), self.receipt("2001-01-01T10:00:02")]
        with tempfile.TemporaryDirectory() as folder, patch.object(
            execution, "execute_once", side_effect=attempts
        ) as execute:
            path = Path(folder)
            policy = self.policy()
            result = execution.screen_reference(path, generation, {}, {}, comparison_policy=policy)
            self.assertEqual(2, execute.call_count)
            self.assertEqual("ready", result["status"])
            self.assertEqual("different", result["comparison"]["strict"])
            self.assertEqual("equal", result["comparison"]["contract"])
            self.assertEqual(attempts, result["references"])
            self.assertEqual(result, execution.screen_reference(path, generation, {}, {},
                                                                comparison_policy=policy))
            with self.assertRaisesRegex(ValueError, "saved generation"):
                execution.screen_reference(path, generation, {}, {})
            self.assertEqual(2, execute.call_count)

    def test_missing_comparison_blocks_success_at_execution(self):
        receipt = self.receipt("2001-01-01T10:00:01")
        receipt["observations"].pop()
        result = execution.run_cell({}, {}, {"status": "ready", "witness": self.witness},
                                    run_attempt=lambda _: receipt, comparison_policy=self.policy())
        self.assertEqual("inconclusive", result["status"])
        self.assertEqual([], result["signals"])
