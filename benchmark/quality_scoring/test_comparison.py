"""Offline regression checks for scores, ballots, and comparison reports."""

import json
import tempfile
import unittest
from itertools import product
from pathlib import Path
from stat import S_IMODE, S_ISGID
from types import SimpleNamespace
from unittest.mock import patch

from compare import ATTEMPTS, PROFILES, compare, direct_verdict, score, write_comparison
from judging import AXES
from scoring import total


def rows_for(cases):
    for task, mode, attempt in product(cases, PROFILES, ATTEMPTS):
        row = dict(
            task=task,
            mode=mode,
            attempt=attempt,
            checks=dict(compiled=True, selftest=True, passed=cases[task], total=cases[task]),
            total=80,
            correctness=100,
            architecture=50,
            readability=75,
            reliability=75,
            tests=75,
        )
        if mode != "timmy":
            row["verdict"] = "timmy"
            row["votes"] = [
                dict(winner="timmy", challenger_first=first) for first in (True, False)
            ]
        yield row


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.checks = dict(total=10, passed=10, compiled=True, selftest=True)
        self.review = {axis: {"score": 4} for axis in AXES}

    def total(self, **overrides):
        return score({**self.checks, **overrides}, self.review)["total"]

    def test_followup_free_scores_use_the_leaderboard_weights(self):
        self.assertEqual(self.total(), 100)
        self.assertEqual(self.total(compiled=False, passed=0, selftest=False), 0)
        self.assertAlmostEqual(self.total(selftest=False), 100 * 65 / 75)

    def test_cap_uses_unrounded_correctness_and_startup_even_when_tests_pass(self):
        self.assertEqual(self.total(passed=4), 49)
        self.assertAlmostEqual(self.total(passed=5), 80)
        self.assertEqual(self.total(passed=9, startup_fatal=True), 49)
        with self.assertRaises(ValueError):
            self.total(passed=11)

    def test_two_choices_must_decode_to_same_winner_to_count(self):
        for choices, expected in {
            ("X", "Y"): "old",
            ("Y", "X"): "new",
            ("tie", "tie"): "tie",
            ("X", "X"): "inconclusive",
            ("tie", "Y"): "inconclusive",
        }.items():
            with self.subTest(choices=choices):
                votes = [dict(x=x, choice=choice) for x, choice in zip(("old", "new"), choices)]
                self.assertEqual(direct_verdict(votes), expected)
                self.assertEqual(direct_verdict(votes[::-1]), expected)
        for votes in ([], [dict(x="old", choice="X")] * 2, [
            dict(x="old", choice="X"), dict(x="new", choice="missing")
        ]):
            with self.subTest(votes=votes), self.assertRaises(ValueError):
                direct_verdict(votes)


class ComparisonTest(unittest.TestCase):
    cases = {"zipper": 3, "matrix": 5}

    def test_comparison_uses_matched_tasks_not_checks_or_row_order(self):
        before = list(rows_for(self.cases))
        after = list(rows_for(self.cases))
        for row in after:
            if row["mode"] == "timmy":
                row["architecture"] += 40 if row["task"] == "zipper" else 10
            elif row["mode"] == "api":
                row["architecture"] += 45 if row["task"] == "zipper" else 15
            row["total"] = total(row, compiled=True)
        after[3]["votes"][0]["winner"] = "tie"
        after[3]["verdict"] = "inconclusive"
        compared = compare(before, after[::-1], self.cases)
        timmy = compared["participants"]["timmy"]
        self.assertEqual(timmy["total"]["delta"], 5)
        self.assertEqual(timmy["total"]["bootstrap95"], [2, 8])
        self.assertEqual(compared["gaps"]["api"]["bootstrap95"], [-1, -1])
        self.assertEqual(compared["participants"]["api"]["inconclusive"]["after"], 1)

    def test_summary_distinguishes_external_and_own_suite_successes(self):
        before = list(rows_for(self.cases))
        after = list(rows_for(self.cases))
        after[0]["checks"]["selftest"] = False
        after[1]["checks"]["passed"] -= 1
        after[2]["checks"].update(selftest=False, passed=0)
        for row in after:
            checks = row["checks"]
            row["correctness"] = 100 * checks["passed"] / checks["total"]
            if not checks["selftest"]:
                row["tests"] = 0
            row["total"] = total(row, compiled=checks["compiled"])
        timmy = compare(before, after, self.cases)["participants"]["timmy"]
        self.assertEqual(timmy["own"]["after"], 4)
        self.assertEqual(timmy["external"]["after"], 4)
        self.assertEqual(timmy["both"]["after"], 3)

    def test_unbuilt_row_may_keep_static_review_but_has_no_points(self):
        before = list(rows_for(self.cases))
        after = list(rows_for(self.cases))
        row = after[0]
        row["checks"].update(compiled=False, passed=0, selftest=False)
        row.update(correctness=0, tests=0, total=0)
        result = compare(before, after, self.cases)
        self.assertEqual(result["participants"]["timmy"]["compiled"]["after"], 5)
        self.assertEqual(result["timmy"]["zipper"]["total"]["after"], 160 / 3)

    def test_rejects_missing_attempt_and_extra_results(self):
        def replace_attempt(rows):
            rows[2]["attempt"] = rows[1]["attempt"]

        def extra_task(rows):
            rows.append({**rows[0], "task": "unexpected"})

        for corrupt in (list.pop, replace_attempt, extra_task):
            with self.subTest(corrupt=corrupt):
                before = list(rows_for(self.cases))
                after = list(rows_for(self.cases))
                corrupt(after)
                with self.assertRaises(ValueError):
                    compare(before, after, self.cases)

    def test_same_total_does_not_allow_checks_to_move_between_tasks(self):
        changed = list(rows_for({"zipper": 4, "matrix": 4}))
        before = list(rows_for(self.cases))
        with self.assertRaisesRegex(ValueError, "manifest"):
            compare(before, changed, self.cases)
        with self.assertRaisesRegex(ValueError, "manifest"):
            compare(changed, changed, self.cases)

    def test_rejects_invalid_checks_ballots_and_grades(self):
        for name, corrupt in {
            "pass count": lambda rows: rows[0]["checks"].update(passed=4),
            "selftest": lambda rows: rows[0]["checks"].update(selftest=None),
            "build": lambda rows: rows[0]["checks"].update(compiled=False),
            "duplicate failure": lambda rows: rows[0]["checks"].update(failures=["one", "one"]),
            "NaN": lambda rows: rows[0].update(total=float("nan")),
            "missing ballot": lambda rows: rows[3]["votes"].pop(),
            "same order": lambda rows: rows[3]["votes"][0].update(challenger_first=False),
            "wrong verdict": lambda rows: rows[3].update(verdict="tie"),
            "extra verdict": lambda rows: rows[0].update(verdict="tie"),
            "changed review": lambda rows: rows[0].update(review={k: {"score": 4} for k in AXES}),
            "unsubstantiated total": lambda rows: rows[0].update(total=81),
            "unsubstantiated correctness": lambda rows: rows[0].update(correctness=95, total=78),
            "test points without own suite": lambda rows: rows[0]["checks"].update(selftest=False),
            "missing startup cap": lambda rows: rows[0]["checks"].update(startup_fatal=True),
        }.items():
            with self.subTest(name=name):
                before = list(rows_for(self.cases))
                after = list(rows_for(self.cases))
                corrupt(after)
                with self.assertRaises(ValueError):
                    compare(before, after, self.cases)

    def test_rounding_cannot_move_a_result_below_the_half_pass_cap(self):
        cases = {"public": 10}
        before = list(rows_for(cases))
        after = list(rows_for(cases))
        row = after[0]
        row["checks"]["passed"] = 5
        row.update(correctness=49.99999999, architecture=100, readability=100,
                   reliability=100, tests=100, total=49)
        with self.assertRaisesRegex(ValueError, "weighted score"):
            compare(before, after, cases)
        row["total"] = 80
        result = compare(before, after, cases)
        self.assertEqual(result["participants"]["timmy"]["total"]["after"], 80)

    def test_followup_axis_cannot_change_single_checkpoint_totals(self):
        before = list(rows_for(self.cases))
        after = list(rows_for(self.cases))
        row = after[0]
        row.update(evolution=100, total=85)
        with self.assertRaisesRegex(ValueError, "weighted score"):
            compare(before, after, self.cases)

    def test_report_regeneration_does_not_link_an_unverified_direct_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            earlier = root / "earlier"
            later = root / "later"
            earlier.mkdir()
            later.mkdir()
            manifest = root / "cases.json"
            manifest.write_text(json.dumps(self.cases))
            rows = list(rows_for(self.cases))
            (earlier / "evidence.json").write_text(json.dumps(rows))
            evidence = later / "evidence.json"
            evidence.write_text(json.dumps(rows[:-1]))
            with self.assertRaisesRegex(ValueError, "Missing results"):
                write_comparison(earlier, later, manifest)
            self.assertEqual(list(later.glob("comparison.*")), [])
            evidence.write_text(json.dumps(rows))
            report = later / "comparison.md"
            write_comparison(earlier, later, manifest)
            self.assertNotIn("direct.md", report.read_text())
            direct = later / "direct.md"
            direct.write_text("Two reversed ballots")
            write_comparison(earlier, later, manifest)
            self.assertNotIn("direct.md", report.read_text())
            other = root / "other-earlier"
            other.mkdir()
            rows[0]["architecture"] = 60
            rows[0]["total"] = total(rows[0], compiled=True)
            (other / "evidence.json").write_text(json.dumps(rows))
            write_comparison(other, later, manifest)
            updated_scores = json.loads((later / "comparison.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(updated_scores["participants"]["timmy"]["total"]["before"], 80 + 1 / 3)
            markdown = report.read_text(encoding="utf-8")
            self.assertIn("| timmy | 80.33 | 80.00 | -0.33 |", markdown)
            self.assertNotIn("direct.md", markdown)
            self.assertEqual(direct.read_text(), "Two reversed ballots")
            self.assertEqual(list(earlier.iterdir()), [earlier / "evidence.json"])

    def test_regeneration_preserves_read_only_reports_and_rejects_output_links(self):
        for protected in ("read-only", "symlink"):
            with self.subTest(protected=protected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                earlier = root / "earlier"
                later = root / "later"
                earlier.mkdir()
                later.mkdir()
                manifest = root / "cases.json"
                manifest.write_text(json.dumps(self.cases))
                rows = list(rows_for(self.cases))
                for folder in (earlier, later):
                    (folder / "evidence.json").write_text(json.dumps(rows))
                write_comparison(earlier, later, manifest)
                report = later / "comparison.json"
                markdown = later / "comparison.md"
                original = report.read_bytes(), markdown.read_bytes()
                if protected == "read-only":
                    report.chmod(0o444)
                else:
                    target = root / "saved.json"
                    report.replace(target)
                    report.symlink_to(target)
                rows[0]["architecture"] = 60
                rows[0]["total"] = total(rows[0], compiled=True)
                (later / "evidence.json").write_text(json.dumps(rows))

                with self.assertRaises((PermissionError, ValueError)):
                    write_comparison(earlier, later, manifest)

                self.assertEqual((report.read_bytes(), markdown.read_bytes()), original)
                if protected == "symlink":
                    self.assertTrue(report.is_symlink())
                    self.assertEqual(report.readlink(), target)

    def test_interrupted_report_staging_preserves_both_published_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            earlier = root / "earlier"
            later = root / "later"
            earlier.mkdir()
            later.mkdir()
            manifest = root / "cases.json"
            manifest.write_text(json.dumps(self.cases))
            rows = list(rows_for(self.cases))
            for folder in (earlier, later):
                (folder / "evidence.json").write_text(json.dumps(rows))
            write_comparison(earlier, later, manifest)
            files = [later / name for name in ("comparison.json", "comparison.md")]
            original = [path.read_bytes() for path in files]
            modes = (0o600, 0o640)
            for path, mode in zip(files, modes, strict=True):
                path.chmod(mode)
            rows[0]["architecture"] = 60
            rows[0]["total"] = total(rows[0], compiled=True)
            (later / "evidence.json").write_text(json.dumps(rows))

            write_text = Path.write_text
            for failing in files:
                with self.subTest(failing=failing.name):
                    def interrupt(path, content, **kwargs):
                        if path.name == failing.name:
                            write_text(path, content[:5], **kwargs)
                            raise OSError("write interrupted")
                        return write_text(path, content, **kwargs)

                    with patch.object(Path, "write_text", interrupt):
                        with self.assertRaisesRegex(OSError, "write interrupted"):
                            write_comparison(earlier, later, manifest)
                    self.assertEqual([path.read_bytes() for path in files], original)

            replace = Path.replace

            def interrupt_before_json(path, target):
                if target == files[0]:
                    raise OSError("publication interrupted")
                return replace(path, target)

            with patch.object(Path, "replace", interrupt_before_json):
                with self.assertRaisesRegex(OSError, "publication interrupted"):
                    write_comparison(earlier, later, manifest)
            self.assertEqual(files[0].read_bytes(), original[0])
            updated_markdown = files[1].read_bytes()
            self.assertNotEqual(updated_markdown, original[1])

            write_comparison(earlier, later, manifest)
            self.assertEqual(files[1].read_bytes(), updated_markdown)
            self.assertEqual(tuple(S_IMODE(path.stat().st_mode) for path in files), modes)

            published = [path.read_bytes() for path in files]
            chmod = Path.chmod

            lstat = Path.lstat

            for file, mode in ((files[1], 0o466), (files[0], 0o266)):
                with self.subTest(file=file.name, mode=mode):
                    def old_artifact_accessible_by_non_owner(path, *args, **kwargs):
                        status = lstat(path, *args, **kwargs)
                        if path == file:
                            # Model group/other access before the publishing process owns the file.
                            return SimpleNamespace(st_mode=(status.st_mode & ~0o777) | mode)
                        return status

                    with (
                        patch.object(Path, "lstat", old_artifact_accessible_by_non_owner),
                        self.assertRaises(PermissionError),
                    ):
                        write_comparison(earlier, later, manifest)
                    self.assertEqual([path.read_bytes() for path in files], published)
                    self.assertEqual(tuple(S_IMODE(path.stat().st_mode) for path in files), modes)

            def prior_report_has_setgid(path, *args, **kwargs):
                status = lstat(path, *args, **kwargs)
                if path == files[1]:
                    return SimpleNamespace(st_mode=status.st_mode | S_ISGID)
                return status

            def drop_setgid(path, mode):
                chmod(path, mode & ~S_ISGID)

            with (
                patch.object(Path, "lstat", prior_report_has_setgid),
                patch.object(Path, "chmod", drop_setgid),
                self.assertRaises(PermissionError),
            ):
                write_comparison(earlier, later, manifest)
            self.assertEqual([path.read_bytes() for path in files], published)
            self.assertEqual(tuple(S_IMODE(path.stat().st_mode) for path in files), modes)
            self.assertAlmostEqual(
                json.loads(files[0].read_bytes())["timmy"]["zipper"]["total"]["delta"], 2 / 3
            )


if __name__ == "__main__":
    unittest.main()
