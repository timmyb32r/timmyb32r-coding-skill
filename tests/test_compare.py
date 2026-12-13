"""Регрессии по ID и целостность повторного сравнения на двух вымышленных ответах."""

import runpy
import tempfile
import unittest
from pathlib import Path

COMPARE = runpy.run_path(str(Path(__file__).parent / "repair/compare.py"))
RUN = COMPARE["RUN"]


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        self.observed = root / "observed"
        self.retest = root / "retest"
        cases = RUN["read_cases"]()
        self.groups = {"01.md": {"001": cases["I01"], "002": cases["I02"]}}
        self.trial(self.observed, (0, 1), ("MP", "PF"))
        self.trial(self.retest, (1, 2), ("FP", "MF"))
        # Повторный опыт публикуется без дубликата старого ответа.
        (self.retest / "base/01.md").unlink()

    def trial(self, folder, versions, marks):
        RUN["export"](folder, self.groups)
        for arm, version in zip(RUN["ARMS"], versions, strict=True):
            text = "\n\n".join(
                f"## {number}\n\nПояснение.\n\n```python\nvalue = {version}\n```"
                for number in self.groups["01.md"]
            )
            RUN["save"](folder / arm / "01.md", text)
        RUN["blind"](folder, self.groups)
        for panel in RUN["PANELS"]:
            verdicts = []
            for number, pair in zip(self.groups["01.md"], marks, strict=True):
                grades = dict(zip(RUN["ARMS"], pair, strict=True))
                first, second = panel.order(number)
                verdicts.append(
                    f"{number} | {grades[first]} | {grades[second]} | X | Y"
                )
            RUN["save"](folder / panel.marks / "01.md", "\n".join(verdicts))

    def compare(self):
        with tempfile.TemporaryDirectory() as work:
            return COMPARE["compare"](
                Path(work), self.groups, self.observed, self.retest
            )

    def test_equal_totals_can_hide_a_regression_and_a_fix(self):
        primary, audit = self.compare()
        self.assertEqual(primary, audit)
        self.assertEqual(primary["I01"], COMPARE["Grades"]("P", "F", "P"))
        self.assertEqual(primary["I02"], COMPARE["Grades"]("F", "M", "F"))
        self.assertEqual(COMPARE["changes"](primary, "original"), {})
        self.assertEqual(
            COMPARE["changes"](primary, "previous"),
            {"F → P": ["I01"], "M → F": ["I02"]},
        )
        report = COMPARE["table"](self.groups, primary, audit)
        self.assertIn("[I01](cases/design.md#i01)", report)
        self.assertIn("[F / F](observed/style/01.md#001)", report)
        self.assertIn("[P / P](retest/style/01.md#001)", report)

    def test_regression_check_includes_both_panels_and_targeted_cases(self):
        check = COMPARE["check_regressions"]
        grades = COMPARE["Grades"]
        passes = {"N05": grades("F", "P", "F"), "D01": grades("P", "M", "P")}
        check(passes, passes)
        with self.assertRaisesRegex(ValueError, "D01, D02, N05"):
            check(
                passes,
                {
                    "D01": grades("P", "M", "M"),
                    "D02": grades("P", "F", "P"),
                    "N05": grades("P", "P", "P"),
                },
            )

    def test_reject_changed_inputs_or_answers_in_either_snapshot(self):
        for folder in (self.observed, self.retest):
            for file in ("input.txt", "blind.json", "style/01.md"):
                with self.subTest(snapshot=folder.name, file=file):
                    path = folder / file
                    source = RUN["read"](path)
                    broken = (
                        source.replace("value =", "other =")
                        if file.endswith(".md")
                        else "{}"
                    )
                    path.write_text(broken, encoding="utf-8")
                    try:
                        with self.assertRaises(ValueError):
                            self.compare()
                    finally:
                        path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
