"""Run integration checks with TRY01_TEST_GO=1 and a prepared GOMODCACHE."""

import os
import re
import tempfile
import unittest
from pathlib import Path

import fx


class FixtureTests(unittest.TestCase):
    def test_public_contract_matches_prompt(self):
        prompt = fx.prompt()
        self.assertIn((fx.FIXTURE / "contract.go").read_text(), prompt)
        module = (fx.FIXTURE / "go.mod").read_text()
        version = re.search(r"require go.uber.org/fx (v[\d.]+)", module).group(1)
        self.assertIn(f"go.uber.org/fx {version}", prompt)

    def test_every_behavior_is_scored(self):
        source = (fx.FIXTURE / "behavior_test.go").read_text()
        names = re.findall(r"^func Test(\w+)\(", source, re.MULTILINE)
        self.assertCountEqual([name.lower() for name in names], fx.GROUPS)


@unittest.skipUnless(
    os.environ.get("TRY01_TEST_GO") == "1", "requires isolated Go execution"
)
class GradingTests(unittest.TestCase):
    def test_implementation_and_own_suite_are_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            solution = Path(directory)
            (solution / "implementation.go").write_text(
                'package jobs\nimport "go.uber.org/fx"\nfunc Module() fx.Option { return fx.Options() }'
            )
            (solution / "implementation_test.go").write_text(
                'package jobs\nimport "testing"\nfunc TestOption(t *testing.T) { if Module()==nil {t.Fail()} }'
            )
            results = fx.grade(solution)
            self.assertTrue(results["compiled"])
            self.assertTrue(results["selftest"])
            self.assertFalse(any(results[name] for name in fx.GROUPS))

    def test_missing_implementation_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            results = fx.grade(Path(directory))
            self.assertEqual(set(results), {"compiled", "selftest", *fx.GROUPS})
            self.assertFalse(any(results.values()))


if __name__ == "__main__":
    unittest.main()
