"""Public task coverage and escaping in the standalone guide."""

import runpy
import unittest
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "tools/build.py"))


class GuideCasesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        topics, cls.cards, _, notes = BUILD["from_source"](ROOT, check_code=False)
        cls.html = BUILD["render_guide"](topics, cls.cards, notes=notes)

    def test_one_shared_set_of_tasks_per_rule(self):
        for key in self.cards:
            article = self.html.split(f'<article id="{key.lower()}">', 1)[1].split("</article>", 1)[0]
            with self.subTest(key=key):
                self.assertEqual(article.count('<details class="cases">'), 1)
                self.assertEqual(article.count('data-suite="synthetic"'), 4)
                self.assertEqual(article.count('data-suite="history"'), 4)
        for suite, count in (("choice", 207), ("repair", 207)):
            self.assertEqual(self.html.count(f'data-suite="{suite}"'), count)

    def test_additional_regressions_are_bilingual_and_linked_to_i01(self):
        article = self.html.split('<article id="i01">', 1)[1].split("</article>", 1)[0]
        tasks = article.split('data-suite="regressions"')[1:]
        self.assertEqual(len(tasks), 4)
        for task in tasks:
            self.assertIn('<span lang="en">', task)
            self.assertIn('<span lang="ru">', task)

    def test_architecture_simplification_regressions_are_in_guide(self):
        article = self.html.split('<article id="d08">', 1)[1].split("</article>", 1)[0]
        self.assertEqual(article.count('data-suite="regressions"'), 3)

    def test_subsections_and_duplicate_titles_keep_their_own_tasks(self):
        for rule in ("i04", "d11", "d51"):
            article = self.html.split(f'<article id="{rule}">', 1)[1].split("</article>", 1)[0]
            self.assertEqual(article.count('data-suite="repair"'), 2)
            self.assertEqual(article.count('data-suite="choice"'), 2)
            self.assertIn(rule.upper() + ".2", article)

    def test_task_code_is_inert_and_preserves_indentation(self):
        renderer = runpy.run_path(str(ROOT / "tools/guide_cases.py"))
        code = 'if x < amount:\n    print("</code></pre><script>1</script>")'
        markup = renderer["render_case"]("synthetic", "A test\n" + code, "x < amount")
        self.assertIn(f"<pre><code>{escape(code)}</code></pre>", markup)
        self.assertIn("x &lt; amount", markup)
        self.assertNotIn("<script>", markup)

    def test_every_practice_case_has_both_prompts_and_criteria(self):
        for suite in ("history", "synthetic"):
            tasks = self.html.split(f'data-suite="{suite}"')[1:]
            self.assertEqual(len(tasks), 4 * len(self.cards))
            for task in tasks:
                prompt = task.split('<span class="prompt">', 1)[1].split('</summary>', 1)[0]
                criterion = task.split('<p>', 1)[1].split('</p>', 1)[0]
                for text in (prompt, criterion):
                    self.assertIn('<span lang="en">', text)
                    self.assertRegex(text, r'<span lang="ru">.*[а-яА-ЯёЁ]')

    def test_translation_tracks_input_and_criterion(self):
        renderer = runpy.run_path(str(ROOT / "tools/guide_cases.py"))
        task = {"input": "A test\n# Close file", "expect": "Close it"}
        entry = {
            "source_sha256": renderer["source_digest"](task),
            "prompt": "Задание",
            "expect": "Закрой файл",
            "notes": {"Close file": "Закрыть файл"},
        }
        localize = renderer["translate_case"]
        for field in ("input", "expect"):
            with self.assertRaisesRegex(ValueError, "example"):
                localize("example", {**task, field: "Changed"}, {"example": entry})
        for invalid in ({}, {"prompt": "English"}, {"expect": ""}, {"notes": {"absent": "нет"}}):
            with self.assertRaisesRegex(ValueError, "example"):
                localize("example", task, {"example": {**entry, **invalid} if invalid else {}})

    def test_translated_text_is_inert(self):
        renderer = runpy.run_path(str(ROOT / "tools/guide_cases.py"))
        injection = 'Пример <script>1</script>'
        markup = renderer["render_case"](
            "history", "A test\n# Example", "Check",
            translation={"prompt": injection, "expect": injection, "notes": {"Example": injection}},
        )
        self.assertNotIn("<script>", markup)
        self.assertEqual(markup.count(escape(injection)), 3)
