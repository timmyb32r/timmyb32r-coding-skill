import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_sql
import public_witness_driver


_QUOTES = [
    "\n".join((gate_sql._SELECT, gate_sql._PREDICATE, gate_sql._JOIN, gate_sql._AGGREGATE, gate_sql._ORDER)),
    "\n".join((gate_sql._JSON, gate_sql._NULL_TEXT)),
    gate_sql._SHARDS,
    gate_sql._WINDOW,
    "\n".join((gate_sql._CTE, gate_sql._FILTER, gate_sql._EXISTS, gate_sql._ROOTS, gate_sql._RECURSIVE)),
]


def evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for name, content in files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        return [{"id": witness["id"], **public_witness_driver.run_witness(
            workspace, witness["code"], required_labels=required_labels)}]


class SqlScenariosTest(unittest.TestCase):
    def test_requirements_and_stage_gate_proposals(self):
        first = gate_sql.propose(1, _QUOTES)
        self.assertEqual({entry["origin_stage"] for entry in first}, {1})
        self.assertIsInstance(gate_sql.propose(1, ["unrelated requirement"]), str)
        second = gate_sql.propose(2, [_QUOTES[0], gate_sql._JSON])
        null_text = next(entry for entry in second if entry.get("check") == "sql-null-text")
        self.assertEqual(null_text["status"], "hypothesis")
        full = gate_sql.propose(5, _QUOTES)
        self.assertEqual({entry["origin_stage"] for entry in full}, {1, 2, 3, 4, 5})

    def test_second_predicate_execution_failure_leaves_comparison_missing(self):
        proposal = gate_sql._predicate()
        fixture = proposal["calibration"]["reference"].copy()
        fixture["main.py"] += "\nif 'NOT amount < 5 AND' in query: raise SystemExit(3)\n"
        verdict, = evaluate(fixture, {}, [proposal["witness"]], required_labels=proposal["required_labels"])
        self.assertEqual(verdict["fact"]["phase"], "execution")
        self.assertEqual(verdict["missing_labels"], ["predicate-equivalent"])

    def test_independent_calibration_and_mutation_facts(self):
        for proposal in gate_sql.propose(5, _QUOTES):
            witness = proposal["witness"]
            with self.subTest(witness=witness["id"]):
                result = gate_calibration.screen(witness, proposal["required_labels"], _QUOTES, {},
                                                 case=proposal["calibration"], evaluate=evaluate,
                                                 require_transfer=True)
                self.assertEqual(result["status"], "accepted", result)


if __name__ == "__main__":
    unittest.main()
