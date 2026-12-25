"""Check the task contract separately from the outcomes of a model run."""

from pathlib import Path
import runpy
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
PRACTICE = runpy.run_path(str(ROOT / "bench/practice.py"))


class PracticeTests(unittest.TestCase):
    def test_go_fixture_uses_current_rule_examples(self):
        verify = runpy.run_path(str(ROOT / "bench/verify_examples.py"))
        fixture = verify["go_rules_test"]()
        self.assertNotIn("// INSERT", fixture)
        _, cards = runpy.run_path(str(ROOT / "tools/build.py"))["read_cards"](check_code=False)
        for key in ("G42", "OUSTERHOUT23", "G34"):
            self.assertIn(cards[key].examples[0].after, fixture)

    def test_published_tasks(self):
        rules = tomllib.loads((ROOT / "tools/rules.toml").read_text(encoding="utf-8"))
        all_ids = set()
        for filename in ("synthetic.json", "history.json"):
            cases = PRACTICE["load_unique"](PRACTICE["SUITE"] / filename)
            indexed = PRACTICE["validate_cases"](cases, rules.keys())
            self.assertTrue(all_ids.isdisjoint(indexed))
            all_ids.update(indexed)
            exported = PRACTICE["blind"](indexed)
            for key, (_, task) in indexed.items():
                with self.subTest(case=key):
                    self.assertEqual(exported[key], task["input"])
                    self.assertNotIn(task["expect"], exported[key])

    def test_additional_regressions_have_blind_inputs_and_separate_criteria(self):
        rules = tomllib.loads((ROOT / "tools/rules.toml").read_text(encoding="utf-8"))
        cases = PRACTICE["load_unique"](PRACTICE["SUITE"] / "regressions.json")
        indexed = PRACTICE["validate_cases"](cases, rules.keys(), full=False)
        self.assertEqual(len(cases["I01"]), 4)
        self.assertEqual(len(cases["D08"]), 5)
        self.assertEqual(len(indexed), 9)
        exported = PRACTICE["blind"](indexed)
        for key, (_, task) in indexed.items():
            self.assertEqual(exported[key], task["input"])
            self.assertNotIn(task["expect"], exported[key])

    def test_exporter_never_disposes_of_a_borrowed_reader(self):
        cases = PRACTICE["load_unique"](PRACTICE["SUITE"] / "synthetic.json")
        (export,) = [t for t in cases["G03"] if "func Export(" in t["input"]]
        self.assertIn("borrows a reader", export["input"])
        self.assertIn("Do not close the borrowed reader", export["expect"])
        self.assertIn("cancellation cause", export["expect"])

    def test_reject_incomplete_or_duplicate_tasks(self):
        task = {"input": "run\ncalculate(x)", "expect": "Preserve the count"}
        for tasks in [[task], [task] * 4]:
            with self.assertRaises(ValueError):
                PRACTICE["validate_cases"]({"X": tasks}, {"X"})

    def test_reject_missing_and_non_boolean_verdicts(self):
        indexed = {"a": ("X", {"input": "run", "expect": "done"})}
        for data in ({}, {"a": {"pass": "false", "reason": "incorrect"}}):
            with self.assertRaises(ValueError):
                PRACTICE["score"](indexed, data)
        result = PRACTICE["score"](
            indexed, {"a": {"pass": False, "reason": "incorrect"}}
        )
        self.assertEqual(result["failed"], ["a"])
        self.assertEqual(result["passed"], 0)
        for answers in ({}, {"a": "  "}):
            with self.assertRaises(ValueError):
                PRACTICE["judging_packet"](indexed, answers)
        answer = PRACTICE["judging_packet"](indexed, {"a": "done()"})
        self.assertEqual(answer["a"]["answer"], "done()")
