"""Проверка условий испытания. Ответы модели оценивает отдельная команда test-rules."""

import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
RUN = runpy.run_path(str(HERE / "run_rules.py"))
BUILD = runpy.run_path(str(HERE.parent / "tools/build.py"))


class RuleCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.cards = BUILD["read_cards"](check_code=False)
        cls.cases = RUN["read_cases"](HERE / "rules", cls.cards)
        cls.packets, cls.tests = RUN["prepare"](cls.cases, cls.cards)

    def test_decisions_cover_rules_and_extra_cases_without_exposing_the_key(self):
        self.assertCountEqual(
            [case.key for case, _ in self.tests.values()],
            self.cards.keys() | {"I04.2", "D11.2", "D51.2"},
        )
        self.assertEqual(len(self.tests), 207)
        questions = "\n".join(self.packets.values())
        self.assertNotIn("**Верное решение**", questions)
        self.assertNotIn("**Почему**", questions)
        for label, (case, expected) in self.tests.items():
            task = questions.split(f"## {label}", 1)[1].split("\n## ", 1)[0]
            self.assertIn(case.task, task)
            self.assertIn(f"\n{expected}. {case.correct}\n", task)
            other = "B" if expected == "A" else "A"
            self.assertIn(f"\n{other}. {case.alternative}\n", task)
            self.assertNotIn(case.reason, task)

    def test_outer_name_filter_does_not_hide_rule_tests(self):
        answers = {label: expected for label, (_, expected) in self.tests.items()}
        with patch.object(unittest.defaultTestLoader, "testNamePatterns", ["*outer*"]):
            suite = RUN["suite"](self.tests, answers)
        self.assertEqual(suite.countTestCases(), len(self.cases))

    def test_wrong_decision_fails_only_the_corresponding_test(self):
        # Подменяем один голос в служебном наборе. Оригинальные ответы не трогаем.
        answers = {label: expected for label, (_, expected) in self.tests.items()}
        label = next(k for k, (case, _) in self.tests.items() if case.key == "G39")
        answers[label] = "A" if answers[label] == "B" else "B"
        runner = unittest.TextTestRunner(stream=io.StringIO())
        for chosen, count in [(None, len(self.cases)), ("G39", 1)]:
            result = runner.run(RUN["suite"](self.tests, answers, chosen))
            self.assertEqual(result.testsRun, count)
            self.assertFalse(result.errors)
            self.assertEqual(len(result.failures), 1)
            self.assertTrue(result.failures[0][0].id().endswith(".test_G39"))
        with self.assertRaisesRegex(ValueError, "Нет теста"):
            RUN["suite"](self.tests, answers, "UNKNOWN")

    def test_second_case_has_its_own_result_and_supports_the_old_name(self):
        answers = {label: expected for label, (_, expected) in self.tests.items()}
        for key in ("I04.2", "D27", "OUSTERHOUT10", "O04"):
            suite = RUN["suite"](self.tests, answers, key)
            self.assertEqual(suite.countTestCases(), 1)
            rule = "I04.2" if key in ("I04.2", "D27") else "OUSTERHOUT10"
            self.assertTrue(next(iter(suite)).id().endswith(".test_" + rule))

    def test_missing_duplicate_and_indistinguishable_cases(self):
        case = "# Test\n\n## G01\n\nPick one\n\n**Верное решение** Left\n\n**Альтернатива** Right\n\n**Почему** A reason\n"
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            path = folder / "sample.md"
            path.write_text(case, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Разные ID"):
                RUN["read_cases"](folder, self.cards)
            path.write_text(
                case.rstrip() + "\n\n## " + case.split("## ")[1], encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "повтор"):
                RUN["read_cases"](folder, self.cards)
            path.write_text(case.replace("Right", "Left"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "совпали"):
                RUN["read_cases"](folder, self.cards)

    def test_external_run_requires_the_original_packets(self):
        with tempfile.TemporaryDirectory() as work:
            out = Path(work) / "trial"
            RUN["export"](out, self.packets, self.tests)
            path = out / "answers.json"
            sheet = json.loads(path.read_text(encoding="utf-8"))
            sheet["answers"] = dict.fromkeys(self.tests, "A")
            path.write_text(json.dumps(sheet), encoding="utf-8")
            packet = out / "inputs/01.md"
            packet.write_text("changed input", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "01.md"):
                RUN["read_answers"](path, self.packets, self.tests)
            packet.unlink()
            with self.assertRaisesRegex(ValueError, "состав"):
                RUN["read_answers"](path, self.packets, self.tests)

    def test_no_score_for_incomplete_or_stale_answers(self):
        with tempfile.TemporaryDirectory() as work:
            out = Path(work) / "trial"
            RUN["export"](out, self.packets, self.tests)
            path = out / "answers.json"
            sheet = json.loads(path.read_text(encoding="utf-8"))
            with self.assertRaisesRegex(ValueError, "ответ"):
                RUN["read_answers"](path, self.packets, self.tests)
            sheet["answers"] = dict.fromkeys(self.tests, "A")
            path.write_text(json.dumps(sheet), encoding="utf-8")
            self.assertEqual(
                RUN["read_answers"](path, self.packets, self.tests), sheet["answers"]
            )
            with self.assertRaisesRegex(ValueError, "Изменились"):
                RUN["read_answers"](path, {"01": "another task"}, self.tests)
            sheet["answers"].pop("001")
            path.write_text(json.dumps(sheet), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "номера"):
                RUN["read_answers"](path, self.packets, self.tests)
            with self.assertRaises(FileExistsError):
                RUN["export"](out, self.packets, self.tests)
            with self.assertRaises(ValueError):
                RUN["export"](HERE / "scratch", self.packets, self.tests)


if __name__ == "__main__":
    unittest.main()
