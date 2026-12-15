"""Contract checks for the final walkthrough of complicated changes."""
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]


class WalkthroughTest(unittest.TestCase):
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
