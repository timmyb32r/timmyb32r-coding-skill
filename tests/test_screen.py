"""Exercise the quick screen without requiring a new model run when a rule changes."""

import hashlib
import io
import runpy
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "bench"
SCREEN = runpy.run_path(str(BENCH / "screen.py"))


def write_votes(folder, overrides):
    pair_count = 0
    for reader, packet, cases in SCREEN["packets"]():
        digest = hashlib.sha256(packet.encode()).hexdigest()
        votes = []
        for example, side in cases:
            expected = "X" if side == "before" else "O"
            votes.append(overrides.get((example.key, side), expected))
            pair_count += side == "before"
        (folder / f"{reader}.txt").write_text(
            f"{digest}\n{''.join(votes)}\n", encoding="utf-8"
        )
    return pair_count


class ScreenTests(unittest.TestCase):
    def test_sides_go_to_different_readers(self):
        _, cards = runpy.run_path(str(BENCH.parent / "tools/build.py"))["read_cards"](
            check_code=False
        )
        expected = {example.key for card in cards.values() for example in card.examples}
        for initial in (False, True):
            seen = {}
            for reader, packet, cases in SCREEN["packets"](initial):
                self.assertEqual(
                    packet.splitlines().count("D11 " + cards["D11"].title), 1
                )
                for example, side in cases:
                    pair = seen.setdefault(example.key, {})
                    self.assertNotIn(side, pair)
                    pair[side] = reader
            self.assertEqual(seen.keys(), expected)
            self.assertIn("D11.1", seen)
            self.assertIn("D11.2", seen)
            for pair in seen.values():
                self.assertNotEqual(pair["before"], pair["after"])

    def test_report_distinguishes_the_pairs_of_one_rule(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            total = write_votes(
                folder, {("D11.1", "before"): "O", ("D11.2", "after"): "X"}
            )
            output = io.StringIO()
            with redirect_stdout(output):
                SCREEN["score"](folder, False)
            self.assertIn(f"{total - 1}/{total}", output.getvalue())
            self.assertIn(f"и 1/{total} положительных", output.getvalue())
            self.assertEqual(
                output.getvalue().splitlines()[1:],
                ["Пропустили D11.1", "Лишние замечания по ключу D11.2"],
            )

    def test_scores_require_the_same_inputs(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            total = write_votes(folder, {})
            output = io.StringIO()
            with redirect_stdout(output):
                SCREEN["score"](folder, False)
            self.assertIn(f"{total}/{total}", output.getvalue())
            self.assertIn(f"0/{total}", output.getvalue())
            path = folder / "A.txt"
            path.write_text(
                path.read_text(encoding="utf-8").strip()[:-1], encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "голоса"):
                SCREEN["score"](folder, False)
            path.write_text("obsolete\nX", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "вход"):
                SCREEN["score"](folder, False)


if __name__ == "__main__":
    unittest.main()
