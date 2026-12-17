import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from rule_lookup import STRATEGIES, Rule, read_rules, select


class SelectTest(unittest.TestCase):
    def setUp(self):
        self.rules = [
            Rule("D100", "Propagate cancellation deadlines",
                 "Carry cancellation through the call to storage.", "Cancellation"),
            Rule("D101", "Release resources",
                 "Close the file when its reader finishes.", "Ownership"),
            Rule("D102", "Name values clearly",
                 "Give a value a name that means one thing.", "Naming"),
        ]

    def test_find_the_rule_for_an_explicit_question(self):
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                selected = select(self.rules, "Propagate cancellation deadlines", strategy, limit=1)
                self.assertEqual(["D100"], [rule.id for rule in selected])

    def test_abstain_when_nothing_matches(self):
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual([], select(self.rules, "Unrelated widget paint", strategy))

    def test_empty_catalog_abstains_in_every_strategy(self):
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual([], select([], "Propagate cancellation deadlines", strategy))

    def test_actual_catalog_respects_language_and_ui_scope(self):
        repository = Path(__file__).resolve().parents[2]
        go = {rule.id for rule in read_rules(repository, "go")}
        python = {rule.id for rule in read_rules(repository, "python")}
        go_ui = {rule.id for rule in read_rules(repository, "go", ui=True)}
        self.assertTrue({"I01", "G01"} <= go)
        self.assertTrue({"I01", "P01"} <= python)
        self.assertNotIn("P01", go)
        self.assertNotIn("G01", python)
        self.assertNotIn("UI01", go | python)
        self.assertIn("UI01", go_ui)
        self.assertTrue(all(rule.startswith("UI") for rule in go_ui - go))

    def test_cli_preserves_typed_quotes_under_ascii_locale(self):
        repository = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            [sys.executable, "-IB", "-X", "utf8=0", str(Path(__file__).with_name("rule_lookup.py")),
             str(repository), "go", "title-overlap", "Eliminate ambiguity"],
            env=os.environ | {"LC_ALL": "C"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        details = {entry["id"]: entry["detail"] for entry in json.loads(result.stdout)}
        expected = next(rule.detail for rule in read_rules(repository, "go") if rule.id == "I02")
        self.assertIn("“", expected)
        self.assertEqual(details["I02"], expected)

    def test_zero_limit(self):
        for strategy in STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertEqual(
                    [], select(self.rules, "Propagate cancellation deadlines", strategy, limit=0)
                )

    def test_query_coverage_reaches_two_unrelated_concerns(self):
        selected = select(self.rules, "Cancellation deadlines and close file reader", "query-coverage")
        self.assertEqual({"D100", "D101"}, {rule.id for rule in selected})


if __name__ == "__main__":
    unittest.main()
