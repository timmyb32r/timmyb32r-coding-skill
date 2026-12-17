import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from checkpoint_report import outcomes

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "try01"))
import experiment


class CheckpointReportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.xml = Path(directory.name) / "report.xml"
        self.checkpoints = {
            "test_checkpoint_1.py": {"test_core[example]"},
            "test_checkpoint_2.py": {"test_core[example]"},
        }

    @staticmethod
    def _case_xml(checkpoint, inner="", *, name="test_core[example]"):
        return f'<testcase file="test_checkpoint_{checkpoint}.py" name="{name}">{inner}</testcase>'

    def write(self, *cases):
        self.xml.write_text("<testsuites><testsuite>" + "".join(cases) + "</testsuite></testsuites>")

    def test_case_identity_preserves_success_in_one_checkpoint_and_failure_in_another(self):
        self.write(self._case_xml(1), self._case_xml(2, "<failure/>"))
        self.assertEqual(outcomes(self.xml, self.checkpoints), {
            ("test_checkpoint_1.py", "test_core[example]"): True,
            ("test_checkpoint_2.py", "test_core[example]"): False,
        })

    def test_same_basename_in_distinct_directories_is_qualified(self):
        checkpoints = {
            "stage1/scenarios.py": {"example"},
            "stage2/scenarios.py": {"example"},
        }
        absolute = self.xml.parent / "stage2/scenarios.py"
        self.write(
            '<testcase file="./stage1/scenarios.py" name="example"/>',
            f'<testcase file="{absolute}" name="example"><failure/></testcase>',
        )
        self.assertEqual(outcomes(self.xml, checkpoints), {
            ("stage1/scenarios.py", "example"): True,
            ("stage2/scenarios.py", "example"): False,
        })
        self.write('<testcase file="scenarios.py" name="example"/>')
        with self.assertRaisesRegex(ValueError, "Unknown checkpoint file"):
            outcomes(self.xml, checkpoints)

    def test_foreign_relative_path_does_not_match_an_expected_suffix(self):
        self.write('<testcase file="legacy/stage1/scenarios.py" name="example"/>')
        with self.assertRaisesRegex(ValueError, "Unknown checkpoint file"):
            outcomes(self.xml, {"stage1/scenarios.py": {"example"}})

    def test_legacy_absolute_path_requires_an_unambiguous_suffix(self):
        old_checkout = self.xml.parent / "stage1/scenarios.py"
        self.write(f'<testcase file="{old_checkout}" name="example"/>')
        with self.assertRaisesRegex(ValueError, "Ambiguous checkpoint file"):
            outcomes(self.xml, {
                "scenarios.py": {"example"},
                "stage1/scenarios.py": {"example"},
            })

    def test_duplicate_missing_and_foreign_cases_do_not_shrink_the_denominator(self):
        for cases in ([], [self._case_xml(1)], [self._case_xml(1)] * 2, [
            self._case_xml(1), self._case_xml(2, name="test_core[foreign]")
        ]):
            with self.subTest(cases=cases):
                self.write(*cases)
                with self.assertRaises(ValueError):
                    outcomes(self.xml, self.checkpoints)

    def test_skipped_and_errored_cases_are_incomplete_runs(self):
        for status in ("skipped", "error"):
            with self.subTest(status=status):
                self.write(self._case_xml(1), self._case_xml(2, f"<{status}/>"))
                with self.assertRaisesRegex(ValueError, "did not run"):
                    outcomes(self.xml, self.checkpoints)

    def test_initial_prompt_does_not_read_or_expose_followup(self):
        def spec(cache, task, phase=1):
            self.assertEqual(phase, 1)
            return "Implement the first checkpoint"

        with (
            patch.object(experiment, "requirement", side_effect=spec),
            patch.object(experiment.sources, "bundle", return_value="style"),
        ):
            prompt = experiment.code_prompt(None, "A", "timmy")
        self.assertIn("Implement the first checkpoint", prompt)
        self.assertNotIn("<addition>", prompt)
        self.assertNotIn("<existing>", prompt)

    def test_followup_gets_previous_solution_and_new_public_requirements(self):
        def requirements(cache, task, phase=1):
            return {1: "first step", 2: "add pagination"}[phase]

        with patch.object(experiment, "requirement", side_effect=requirements) as spec:
            previous = {"implementation": "previous code", "tests": "old tests"}
            prompt = experiment.code_prompt(None, "A", "timmy", previous)
            self.assertEqual([call.args[2:] for call in spec.call_args_list], [(), (2,)])
        self.assertIn("<addition>add pagination</addition>", prompt)
        self.assertIn("previous code", prompt)
        self.assertIn("old tests", prompt)


if __name__ == "__main__":
    unittest.main()
