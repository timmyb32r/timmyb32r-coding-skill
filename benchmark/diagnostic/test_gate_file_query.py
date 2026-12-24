import json
import tempfile
import unittest
from pathlib import Path

import gate_file_query
import public_witness_bank
import public_witness_driver


REQUIREMENTS = [
    "Support JSON record files, COUNT(value), and CSV results at --out. "
    "For source decoding, a JSON string containing the text NULL remains a string, distinct from JSON null."
]

# A tiny independent candidate, using only the documented CLI for this query.
CORRECT_MAIN = """
import argparse
import csv
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--data", required=True, type=Path)
parser.add_argument("--sql", required=True)
parser.add_argument("--out", required=True, type=Path)
args = parser.parse_args()
assert args.sql == "SELECT COUNT(value) AS available FROM stock"
records = json.loads((args.data / "stock.json").read_text())
values = [record["value"] for record in records]
with Path("calls.jsonl").open("a") as stream:
    stream.write(json.dumps(values) + "\\n")
rows = [["available"], [str(sum(value is not None for value in values))]]
quoting = csv.QUOTE_ALL if values[0] == "oak" else csv.QUOTE_MINIMAL
with args.out.open("w", newline="") as stream:
    csv.writer(stream, quoting=quoting).writerows(rows)
"""

ROWS = 'rows = [["available"], [str(sum(value is not None for value in values))]]'


class GateFileQueryTest(unittest.TestCase):
    def test_only_explicit_json_null_contract_is_applicable(self):
        for checkpoint in (1, 3):
            witness, labels = gate_file_query.propose(checkpoint, REQUIREMENTS)
            self.assertEqual({"count"}, labels)
            public_witness_bank.validate_witness(witness, REQUIREMENTS)
        old_requirements = [
            "Support JSON input and COUNT(value). "
            "For CSV/TSV source fields, treat an empty field and the literal marker NULL as absent values."
        ]
        self.assertIsInstance(gate_file_query.propose(1, old_requirements), str)
        self.assertIsInstance(gate_file_query.propose(0, REQUIREMENTS), str)

    def run_candidate(self, program):
        witness, labels = gate_file_query.propose(1, REQUIREMENTS)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "main.py").write_text(program, encoding="utf-8")
            verdict = public_witness_driver.run_witness(directory, witness["code"], required_labels=labels)
            calls_path = directory / "calls.jsonl"
            calls = [json.loads(line) for line in calls_path.read_text().splitlines()] if calls_path.exists() else []
            return verdict, calls

    def test_permutation_and_equivalent_csv_quoting(self):
        verdict, calls = self.run_candidate(CORRECT_MAIN)
        self.assertEqual("ok", verdict["status"], verdict)
        self.assertEqual([], verdict["missing_labels"])
        self.assertEqual([[None, "NULL", "oak"], ["oak", None, "NULL"]], calls)

    def test_label_reports_complete_table_mismatch(self):
        for observed in (
            [["available"], ["1"]],
            [["available"], ["3"]],
            [["available"], ["2"], ["2"]],
            [["other"], ["2"]],
            [["available", "extra"], ["2", "extra"]],
            [["available"]],
            [],
        ):
            with self.subTest(observed=observed):
                verdict, _ = self.run_candidate(CORRECT_MAIN.replace(ROWS, f"rows = {observed!r}"))
                self.assertEqual("caught", verdict["status"], verdict)
                self.assertEqual({
                    "phase": "semantic",
                    "label": "count",
                    "expected": {"values": [None, "NULL", "oak"], "rows": [["available"], ["2"]]},
                    "observed": {"values": [None, "NULL", "oak"], "rows": observed},
                    "complete": True,
                }, verdict["fact"])

    def test_second_query_must_also_produce_correct_result(self):
        changed = CORRECT_MAIN.replace(
            ROWS, 'rows = [["available"], ["1" if values[0] == "oak" else "2"]]',
        )
        verdict, calls = self.run_candidate(changed)
        self.assertEqual("caught", verdict["status"], verdict)
        self.assertEqual({"values": ["oak", None, "NULL"], "rows": [["available"], ["1"]]},
                         verdict["fact"]["observed"])
        self.assertEqual([[None, "NULL", "oak"], ["oak", None, "NULL"]], calls)

    def test_exit_zero_without_output_cannot_pass(self):
        verdict, _ = self.run_candidate("pass\n")
        self.assertEqual("caught", verdict["status"], verdict)
        self.assertEqual("count", verdict["fact"]["label"])
        self.assertIsNone(verdict["fact"]["observed"]["rows"])

    def test_cli_failure_is_not_a_semantic_count_mismatch(self):
        verdict, _ = self.run_candidate("raise SystemExit(2)\n")
        self.assertEqual("caught", verdict["status"], verdict)
        self.assertEqual("execution", verdict["fact"]["phase"])
        self.assertEqual(["count"], verdict["missing_labels"])


if __name__ == "__main__":
    unittest.main()
