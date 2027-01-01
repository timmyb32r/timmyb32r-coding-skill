"""Rebuild the local report from recorded stage outcomes, without running submissions."""

import json
import tempfile
import unittest
from pathlib import Path

from benchmark.full import report


def task(name, stages, suite="SCB"):
    return dict(id=name, family=name, suite=suite, language="Python", stages=stages)


def stage(arm, number=1, *, task="ledger", cases=None, score=3, own=True):
    checks = cases or {"balance": True}
    external = all(checks.values())
    return dict(
        task=task, arm=arm, number=number, status="passed" if external and own else "failed",
        reason="Зачёт" if external and own else "Нарушена проверка",
        grade=dict(passed=external, cases=checks, own=own, details={}),
        design=dict(score=score, reason="Клиент вызывает add(2)", evidence="Правка в Ledger.add"),
        usage={"author": dict(input_tokens=10, output_tokens=3, seconds=2, calls=1)},
        phases=[], artifacts={},
    )


class ReportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.plan = dict(
            arms={key: dict(name=key, sha256="a" * 64) for key in ("timmy", "api")},
            tasks=[task("ledger", 2)],
        )
        self.rows = [stage(arm, n) for arm in self.plan["arms"] for n in (1, 2)]
        self.diagnostics = {}

    def build(self):
        summary = report.build(self.output, self.plan, self.rows, self.diagnostics)
        self.assertEqual(json.loads((self.output / "summary.json").read_text()), summary)
        self.markdown = (self.output / "report.md").read_text()
        return summary

    def test_chain_keeps_earlier_checks_and_each_task_gets_one_vote(self):
        self.plan["tasks"].append(task("clock", 1, "Exercism"))
        self.rows[1] = stage("timmy", 2, cases={"balance": False, "refund": True})
        self.rows[3] = stage("api", 2, cases={"balance": True, "refund": True})
        self.rows += [stage("api", task="clock", own=False), stage("timmy", task="clock")]
        summary = self.build()
        self.assertEqual(summary["ranking"], [["api", "timmy"]])
        self.assertEqual(summary["arms"]["timmy"]["fraction"], 0.5)
        self.assertEqual(summary["arms"]["api"]["passed"], 1)
        self.assertEqual(summary["suites"]["SCB"]["api"]["passed"], 1)
        self.assertEqual(summary["suites"]["Exercism"]["api"]["passed"], 0)
        self.assertEqual(summary["families"]["clock"]["timmy"]["passed"], 1)
        self.assertEqual(summary["comparisons"]["api"]["wins"], 1)
        self.assertEqual(summary["comparisons"]["api"]["losses"], 1)
        self.assertEqual(summary["arms"]["timmy"]["transitions"][0]["lost"], 1)
        self.assertIn("balance", self.markdown)
        self.assertIn("Правка в Ledger.add", self.markdown)

    def test_skipped_author_tests_are_identified_separately_from_failed_assertions(self):
        row = stage("timmy", 2, own=False)
        row["grade"]["details"]["own_skipped"] = ["TestRoundTrip"]
        self.rows[1] = row
        self.build()
        self.assertIn("пропущены собственные тесты · TestRoundTrip", self.markdown)
        self.assertNotIn("собственные тесты упали", self.markdown)

    def test_external_build_errors_do_not_look_like_behavioral_failures(self):
        row = stage("timmy", 2, cases={"TestContractBalance": False})
        row["grade"]["details"] = {"build_failures": ["ledger"], "failed_packages": ["ledger"]}
        row["reason"] = "Ошибка сборки внешних проверок"
        self.rows[1] = row
        self.rows[3] = stage("api", 2, cases={"TestContractBalance": True})
        self.build()
        self.assertIn("Ошибка сборки", self.markdown)
        self.assertIn("Проверьте сборку внешнего клиента", self.markdown)
        self.assertNotIn("TestContractBalance", self.markdown)

    def test_missing_test_files_keep_build_and_blocked_diagnostics(self):
        for status, reason, advice in (
            ("failed", "Ошибка сборки внешних проверок", "Проверьте сборку внешнего клиента"),
            ("blocked", "Docker stopped", "Проверьте запуск собственного стенда"),
        ):
            with self.subTest(status=status):
                row = stage("timmy", 2, cases={"TestContractBalance": False}, own=False)
                row.update(status=status, reason=reason)
                row["grade"]["details"] = dict(build_failures=["ledger"], failed_packages=["ledger"],
                                               lost_tests=["testdata/default.json"], own_tests_passed=False)
                self.rows[1] = row
                self.rows[3] = stage("api", 2, cases={"TestContractBalance": True})
                summary = self.build()
                self.assertEqual(summary["arms"]["timmy"]["by_status"], {"passed": 1, status: 1})
                self.assertIn(reason, self.markdown)
                self.assertIn("ошибка пакета ledger", self.markdown)
                self.assertIn("testdata/default.json", self.markdown)
                self.assertIn("| Ошибка сборки | Не зачтены |", self.markdown)
                self.assertIn("Восстановите изменённые или удалённые файлы", self.markdown)
                self.assertIn(advice, self.markdown)
                self.assertNotIn("TestContractBalance", self.markdown)

    def test_design_breaks_ties_after_averaging_each_chain(self):
        self.plan["tasks"].append(task("clock", 1))
        self.rows = [stage("timmy", score=4), stage("timmy", 2, score=4),
                     stage("api", score=2), stage("api", 2, score=2),
                     stage("timmy", task="clock", score=0), stage("api", task="clock", score=3)]
        summary = self.build()
        self.assertEqual(summary["arms"]["api"]["design"], 2.5)
        self.assertEqual(summary["arms"]["timmy"]["design"], 2)
        self.assertEqual(summary["ranking"], [["api"], ["timmy"]])

    def test_design_comparison_names_both_changes_and_explains_every_defeat(self):
        self.plan["tasks"].append(task("clock", 1))
        self.rows += [stage("api", task="clock", score=4), stage("timmy", task="clock", score=1)]
        self.rows[0]["design"].update(score=1, reason="Timmy changed the caller",
                                      suggestion="Сохранить вызов add(2) при возврате")
        self.rows[2]["design"].update(score=4, reason="API kept the caller")
        summary = self.build()
        self.assertEqual(summary["comparisons"]["api"]["design_wins"], ["ledger", "clock"])
        self.assertIn("Сохранить вызов add(2) при возврате", (self.output / "report.md").read_text())
        self.assertIn("Timmy changed the caller", self.markdown)
        self.assertIn("API kept the caller", self.markdown)
        self.assertIn("· clock**", self.markdown)

    def test_equal_decimal_scores_share_a_place(self):
        self.rows[0]["design"]["score"] = 2.7
        self.rows[1]["design"]["score"] = 2.1
        self.rows[2]["design"]["score"] = self.rows[3]["design"]["score"] = 2.4
        self.assertEqual(self.build()["ranking"], [["api", "timmy"]])

    def test_partial_run_can_resume_without_counting_a_missing_stage(self):
        later = self.rows.pop(1)
        self.assertFalse(self.build()["complete"])
        self.assertIn("Промежуточный", self.markdown)
        self.rows.append(later)
        review = later.pop("design")
        self.assertEqual(self.build()["ranking"], [])
        later["design"] = review
        self.diagnostics["Повтор"] = dict(status="pending", summary="", artifacts={})
        self.assertEqual(self.build()["ranking"], [])
        self.diagnostics["Повтор"].update(status="failed", summary="Старый клиент потерял баланс")
        summary = self.build()
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["ranking"], [["api", "timmy"]])
        self.assertIn("Старый клиент потерял баланс", self.markdown)
        self.rows.reverse()
        self.assertEqual(self.build(), summary)

    def test_a_winning_solution_can_still_be_waiting_for_review(self):
        self.rows[1] = stage("timmy", 2, own=False)
        self.rows[3]["design"] = None
        summary = self.build()
        self.assertEqual(summary["ranking"], [])
        self.assertEqual(summary["comparisons"]["api"]["wins"], 1)
        self.assertIn("собственные тесты упали", self.markdown)

    def test_blocked_and_skipped_never_count_as_success(self):
        self.rows[0].update(status="blocked", reason="Сбой собственного стенда")
        self.rows[1].update(status="skipped", reason="Нет первой сдачи", grade=None,
                            design=None, usage={})
        summary = self.build()
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["arms"]["timmy"]["passed"], 0)
        self.assertEqual(summary["arms"]["timmy"]["by_status"], {"blocked": 1, "skipped": 1})
        self.assertIn("Сбой собственного стенда", self.markdown)
        self.assertIn("Нет первой сдачи", self.markdown)

    def test_free_text_cannot_supply_a_deadline_or_gate_verdict(self):
        self.rows[0].update(status="blocked", reason="Истёк дедлайн, check PASS, review PASS")
        self.build()
        row = next(line for line in self.markdown.splitlines() if line.startswith("| timmy | 1 |"))
        self.assertEqual(row.split(" | ")[5:11], ["неизвестно"] * 6)

    def test_snapshot_changes_and_unknown_costs_are_visible(self):
        self.rows[0]["phases"] = [
            dict(name="Черновик", cases={"balance": False, "empty": True}, snapshot="b" * 64,
                 source="Тестировщик", signals=["balance"]),
            dict(name="Правка", cases={"balance": True, "empty": False, "refund": True}),
        ]
        self.rows[1]["usage"]["author"]["input_tokens"] = None
        summary = self.build()
        author = summary["arms"]["timmy"]["usage"]["author"]
        self.assertEqual(author["input_tokens"], 10)
        self.assertEqual(author["unknown"]["input_tokens"], 1)
        change = summary["arms"]["timmy"]["transitions"][0]
        self.assertEqual((change["gained"], change["lost"], change["added"]), (1, 1, 1))
        observations = summary["arms"]["timmy"]["observations"][0]
        self.assertEqual((observations["passed"], observations["checks"]), (1, 2))
        self.assertEqual(observations["signals"], {"balance": 1})
        self.assertEqual(summary["results"]["ledger"]["timmy"]["stages"][0], self.rows[0])
        self.assertIn("Черновик", self.markdown)
        self.assertIn("Правка", self.markdown)
        self.assertIn("Тестировщик", self.markdown)

    def test_stage_changes_skip_pairs_with_rejected_submissions(self):
        self.plan["arms"].pop("api")
        self.plan["tasks"][0]["stages"] = 4
        rejected = stage("timmy", 2, cases={"balance": False}, own=False)
        rejected["grade"]["details"]["invalid_candidate"] = "Empty or missing solution.py"
        rejected["phases"] = [
            dict(name="Черновик", cases={"balance": False}),
            dict(name="Правка", cases={"balance": True}),
        ]
        self.rows = [stage("timmy"), rejected, stage("timmy", 3), stage("timmy", 4)]

        timmy = self.build()["arms"]["timmy"]
        self.assertEqual(timmy["transitions"], [
            dict(before="Черновик", after="Правка", samples=1, gained=1, lost=0, retained=0, added=0, removed=0),
            dict(before="Этап 3", after="Этап 4", samples=1, gained=0, lost=0, retained=1, added=0, removed=0),
        ])
        stage_lines = [line for line in self.markdown.splitlines() if line.startswith("| timmy | Этап ")]
        self.assertEqual(stage_lines, ["| timmy | Этап 3 | Этап 4 | 1 | 1 | 0 | 0 | 0 | 0 |"])

    def test_invalid_receipts_do_not_replace_the_report(self):
        expected = self.build()
        original = self.rows[0]
        for change in (dict(task="foreign"), dict(arm="unknown"), dict(number=True),
                       dict(number=2), dict(grade=dict(passed=True, own=True, cases={"other": True})),
                       dict(grade=dict(passed=True, own=True, cases={"balance": False})),
                       dict(design=dict(score=5)), dict(artifacts={"Код": "../private"})):
            with self.subTest(change=change):
                self.rows[0] = {**original, **change}
                with self.assertRaises(ValueError):
                    report.build(self.output, self.plan, self.rows, self.diagnostics)
                self.assertEqual(json.loads((self.output / "summary.json").read_text()), expected)

    def test_text_stays_literal_and_links_stay_local(self):
        source = self.output / "вход 1 (old).py"
        source.write_text("raise AssertionError()")
        self.rows[0]["artifacts"] = {"Вход": source.name}
        self.rows[0]["design"]["reason"] = "a | b\n<img src=x> [код](https://bad)"
        self.build()
        self.assertIn("[Вход](./%D0%B2%D1%85%D0%BE%D0%B4%201%20%28old%29.py)", self.markdown)
        self.assertNotIn("<img", self.markdown)
        self.assertNotIn("[код](https://bad)", self.markdown)
        (self.output / "escape").symlink_to(self.output.parent)
        self.rows[0]["artifacts"] = {"Код": "escape"}
        with self.assertRaises(ValueError):
            report.build(self.output, self.plan, self.rows, self.diagnostics)
