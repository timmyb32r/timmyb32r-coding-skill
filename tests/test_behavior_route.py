"""Contract checks for the final walkthrough of complicated changes."""
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]


class WalkthroughTest(unittest.TestCase):
    def test_gate_connects_preparation_to_both_review_phases(self):
        for skills in (ROOT / "skills", ROOT / "variants/deepseek/skills"):
            with self.subTest(skills=skills):
                routes = runpy.run_path(str(ROOT / "tools/size.py"))["routes"](skills)
                texts = {name: content for name, content, *_ in routes}
                entry = texts["core"].split("## Index", 1)[0]
                self.assertLess(entry.index("[Quality Gate](references/gate.md)"), entry.index("прогони тесты"))
                protocol = texts["review"]
                self.assertLess(protocol.index("(gate.md)"), protocol.index("[review]"))
                self.assertIn("Quality Gate", protocol.split("## Проверка", 1)[1])
                gate = (skills / "timmy-code-style/references/gate.md").read_text().strip()
                self.assertEqual(texts["gate"], gate)
                self.assertNotIn(gate, texts["core"])
                self.assertNotIn(gate, texts["python"])
                self.assertIn("Обычные проверки", gate)
                self.assertIn("Quality Gate R=", gate)
                self.assertLess(gate.index("`freeze`"), gate.index("`check`"))
                self.assertIn("next=wait", gate)
                self.assertIn("timmy-gate receipt", gate)

    def test_gate_distinguishes_current_tests_transfers_and_project_questions(self):
        for skills in (ROOT / "skills", ROOT / "variants/deepseek/skills"):
            with self.subTest(skills=skills):
                guide = (skills / "timmy-code-style/references/gate.md").read_text(encoding="utf-8")
                self.assertRegex(guide, r"`stage=now`.*`process`.*`project`.*`regression`.*`contract.required_tests`")
                self.assertRegex(guide, r"`proof=project`.*`regression`.*`stage`.*`contract.deferred`")
                self.assertRegex(guide, r"`contract.inspections`.*добав[а-я]+ сам")

    def test_behavior_is_review_material_and_not_a_language(self):
        routes = runpy.run_path(str(ROOT / "tools/size.py"))["routes"]()
        texts = {name: content for name, content, *_ in routes}
        path = ROOT / "skills/timmy-code-style/references/behavior.md"
        walkthrough = path.read_text(encoding="utf-8").strip()
        self.assertIn("(references/behavior.md)", texts["core"])
        self.assertNotIn("behavior", texts)
        for profile in ("core", "go", "python", "cpp", "java", "rust", "ui"):
            with self.subTest(profile=profile):
                self.assertNotIn(walkthrough, texts[profile])
        for route in ("review-go", "review-ui"):
            with self.subTest(route=route):
                self.assertEqual(texts[route].count(walkthrough), 1)

    def test_architecture_guidance_is_in_the_separate_reviewer_route(self):
        routes = runpy.run_path(str(ROOT / "tools/size.py"))["routes"]()
        texts = {name: content for name, content, *_ in routes}
        refs = ROOT / "skills/timmy-code-style/references"
        architecture = (refs / "architecture-review.md").read_text(encoding="utf-8").strip()
        self.assertIn("(architecture-review.md)", texts["review"])
        for profile in ("go", "ui"):
            with self.subTest(profile=profile):
                self.assertNotIn(architecture, texts[profile])
                reviewer = texts[f"review-{profile}"]
                architect = texts[f"architect-{profile}"]
                self.assertNotIn(architecture, reviewer)
                self.assertIn(reviewer, architect)
                self.assertEqual(architect.count(architecture), 1)

    def test_wait_for_writers_before_testing_the_version_sent_for_review(self):
        routes = runpy.run_path(str(ROOT / "tools/size.py"))["routes"]()
        protocol = next(text for name, text, *_ in routes if name == "review")
        self.assertIn("Дождись всех исполнителей", protocol)
        self.assertLess(protocol.index("Дождись всех исполнителей"), protocol.index("Проверь итог"))
        self.assertLess(protocol.index("Проверь итог"), protocol.index("[review]"))

    def test_both_roles_and_review_phases_are_discoverable(self):
        routes = runpy.run_path(str(ROOT / "tools/size.py"))["routes"]()
        texts = {name: content for name, content, *_ in routes}
        for role in ("timmy_reviewer", "timmy_architect"):
            for route in ("core", "review"):
                with self.subTest(role=role, route=route):
                    self.assertIn(role, texts[route])
        protocol = texts["review"]
        first = protocol.index("[review]")
        final = protocol.index("[final-review]")
        self.assertIn("упростить", protocol[first:final])
        self.assertIn("двух финальных PASS", protocol[final:])

    def test_delivery_checks_are_visible_without_loading_rule_details(self):
        main = ROOT / "skills/timmy-code-style/SKILL.md"
        preamble, _, _ = main.read_text(encoding="utf-8").partition("## Index")
        checks = {
            "D21": "Выведи эталон независимо",
            "D19": "Сверь импорты, имена, сигнатуры и возвраты",
            "D33": "Допустимы разные ответы? Проверь свойства",
            "D53": "Сохрани значимые различия при нормализации",
            "I06": "Как следующий шаг влияет на предыдущий результат",
            "D20": "тест достиг нужной ветки или фазы",
            "D51": "До рефакторинга зафиксируй тестом поведение исходника",
            "D90": "Обработай частные ошибки до общих",
        }
        for rule, instruction in checks.items():
            with self.subTest(rule=rule):
                self.assertIn(instruction, preamble)


    def test_quality_guide_loads_only_after_selecting_the_behavior_route(self):
        routes = runpy.run_path(str(ROOT / "tools/size.py"))["routes"]()
        texts = {name: content for name, content, *_ in routes}
        refs = ROOT / "skills/timmy-code-style/references"
        quality = (refs / "quality.md").read_text(encoding="utf-8").strip()

        self.assertIn("прогони тесты", texts["core"])
        self.assertIn("опровергающие гарантию", texts["review"])
        self.assertIn("(quality.md)", (refs / "behavior.md").read_text(encoding="utf-8"))
        self.assertNotIn(quality, texts["core"])
        self.assertNotIn(quality, texts["review-go"])

    def test_paired_checks_keep_the_independent_expectation_and_contract_limits(self):
        for root in (ROOT / "skills", ROOT / "variants/deepseek/skills"):
            with self.subTest(root=root):
                guide = (root / "timmy-code-style/references/quality.md").read_text(encoding="utf-8")
                section = guide.split("### Сравни два вызова", 1)[1].split("\n## ", 1)[0]
                for condition in ("Сначала проверь конкретный ответ", "ровно на 700 ₽",
                                  "Если порядок позиций не влияет", "на независимых копиях данных",
                                  "Номера заказов могут отличаться", "упало до расчёта"):
                    self.assertIn(condition, section)
