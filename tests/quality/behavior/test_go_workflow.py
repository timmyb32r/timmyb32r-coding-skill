"""Reproduce the build and test diagnostics on authored Go fixtures."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from textwrap import dedent
import unittest


GO = shutil.which("go")
TOTAL = dedent("""\
    package cart

    func Total(prices []int, discount int) int {
        total := 0
        for _, price := range prices {
            total += price
        }
        if total < discount {
            return 0
        }
        return total - discount
    }
""")
OWN_TEST = dedent("""\
    package cart

    import "testing"

    func TestTotal(t *testing.T) {
        if result := Total([]int{4, 5}, 3); result != 6 {
            t.Fatalf("Total = %d, want 6", result)
        }
    }
""")
CONTRACT_TEST = dedent("""\
    package cart

    import "testing"

    func TestDiscountClampsToZero(t *testing.T) {
        if result := Total([]int{2}, 3); result != 0 {
            t.Fatalf("Total = %d, want zero", result)
        }
    }
""")
TEST_WITH_SYNC = dedent("""\
    package cart

    import (
        "sync"
        "testing"
    )

    func TestTotal(t *testing.T) {
        var once sync.Once
        var result int
        once.Do(func() { result = Total([]int{4, 5}, 3) })
        if result != 6 {
            t.Fatalf("Total = %d, want 6", result)
        }
    }
""")


LETTER_FREQUENCY = dedent("""\
    package cart

    import "unicode"

    func LetterFrequency(text string) map[rune]int {
        counts := make(map[rune]int)
        for _, letter := range text {
            if unicode.IsLetter(letter) {
                counts[unicode.ToLower(letter)]++
            }
        }
        return counts
    }
""")
FREQUENCY_TEST = dedent("""\
    package cart

    import (
        "reflect"
        "testing"
    )

    func TestLetterFrequency(t *testing.T) {
        expected := map[rune]int{'é': 2, 'σ': 2, 'ß': 1}
        if actual := LetterFrequency("Éé Σσ 1-ß"); !reflect.DeepEqual(actual, expected) {
            t.Fatalf("LetterFrequency = %v, want %v", actual, expected)
        }
    }
""")


@unittest.skipUnless(GO, "Go is needed to compile the authored Go fixtures")
class GoWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.environment = os.environ | {
            "CGO_ENABLED": "0",
            "GOCACHE": str(directory / "build"),
            "GOMODCACHE": str(directory / "modules"),
            "GOENV": "off",
            "GOFLAGS": "",
            "GOPROXY": "off",
            "GOSUMDB": "off",
            "GOTOOLCHAIN": "local",
            "GOWORK": "off",
        }

    def run_go(self, *args, implementation=TOTAL, suite=None):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "go.mod").write_text("module cart\n\ngo 1.18\n")
            (workspace / "cart.go").write_text(implementation, encoding="utf-8")
            if suite is not None:
                (workspace / "cart_test.go").write_text(suite, encoding="utf-8")
            return subprocess.run(
                [GO, *args],
                cwd=workspace,
                env=self.environment,
                capture_output=True,
                text=True,
                timeout=60,
            )

    def assert_detected(self, result, diagnostic):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(diagnostic, result.stdout + result.stderr)

    def assert_passed(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_build_rejects_unused_production_import(self):
        for package in ("strings", "fmt"):
            with self.subTest(package=package):
                invalid = TOTAL.replace("package cart", f'package cart\n\nimport "{package}"')
                self.assert_detected(
                    self.run_go("build", ".", implementation=invalid),
                    "imported and not used",
                )
        self.assert_passed(self.run_go("build", "."))

    def test_own_test_file_can_break_an_otherwise_valid_build(self):
        self.assert_passed(self.run_go("build", "."))
        for invalid, diagnostic in (
            (
                OWN_TEST.replace('import "testing"', 'import ("testing"\n"strings")'),
                "imported and not used",
            ),
            (TEST_WITH_SYNC.replace('    "sync"\n', ""), "undefined: sync"),
            (OWN_TEST.rstrip()[:-1], "expected '}'"),
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assert_detected(self.run_go("test", "-run", "^$", suite=invalid), diagnostic)
        self.assert_passed(self.run_go("test", "-count=1", "-timeout=3s", suite=TEST_WITH_SYNC))

    def test_own_test_reports_a_wrong_expected_value_after_it_compiles(self):
        invalid = OWN_TEST.replace("!= 6", "!= 7").replace("want 6", "want 7")
        self.assert_passed(self.run_go("test", "-run", "^$", suite=invalid))
        self.assert_detected(
            self.run_go("test", "-count=1", "-timeout=3s", suite=invalid),
            "Total = 6, want 7",
        )
        self.assert_passed(self.run_go("test", "-count=1", "-timeout=3s", suite=OWN_TEST))

    def test_contract_example_exposes_a_defect_that_own_test_misses(self):
        invalid = TOTAL.replace("    if total < discount {\n        return 0\n    }\n", "")
        self.assert_passed(
            self.run_go("test", "-count=1", "-timeout=3s", implementation=invalid, suite=OWN_TEST),
        )
        self.assert_detected(
            self.run_go(
                "test", "-count=1", "-timeout=3s", implementation=invalid, suite=CONTRACT_TEST
            ),
            "Total = -1, want zero",
        )
        self.assert_passed(self.run_go("test", "-count=1", "-timeout=3s", suite=CONTRACT_TEST))

    def test_letter_frequency_normalizes_case_and_excludes_nonletters(self):
        invalid = (
            LETTER_FREQUENCY.replace('import "unicode"\n\n', "")
            .replace(
                "        if unicode.IsLetter(letter) {\n"
                "            counts[unicode.ToLower(letter)]++\n"
                "        }",
                "        counts[letter]++",
            )
        )
        self.assert_detected(
            self.run_go(
                "test", "-count=1", "-timeout=3s", implementation=invalid, suite=FREQUENCY_TEST
            ),
            "LetterFrequency = ",
        )
        self.assert_passed(
            self.run_go(
                "test", "-count=1", "-timeout=3s",
                implementation=LETTER_FREQUENCY,
                suite=FREQUENCY_TEST,
            ),
        )
