"""Проверки воспроизводимости пакетов и подсчёта по ручной разметке."""

import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "bench"
OBSERVED = BENCH / "observed"
SCRIPT = BENCH / "experiment.py"
TOOL = runpy.run_path(str(SCRIPT))


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_core_and_routed_payloads(self):
        main = BENCH.parent / "skills/timmy-code-style"
        design = BENCH.parent / "skills/timmy-posd"
        inputs = [main / "SKILL.md", design / "SKILL.md"]
        profiles = {
            "architecture": [
                main / f"references/{lang}.md" for lang in ("go", "python")
            ],
            "calibration": [
                main / f"references/{lang}.md" for lang in ("go", "cpp", "python")
            ],
            "transfer": [
                main / "references/go.md",
                design / "references/java.md",
                design / "references/rust.md",
            ],
        }
        for stage, extra in profiles.items():
            for profile, files in [("core", inputs), ("routed", inputs + extra)]:
                with self.subTest(stage=stage, profile=profile):
                    result = subprocess.check_output(
                        [sys.executable, "-I", "-B", SCRIPT, "prompt", stage, profile],
                        cwd=self.root,
                    )
                    parts = [
                        p.read_text(encoding="utf-8").strip()
                        for p in [*files, BENCH / f"{stage}.md"]
                    ]
                    self.assertEqual(result, ("\n\n".join(parts) + "\n").encode())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_private_baseline_is_opt_in(self):
        prompt = TOOL["prompt"]
        with self.assertRaises(ValueError):
            prompt("calibration", "baseline")
        with self.assertRaises(ValueError):
            prompt("transfer", "core", self.root)

        for name in ("timmy-code-style", "timmy-posd"):
            (self.root / name).mkdir()
            (self.root / name / "SKILL.md").write_text(name, encoding="utf-8")
        refs = self.root / "timmy-posd/references"
        refs.mkdir()
        for lang in ("go", "cpp", "other", "java", "rust"):
            (refs / f"{lang}.md").write_text(lang, encoding="utf-8")
        for stage, order in [
            ("calibration", ["go", "cpp", "other"]),
            ("transfer", ["go", "java", "rust"]),
            ("architecture", ["go", "other"]),
        ]:
            parts = prompt(stage, "baseline", self.root).split("\n\n")
            self.assertEqual(
                parts[: 2 + len(order)], ["timmy-code-style", "timmy-posd", *order]
            )

    def test_observed_results(self):
        rows = TOOL["score"](OBSERVED / "misses.json")
        self.assertEqual(
            [row.split()[:2] + [row.split()[-1]] for row in rows],
            [
                ["architecture", "baseline", "13/14"],
                ["architecture", "core", "14/14"],
                ["architecture", "routed", "14/14"],
                ["calibration", "baseline", "18/19"],
                ["calibration", "core", "16/19"],
                ["calibration", "routed", "19/19"],
                ["transfer", "baseline", "15/17"],
                ["transfer", "core", "15/17"],
                ["transfer", "routed", "16/17"],
            ],
        )

    def test_round_trip_hides_key_and_preserves_every_answer(self):
        recorded = TOOL["load"](OBSERVED / "misses.json")
        for stage in recorded:
            out = self.root / stage
            TOOL["blind"](stage, OBSERVED, out, seed=7)
            judge = out / "judge"
            self.assertEqual(
                {p.name for p in judge.iterdir()},
                {"A.md", "B.md", "C.md", "misses.json"},
            )
            key = out / "key.json"
            sheet = judge / "misses.json"
            with self.assertRaises(ValueError):
                TOOL["score"](sheet, key)
            marks = TOOL["load"](sheet)
            for letter, role in TOOL["load"](key)[stage].items():
                original = OBSERVED / f"{role}-{stage}.md"
                self.assertEqual(
                    original.read_bytes(), (judge / f"{letter}.md").read_bytes()
                )
                marks[stage][letter] = recorded[stage][role]
            TOOL["write_json"](sheet, marks)
            expected = TOOL["score"](OBSERVED / "misses.json")
            self.assertEqual(
                TOOL["score"](sheet, key),
                [line for line in expected if line.startswith(stage)],
            )
            with self.assertRaises(FileExistsError):
                TOOL["blind"](stage, OBSERVED, out, seed=7)

    def test_without_baseline_and_wrong_key(self):
        for profile in ("routed", "core"):
            name = f"{profile}-calibration.md"
            (self.root / name).write_bytes((OBSERVED / name).read_bytes())
        out = self.root / "trial"
        TOOL["blind"]("calibration", self.root, out, seed=12)
        key = out / "key.json"
        self.assertEqual(
            set(TOOL["load"](key)["calibration"].values()), {"core", "routed"}
        )
        TOOL["write_json"](key, {"calibration": {"A": "core", "B": "core"}})
        with self.assertRaisesRegex(ValueError, "ключ"):
            TOOL["score"](out / "judge/misses.json", key)

    def test_duplicate_unknown_and_unexplained_misses_are_invalid(self):
        path = self.root / "errors.json"
        path.write_text(
            '{"calibration":{"core":{"lime":{"K1":"one","K1":"two"}}}}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Повтор"):
            TOOL["load"](path)
        for marks in [
            {},
            {"lime": {"K8": "absent"}},
            {"lime": {"K1": " "}},
            {"lime": None},
        ]:
            with self.subTest(marks=json.dumps(marks)), self.assertRaises(ValueError):
                TOOL["tally"]({"lime": {"K1", "S1"}}, marks)
        self.assertEqual(
            TOOL["tally"]({"lime": {"K1", "S1"}}, {"lime": {"K1": "wrong result"}}),
            (0, 1, 1, 1),
        )


if __name__ == "__main__":
    unittest.main()
