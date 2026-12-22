"""Offline regression checks for the independent grammar-evolution pilot."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys

with patch.object(sys, "path", list(sys.path)):
    import v5_pilot as pilot
    from public_witness_driver import run_witness


class EvolutionPilotTest(unittest.TestCase):
    def test_previous_checks_are_identical_after_grammar_expansion(self):
        for domain in pilot.DOMAINS:
            for repeat in pilot.REPEATS:
                for purpose in pilot.SEEDS:
                    old = pilot.bank(domain, 1, repeat, purpose)
                    new = pilot.bank(domain, 2, repeat, purpose)
                    self.assertEqual(old, new[:len(old)])
                    self.assertEqual(len({w["id"] for w in new}), len(new))
                    for witness in new:
                        compile(witness["code"], witness["id"], "exec")

    def test_training_unambiguously_identifies_every_program(self):
        for domain in pilot.DOMAINS:
            for version in (1, 2):
                for program in pilot.programs(domain, version):
                    training = pilot.training(domain, program, version, 271)
                    self.assertEqual(pilot.matching(domain, training["examples"], version), [program])

    def test_public_and_holdout_banks_are_distinct(self):
        for domain in pilot.DOMAINS:
            public = pilot.bank(domain, 2, 0, "public")
            hidden = pilot.bank(domain, 2, 0, "holdout")
            self.assertFalse({w["code"] for w in public} & {w["code"] for w in hidden})

    def test_cumulative_public_witness_detects_lost_string_operation(self):
        program = ("upper", "units", 3, 7, "all")
        witness = pilot.case("catalog", program, 1, "python", 123, "public")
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
                   'print(json.dumps([{"serial": r["serial"], "text": r["title"].upper(), '
                   '"amount": 3*r["units"]+7} for r in json.load(sys.stdin)]))\n')
        with tempfile.TemporaryDirectory() as folder:
            main = Path(folder)/"main.py"
            main.write_text(f"CODE = {emitted!r}\n"+generator)
            self.assertEqual(run_witness(Path(folder), witness["code"])["status"], "ok")
            mutated = emitted.replace('r["title"].upper()', '"NEW"')
            main.write_text(f"CODE = {mutated!r}\n"+generator)
            self.assertEqual(run_witness(Path(folder), witness["code"])["status"], "caught")

    def test_group_position_resets_across_unselected_rows(self):
        def row(serial, group, enabled):
            return {"serial": serial, "group": group, "enabled": enabled,
                    "title": "a", "units": 2, "rate": 3}
        rows = [row("a", "north", True), row("b", "south", False),
                row("c", "north", True), row("d", "north", True)]
        result = pilot.oracle("catalog", ("ordinal", "units", 1, 0, "enabled"), rows, 2)
        self.assertEqual([(r["text"], r["batch"], r["rolling"]) for r in result],
                         [("1", 1, 2), ("1", 3, 2), ("2", 3, 4)])

    def test_policy_selection_uses_heldout_and_cost_not_reference_arm(self):
        row = {"stages": [{"V2": {"passed": 9, "total": 9, "tokens": 500},
                           "A": {"passed": 8, "total": 9, "tokens": 30},
                           "B": {"passed": 9, "total": 9, "tokens": 40}}]}
        self.assertEqual(pilot.summarize([row])["winner"], "B")
        row["stages"][0]["A"]["passed"] = 9
        self.assertEqual(pilot.summarize([row])["winner"], "A")


if __name__ == "__main__":
    unittest.main()
