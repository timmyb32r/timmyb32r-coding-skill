import tempfile
import unittest
from pathlib import Path

import gate_calibration as calibration
import gate_metrics
import public_witness_driver


REQUIREMENT = "Export returns the row IDs after the consumed prefix, given the JSON rows and prefix length."
WITNESS = {
    "id": "export", "requirement": REQUIREMENT, "description": "Check the continued rows",
    "code": """
import json
actual = json.loads(run_cli(json.dumps(["a", "b", "c", "d"]), "2", expected_returncode=0).stdout)
expected = ["c", "d"]
check(actual == expected, expected, actual, label="result")
""",
}
LABELS = {"result"}
IDENTITY = dict(zip(gate_metrics.ROW_FIELDS, (
    "synthetic", "export", 2, "contract", 1, "extra", "Q7", "export"
)))


def fact(observed, *, expected=None, phase="semantic", label="result", complete=True):
    return {"phase": phase, "label": label, "expected": expected if expected is not None else ["c", "d"],
            "observed": observed, "complete": complete}


def verdict(status, detail=None, *, missing=(), identifier="export", assertion_status=None):
    return {"id": identifier, "status": status, "evidence": "same text",
            "assertion_status": assertion_status or status, "missing_labels": list(missing), "fact": detail}


def receipt(result):
    return {"verdict": result, "seconds": 0.1}


def synthetic_evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "main.py").write_text(files["main.py"], encoding="utf-8")
        return [{"id": witness["id"], **public_witness_driver.run_witness(
            root, witness["code"], required_labels=required_labels)}]


def output_files(value, *, indent=None):
    return {"main.py": f"import json\nprint(json.dumps({value!r}, indent={indent!r}))\n"}


def transfer_case(expected, mutations):
    return {
        "reference": output_files(expected),
        "alternative": output_files(expected, indent=2),
        "mutations": [
            {"id": ident, "files": output_files(observed),
             "fact": fact(observed, expected=expected), "explanation": reason}
            for ident, observed, reason in mutations
        ],
    }


class GateCalibrationTest(unittest.TestCase):
    def test_control_contrast_retains_semantic_and_execution_phases(self):
        clean = output_files(["c", "d"])
        variants = (("semantic", output_files(["a"])),
                    ("execution", {"main.py": "raise SystemExit(4)"}))
        for phase, mutant in variants:
            with self.subTest(phase=phase):
                result = calibration.compare_mutation(clean, mutant, {}, WITNESS, LABELS,
                                                      evaluate=synthetic_evaluate)
                self.assertEqual("ok", result["clean"]["status"])
                self.assertEqual(2, len(result["clean"]["attempts"]))
                self.assertEqual("caught", result["mutation"]["status"])
                self.assertEqual(2, len(result["mutation"]["attempts"]))
                self.assertTrue(result["mutation"]["stable"])
                self.assertEqual(phase, result["mutation"]["fact"]["phase"])

    def test_control_contrast_reports_unstable_mutation_without_fact(self):
        clean, mutant = {"variant": "clean"}, {"variant": "mutant"}
        outcomes = iter([verdict("ok"), verdict("ok"),
                         verdict("caught", fact(["a"])), verdict("caught", fact(["b"]))])

        def evaluate(files, context, witnesses, *, required_labels):
            return [next(outcomes)]

        result = calibration.compare_mutation(clean, mutant, {}, WITNESS, LABELS, evaluate=evaluate)
        self.assertEqual("unstable", result["mutation"]["status"])
        self.assertFalse(result["mutation"]["stable"])
        self.assertIsNone(result["mutation"]["fact"])
        self.assertEqual(4, sum(len(item["attempts"]) for item in result.values()))

    def test_bundled_synthetic_contracts_and_two_independent_mutations_each(self):
        report = calibration.local_calibration_report()
        self.assertEqual("bundled synthetic fixtures only", report["scope"])
        self.assertEqual({"json-null-count", "gate-resume"},
                         {row["witness_id"] for row in report["checks"]})
        for row in report["checks"]:
            self.assertEqual("accepted", row["status"], row)
            self.assertEqual(["ok", "ok"], [a["verdict"]["status"] for a in row["clean"]["attempts"]])
            self.assertEqual("ok", row["alternative"]["status"])
            self.assertEqual(2, len(row["mutations"]))
            for mutant in row["mutations"]:
                self.assertEqual("detected", mutant["status"], mutant)
                self.assertEqual(mutant["prediction"], mutant["fact"])
                self.assertEqual(2, len(mutant["attempts"]))

    def test_observe_success_does_not_repeat_and_labels_fingerprint_matters(self):
        calls = []

        def execute(number):
            calls.append(number)
            return receipt(verdict("ok"))

        row = calibration.observe(IDENTITY, {}, {}, WITNESS, LABELS, run_attempt=execute)
        self.assertEqual([1], calls)
        self.assertEqual("ok", row["status"])
        self.assertFalse(row["observed"])
        self.assertEqual(1, row["executions"])
        self.assertIsNone(row["public_example"])
        self.assertNotEqual(calibration.fingerprint(WITNESS, LABELS), calibration.fingerprint(WITNESS, set()))

    def test_repeat_uses_typed_facts_even_if_evidence_text_is_identical(self):
        first = verdict("caught", fact({"common": "x" * 1000, "last": 1}))
        second = verdict("caught", fact({"common": "x" * 1000, "last": 2}))
        for following, expected_status in ((first, "caught"), (second, "unstable")):
            with self.subTest(expected_status=expected_status):
                attempts = [receipt(first), receipt(following)]
                row = calibration.observe(IDENTITY, {}, {}, WITNESS, LABELS,
                                          run_attempt=lambda number: attempts[number - 1])
                self.assertEqual(expected_status, row["status"])
                self.assertTrue(row["observed"])
                self.assertEqual(2, row["executions"])
                self.assertEqual(expected_status == "caught", row["public_example"] is not None)
                self.assertTrue(all(signal["stable"] == (expected_status == "caught")
                                    for signal in row["signals"]))
                self.assertEqual(1 if expected_status == "caught" else 2, len(row["signals"]))
                for signal in row["signals"]:
                    self.assertEqual(signal["id"], gate_metrics.evidence_id(signal["public"], signal["phase"]))

    def test_incomplete_or_unknown_facts_are_not_repeatable_evidence(self):
        for detail in (fact(None, complete=False), fact(["d"], phase="unknown"), fact(["c", "d"])):
            with self.subTest(detail=detail):
                row = calibration.observe(
                    IDENTITY, {}, {}, WITNESS, LABELS,
                    run_attempt=lambda _: receipt(verdict("caught", detail)),
                )
                self.assertTrue(row["observed"])
                self.assertEqual("unstable", row["status"])
                self.assertEqual([], row["signals"])
                self.assertIsNone(row["public_example"])

    def test_repeated_execution_failure_is_distinct_from_semantic_error(self):
        detail = fact({"returncode": 2, "stderr": "bad input"}, expected={"returncode": 0},
                      phase="execution", label=None)
        result = receipt(verdict("caught", detail, missing=("result",)))
        row = calibration.observe(IDENTITY, {}, {}, WITNESS, LABELS, run_attempt=lambda _: result)
        self.assertEqual("caught", row["status"])
        self.assertEqual("execution", row["signals"][0]["phase"])
        self.assertEqual("returncode", row["public_example"]["property"])

    def test_missing_labels_timeout_and_infrastructure_are_separate(self):
        for result in (
            verdict("inconclusive", missing=("result",), assertion_status="ok"),
            verdict("timeout", missing=("result",)),
            {"id": WITNESS["id"], "status": "infrastructure_error"},
        ):
            with self.subTest(result=result):
                row = calibration.observe(IDENTITY, {}, {}, WITNESS, LABELS,
                                          run_attempt=lambda _: receipt(result))
                self.assertEqual(result["status"], row["status"])
                self.assertFalse(row["observed"])
                self.assertEqual(1, row["executions"])
                self.assertIsNone(row["public_example"])

    def test_attempt_from_another_witness_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "witness ID"):
            calibration.observe(IDENTITY, {}, {}, WITNESS, LABELS,
                                run_attempt=lambda _: receipt(verdict("ok", identifier="other")))

    def test_transfer_to_continued_export_and_presence_count(self):
        export = transfer_case(["c", "d"], [
                ("repeat", ["b", "c", "d"], "The consumed row b is repeated."),
                ("skip", ["d"], "The next row c is lost."),
        ])
        export_program = """
import sys, json
rows = json.loads(sys.argv[1])
start = int(sys.argv[2]) + OFFSET
print(json.dumps(rows[start:]))
"""
        export["reference"] = {"main.py": export_program.replace("OFFSET", "0")}
        export["alternative"] = {"main.py": """
import sys, json, itertools
print(json.dumps(list(itertools.islice(json.loads(sys.argv[1]), int(sys.argv[2]), None)), indent=2))
"""}
        export["mutations"][0]["files"] = {"main.py": export_program.replace("OFFSET", "-1")}
        export["mutations"][1]["files"] = {"main.py": export_program.replace("OFFSET", "1")}
        inventory_witness = {
            "id": "inventory-count", "requirement": "Count present labels from JSON, including the text NA.",
            "description": "Count present inventory labels",
            "code": '''
import json
actual = json.loads(run_cli(json.dumps([None, "NA", "stock"]), expected_returncode=0).stdout)
check(actual == 2, 2, actual, label="result")
''',
        }
        inventory = transfer_case(2, [
            ("discard-marker", 1, "The present text NA is incorrectly treated as absent."),
            ("all", 3, "The missing value is included in the count."),
        ])
        inventory_program = """
import sys, json
labels = json.loads(sys.argv[1])
print(json.dumps(COUNT))
"""
        inventory["reference"] = {"main.py": inventory_program.replace(
            "COUNT", "sum(label is not None for label in labels)")}
        inventory["alternative"] = {"main.py": inventory_program.replace(
            "COUNT", "len(labels) - labels.count(None)")}
        inventory["mutations"][0]["files"] = {"main.py": inventory_program.replace(
            "COUNT", 'sum(label is not None and label != "NA" for label in labels)')}
        inventory["mutations"][1]["files"] = {"main.py": inventory_program.replace("COUNT", "len(labels)")}
        scenarios = (
            (WITNESS, export),
            (inventory_witness, inventory),
        )
        for witness, case in scenarios:
            with self.subTest(witness=witness["id"]):
                report = calibration.screen(
                    witness, LABELS, [witness["requirement"]], {}, case=case,
                    evaluate=synthetic_evaluate,
                )
                self.assertEqual("accepted", report["status"], report)
                self.assertEqual(["detected", "detected"], [m["status"] for m in report["mutations"]])

    def test_wrong_failure_cause_equivalent_and_unexecuted_mutations(self):
        case = transfer_case(["c", "d"], [
            ("repeat", ["b", "c", "d"], "The previous row is repeated."),
            ("skip", ["d"], "The next row is lost."),
            ("pending", [], "Both rows would be lost."),
        ])
        case["mutations"][0]["files"] = {"main.py": "raise SystemExit(2)\n"}
        case["mutations"][2]["files"] = None
        case["mutations"].append({"id": "equivalent", "equivalent": True,
                                  "explanation": "Output whitespace is immaterial."})
        result = calibration.screen(WITNESS, LABELS, [REQUIREMENT], {}, case=case,
                                    evaluate=synthetic_evaluate)
        self.assertEqual("inconclusive", result["status"])
        self.assertEqual(["disputed", "detected", "not_run", "equivalent"],
                         [m["status"] for m in result["mutations"]])
        self.assertEqual("execution", result["mutations"][0]["fact"]["phase"])
        self.assertEqual([], result["mutations"][3]["attempts"])

    def test_official_conflict_keeps_both_assessments(self):
        case = transfer_case(["c", "d"], [
            ("repeat", ["b", "c", "d"], "The previous row is repeated."),
            ("skip", ["d"], "The next row is lost."),
        ])
        result = calibration.screen(WITNESS, LABELS, [REQUIREMENT], {}, case=case,
                                    reference_files=output_files(["d"]), evaluate=synthetic_evaluate)
        self.assertEqual("inconclusive", result["status"])
        self.assertEqual("ok", result["clean"]["status"])
        self.assertEqual("caught", result["official"]["status"])
        self.assertTrue(result["adjudication"]["reference_disagreement"])

    def test_unjustified_quote_never_runs(self):
        with self.assertRaisesRegex(ValueError, "verbatim"):
            calibration.screen(WITNESS, LABELS, ["another public requirement"], {},
                               evaluate=lambda *args: self.fail("Executed ungrounded witness"))


if __name__ == "__main__":
    unittest.main()
