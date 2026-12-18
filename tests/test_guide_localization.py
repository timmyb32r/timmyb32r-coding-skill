"""Check the default English guide without executing browser JavaScript."""

import json
import re
import runpy
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = runpy.run_path(str(ROOT / "tools/build.py"))
READER = BUILD["READER"]


class LocalizedMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.article_ids = []
        self.anchor_ids = []
        self.links = []
        self.prose = []
        self.ignore_depth = 0

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        fragment = attributes.get("id")
        if fragment:
            self.anchor_ids.append(fragment)
        if tag == "article":
            self.article_ids.append(fragment)
        if tag == "a" and attributes.get("href", "").startswith("#"):
            self.links.append(attributes["href"][1:])
        # Test prompts are kept in the source language in both views.
        if tag in ("option", "details"):
            self.ignore_depth += 1

    def handle_data(self, data):
        if self.ignore_depth == 0:
            self.prose.append(data)

    def handle_endtag(self, tag):
        if tag in ("option", "details"):
            self.ignore_depth -= 1


class GuideLocalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        topics, cls.cards, _, notes = BUILD["from_source"](ROOT, check_code=False)
        cls.html = BUILD["render_guide"](topics, cls.cards, notes=notes)

    def test_two_languages_have_stable_local_links(self):
        body = self.html.partition('<body id="top">')[2]
        # The shared toolbar contains both endonyms outside the localized views.
        body = body.split('<div class="wrapper"', 1)[1]
        english, marker, alternate = body.partition(
            '<template id="alternate-language">'
        )
        self.assertTrue(marker)
        russian = alternate.partition("</template>")[0]
        self.assertIn('<html lang="en">', self.html)
        self.assertIn("<h1>How I write code</h1>", english)
        self.assertIn("<h1>Как я пишу код</h1>", russian)
        self.assertIn("at or below seven concepts", english)
        self.assertIn("Notify the editor after printing", english)
        self.assertIn("# The broker replays unconfirmed batches.", english)
        self.assertIn("# Брокер повторит неподтверждённые пачки.", russian)
        self.assertIn("После печати последней копии", russian)
        self.assertIn('href="#d64"', english)
        self.assertIn('href="#d62"', russian)
        for markup, language in ((english, "en"), (russian, "ru")):
            with self.subTest(language=language):
                document = LocalizedMarkup()
                document.feed(markup)
                document.close()
                self.assertEqual(
                    document.article_ids, [key.lower() for key in self.cards]
                )
                self.assertEqual(
                    len(document.anchor_ids), len(set(document.anchor_ids))
                )
                self.assertFalse(
                    set(document.links) - set(document.anchor_ids) - {"top"}
                )
                cyrillic = re.search(r"[А-Яа-яЁё]", "".join(document.prose))
                self.assertEqual(cyrillic is not None, language == "ru")

    def test_repository_link_is_in_shared_toolbar(self):
        toolbar = self.html.split('<div class="toolbar" hidden>', 1)[1].split(
            '<div class="wrapper"', 1
        )[0]
        self.assertIn(
            '<a class="brand" href="https://github.com/timmyb32r/timmyb32r-coding-skill">GitHub</a>',
            toolbar,
        )

    def test_changed_source_requires_translation_review(self):
        translations = json.loads((ROOT / "tools/guide.en.json").read_text())
        rule = translations["I01.A"]
        self.assertEqual(
            READER["translated"]("I01.A", rule["source"], translations), rule["en"]
        )
        with self.assertRaisesRegex(ValueError, "I01.A"):
            READER["translated"]("I01.A", rule["source"] + " Правка.", translations)
        with self.assertRaisesRegex(ValueError, "русский текст"):
            READER["translated"](
                "I01.A", rule["source"], {"I01.A": {**rule, "en": "Untranslated текст"}}
            )

    def test_generated_guide_is_in_sync(self):
        self.assertEqual((ROOT / "guide.html").read_bytes(), self.html.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
