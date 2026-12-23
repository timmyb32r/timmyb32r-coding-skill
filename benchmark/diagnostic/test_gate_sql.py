import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_sql
import gate_sql_next
import public_witness_bank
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


class DistinguishingSqlTest(unittest.TestCase):
    def test_strict_and_hypothetical_public_contracts(self):
        original = [*_QUOTES, gate_sql_next._STDOUT]
        proposals = gate_sql.propose_next(5, original)
        strict = {entry["witness"]["id"] for entry in proposals if entry.get("status") != "hypothesis"}
        hypothetical = {entry["witness"]["id"] for entry in proposals if entry.get("status") == "hypothesis"}
        self.assertEqual(strict, {"sql-next-clients", "sql-next-csv-roots", "sql-next-ascending-defined"})
        self.assertEqual(hypothetical, {"sql-next-ascending-null", "sql-next-membership", "sql-next-join-chain"})
        amended = [*original, gate_sql_next._NULLS_LAST, gate_sql_next._MEMBERSHIP, gate_sql_next._DECIMAL]
        strict = gate_sql.propose_next(5, amended)
        self.assertTrue(all(entry.get("status") != "hypothesis" for entry in strict))
        self.assertEqual(len(strict), 7)
        for entry in strict:
            public_witness_bank.validate_witness(entry["witness"], amended)

    def test_distinguishing_cases_pass_calibration(self):
        requirements = [*_QUOTES, gate_sql_next._STDOUT, gate_sql_next._NULLS_LAST,
                        gate_sql_next._MEMBERSHIP, gate_sql_next._DECIMAL, gate_sql_next._PARQUET]
        for proposal in gate_sql.propose_next(5, requirements):
            witness = proposal.get("witness")
            if witness is None:
                self.assertEqual(proposal["check"], "sql-next-parquet")
                self.assertEqual(proposal["status"], "inconclusive")
                continue
            with self.subTest(witness=witness["id"]):
                public_witness_bank.validate_witness(witness, requirements)
                result = gate_calibration.screen(witness, proposal["required_labels"], requirements, {},
                                                 case=proposal["calibration"], evaluate=evaluate,
                                                 require_transfer=True)
                self.assertEqual(result["status"], "accepted", result)

    def test_legacy_probes_miss_new_distinctions(self):
        comparisons = [(gate_sql._order(), gate_sql_next._null_order(gate_sql_next._NULLS_LAST), 0),
                       (gate_sql._order(), gate_sql_next._defined_order(), 0),
                       (gate_sql._predicate(), gate_sql_next._membership(gate_sql_next._MEMBERSHIP), 0),
                       (gate_sql._join(), gate_sql_next._join_chain(gate_sql_next._MEMBERSHIP), 0),
                       (gate_sql._projection(), gate_sql_next._clients(), 0),
                       (gate_sql._roots(), gate_sql_next._csv_root(), 0),
                       (gate_sql._aggregate(), gate_sql_next._decimal(), 0)]
        for old, new, index in comparisons:
            with self.subTest(new=new["witness"]["id"]):
                files = new["calibration"]["mutations"][index]["files"]
                verdict, = evaluate(files, {}, [old["witness"]], required_labels=old["required_labels"])
                self.assertEqual(verdict["status"], "ok", verdict)
                verdict, = evaluate(files, {}, [new["witness"]], required_labels=new["required_labels"])
                self.assertEqual(verdict["status"], "caught", verdict)


if __name__ == "__main__":
    unittest.main()
