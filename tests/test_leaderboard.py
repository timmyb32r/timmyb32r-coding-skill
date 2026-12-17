"""Exercise the guide against a miniature try01 score matrix."""

import re
import runpy
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
render = runpy.run_path(str(ROOT / "tools/leaderboard.py"))["render_leaderboard"]


def run(task, score):
    return {
        "total": score,
        "correctness": score,
        "evolution": None if task == "C" else score,
        "architecture": score,
        "readability": score,
        "reliability": score,
        "tests": score,
        "tokens": 1000,
        "seconds": 1.2,
        "passed": round(score * 100),
        "checks": 10000,
        "retained": round(score * 100),
        "new_passed": round(score * 100),
        "new_checks": 10000,
        "compiled": True,
        "startup_and_lifecycle_failed": False,
        "selftest": True,
        "note": {"en": "A < B", "ru": "А & Б"},
    }


def results():
    rows = []
    for key in ("vanilla", "clean", "timmy", "matt", "api", "ciembor"):
        rows.append(
            {
                "id": key,
                "name": key,
                "url": None,
                "runs": {"A": run("A", 60), "C": run("C", 80)},
            }
        )
    rows[0]["runs"]["A"] = run("A", 0)
    rows.append(
        {
            "id": "fx",
            "name": "Samber",
            "url": "https://example.com/",
            "runs": {"C": run("C", 100)},
        }
    )
    return {
        "date": "2026-01-01",
        "model": "Test",
        "weights": {
            "correctness": 30,
            "evolution": 25,
            "architecture": 15,
            "readability": 10,
            "reliability": 10,
            "tests": 10,
        },
        "tasks": {"A": "Search", "C": "Go"},
        "rows": rows,
    }


class LeaderboardTests(unittest.TestCase):
    def test_difference_uses_unrounded_totals(self):
        data = results()
        data["rows"][0]["runs"]["A"] = run("A", 60.04)
        data["rows"][1]["runs"]["A"] = run("A", 60.06)
        markup = render(data).split('id="scores-A"')[1].split('id="scores-C"')[0]
        self.assertIn("+0.0 points vs Vanilla", markup)
        self.assertNotIn("+0.1 points vs Vanilla", markup)

    def test_equal_places_and_specialist_eligibility(self):
        markup = render(results())
        overall, others = markup.split('id="scores-A"')
        search, fx = others.split('id="scores-C"')
        self.assertNotIn('id="scores-B"', markup)
        self.assertNotIn("Samber ↗", overall + search)
        self.assertIn("Samber ↗", fx)
        self.assertEqual(re.findall('data-skill="(.*?)"', fx)[0], "fx")
        self.assertEqual(
            re.findall('class="place">(.*?)<', overall), ["01"] * 5 + ["06"]
        )
        self.assertEqual(
            re.findall(r"<strong>(.*?)</strong>", overall), ["70.0"] * 5 + ["40.0"]
        )
        self.assertIn("14000/20000", overall)
        self.assertIn("+30.0 points vs Vanilla", overall)
        self.assertIn("+20.0 points vs Vanilla", fx)
        self.assertIn("Разница с Vanilla · +60.0", search)
        self.assertIn("After handoff", search)
        self.assertNotIn("After handoff", fx)
        self.assertIn("2 000", overall)
        self.assertIn("2.4 ", overall)
        self.assertIn("Maintenance", search)
        self.assertNotIn("Maintenance", fx)
        self.assertIn("40.0%", fx)

    def test_aggregate_uses_unrounded_task_scores(self):
        data = results()
        data["tasks"]["B"] = "ETL"
        for row in data["rows"][:-1]:
            row["runs"]["B"] = run("B", 80.14)
        data["rows"][0]["runs"]["A"] = run("A", 80.04)
        markup = render(data)
        self.assertIn('id="scores-B"', markup)
        self.assertEqual(re.search(r"<strong>(.*?)</strong>", markup)[1], "80.1")

    def test_task_caps_and_failure_notes(self):
        data = results()
        runs = data["rows"][0]["runs"]
        runs["A"] = run("A", 80)
        runs["A"].update(compiled=False, passed=0, correctness=0, total=0)
        runs["C"].update(
            total=49, selftest=False, tests=0, startup_and_lifecycle_failed=True
        )
        markup = render(data)
        self.assertIn("Build failed", markup)
        self.assertIn("Own tests failed or missing", markup)
        self.assertIn("<strong>24.5</strong>", markup)

    def test_unsafe_text_is_escaped_and_links_are_checked(self):
        data = results()
        row = data["rows"][0]
        row["name"] = '<b onclick="bad()">skill</b>'
        markup = render(data)
        self.assertNotIn("<b onclick", markup)
        self.assertIn("&lt;b onclick=&quot;", markup)
        self.assertIn("A &lt; B", markup)
        self.assertIn("А &amp; Б", markup)
        row["url"] = "javascript:alert(1)"
        with self.assertRaises(ValueError):
            render(data)

    def test_incomplete_or_inconsistent_results_do_not_publish(self):
        data = results()
        data["rows"][0]["runs"].pop("A")
        with self.assertRaises(ValueError):
            render(data)
        for key, value in (
            ("architecture", -1),
            ("total", 75),
            ("seconds", float("nan")),
            ("passed", 6),
            ("retained", 10001),
            ("new_passed", 2000),
            ("compiled", False),
            ("evolution", None),
            ("tokens", False),
        ):
            with self.subTest(key=key):
                data = results()
                data["rows"][1]["runs"]["A"][key] = value
                with self.assertRaises(ValueError):
                    render(data)


class IndexReleaseTests(unittest.TestCase):
    def test_latest_scores_and_history_are_visible_in_both_languages(self):
        benchmark = ROOT / "benchmark"
        page = render(results(), benchmark)
        self.assertEqual(
            re.findall('data-profile="(.*?)"', page),
            ["index", "api", "vanilla"],
        )
        current = page.split("</footer>", 1)[0]
        self.assertEqual(
            re.findall('class="place">(.*?)<', current), ["01", "02", "03"]
        )
        self.assertEqual(current.count('class="entrant">Timmy'), 1)
        self.assertNotIn("Short", current)
        for phrase in (
            "72 solutions",
            "72 решения",
            "96 attempts",
            "96 попыток",
            "91.88",
            "91,88",
            "23/24",
            "Index preferred 13",
            "Index выбрали 13",
        ):
            self.assertIn(phrase, current)
        for phrase in (
            "Try 04",
            "Try 03",
            "Try 02",
            "Try 01",
            "91.90",
            "92.96",
            "92.61",
        ):
            self.assertIn(phrase, page)
        self.assertLess(page.index("Try 05"), page.index("Try 04"))

    def test_holdout_requires_every_attempt_once_and_recomputes_totals(self):
        import json
        import tempfile

        check = runpy.run_path(str(ROOT / "tools/leaderboard.py"))["latest_scores"]
        rows = json.loads((ROOT / "benchmark/try05/scores.json").read_text())
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "scores.json"
            without_short = [row for row in rows if row["profile"] != "short"]
            for data in (
                without_short,
                rows[1:],
                rows + [rows[0]],
                [dict(rows[0], total=0), *rows[1:]],
            ):
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    check(path)
