"""Проверка протокола. Код из ответов не запускаем."""

import runpy
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = runpy.run_path(str(HERE / "repair/experiment.py"))


class RepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = RUN["read_cases"]()
        cls.groups = RUN["packets"](cls.cases)

    def test_only_context_and_code_reach_each_participant(self):
        seen = []
        for group in self.groups.values():
            prompt = RUN["prompt"](group)
            self.assertNotIn("**Критерий**", prompt)
            for number, case in group.items():
                with self.subTest(rule=case.key):
                    self.assertIn(f"## {number}\n\n{case.task}\n", prompt)
                    self.assertNotIn(case.criterion, prompt)
                    self.assertNotIn(f"## {case.key}", prompt)
                    self.assertEqual(prompt.count("\n" + case.code + "\n```"), 1)
                    seen.append(case.key)
        self.assertCountEqual(seen, self.cases.keys())

    def test_restored_assignments_use_original_ids_and_criteria(self):
        self.assertEqual(len(self.cases), 207)
        self.assertIn("D11.2", self.cases)
        self.assertNotIn(
            "<a id=", "".join(RUN["prompt"](group) for group in self.groups.values())
        )
        saved = RUN["historical_cases"](self.cases)
        for old, new in (("D27", "I04.2"), ("F01", "D51.2"), ("O02", "OUSTERHOUT08")):
            self.assertEqual(saved[old].key, old)
            self.assertNotIn(new, saved)
            self.assertEqual(saved[old].path.name, self.cases[new].path.name)
        self.assertNotEqual(saved["F01"].task, self.cases["F01"].task)
        self.assertEqual(saved["F01"].criterion, self.cases["D51.2"].criterion)
        self.assertIn("panel.settings.language", saved["F01"].code)
        self.assertIn("panel.current_language()", self.cases["D51.2"].code)
        self.assertNotIn("D51", saved)
        previous = RUN["historical_cases"](self.cases, version="pre_edit")
        self.assertIn("schedule.busy_rooms.return_value", previous["D51"].code)
        self.assertEqual(previous["O04"].task, self.cases["OUSTERHOUT10"].task)
        for key in ("D40", "D51", "F01"):
            self.assertIn(previous[key].code, previous[key].task)
            self.assertNotEqual(previous[key].task, self.cases[key].task)
        for key in ("D40", "F01"):
            self.assertIn(saved[key].code, saved[key].task)
            self.assertEqual(saved[key].task, previous[key].task)

    def test_report_links_open_the_exact_task_and_criterion_used_for_grading(self):
        saved = RUN["historical_cases"](self.cases)
        for key in ("D14", "D40", "F01", "O04"):
            with self.subTest(key=key):
                case = saved[key]
                link = case.report_link()
                path = case.path.relative_to(RUN["HERE"]).as_posix()
                self.assertTrue(link.startswith(f"[{key}]({path}#{key.lower()})"))
                self.assertIn(
                    f"## {key}\n\n{case.task}\n\n**Критерий** {case.criterion}\n",
                    RUN["read"](case.path),
                )
                target = case.current_key.lower().replace(".", "")
                self.assertIn(f"[сейчас](cases/{case.path.name}#{target})", link)
                for report in ("results.md", "intermediate.md", "changes.md"):
                    self.assertIn(f"| {link} |", RUN["read"](RUN["HERE"] / report))

    def test_archive_cannot_link_to_a_different_case_file(self):
        cases = self.cases.copy()
        cases["D40"] = replace(cases["D40"], path=cases["N01"].path)
        with self.assertRaisesRegex(ValueError, "D40"):
            RUN["historical_cases"](cases)

    def test_archived_report_links_use_current_case_anchors(self):
        saved = RUN["historical_cases"](self.cases)
        for key, target in (("D27", "i042"), ("F01", "d512"), ("O04", "ousterhout10")):
            case = saved[key]
            self.assertIn(f"cases/{case.path.name}#{target}", case.report_link())
            self.assertNotIn('<a id=', RUN["read"](RUN["HERE"] / "cases" / case.path.name))

    def test_changed_criterion_invalidates_existing_results(self):
        before = self.groups
        edited = dict(self.cases)
        edited["G39"] = replace(edited["G39"], criterion="Другой критерий")
        after = RUN["packets"](edited)
        self.assertNotEqual(RUN["fingerprint"](before), RUN["fingerprint"](after))

    def test_quality_revision_keeps_original_tasks_for_reproduction(self):
        for version in ("before_repair", "after_cause"):
            self.assertEqual(
                self.cases, RUN["historical_cases"](self.cases, version=version)
            )
        old = RUN["historical_cases"](self.cases, version="pre_edit")
        for former, current in (
            ("B02", "OUSTERHOUT02"),
            ("B05", "OUSTERHOUT05"),
            ("O01", "OUSTERHOUT07"),
            ("G30", "G30"),
            ("C12", "C12"),
            ("P02", "P02"),
            ("D30", "D30"),
        ):
            with self.subTest(case=current):
                self.assertNotEqual(old[former].task, self.cases[current].task)
                self.assertNotEqual(
                    old[former].criterion, self.cases[current].criterion
                )
                self.assertIn("archive/", old[former].report_link())
        self.assertIn("countLostPackages", self.cases["G30"].task)
        self.assertIn("lostCount", old["G30"].task)

    def test_both_judges_see_permission_to_change_internal_interfaces(self):
        group = {"001": self.cases["D28"]}
        responses = {arm: {"001": "Ответ"} for arm in RUN["ARMS"]}
        permission = "менять внутренние имена, интерфейсы"
        self.assertIn(permission, RUN["prompt"](group))
        for panel in RUN["PANELS"]:
            sheet = RUN["blind_packet"](panel, group, responses)
            self.assertIn(permission, sheet)
            self.assertIn("показанные вызовы", sheet)
            old = RUN["blind_packet"](panel, group, responses, version="before_repair")
            self.assertNotIn(permission, old)

    def test_isolated_participants_receive_one_task_without_criteria(self):
        group = {"013": self.cases["OUSTERHOUT05"], "132": self.cases["D34"]}
        groups = {"01.md": group}
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "trial"
            RUN["export_separate"](path, groups)
            for number, case in group.items():
                name = f"{number}.md"
                exam = path / "separate" / "exam" / name
                self.assertEqual(RUN["read"](exam), RUN["prompt"]({number: case}))
                self.assertNotIn(case.criterion, RUN["read"](exam))
                for arm in RUN["ARMS"]:
                    answer = f"## {number}\n\nОписание.\n\n```python\ncount = 1\n```\n"
                    RUN["save"](path / "separate" / arm / name, answer)
            exam.write_text("Замена", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "изменено задание"):
                RUN["collect_separate"](path, groups)
            exam.write_text(RUN["prompt"]({number: case}), encoding="utf-8")
            RUN["collect_separate"](path, groups)
            for arm in RUN["ARMS"]:
                answers = RUN["read_responses"](
                    RUN["read"](path / arm / "01.md"), group
                )
                self.assertEqual(list(answers), list(group))

    def test_published_repair_packets_match_the_rule_catalog(self):
        self.check_saved_run(RUN["INITIAL"], "initial207.md")
        self.check_saved_run(RUN["MIDDLE"], "middle207.md")
        self.check_saved_run(RUN["PUBLISHED"], "results207.md")

    def test_isolated_recheck_includes_every_disputed_task(self):
        group = RUN["focus_group"](self.groups)
        expected = {
            "OUSTERHOUT05",
            "D17",
            "D26",
            "D28",
            "D30",
            "D34",
            "D49",
            "D50",
            "D59",
            "UI15",
        }
        self.assertEqual({case.key for case in group["01.md"].values()}, expected)
        directory = RUN["FOCUSED"]
        rows = [RUN["score"](directory, group, panel) for panel in RUN["PANELS"]]
        self.assertEqual(
            RUN["report_table"](group, *rows, folder=directory.name),
            RUN["read"](RUN["HERE"] / "focused.md"),
        )

    def test_latest_solution_of_every_task_passes_both_judges(self):
        # Всегда бери обе оценки последней попытки, даже если прежняя была лучше.
        focused = RUN["focus_group"](self.groups)
        for panel in RUN["PANELS"]:
            full = RUN["score"](RUN["PUBLISHED"], self.groups, panel)
            retry = RUN["score"](RUN["FOCUSED"], focused, panel)
            latest = full | retry
            self.assertEqual(latest.keys(), self.cases.keys())
            for key, marks in latest.items():
                with self.subTest(
                    case=key, reviewer=panel.marks, repeated=key in retry
                ):
                    self.assertEqual(marks["style"], "F")

    def test_masked_example_addresses_are_restored_only_in_saved_packets(self):
        for directory, name in (
            (RUN["INITIAL"], "07.md"),
            (RUN["MIDDLE"], "07.md"),
            (RUN["FOCUSED"], "01.md"),
        ):
            stored = RUN["read"](directory / "style" / name)
            self.assertIn("[at]example.org", stored)
            self.assertNotIn("@" + "example.org", stored)
            original = RUN["participant_text"](directory, "style", name)
            self.assertEqual(
                original.replace("@" + "example.org", "[at]example.org"), stored
            )
            self.assertNotIn("[at]example.org", original)
        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            (path / "style").mkdir()
            RUN["save"](path / "style/07.md", stored)
            self.assertEqual(RUN["participant_text"](path, "style", "07.md"), stored)

    def check_saved_run(self, directory, report):
        rows = [RUN["score"](directory, self.groups, panel) for panel in RUN["PANELS"]]
        for panel in rows:
            self.assertEqual(panel.keys(), self.cases.keys())
        table = RUN["report_table"](self.groups, *rows, folder=directory.name)
        self.assertEqual(table, RUN["read"](RUN["HERE"] / report))
        self.assertIn(f"({directory.name}/style/", table)
        control = RUN["PUBLISHED"] if directory == RUN["MIDDLE"] else directory
        self.assertIn(f"({control.name}/base/", table)
        if directory == RUN["MIDDLE"]:
            self.assertFalse((directory / "base").exists())
            self.assertNotIn(f"({directory.name}/base/", table)
        self.assertIn("(../../guide.html#d11)", table)
        self.assertIn("[D11.2](cases/design.md#d112)", table)
        self.assertIn("[D51.2](cases/naming.md#d512)", table)
        self.assertIn("[I04.2](cases/design.md#i042)", table)
        self.assertNotIn("(observed/", table)

    def test_strict_check_requires_two_full_verdicts_only_for_style(self):
        require_full_repairs = RUN["require_full_repairs"]
        full = {"D01": {"base": "P", "style": "F"}}
        require_full_repairs(full, full)
        for mark in ("M", "P"):
            missed = {"D01": {"base": "F", "style": mark}}
            for primary, audit in ((full, missed), (missed, full)):
                with self.assertRaisesRegex(ValueError, "D01"):
                    require_full_repairs(primary, audit)

    def test_ui_can_be_exercised_without_exposing_other_tasks(self):
        ui = self.groups["11.md"]
        keys = [case.key for case in ui.values()]
        self.assertCountEqual(keys, [f"UI{i:02}" for i in range(1, 17)])
        self.assertTrue(all(case.language == "javascript" for case in ui.values()))
        with tempfile.TemporaryDirectory() as work:
            trial = Path(work) / "trial"
            command = [
                sys.executable,
                "-I",
                "-B",
                str(HERE / "repair/experiment.py"),
                "export",
                str(trial),
                "--packet",
            ]
            invalid = subprocess.run([*command, "99"], capture_output=True)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertFalse(trial.exists())
            subprocess.run([*command, "11"], check=True)
            self.assertEqual(list((trial / "exam").iterdir()), [trial / "exam/11.md"])
            self.assertEqual(RUN["read"](trial / "exam/11.md"), RUN["prompt"](ui))
            RUN["verify_inputs"](trial, {"11.md": ui})
            with self.assertRaises(ValueError):
                RUN["verify_inputs"](trial, self.groups)

    def test_archived_assignment_stays_out_of_new_packets_and_criteria(self):
        archived = RUN["historical_cases"](self.cases)["O04"]
        current = self.cases["OUSTERHOUT10"]
        self.assertIn("[O04](archive/posd.md#o04)", archived.report_link())
        self.assertIn("(cases/posd.md#ousterhout10)", archived.report_link())
        header = RUN["read"](RUN["HERE"] / "archive/posd.md").splitlines()[0]
        self.assertIn("(../cases/posd.md#ousterhout10)", header)
        self.assertIn("## OUSTERHOUT10", RUN["read"](RUN["HERE"] / "cases/posd.md"))
        self.assertEqual(
            current.report_link(), "[OUSTERHOUT10](cases/posd.md#ousterhout10)"
        )
        groups = RUN["packets"]({current.key: current})
        name, group = next(iter(groups.items()))
        with tempfile.TemporaryDirectory() as work:
            trial = Path(work) / "trial"
            RUN["export"](trial, groups)
            exam = RUN["read"](trial / "exam" / name)
            self.assertIn(current.task, exam)
            self.assertNotIn(archived.task, exam)
            responses = {arm: {"001": "Ответ"} for arm in RUN["ARMS"]}
            sheet = RUN["blind_packet"](RUN["PRIMARY"], group, responses)
            self.assertIn(current.criterion, sheet)
            self.assertNotIn(archived.criterion, sheet)
            with self.assertRaisesRegex(ValueError, "Изменились"):
                RUN["verify_inputs"](trial, RUN["packets"]({"O04": archived}))

    def test_incomplete_duplicate_and_wrong_language_are_rejected(self):
        group = {"001": self.cases["I01"]}
        answer = "## 001\n\nЕдиницы не видны.\n\n```python\nkilometers = 1\n```"
        for text in (
            "",
            answer + "\n" + answer,
            answer.replace("001", "002"),
            answer.replace("python", "go"),
            answer.replace("kilometers = 1", " "),
        ):
            with self.assertRaises(ValueError):
                RUN["read_responses"](text, group)
        grade = "001 | F | M | верно | мимо"
        for text in ("", grade + "\n" + grade, grade.replace("F", "Z"), grade[:-4]):
            with self.assertRaises(ValueError):
                RUN["read_grades"](RUN["PRIMARY"], text, group)

    def test_both_orders_restore_the_same_winner(self):
        seen = set()
        for number in ("001", "002", "003", "004", "005", "006", "007", "008"):
            group = {number: self.cases["OUSTERHOUT08"]}
            for panel in RUN["PANELS"]:
                left, right = panel.order(number)
                seen.add(left)
                marks = {"base": "P", "style": "F"}
                grade = f"{number} | {marks[left]} | {marks[right]} | один | два"
                result = RUN["read_grades"](panel, grade, group)
                self.assertEqual(result[number], marks)
            self.assertEqual(
                RUN["PRIMARY"].order(number), RUN["SECONDARY"].order(number)[::-1]
            )
        self.assertEqual(seen, set(RUN["ARMS"]))

    def test_external_run_and_stale_packets(self):
        groups = {"01.md": {"001": self.cases["I01"]}}
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "trial"
            RUN["export"](folder, groups)
            with self.assertRaises(FileExistsError):
                RUN["export"](folder, groups)
            for arm, value in (("base", 10), ("style", 20)):
                answer = f"## 001\n\nПричина.\n\n```python\nlength = {value}\n```"
                RUN["save"](folder / arm / "01.md", answer)
            RUN["blind"](folder, groups)
            for panel in RUN["PANELS"]:
                path = folder / panel.packets / "01.md"
                sheet = RUN["read"](path)
                self.assertIn(self.cases["I01"].criterion, sheet)
                first, second = sheet.split("### X\n\n")[1].split("### Y\n\n")
                for arm, answer in zip(
                    panel.order("001"), (first, second), strict=True
                ):
                    self.assertIn(
                        "length = " + ("10" if arm == "base" else "20"), answer
                    )
                RUN["save"](folder / panel.marks / "01.md", "001 | P | P | x | y\n")
                self.assertEqual(
                    RUN["score"](folder, groups, panel),
                    {"I01": {"base": "P", "style": "P"}},
                )
                for directory in ("exam", panel.packets, "style"):
                    file = folder / directory / "01.md"
                    original = RUN["read"](file)
                    file.write_text(
                        original.replace("length = 20", "length = 21") + "\n",
                        encoding="utf-8",
                    )
                    with self.assertRaises(ValueError):
                        RUN["score"](folder, groups, panel)
                    file.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
