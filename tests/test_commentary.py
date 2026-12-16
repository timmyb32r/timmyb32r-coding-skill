"""Публичные комментарии, составные правила и прежние ссылки."""

import re
import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "tools/build.py"))
READER = BUILD["READER"]


class CommentaryTest(unittest.TestCase):
    def test_values_link_to_rules_before_the_first_chapter(self):
        topics, cards, _, notes = BUILD["from_source"](ROOT, check_code=False)
        html = BUILD["render_guide"](topics, cards, notes=notes)
        headers = re.findall(r"<main>\s*<header>(.*?)</header>", html, re.S)
        self.assertEqual(len(headers), 2)
        targets_by_language = []
        for header in headers:
            self.assertIn('id="values"', header)
            values = header.split('<div id="values">', 1)[1].split("</div>", 1)[0]
            intro, items = values.split("<ul>", 1)
            self.assertIn('href="#i08"', intro)
            targets = re.findall(r'<li><a href="#([^"]+)"', items)
            self.assertEqual(len(targets), items.count("<li>"))
            self.assertIn("d01", targets)
            self.assertTrue({"i08", "d62", "d64"}.isdisjoint(targets))
            targets_by_language.append(targets)
            for target in targets + ["i08", "d62", "d64"]:
                with self.subTest(target=target):
                    self.assertIn(target.upper(), cards)
                    self.assertIn(f'<article id="{target}">', html)
        self.assertEqual(targets_by_language[0], targets_by_language[1])

    def test_comment_markdown_and_untrusted_input(self):
        text = (
            "# Заголовок\n\n**Важно** прочесть `a_b`.\n\n"
            "- *Раз*\n- Два <script>\n\n1. Три\n2. Четыре\n\n"
            "```go\nif x < y {\n\treturn\n}\n```"
        )
        markup = READER["render_comment"](text)
        for fragment in (
            "<h5>Заголовок</h5>",
            "<strong>Важно</strong>",
            "<code>a_b</code>",
            "<ul><li><em>Раз</em></li>",
            "<ol><li>Три</li>",
            "&lt;script&gt;",
            "<pre><code>if x &lt; y {\n\treturn\n}</code></pre>",
        ):
            self.assertIn(fragment, markup)
        self.assertNotIn("<script>", markup)
        self.assertIn("<code>**x**</code>", READER["render_comment"]("`**x**`"))

    def test_unfinished_comment_does_not_publish(self):
        for text in ("`x", "**не дописано", "```go\nx", "… TODO", "```go\n```"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                READER["render_comment"](text)

    def test_shared_preface_and_legacy_ids(self):
        topics, cards, pages, notes = BUILD["from_source"](ROOT, check_code=False)
        html = BUILD["render_guide"](topics, cards, notes=notes)
        for key in ["D11", "I04"]:
            card = cards[key]
            self.assertEqual(len(card.examples), 2)
            self.assertTrue(card.intro)
            self.assertIn(card.intro, pages[card.page])
            self.assertIn(READER["inline"](card.intro), html)
        self.assertIn("DRY", cards["D11"].intro)
        self.assertIn('id="b02" data-alias="ousterhout02"', html)
        self.assertIn('id="d27" data-alias="i04.2"', html)
        self.assertIn("OUSTERHOUT43", cards)
        for key in ("D61", "D62", "D63", "UI16"):
            self.assertIn(key, cards)

    def test_old_bookmarks_survive_renames_and_moves(self):
        topics, cards, pages, notes = BUILD["from_source"](ROOT, check_code=False)
        html = BUILD["render_guide"](topics, cards, notes=notes)
        aliases = BUILD["RULEBOOK"]["aliases"](ROOT, cards)
        for old, new in aliases.items():
            card = cards[new.partition(".")[0]]
            self.assertIn(f'id="{old.lower()}" data-alias="{new.lower()}"', html)
            if old == "D27":
                old_page = next(page for page in pages if page.stem == "d27")
                self.assertIn('<a name="d27"></a>', pages[old_page])
                self.assertIn(f"({card.page.name}#i04)", pages[old_page])
            else:
                self.assertIn(f'<a name="{old.lower()}"></a>', pages[card.page])
        for topic in topics:
            if "page" in topic:
                self.assertIn(f'id="group-{topic["page"]}"', html)

    def test_ui_retries_respect_unknown_status(self):
        _, cards, _, _ = BUILD["from_source"](ROOT, check_code=False)
        rule = cards["UI01"].examples[0].rule
        self.assertIn("неизвест", rule)
        self.assertIn("статус", rule)
        self.assertIn("ключ", rule)
