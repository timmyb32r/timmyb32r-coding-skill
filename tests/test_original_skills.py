"""Старый отпечаток должен подходить только встроенному снимку."""

import hashlib
import io
import json
import runpy
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class OriginalSkillTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.work = Path(workspace.name).resolve()
        self.repo = self.work / "repo"
        for name in ("skills", "tools"):
            shutil.copytree(ROOT / name, self.repo / name)
        for name in (
            "bench/experiment.py",
            "bench/skill_texts.py",
            "bench/screen.py",
            "bench/screen/initial.json",
            "tests/run_rules.py",
            "tests/repair/experiment.py",
        ):
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)

        # Для пробного архива возьми одну страницу из копии. Остальные, включая
        # карточки, должны соответствовать каталогу именно этой копии.
        self.history = runpy.run_path(str(self.repo / "bench/skill_texts.py"))
        page = "timmy-code-style/SKILL.md"
        source = self.history["skill_texts"]()[page]
        for version in self.history["LAYERS"]["original"]:
            archive = self.repo / "bench" / f"{version}_skills.json"
            archive.write_text(json.dumps({page: source}), encoding="utf-8")

    def change_skill(self, page="timmy-code-style/SKILL.md"):
        path = self.repo / "skills" / page
        with path.open("a", encoding="utf-8") as file:
            file.write("\nНовая редакция\n")

    def test_only_historical_runs_consult_the_archive(self):
        current = self.history["skill_texts"]()
        archive = self.repo / "bench/original_skills.json"
        for text in ('{"../page.md": "new"}', '{"x": "old", "x": "new"}'):
            with self.subTest(archive=text):
                archive.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.history["skill_texts"]("original")
                self.assertEqual(self.history["skill_texts"](), current)

    def test_intermediate_snapshot_is_independent_of_original_and_current(self):
        path = self.repo / "bench/intermediate_skills.json"
        page = "timmy-posd/SKILL.md"
        pages = self.history["skill_texts"]
        path.write_text(json.dumps({page: "Версия 2"}), encoding="utf-8")
        self.change_skill()
        self.assertEqual(pages("intermediate")[page], "Версия 2")
        self.assertNotEqual(pages("original")[page], "Версия 2")
        self.assertNotEqual(pages()[page], "Версия 2")
        with self.assertRaises(ValueError):
            pages("missing")

    def test_saved_choice_data_cannot_change_ids_or_paths(self):
        path = self.repo / "bench/pre_edit_cases.json"
        for changes in ({"F01": {"path": "other.md"}}, {"D40": {"key": "D38"}}, None):
            with self.subTest(changes=changes):
                path.write_text(json.dumps(changes), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "архив"):
                    self.history["case_changes"]()

    def test_archived_ui_pages_stop_at_the_version_that_introduced_ui(self):
        page = "timmy-ui/references/rules/ui06.md"
        archive = self.repo / "bench/boundaries_skills.json"
        archive.write_text(json.dumps({page: "Старый текст"}), encoding="utf-8")
        pages = self.history["skill_texts"]
        self.assertNotEqual(pages()[page], "Старый текст")
        self.assertEqual(pages("boundaries")[page], "Старый текст")
        self.assertEqual(pages("ui")[page], "Старый текст")
        self.assertNotIn(page, pages("observability"))
        self.assertNotIn(page, pages("original"))

    def test_ui_rule_edits_affect_only_runs_with_ui(self):
        run = runpy.run_path(str(self.repo / "tests/run_rules.py"))
        fingerprint = run["fingerprint"]
        packets = {"01": "Задание"}
        current = fingerprint(packets)
        documentation = fingerprint(packets, version="documentation")
        correctness = fingerprint(packets, version="correctness")
        parts = fingerprint(packets, version="parts")
        codegen = fingerprint(packets, version="codegen")
        test_execution = fingerprint(packets, version="test_execution")
        errors = fingerprint(packets, version="errors")
        capabilities = fingerprint(packets, version="capabilities")
        execution = fingerprint(packets, version="execution")
        expectations = fingerprint(packets, version="expectations")
        ui = fingerprint(packets, version="ui")
        saved = fingerprint(packets, version="observability")
        self.change_skill("timmy-ui/references/rules/ui01.md")
        self.assertNotEqual(fingerprint(packets), current)
        self.assertNotEqual(
            fingerprint(packets, version="documentation"), documentation
        )
        self.assertNotEqual(fingerprint(packets, version="correctness"), correctness)
        self.assertNotEqual(fingerprint(packets, version="parts"), parts)
        self.assertNotEqual(fingerprint(packets, version="codegen"), codegen)
        self.assertNotEqual(
            fingerprint(packets, version="test_execution"), test_execution
        )
        self.assertNotEqual(fingerprint(packets, version="errors"), errors)
        self.assertNotEqual(fingerprint(packets, version="capabilities"), capabilities)
        self.assertNotEqual(fingerprint(packets, version="execution"), execution)
        self.assertNotEqual(fingerprint(packets, version="expectations"), expectations)
        self.assertNotEqual(fingerprint(packets, version="ui"), ui)
        self.assertEqual(fingerprint(packets, version="observability"), saved)

    def test_saved_tasks_keep_their_numbers_after_catalog_growth(self):
        run = runpy.run_path(str(ROOT / "tests/repair/experiment.py"))
        cases = run["read_cases"]()
        select = run["historical_cases"]
        saved = select(cases)
        self.assertEqual(len(saved), 170)
        for key in (
            "N09",
            "N10",
            "N11",
            "G46",
            "D49",
            "D50",
            "D51",
            "D52",
            "D53",
            "D54",
            "D55",
            "D56",
            "D57",
            "D58",
            "D59",
            "D60",
            "UI01",
            "UI15",
        ):
            self.assertIn(key, cases)
            self.assertNotIn(key, saved)
            with self.assertRaisesRegex(ValueError, "нет сохранённого ответа"):
                select(cases, key)
        groups = run["packets"](saved)
        for version, folder in (
            ("original", "observed"),
            ("intermediate", "intermediate"),
            ("retest", "retest"),
        ):
            with self.subTest(version=version):
                digest = run["read"](run["HERE"] / folder / "input.txt").strip()
                self.assertEqual(run["fingerprint"](groups, version=version), digest)
        without_first = cases.copy()
        del without_first["I01"]
        with self.assertRaisesRegex(ValueError, "I01"):
            select(without_first)

    def test_pre_edit_choice_sheet_retains_old_tasks_and_ids(self):
        run = runpy.run_path(str(ROOT / "tests/run_rules.py"))
        _, cards = runpy.run_path(str(ROOT / "tools/build.py"))["read_cards"](
            check_code=False
        )
        current = run["read_cases"](ROOT / "tests/rules", cards)
        saved = run["HISTORY"]["historical_cases"](current, version="pre_edit")
        for key in ("F01", "D38", "D40"):
            self.assertNotEqual(saved[key].task, current[key].task)
        for before, after in (
            ("F01", "D51.2"),
            ("D27", "I04.2"),
            ("O04", "OUSTERHOUT10"),
        ):
            self.assertEqual(saved[before].task, current[after].task)
            self.assertEqual(saved[before].key, before)
            self.assertNotIn(after, saved)
        path = ROOT / "tests/answers_pre_edit.json"
        with self.assertRaisesRegex(ValueError, "Изменились"):
            run["read_answers"](path, *run["prepare"](current, cards))

    def test_saved_choices_require_the_skills_of_each_run(self):
        run = runpy.run_path(str(ROOT / "tests/run_rules.py"))
        _, cards = runpy.run_path(str(ROOT / "tools/build.py"))["read_cards"](
            check_code=False
        )
        cases = run["read_cases"](ROOT / "tests/rules", cards)
        trial = runpy.run_path(str(self.repo / "tests/run_rules.py"))
        current = trial["CURRENT_ANSWERS"]
        select = run["HISTORY"]["historical_cases"]
        for name, count, included, excluded in (
            ("answers.json", 170, ("G45",), ("N09", "N10", "G46", "N11", "D49", "D50")),
            ("answers_173.json", 173, ("N09", "N10", "G46"), ("N11", "D49", "D50")),
            ("answers_units.json", 174, ("N11",), ("D49", "D50")),
            ("answers_compatibility.json", 174, ("N11",), ("D49", "D50")),
            ("answers_verbs.json", 174, ("N11",), ("D49", "D50")),
            ("answers_lists.json", 175, ("D49",), ("D50",)),
            ("answers_pola.json", 176, ("D50",), ("D51",)),
            ("answers_owners.json", 176, ("D50",), ("D51",)),
            ("answers_feature.json", 177, ("D51",), ("D52",)),
            ("answers_feedback.json", 178, ("D52",), ("D53",)),
            ("answers_values.json", 179, ("D53",), ("D54",)),
            ("answers_builder.json", 180, ("D54",), ("D55",)),
            ("answers_recovery.json", 181, ("D55",), ("D56",)),
            ("answers_limits.json", 182, ("D56",), ("D57", "D58")),
            ("answers_outbound.json", 184, ("D57", "D58"), ("D59",)),
            ("answers_observability.json", 185, ("D59",), ("UI01", "UI15")),
            ("answers_ui.json", 200, ("UI01", "UI15"), ()),
            ("answers_expectations.json", 200, ("D33", "D40", "UI01", "UI15"), ()),
            ("answers_execution.json", 200, ("D05", "D42", "OG01", "UI15"), ("D60",)),
            ("answers_capabilities.json", 201, ("D30", "D60", "UI15"), ()),
            ("answers_errors.json", 201, ("D30", "D51", "D60", "UI15"), ()),
            ("answers_test_execution.json", 201, ("D11", "D51", "D60", "UI15"), ()),
            ("answers_codegen.json", 201, ("D11", "D51", "D60", "UI15"), ()),
            ("answers_parts.json", 201, ("I03", "D11", "D51", "UI15"), ()),
            ("answers_correctness.json", 201, ("I03", "D04", "D51", "UI15"), ()),
            ("answers_documentation.json", 201, ("D04", "D11", "D51", "UI15"), ()),
            ("answers_boundaries.json", 201, ("I02", "D58", "UI08"), ()),
            ("answers_pre_edit.json", 201, ("D27", "OG01", "F01"), ("D61", "UI16")),
        ):
            with self.subTest(sheet=name):
                path = ROOT / "tests" / name
                version = run["answer_version"](path)
                saved = select(cases, version=version)
                self.assertEqual(len(saved), count)
                self.assertTrue(set(included) <= saved.keys())
                for key in excluded:
                    self.assertIn(key, cases)
                    self.assertNotIn(key, saved)
                    with self.assertRaisesRegex(ValueError, "нет сохранённого ответа"):
                        select(cases, key, version=version)

                # Даже если состав заданий совпал, у каждой редакции свой отпечаток.
                packets, tests = run["prepare"](saved, cards)
                run["read_answers"](path, packets, tests)
                shutil.copyfile(path, current)
                with self.assertRaisesRegex(ValueError, "Изменились"):
                    trial["read_answers"](current, packets, tests)
                alias = self.work / path.name
                alias.symlink_to(path)
                with self.assertRaisesRegex(ValueError, "Изменились"):
                    run["read_answers"](alias, packets, tests)

    def test_choice_answers_cannot_be_reused_in_external_run(self):
        run = runpy.run_path(str(self.repo / "tests/run_rules.py"))
        packets = {"01": "Задание"}
        keys = {"001": "A"}
        folder = self.work / "choice"
        run["export"](folder, packets, keys)
        path = folder / "answers.json"
        sheet = json.loads(path.read_text(encoding="utf-8"))
        sheet["answers"] = keys
        path.write_text(json.dumps(sheet), encoding="utf-8")
        current = run["CURRENT_ANSWERS"]
        shutil.copyfile(path, current)
        self.assertEqual(run["read_answers"](current, packets, keys), keys)
        saved = self.repo / "tests/answers.json"
        sheet["sha256"] = run["fingerprint"](packets, version="original")
        saved.write_text(json.dumps(sheet), encoding="utf-8")
        other = saved.parent / "other.json"
        shutil.copyfile(path, other)
        with self.assertRaisesRegex(ValueError, "inputs"):
            run["read_answers"](other, packets, keys)
        self.change_skill()
        with self.assertRaisesRegex(ValueError, "Изменились"):
            run["read_answers"](current, packets, keys)
        self.assertEqual(run["read_answers"](saved, packets, keys), keys)
        with self.assertRaisesRegex(ValueError, "Изменились"):
            run["read_answers"](path, packets, keys)
        alias = folder / "alias.json"
        alias.symlink_to(saved)
        with self.assertRaisesRegex(ValueError, "Изменились"):
            run["read_answers"](alias, packets, keys)

    def test_repair_answers_cannot_be_reused_in_external_run(self):
        run = runpy.run_path(str(self.repo / "tests/repair/experiment.py"))
        case = run["Case"](
            "I01",
            "Задание\n\n```python\nvalue = 1\n```",
            "Критерий",
            run["HERE"] / "cases/design.md",
        )
        groups = {"01.md": {"001": case}}
        folder = self.work / "repair"
        run["export"](folder, groups)
        for arm in run["ARMS"]:
            run["save"](
                folder / arm / "01.md",
                "## 001\n\nПричина.\n\n```python\nnumber = 1\n```",
            )
        run["blind"](folder, groups)
        panel = run["PRIMARY"]
        run["save"](folder / panel.marks / "01.md", "001 | F | F | x | y\n")
        saved = run["OBSERVED"]
        shutil.copytree(folder, saved)
        (saved / "input.txt").write_text(
            run["fingerprint"](groups, version="original") + "\n", encoding="utf-8"
        )
        sheets = {
            side.packets: {
                name: run["digest"](text)
                for name, text in run["prepare_judging"](
                    saved, groups, side, version="original"
                ).items()
            }
            for side in run["PANELS"]
        }
        (saved / "blind.json").write_text(json.dumps(sheets), encoding="utf-8")
        self.change_skill()
        self.assertEqual(
            run["score"](saved, groups, panel), {"I01": {"base": "F", "style": "F"}}
        )
        with self.assertRaisesRegex(ValueError, "Изменились"):
            run["score"](folder, groups, panel)
        with self.assertRaisesRegex(ValueError, "Изменились"):
            run["blind"](saved, groups)

    def test_saved_screen_packets_include_the_original_examples(self):
        screen = runpy.run_path(str(ROOT / "bench/screen.py"))
        for name in ("initial", "final"):
            with self.subTest(version=name), redirect_stdout(io.StringIO()):
                screen["score"](ROOT / "bench/screen" / name, name == "initial")

    def test_screen_keeps_each_version_separate(self):
        screen = runpy.run_path(str(self.repo / "bench/screen.py"))
        ui = self.history["skill_texts"]()["timmy-ui/SKILL.md"].strip()
        for initial in (False, True):
            name = "initial" if initial else "final"
            saved = self.repo / "bench/screen" / name
            for folder, original in ((saved, True), (self.work / name, False)):
                folder.mkdir()
                for reader, packet, cases in screen["packets"](
                    initial, original=original
                ):
                    self.assertEqual(ui in packet, not original)
                    digest = hashlib.sha256(packet.encode()).hexdigest()
                    votes = "O" * len(cases)
                    (folder / f"{reader}.txt").write_text(
                        f"{digest}\n{votes}\n", encoding="utf-8"
                    )
                with redirect_stdout(io.StringIO()):
                    screen["score"](folder, initial)
        self.change_skill()
        for initial in (False, True):
            name = "initial" if initial else "final"
            with self.subTest(version=name), redirect_stdout(io.StringIO()):
                screen["score"](self.repo / "bench/screen" / name, initial)
                with self.assertRaisesRegex(ValueError, "вход изменился"):
                    screen["score"](self.work / name, initial)
                for _, packet, _ in screen["packets"](initial):
                    self.assertIn("Новая редакция", packet)


if __name__ == "__main__":
    unittest.main()
