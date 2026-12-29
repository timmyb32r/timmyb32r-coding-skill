"""Exercise the guide against a miniature try01 score matrix."""

import json
import re
import runpy
import tempfile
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


class TransferiaTests(unittest.TestCase):
    def render_transferia(self, data=None):
        with tempfile.TemporaryDirectory() as work:
            benchmark = Path(work)
            for trial in ("try03", "try04", "try05", "try08", "try09"):
                (benchmark / trial).symlink_to(ROOT / "benchmark" / trial)
            if data is not None:
                path = benchmark / "transferia/leaderboard.json"
                path.parent.mkdir()
                path.write_text(json.dumps(data))
            page = render(results(), benchmark)
        controls = page.split('<section id="benchmark-transferia">', 1)[0]
        self.assertEqual(
            re.findall(r'aria-pressed="(.*?)">(.*?)</button>', controls),
            [("true", "benchmark-transferia"), ("false", "SlopCodeBench"), ("false", "Exercism")],
        )
        return page.split('<section id="benchmark-transferia">', 1)[1].split("</section>", 1)[0]

    def test_profiles_follow_their_projects_in_a_provisional_comparison(self):
        data = dict(
            schema=1, complete=False, model="gpt-6.2-sol", effort="medium",
            profiles={"timmy": "b" * 64}, profiles_by_task={"timmy": {"P02": "a" * 64, "E02": "b" * 64}},
            projects=2, stages=2, participants=[dict(
                id="timmy", passed=1, design=4, stages_passed=1, failed=0, blocked=0, skipped=0, pending=1,
            )],
            tasks=[
                dict(id="P02", stages=1, results={"timmy": dict(passed=True, status="passed", stages_passed=1, design=4)}),
                dict(id="E02", stages=1, results={"timmy": dict(passed=None, status="pending", stages_passed=0, design=None)}),
            ],
        )
        panel = self.render_transferia(data)
        self.assertIn("два профиля", panel)
        self.assertRegex(panel, r"P02</dt><dd>.*<code>aaaaaaaaaaaa</code></dd>")
        self.assertRegex(panel, r"E02</dt><dd>.*<code>bbbbbbbbbbbb</code></dd>")
        self.assertNotIn('class="place">01', panel)

    def test_missing_results_do_not_display_scores(self):
        panel = self.render_transferia()
        self.assertIn("No results published yet.", panel)
        self.assertIn("Результаты пока не опубликованы.", panel)
        self.assertNotIn("standings", panel)
        self.assertNotIn("leaderboard.json", panel)

    def test_places_and_project_details(self):
        participants = []
        projects = {}
        for key, design in (("vanilla", 3.25), ("timmy", 3.25), ("ousterhout", 2.5)):
            participants.append(dict(
                id=key, passed=1, design=design, stages_passed=2,
                failed=0, blocked=1, skipped=0, pending=0,
            ))
            projects[key] = dict(passed=True, status="passed", stages_passed=2, design=design)
        blocked = dict(passed=False, status="blocked", stages_passed=0, design=None)
        panel = self.render_transferia(dict(
            schema=1, complete=True, model="gpt-6.2-sol", effort="medium",
            profiles=dict.fromkeys(projects, "a" * 64),
            projects=2, stages=3, participants=participants,
            tasks=[
                dict(id="E01", stages=2, results=projects),
                dict(id="P19", stages=1, results={
                    **dict.fromkeys(projects, blocked), "timmy": dict(blocked, diagnostic_design=4),
                }),
            ],
        ))
        self.assertEqual(re.findall('data-transferia="(.*?)"', panel), list(projects))
        self.assertEqual(re.findall('class="place">(.*?)<', panel), ["01", "01", "03"])
        self.assertIn("1/2", panel)
        self.assertIn("2/3", panel)
        self.assertIn("3.250", panel)
        self.assertIn("3,250", panel)
        self.assertIn("P19", panel)
        self.assertIn("Блокировка", panel)
        self.assertIn("0/1 · —", panel)
        self.assertIn("4,000", panel)
        self.assertIn("вне зачёта", panel)
        self.assertIn("transferia/leaderboard.json", panel)
        self.assertIn("<code>aaaaaaaaaaaa</code>", panel)

    def test_pending_results_have_no_places_or_invented_design_scores(self):
        data = dict(
            schema=1, complete=False, model="gpt-6.2-sol", effort="medium",
            profiles=dict.fromkeys(("timmy", "vanilla", "ousterhout"), "a" * 64),
            projects=1, stages=1,
            participants=[dict(
                id="timmy", passed=0, design=None, stages_passed=0,
                failed=0, blocked=0, skipped=0, pending=1,
            )],
            tasks=[dict(id="P19", stages=1, results={
                "timmy": dict(passed=None, status="pending", stages_passed=0, design=None)
            })],
        )
        panel = self.render_transferia(data)
        self.assertIn("Provisional results", panel)
        self.assertIn("Промежуточные результаты", panel)
        self.assertIn("Pending", panel)
        self.assertNotIn('class="place">01', panel)
        self.assertNotIn("0.000", panel)
        with self.assertRaises(ValueError):
            self.render_transferia(dict(data, complete=True))


class PublishedRankingTests(unittest.TestCase):
    def test_latest_scores_and_history_are_visible_in_both_languages(self):
        benchmark = ROOT / "benchmark"
        page = render(results(), benchmark)
        current = page.split('<section id="benchmark-scb" hidden>', 1)[1].split("</footer>", 1)[0]
        self.assertEqual(
            re.findall('data-profile="(.*?)"', current),
            ["ousterhout", "vanilla", "timmy", "matt", "api", "ecc"],
        )
        self.assertEqual(
            re.findall('class="place">(.*?)<', current), ["01", "02", "03", "04", "05", "06"]
        )
        self.assertEqual(current.count('class="entrant">Timmy'), 1)
        self.assertNotIn("Short", current)
        for phrase in (
            "48 attempts",
            "48 попыток",
            "91.67",
            "91,67",
            "90,62",
            "83,33",
            "6/8",
            "8/8",
            "374/376",
            "375/376",
            "try09/report.md",
            "try09/scores.json",
            "строгий",
            "strict",
        ):
            self.assertIn(phrase, current)
        for phrase in (
            "Try 08",
            "144 attempts",
            "144 попытки",
            "81.60",
            "81,60",
            "89,58",
            "6/24",
            "8/24",
            "try08/report.md",
            "try08/scores.json",
            "Try 05",
            "91.88",
            "91,88",
            "23/24",
            "Index preferred 13",
            "Index выбрали 13",
            "Try 04",
            "Try 03",
            "Try 02",
            "Try 01",
            "91.90",
            "92.96",
            "92.61",
        ):
            self.assertIn(phrase, page)
        self.assertLess(page.index("Try 09"), page.index("Try 08"))
        self.assertLess(page.index("Try 08"), page.index("Try 05"))
        for profile, score in (("ousterhout", "91.67"), ("vanilla", "91.26"), ("timmy", "90.62"),
                               ("matt", "90.26"), ("api", "89.37"), ("ecc", "83.48")):
            row = current.split(f'data-profile="{profile}"', 1)[1].split("</summary>", 1)[0]
            self.assertIn(score, row)
            self.assertIn(score.replace(".", ","), row)
        self.assertLess(page.index("Try 05"), page.index("Try 04"))
        self.assertIn('id="benchmark-exercism" hidden', page)
        self.assertIn("SlopCodeBench + Uber Fx", page)
        self.assertIn("try05/report.md", page)
        self.assertIn("try01/COMPETITIVE_ANALYSIS.md", page)

    def test_try09_requires_complete_scores_and_exact_gate_modes(self):
        import json
        import tempfile

        check = runpy.run_path(str(ROOT / "tools/leaderboard.py"))["try09_scores"]
        data = json.loads((ROOT / "benchmark/try09/scores.json").read_text())
        rows = data["rows"]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "scores.json"
            for bad_rows in (rows[1:], rows + rows[:1], *(
                    [dict(rows[0], **change), *rows[1:]]
                    for change in ({"total": 0}, {"passed": 0}, {"cases": 1},
                                   {"admitted": False}, {"own": "false"}))):
                path.write_text(json.dumps(dict(data, rows=bad_rows)))
                with self.assertRaises(ValueError):
                    check(path)
            data["manifest"]["modes"]["vanilla"] = "strict"
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                check(path)

    def test_try08_requires_complete_scores_and_exact_gate_modes(self):
        import json
        import tempfile

        check = runpy.run_path(str(ROOT / "tools/leaderboard.py"))["try08_scores"]
        data = json.loads((ROOT / "benchmark/try08/scores.json").read_text())
        rows = data["rows"]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "scores.json"
            for bad_rows in (
                rows[1:],
                rows + rows[:1],
                [dict(rows[0], total=0), *rows[1:]],
                [dict(rows[0], passed=0), *rows[1:]],
                [dict(rows[0], cases=1), *rows[1:]],
            ):
                path.write_text(json.dumps(dict(data, rows=bad_rows)))
                with self.assertRaises(ValueError):
                    check(path)
            data["manifest"]["profile_modes"]["vanilla"] = "strict"
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                check(path)

    def test_holdout_requires_every_attempt_once_and_recomputes_totals(self):
        import json
        import tempfile

        check = runpy.run_path(str(ROOT / "tools/leaderboard.py"))["try05_scores"]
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
