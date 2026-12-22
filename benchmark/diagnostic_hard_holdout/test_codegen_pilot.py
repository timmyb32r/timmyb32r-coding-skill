"""Deterministic tests for independent multi-stage pilot contracts and selection."""
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch
import json
import shutil
import sys

with patch.object(sys, "path", list(sys.path)):
    import codegen_pilot as pilot
    from public_witness_driver import run_witness


class CodegenPilotTest(unittest.TestCase):
    def test_training_identifies_every_finite_program(self):
        for domain in pilot.DOMAINS:
            for program in pilot.PROGRAMS[domain]:
                for version in (1, 2):
                    sample = pilot.training(domain, program, version, pilot.SEEDS["training"])
                    self.assertEqual(pilot.matching(domain, sample["examples"], version), [program])

    def test_banks_are_deterministic_disjoint_and_cover_previous_language(self):
        for domain in pilot.DOMAINS:
            for repeat in pilot.REPEATS:
                for stage in (1, 2):
                    banks = [pilot.bank(domain, stage, repeat, purpose)
                             for purpose in ("smoke", "generated", "holdout")]
                    all_ids = [w["id"] for bank in banks for w in bank]
                    self.assertEqual(len(all_ids), len(set(all_ids)))
                    for bank in banks:
                        for witness in bank:
                            compile(witness["code"], witness["id"], "exec")
                    self.assertEqual(banks[2], pilot.bank(domain, stage, repeat, "holdout"))
                    if stage == 2:
                        self.assertEqual({w["id"].split("-")[1] for w in banks[2]}, {"1", "2"})
                        self.assertEqual({w["id"].split("-")[2] for w in banks[2]}, {"python", "javascript"})

    def test_group_reset_crosses_unselected_input_and_returns_to_old_group(self):
        program = ("insured", "mass", 1, 0)
        rows = [{"serial": str(i), "group": group, "insured": insured, "mass": amount, "volume": 0}
                for i, (group, insured, amount) in enumerate(
                    [("a", True, 2), ("a", True, 3), ("a", True, 4), ("a", True, 7),
                     ("b", False, 8), ("a", True, 5)])]
        result = pilot.oracle("freight", program, rows, 2)
        self.assertEqual([(r["batch"], r["recent"]) for r in result],
                         [(1, 2), (1, 5), (1, 9), (1, 14), (3, 5)])

    def test_every_generated_scenario_crosses_window_boundary(self):
        for domain in pilot.DOMAINS:
            for program in pilot.PROGRAMS[domain]:
                rows = pilot.scenario_rows(domain, program, random.Random(7), 18, "fresh", 2)
                result = pilot.oracle(domain, program, rows, 2)
                self.assertGreaterEqual(sum(r["batch"] == 1 for r in result), 4)
                self.assertEqual({r["batch"] for r in result}, {1, 2, 3})

    def test_review_witness_labels_computed_by_oracle(self):
        program = ("insured", "volume", 3, 7)
        rows = [{"serial": "n", "group": "g", "insured": True, "mass": 2, "volume": 8}]
        answer = {"program": json.dumps(program), "rows": json.dumps(rows)}
        witness, = pilot.validate_review("freight", answer, 1)
        self.assertIn("'value': 31", witness["code"])
        self.assertEqual(pilot.validate_review("sensors", answer, 1), [])
        self.assertEqual(pilot.validate_review("freight", {**answer, "rows": "[{}]"}, 1), [])

    def test_passing_public_check_protects_draft_from_bad_repair(self):
        before = [{"id": "boundary", "status": "ok"}, {"id": "new", "status": "caught"}]
        self.assertTrue(pilot.public_regressed(before, [{"id": "boundary", "status": "caught"}]))
        self.assertFalse(pilot.public_regressed(before, [{"id": "new", "status": "caught"}]))

    def test_repair_without_entry_never_replaces_executable_draft(self):
        draft = {"files": {"main.py": "print('draft')"}, "invalid": None}
        missing = {"files": {"helper.py": "pass"}, "invalid": None}
        invalid = {"files": {"main.py": "pass"}, "invalid": "invalid submission"}
        self.assertTrue(pilot.has_entry(draft))
        self.assertFalse(pilot.has_entry(missing))
        self.assertFalse(pilot.has_entry(invalid))
        public = {"id": "test", "status": "caught"}
        for proposal in (missing, invalid):
            with self.subTest(proposal=proposal), tempfile.TemporaryDirectory() as folder:
                with patch.object(pilot, "ask", return_value={"usage": {}, "answer": {}}), \
                     patch.object(pilot.fr, "candidate_from_sample", side_effect=[draft, proposal]), \
                     patch.object(pilot, "bank", return_value=[public]), \
                     patch.object(pilot, "validate_review", return_value=[]), \
                     patch.object(pilot, "gate_check", return_value={}), \
                     patch.object(pilot, "check", side_effect=lambda candidate, context, witnesses:
                                  [public] if witnesses else []) as check:
                    result = pilot.evaluate_group(Path(folder), "freight", 1, 0, {}, ["A"], "", {})
                self.assertEqual(result["A"]["candidate"], draft)
                self.assertTrue(all(call.args[0] == draft for call in check.call_args_list))

    def test_tied_quality_prefers_lower_token_cost(self):
        rows = [{"stages": [{"A": {"passed": 4, "total": 4, "tokens": 60, "revisions": 1},
                             "B": {"passed": 4, "total": 4, "tokens": 50, "revisions": 1},
                             "C": {"passed": 3, "total": 4, "tokens": 10, "revisions": 0}}]}]
        self.assertEqual(pilot.summarize(rows)["winner"], "B")
        self.assertEqual(pilot.summarize(rows)["completed_chains"], 3)

    def test_witness_runs_emitted_artifact_and_catches_wrong_output(self):
        program = ("insured", "mass", 3, 7)
        rows = [{"serial": "p", "group": "g", "insured": True, "mass": 5, "volume": 32}]
        witness = pilot.case("freight", program, rows, 1, "python", 819, "test")
        generator = '''
import argparse
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--samples")
p.add_argument("--language")
p.add_argument("--output")
a = p.parse_args()
Path(a.output).write_text(CODE)
'''
        emitted = ('import json,sys\n'
                   'print(json.dumps([{"serial": r["serial"], "value": 3*r["mass"]+7} '
                   'for r in json.load(sys.stdin) if r["insured"]]))\n')
        with tempfile.TemporaryDirectory() as folder:
            main = Path(folder) / "main.py"
            main.write_text(f"CODE = {emitted!r}\n" + generator)
            self.assertEqual(run_witness(Path(folder), witness["code"])["status"], "ok")
            main.write_text(f"CODE = {('print([])')!r}\n" + generator)
            self.assertEqual(run_witness(Path(folder), witness["code"])["status"], "caught")


if __name__ == "__main__":
    unittest.main()
