"""Offline checks for prompt coverage, isolation and bookkeeping."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import trial
import assessment
import experiment
import model
import pool
import profiles
import rivals
import sources


def fixture_book():
    layout = (
        '<div id="values"><p>Priority</p><p>Balance</p>'
        + "".join(f"<li>Value {i}</li>" for i in range(16))
        + "</div>"
    )
    files = {
        "rules.toml": '[D01]\ntitle="Простота"\nA="Упрости."\n[G01]\ntitle="Файлы"\nA="Раздели."',
        "catalog.json": json.dumps(
            [
                {
                    "skill": "style",
                    "language": "pseudo",
                    "index": "design",
                    "ids": ["D01"],
                },
                {"skill": "style", "language": "go", "index": "go", "ids": ["G01"]},
            ]
        ),
        "guide.en.json": json.dumps(
            {
                "D01.title": {"en": "Simplicity"},
                "D01.A": {"en": "Simplify."},
                "G01.title": {"en": "Files"},
                "G01.A": {"en": "Separate."},
            }
        ),
        "layout.html": layout,
        "layout.en.html": layout,
    }
    with patch.object(profiles, "verified", side_effect=files.__getitem__):
        return profiles.Book()


class PreparePinTest(unittest.TestCase):
    def test_prepare_pins_the_series_before_any_model_call(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch("sys.argv", ["trial.py", str(root), "prepare"]), \
                    patch.dict("os.environ", {"TRY01_MAX_USED": "80"}), \
                    patch.object(trial.model, "quota_managed", return_value=True), \
                    patch.object(trial.profiles, "Book", return_value=object()), \
                    patch.object(trial.quota, "weekly_usage", return_value=0), \
                    patch.object(trial.previous, "configure"), \
                    patch.object(trial.previous, "prepare", side_effect=lambda root: (_ for _ in ()).throw(
                        AssertionError("client.json missing")) if not (root / "client.json").is_file() else None):
                trial.main()
            self.assertTrue((root / "client.json").is_file())


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.multiple(sources, ENTRANTS=None, DIGESTS=None))
        trial.configure()
        cache = self.root / "cache"
        cache.mkdir()
        self.rounds = list(trial.groups(self.root))
        self.folder = self.rounds[0][0]
        self.book = fixture_book()
        self.enterContext(
            patch.object(experiment, "requirement", return_value="Task only")
        )
        self.enterContext(patch.object(sources, "bundle", return_value="Base"))
        self.enterContext(
            patch.object(
                profiles,
                "available",
                return_value={
                    "D01": profiles.disclosure.Reference(
                        "page", "Simplicity", "Example text"
                    )
                },
            )
        )

    def test_population(self):
        self.assertEqual(len(self.rounds), 3)
        aliases = {i[2] for _, items in self.rounds for i in items}
        self.assertEqual(len(aliases), 81)
        for folder, items in self.rounds:
            self.assertEqual(len([i for i in items if i[0] != "C"]), 18)
            assessment.freeze_order(folder, items)
            before = (folder / "order.json").read_bytes()
            assessment.freeze_order(folder, items)
            self.assertEqual(before, (folder / "order.json").read_bytes())

    def test_writer_gets_every_rule_and_value_but_only_requested_examples(self):
        for task in "ABC":
            allocation = trial.evaluate.read(self.folder / "allocation.json")[task]
            for key, alias in allocation.items():
                if key in profiles.MODES:
                    trial.evaluate.store(
                        self.folder / "route" / f"{alias}.json",
                        {"answer": {"read": ["D01"], "focus": "probe"}},
                    )
            for key, alias in allocation.items():
                if key == trial.CONTROL:
                    continue
                with (
                    self.subTest(key=key, task=task),
                    patch.object(model, "sample") as send,
                ):
                    profiles.write(self.book, self.folder, task, key, alias)
                    prompt = send.call_args.args[1]
                    english = key == "english"
                    self.assertIn(self.book.values["en" if english else "ru"], prompt)
                    for name, rule in self.book.rules.items():
                        title = (
                            self.book.english[name + ".title"]["en"]
                            if english
                            else rule["title"]
                        )
                        self.assertIn(f"{name} {title}", prompt)
                    self.assertEqual("Example text" in prompt, key == "example")
                    self.assertEqual("probe" in prompt, key in profiles.FOCUS)
                    self.assertIn("<task>\nTask only\n</task>", prompt)
                    self.assertEqual(prompt.count("Base\n"), 1)

    def test_router_does_not_get_second_requirement(self):
        with patch.object(model, "sample") as send:
            profiles.route(self.book, self.folder, "A", "lookup", "anonymous")
        experiment.requirement.assert_called_once_with(self.folder / "cache", "A")
        prompt, schema = send.call_args.args[1:]
        self.assertNotIn("Example text", prompt)
        self.assertEqual(schema["properties"]["read"]["items"]["enum"], ["D01"])

    def test_reading_is_optional(self):
        trial.evaluate.store(self.folder / "route/none.json", {"answer": {"read": []}})
        self.assertEqual(
            profiles.guidance(self.book, self.folder, "A", "index", "missing"),
            profiles.guidance(self.book, self.folder, "A", "lookup", "none"),
        )

    def test_handoff_does_not_disclose_the_variant(self):
        prompt = experiment.code_prompt(
            self.folder / "cache",
            "A",
            "example",
            {"implementation": "program", "tests": "tests"},
        )
        self.assertIn("<guidance>\n\n</guidance>", prompt)
        sources.bundle.assert_not_called()

    def test_quota_and_timeout(self):
        self.enterContext(patch.object(model, "quota_managed", return_value=True))
        self.enterContext(patch.dict(os.environ, TRY01_MAX_USED="97"))
        self.enterContext(patch("builtins.print"))
        calls = []

        def attempt(*item):
            calls.append(item)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("test", 15)

        item = (self.folder, "alias")
        with patch.object(pool.quota, "weekly_usage", return_value=96):
            pool.guarded([item], attempt, 1)
        self.assertEqual(calls, [item, item])
        with (
            patch.object(pool.quota, "weekly_usage", return_value=97),
            self.assertRaises(RuntimeError),
        ):
            pool.guarded([item], attempt, 1)
        self.assertEqual(calls, [item, item])

    def test_only_disallowed_tool_events_and_timeouts_are_retried(self):
        self.enterContext(patch.dict(os.environ, TRY01_MAX_USED="97"))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch.object(pool.quota, "weekly_usage", return_value=91))
        with patch.object(
            model, "sample", side_effect=RuntimeError("unauthorized")
        ) as send:
            with self.assertRaises(RuntimeError):
                pool.guarded([(self.folder, "blind")], send, 1)
            self.assertEqual(send.call_count, 1)
        with patch.object(
            model,
            "sample",
            side_effect=RuntimeError("Unexpected tool use, discard sample"),
        ) as send:
            with self.assertRaises(RuntimeError):
                pool.guarded([(self.folder, "blind")], send, 1)
            self.assertEqual(send.call_count, 3)

    def test_pair_is_anonymous_and_reversed(self):
        aliases = trial.evaluate.read(self.folder / "allocation.json")["A"]
        for key in ["timmy", "lookup"]:
            trial.evaluate.store(
                self.folder / "first" / (aliases[key] + ".json"),
                {
                    "answer": {
                        "implementation": "a" if key == "timmy" else "b",
                        "tests": "unit",
                    }
                },
            )
        alias = aliases["lookup"]
        trial.evaluate.store(self.folder / "order.json", {alias: True})
        with patch.object(model, "sample") as send:
            for stage in ("pairs", "reverse"):
                assessment.judge(self.folder, "A", stage, alias)
        prompts = [c.args[1] for c in send.call_args_list]
        for prompt in prompts:
            for hidden in ["lookup", "timmy", alias]:
                self.assertNotIn(hidden, prompt)
        self.assertIn('"X": {"implementation": "b"', prompts[0])
        self.assertIn('"X": {"implementation": "a"', prompts[1])

    def test_summary_requires_all_tasks_and_preserves_previous_result(self):
        reference = trial.evaluate.read(assessment.aggregate.FROZEN)["runs"]["timmy"]

        def answer(folder, task, key, alias):
            return {**reference[task], "blind_id": alias, "verdict": "challenger"}

        with patch.object(assessment, "entry", side_effect=answer):
            assessment.summarize(self.root, self.rounds, trial.LABELS)
            path = self.root / "summary.json"
            expected = trial.evaluate.read(path)
            row = expected["scores"]["example"]
            self.assertEqual(row["pairs_vs_timmy"], {"challenger": 9})
            self.assertAlmostEqual(row["mean"], 90.07113821138212)
            self.assertEqual(row["checks"]["first"], [177, 183])
            self.assertEqual(row["sensitivity"]["default"], row["mean"])
            self.rounds[-1][-1].pop()
            with self.assertRaises(ValueError):
                assessment.summarize(self.root, self.rounds, trial.LABELS)
            self.assertEqual(trial.evaluate.read(path), expected)

    def test_compare_best_eligible_variant_even_if_control_scores_higher(self):
        scores = {
            key: dict(mean=50, mean_writer_input=12, mean_router_input=1)
            for key in trial.LABELS
        }
        scores[trial.CONTROL]["mean"] = 95
        scores["index"]["mean"] = 90
        scores["lookup"]["mean"] = 90
        scores["index"]["mean_router_input"] = 0
        self.assertEqual(rivals.winner(scores), "index")
        del scores["example"]
        with self.assertRaises(ValueError):
            rivals.winner(scores)

    def test_side_bias_is_not_a_win(self):
        trial.evaluate.store(self.folder / "variant-first.json", {"A": False})
        for stage in ("direct", "flipped"):
            trial.evaluate.store(
                self.folder / stage / "A.json", {"answer": {"choice": "X"}}
            )
        self.assertEqual(
            rivals.compare_votes(self.folder, "A")["verdict"], "inconclusive"
        )
        with patch.object(
            trial.evaluate,
            "read",
            side_effect=[
                {"A": False},
                {"answer": {"choice": "Y"}},
                {"answer": {"choice": "X"}},
            ],
        ):
            self.assertEqual(
                rivals.compare_votes(self.folder, "A")["verdict"], "variant"
            )

    def test_fresh_comparators_have_separate_cache_aliases(self):
        refs = rivals.reference_runs(self.root)
        self.assertEqual(len(refs), 3)
        for folder, items in refs:
            self.assertEqual(folder.parent, self.root / "references")
            self.assertEqual({key for _, key, _ in items}, {"api", "vanilla"})
            self.assertEqual(len(items), 6)
            self.assertEqual((folder / "cache").resolve(), self.root / "cache")

    def test_modified_book_stops_before_requesting_the_model(self):
        (self.root / "rules.toml").write_text("# Later editorial change")
        with (
            patch.object(profiles, "TOOLS", self.root),
            patch.dict(os.environ, TRY01_MAX_USED="97"),
            patch.object(pool.quota, "weekly_usage") as quota,
            patch.object(model, "isolated_call") as call,
        ):
            self.assertIn("D01", fixture_book().rules)
            for stage in ("prepare", "control", "route", "first"):
                with (
                    self.subTest(stage=stage),
                    patch("sys.argv", ["trial.py", str(self.root), stage]),
                ):
                    with self.assertRaisesRegex(
                        ValueError, "Rulebook revision changed"
                    ):
                        trial.main()
            quota.assert_not_called()
            call.assert_not_called()
