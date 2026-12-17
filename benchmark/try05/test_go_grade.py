"""Integration checks with EXERCISM_GO_PRACTICE pointing at exercises/practice."""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try01"))
from go_grade import grade


@unittest.skipUnless(os.getenv("EXERCISM_GO_PRACTICE"), "requires Exercism and sandbox")
class GoGradingTests(unittest.TestCase):
    def setUp(self):
        self.practice = Path(os.environ["EXERCISM_GO_PRACTICE"])

    def test_reference_passes_each_case_even_with_invalid_self_tests(self):
        counts = {
            "bowling": 31,
            "tree-building": 16,
            "circular-buffer": 14,
            "tournament": 17,
        }
        for name, count in counts.items():
            with self.subTest(name=name):
                exercise = self.practice / name
                answer = {
                    "implementation": (exercise / ".meta/example.go").read_text(),
                    "tests": "invalid",
                }
                result = grade(exercise, answer)
                self.assertTrue(result["compiled"])
                self.assertFalse(result["selftest"])
                self.assertEqual(len(result["first"]), count)
                self.assertTrue(all(result["first"].values()))

    def test_partial_and_invalid_implementations_share_denominator(self):
        exercise = self.practice / "tournament"
        answer = {
            "implementation": """package tournament
import "io"
func Tally(r io.Reader, w io.Writer) error { return io.EOF }
""",
            "tests": """package tournament
import "testing"
func TestTallyError(t *testing.T) {
    if Tally(nil, nil) == nil { t.Fatal("expected error") }
}
""",
        }
        result = grade(exercise, answer)
        self.assertTrue(result["compiled"])
        self.assertTrue(result["selftest"])
        self.assertEqual(sum(result["first"].values()), 4)
        for name, passed in result["first"].items():
            self.assertEqual(passed, name.startswith("TestTallyError/"))

        invalid = grade(exercise, dict(answer, implementation="invalid"))
        self.assertFalse(invalid["compiled"])
        self.assertFalse(invalid["selftest"])
        self.assertEqual(invalid["first"], dict.fromkeys(result["first"], False))
