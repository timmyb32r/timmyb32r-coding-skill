import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_sql_third as sql
import public_witness_bank
import public_witness_driver


_BASE = [sql._ORDER, sql._STDOUT, sql._PREDICATE, sql._JOIN]
_CLARIFIED = [*_BASE, sql._JSON, sql._NULLS_LAST, sql._MEMBERSHIP]


def evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for name, content in files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        return [{"id": witness["id"], **public_witness_driver.run_witness(
            workspace, witness["code"], required_labels=required_labels)}]


def verdict(proposal, files):
    result, = evaluate(files, {}, [proposal["witness"]], required_labels=proposal["required_labels"])
    return result


class ThirdSqlTest(unittest.TestCase):
    def test_requirements_gate_and_independent_channels(self):
        self.assertEqual(sql.propose(1, ["unrelated requirement"]), [])
        self.assertEqual(sql.propose(0, _CLARIFIED), [])
        ordinary = sql.propose(1, _BASE)
        self.assertEqual({entry["improvement"] for entry in ordinary}, {"I1.sql-order"})
        self.assertEqual(len(ordinary), 8)
        for entry in ordinary:
            self.assertEqual(entry["origin_stage"], 1)
            self.assertEqual(len(entry["required_labels"]), 1)
            self.assertTrue(entry["required_labels"][0].endswith(entry["public_input"]["channel"]))
        without_stdout = sql.propose(1, [sql._ORDER])
        self.assertEqual(len(without_stdout), 4)
        self.assertEqual({entry["public_input"]["channel"] for entry in without_stdout}, {"file"})
        with_json = sql.propose(2, [*_BASE, sql._JSON])
        self.assertEqual(len(with_json), 10)
        self.assertEqual({entry["required_labels"][0] for entry in with_json if entry["origin_stage"] == 2},
                         {"order-defined-file", "order-defined-stdout"})
        clarified = sql.propose(2, _CLARIFIED)
        self.assertEqual(len(clarified), 16)
        self.assertEqual({entry["required_labels"][0] for entry in clarified if entry["origin_stage"] == 2},
                         {"order-defined-file", "order-defined-stdout", "order-null-last-file", "order-null-last-stdout"})
        self.assertEqual(len(sql.propose(1, [sql._PREDICATE, sql._MEMBERSHIP])), 2)
        self.assertEqual(len(sql.propose(1, [sql._JOIN, sql._MEMBERSHIP])), 2)
        self.assertEqual(sql.propose(1, [sql._PREDICATE, sql._JOIN]), [])

    def test_stdout_and_file_fail_independently(self):
        file_probe = sql._ordinary_order("file", numeric=True, descending=False)
        stdout_probe = sql._ordinary_order("stdout", numeric=True, descending=False)
        no_stdout = sql._fixture(mode="no-stdout")
        self.assertEqual(verdict(file_probe, no_stdout)["status"], "ok")
        result = verdict(stdout_probe, no_stdout)
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["fact"]["phase"], "semantic")
        self.assertEqual(result["fact"]["label"], "order-number-asc-stdout")
        no_file = sql._fixture()
        no_file["main.py"] = no_file["main.py"].replace('if args.out is not None:', 'if False:')
        self.assertEqual(verdict(stdout_probe, no_file)["status"], "ok")
        result = verdict(file_probe, no_file)
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["fact"]["label"], "order-number-asc-file")

    def test_null_placement_is_independent_of_defined_order(self):
        common = sql._json_order("file", strict=False)
        strict = sql._json_order("file", strict=True)
        native_null_first = sql._fixture()
        self.assertEqual(verdict(common, native_null_first)["status"], "ok")
        result = verdict(strict, native_null_first)
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["fact"]["label"], "order-null-last-file")
        self.assertEqual(verdict(common, common["calibration"]["alternative"])["status"], "ok")
        self.assertEqual(verdict(strict, strict["calibration"]["reference"])["status"], "ok")

    def test_equivalent_forms_have_independent_comparison_obligations(self):
        for first, second in [(sql._membership(True), sql._membership(False)),
                              (sql._join_chain(False), sql._join_chain(True))]:
            with self.subTest(first=first["witness"]["id"]):
                self.assertEqual(first["public_input"]["sql"], second["public_input"]["equivalent"])
                self.assertEqual(second["public_input"]["sql"], first["public_input"]["equivalent"])
                self.assertEqual(first["public_input"]["files"], second["public_input"]["files"])
                refused = sql._fixture()
                refused["main.py"] = refused["main.py"].replace(
                    "cursor = connection.execute(query)",
                    f"if query == {first['public_input']['sql']!r}:\n    raise SystemExit(5)\n"
                    "cursor = connection.execute(query)")
                result = verdict(first, refused)
                self.assertEqual(result["fact"]["phase"], "execution")
                self.assertEqual(result["missing_labels"], first["required_labels"])
                self.assertEqual(verdict(second, refused)["status"], "ok")
                incorrect = first["calibration"]["mutations"][0]["files"]
                result = verdict(first, incorrect)
                self.assertEqual(result["fact"]["phase"], "semantic")
                self.assertEqual(result["missing_labels"], [])
                self.assertEqual(verdict(second, incorrect)["status"], "ok")
                self.assertEqual(first["calibration"]["mutations"][0]["fact"]["expected"],
                                 second["calibration"]["mutations"][0]["fact"]["expected"])

    def test_all_scenarios_calibrate(self):
        for proposal in sql.propose(2, _CLARIFIED):
            witness = proposal["witness"]
            with self.subTest(witness=witness["id"]):
                public_witness_bank.validate_witness(witness, _CLARIFIED)
                result = gate_calibration.screen(witness, proposal["required_labels"], _CLARIFIED, {},
                                                 case=proposal["calibration"], evaluate=evaluate,
                                                 require_transfer=True)
                self.assertEqual(result["status"], "accepted", result)


if __name__ == "__main__":
    unittest.main()
