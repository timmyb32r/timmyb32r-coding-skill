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
                self.assertGreaterEqual(article.count('data-suite="history"'), 1)
        for suite, count in (("choice", 207), ("repair", 207), ("history", 404), ("synthetic", 884)):
            self.assertEqual(self.html.count(f'data-suite="{suite}"'), count)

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
