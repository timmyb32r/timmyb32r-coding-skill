"""Offline checks. No network, external checkouts or model credentials required."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import holdout
import results
import evaluate
import model
import trial


class PreparePinTest(unittest.TestCase):
    def test_prepare_pins_the_series_before_downloads(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("sys.argv", ["holdout.py", str(root), "prepare"]), \
                    patch.object(trial.previous, "configure"), \
                    patch.object(holdout, "verify_inputs"), \
                    patch.object(holdout, "requirement", return_value="requirement"), \
                    patch.object(trial.profiles, "Book", return_value=object()), \
                    patch.object(holdout.disclosure, "prepare", side_effect=lambda cache: (_ for _ in ()).throw(
                        AssertionError("client.json missing")) if not (root / "client.json").is_file() else None):
                holdout.main()
            self.assertTrue((root / "client.json").is_file())


class TrialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "cache").mkdir()

    def test_go_contract_spells_out_the_required_package(self):
        for task, package in zip(
            holdout.GO,
            ("bowling", "treebuilding", "circularbuffer", "tournament"),
            strict=True,
        ):
            self.assertIn(f"'package {package}'", holdout.environment(task))

    def test_rounds_reuse_allocation_and_only_index_is_anchor(self):
        groups = list(holdout.rounds(self.root))
        self.assertEqual(groups, list(holdout.rounds(self.root)))
        items = [(p, *i) for p, group in groups for i in group]
        self.assertEqual(len(set(i[-1] for i in items)), 96)
        ballots = holdout.ballots(items)
        self.assertEqual(len(ballots), 240)
        for p, t, key, alias in items:
            phases = [v[2] for v in ballots if v[-1] == alias]
            expected = ["review"] if key == "timmy" else ["review", "pairs", "reverse"]
            self.assertEqual(expected, phases)

    def test_two_orders_and_unstable_judge(self):
        folder, items = next(holdout.rounds(self.root))
        roster = evaluate.read(folder / "allocation.json")["react"]
        for key, alias in roster.items():
            evaluate.store(
                folder / "first" / f"{alias}.json",
                {
                    "answer": {
                        "implementation": "a" if key == "timmy" else "b",
                        "tests": "",
                    }
                },
            )
        other = roster["short"]
        with (
            patch.object(holdout.experiment, "requirement", return_value="task"),
            patch.object(model, "sample") as sample,
        ):
            for phase in ("pairs", "reverse"):
                trial.assessment.judge(folder, "react", phase, other)
                evaluate.store(
                    folder / phase / f"{other}.json", {"answer": {"choice": "X"}}
                )
        forward, reverse = [
            json.loads(c.args[1].removeprefix(trial.assessment.judging.PAIRED))
            for c in sample.call_args_list
        ]
        self.assertEqual(forward["X"], reverse["Y"])
        self.assertEqual(forward["Y"], reverse["X"])
        self.assertNotEqual(forward["X"], forward["Y"])
        self.assertEqual(results.ballot(folder, other), "inconclusive")

    def test_index_keeps_short_and_uses_the_right_language(self):
        with (
            patch.object(holdout.experiment, "requirement", return_value="task"),
            patch.object(
                holdout.sources,
                "bundle",
                side_effect=lambda c, k, t: "" if k == "vanilla" else t,
            ),
            patch.object(
                trial.profiles,
                "guidance",
                side_effect=lambda b, p, t, m, a: t + " " + m,
            ),
            patch.object(model, "sample") as sample,
        ):
            for task, lang in [("ledger", "A"), ("tournament", "C")]:
                for key, guidance in [
                    ("short", lang),
                    ("timmy", lang + " index"),
                    ("vanilla", ""),
                ]:
                    holdout.write(None, self.root, task, key, "test")
                    self.assertIn(
                        f"<guidance>\n{guidance}\n</guidance>", sample.call_args.args[1]
                    )

    def test_permutation_unit_is_the_whole_task(self):
        self.assertEqual(results.compare([1] * 8)["two_sided_sign_flip"], 2 / 256)
        self.assertEqual(results.compare([1, -1] * 4)["two_sided_sign_flip"], 1)
        self.assertEqual(results.compare([1, 3])["leave_one_out"], [1, 3])
        with self.assertRaises(ValueError):
            results.summarize([], holdout.TASKS)
