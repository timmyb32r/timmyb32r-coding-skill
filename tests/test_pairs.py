"""Проверки экспорта и ручной разметки пар."""

import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bench/pairs.py"
TOOL = runpy.run_path(str(SCRIPT))


class PairTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.out = Path(work.name) / "run"

    def export(self, *args):
        command = [sys.executable, "-I", "-B", SCRIPT, "export", self.out]
        subprocess.run([*command, "--seed", "13", *args], check=True)
        return json.loads((self.out / "key.json").read_bytes())

    def test_all_inputs_are_separate_and_unlabelled(self):
        key = self.export()
        _, cards = runpy.run_path(str(ROOT / "tools/build.py"))["read_cards"](
            check_code=False
        )
        examples = {
            example.key: example for card in cards.values() for example in card.examples
        }
        self.assertEqual(key["ids"], list(cards))
        cases = key["cases"]
        paths = list((self.out / "inputs").iterdir())
        self.assertEqual(len(paths), 2 * len(examples))
        seen = []
        for path in paths:
            case = cases[path.stem]
            example = examples[case["id"]]
            seen.append((example.key, case["side"]))
            self.assertEqual(case["rule"], example.rule)
            self.assertEqual(case["reference"], example.after)
            self.assertEqual(
                json.loads(path.read_bytes()),
                {
                    "task": TOOL["TASK"],
                    "language": example.language,
                    "example": getattr(example, case["side"]),
                },
            )
        self.assertCountEqual(
            seen, [(k, s) for k in examples for s in ("before", "after")]
        )
        self.assertEqual(cases, TOOL["prepare"](13, None)[1]["cases"])
        self.assertNotEqual(cases, TOOL["prepare"](14, None)[1]["cases"])

    def test_select_one_rule_and_score_both_pairs(self):
        key = self.export("--ids", "D11")
        self.assertEqual(key["ids"], ["D11"])
        marks = {
            ("D11.1", "before"): "fixed",
            ("D11.1", "after"): "leave",
            ("D11.2", "before"): "miss",
            ("D11.2", "after"): "alarm",
        }
        sides = {
            label: (case["id"], case["side"]) for label, case in key["cases"].items()
        }
        self.assertCountEqual(sides.values(), marks.keys())
        sheet = {label: marks[side] for label, side in sides.items()}
        (self.out / "marks.json").write_text(json.dumps(sheet), encoding="utf-8")
        self.assertEqual(
            TOOL["score"](self.out),
            "Обнаружено 1/2, подтверждено исправлений 1/2, ложных срабатываний 1/2",
        )

    def test_part_ids_export_only_the_corresponding_pairs(self):
        key = self.export("--ids", "I04.2", "OUSTERHOUT22")
        self.assertEqual(key["ids"], ["I04.2", "OUSTERHOUT22"])
        self.assertCountEqual(
            (case["id"] for case in key["cases"].values()),
            ["I04.2", "I04.2", "OUSTERHOUT22", "OUSTERHOUT22"],
        )
        self.assertEqual(TOOL["prepare"](13, key["ids"])[1], key)
        for ids in (["I04.2", "I04"], ["OUSTERHOUT22", "OUSTERHOUT22"]):
            with self.assertRaisesRegex(ValueError, "повтор"):
                TOOL["prepare"](13, ids)

    def test_reject_bad_targets_and_selection(self):
        export = TOOL["export"]
        for ids in (["P01", "P01"], ["unknown"], ["D27"], ["OG01"], ["D11.3"]):
            with self.assertRaises(ValueError):
                export(self.out, 13, ids)
            self.assertFalse(self.out.exists())
        alias = self.out.parent / "alias"
        alias.symlink_to(ROOT, target_is_directory=True)
        with self.assertRaises(ValueError):
            export(alias / "run", 13, None)
        self.out.mkdir()
        with self.assertRaises(FileExistsError):
            export(self.out, 13, ["P01"])

    def test_changed_input_invalidates_run(self):
        TOOL["export"](self.out, 13, ["P02"])
        cases = json.loads((self.out / "key.json").read_bytes())["cases"]
        sheet = {
            label: "fixed" if case["side"] == "before" else "leave"
            for label, case in cases.items()
        }
        (self.out / "marks.json").write_text(json.dumps(sheet), encoding="utf-8")
        label = next(name for name, mark in sheet.items() if mark == "fixed")
        (self.out / "inputs" / f"{label}.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "задание"):
            TOOL["score"](self.out)

    def test_marks_distinguish_detection_from_fix(self):
        TOOL["export"](self.out, 13, ["P01", "P02", "G33"])
        marks = self.out / "marks.json"
        cases = json.loads((self.out / "key.json").read_bytes())["cases"]
        score = TOOL["score"]
        with self.assertRaises(ValueError):
            score(self.out)
        before = iter(["miss", "detected", "fixed"])
        after = iter(["leave", "leave", "alarm"])
        sheet = {
            name: next(before if case["side"] == "before" else after)
            for name, case in cases.items()
        }
        marks.write_text(json.dumps(sheet), encoding="utf-8")
        self.assertEqual(
            score(self.out),
            "Обнаружено 2/3, подтверждено исправлений 1/3, ложных срабатываний 1/3",
        )
        for invalid in (
            {"001": "fixed"},
            dict.fromkeys(sheet, "leave"),
            dict(sheet, other="alarm"),
        ):
            marks.write_text(json.dumps(invalid), encoding="utf-8")
            with self.assertRaises(ValueError):
                score(self.out)
        marks.write_text('{"001":"miss",' + json.dumps(sheet)[1:], encoding="utf-8")
        with self.assertRaises(ValueError):
            score(self.out)
