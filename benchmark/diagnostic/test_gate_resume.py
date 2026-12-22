from pathlib import Path
import tempfile
import unittest

import gate_resume
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


_REQUIREMENT = "The Python iterator must resume from the position where it stopped when recreated with the same cache_dir."

_LIBRARY = """
import json
from pathlib import Path


class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
        self.cache_dir = cache_dir

    def __call__(self, path):
        cursor = Path(self.cache_dir, 'cursor') if self.cache_dir is not None else None
        position = int(cursor.read_text()) if cursor is not None and cursor.exists() else 0
        if position == 2:
            position += OFFSET
        with open(path) as source:
            for index, line in enumerate(source):
                if index < position:
                    continue
                row = json.loads(line)
                if cursor is not None:
                    cursor.write_text(str(index + 1))
                yield {'ticket': row['ticket'], 'scaled': 3 * row['quantity'] - 2}
"""


def _generator(library):
    return ("from pathlib import Path\n"
            "Path('gen').mkdir()\n"
            f"Path('gen/freshprep.py').write_text({library!r})\n")


class GateResumeTest(unittest.TestCase):
    def test_requires_public_resume_promise_and_checkpoint(self):
        self.assertIsInstance(gate_resume.propose(1, [_REQUIREMENT]), str)
        for requirement in (
            "The Python iterator uses buffers.",
            "Preserve the same boundary behavior across buffer boundaries and resume.",
            "The Python iterator does not support resume with cache_dir.",
        ):
            with self.subTest(requirement=requirement):
                self.assertIsInstance(gate_resume.propose(2, [requirement]), str)
        for checkpoint in (2, 3, 4):
            with self.subTest(checkpoint=checkpoint):
                witness, labels = gate_resume.propose(checkpoint, [_REQUIREMENT])
                self.assertEqual(labels, {"resume-1", "resume-2", "resume-3"})
                self.assertEqual(witness["requirement"], _REQUIREMENT)
                validate_witness(witness, [_REQUIREMENT])
                self.assertEqual((witness, labels), gate_resume.propose(checkpoint, [_REQUIREMENT]))

    def exercise(self, library):
        witness, labels = gate_resume.propose(2, [_REQUIREMENT])
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "main.py").write_text(_generator(library), encoding="utf-8")
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_correct_resume_and_two_independent_boundary_mutations(self):
        result = self.exercise(_LIBRARY.replace("OFFSET", "0"))
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["missing_labels"], [])
        for offset, length in ((-1, 5), (1, 3)):
            with self.subTest(offset=offset):
                result = self.exercise(_LIBRARY.replace("OFFSET", str(offset)))
                self.assertEqual(result["status"], "caught", result)
                self.assertEqual(result["missing_labels"], ["resume-3"])
                fact = result["fact"]
                self.assertTrue(fact["complete"])
                self.assertEqual((fact["phase"], fact["label"]), ("semantic", "resume-2"))
                self.assertEqual(fact["expected"]["segment"], "continuation")
                self.assertEqual(fact["observed"]["segment"], "continuation")
                self.assertEqual((fact["expected"]["length"], fact["observed"]["length"]), (4, length))
                self.assertEqual((fact["expected"]["index"], fact["observed"]["index"]), (0, 0))
                self.assertNotEqual(fact["expected"]["value"]["ticket"], fact["observed"]["value"]["ticket"])

    def test_replay_is_independent_and_rejects_short_output_before_resume(self):
        library = _LIBRARY.replace("OFFSET", "0")
        for mutated in (
            library.replace("3 * row['quantity'] - 2", "0"),
            library.replace("if index < position:", "if index < position or index > 0:"),
        ):
            with self.subTest(mutated=mutated):
                result = self.exercise(mutated)
                self.assertEqual(result["status"], "caught", result)
                self.assertEqual(result["missing_labels"], ["resume-1", "resume-2", "resume-3"])
                self.assertEqual(result["fact"]["label"], "training")
                self.assertEqual(result["fact"]["phase"], "semantic")

    def test_skip_at_next_record_reaches_different_label(self):
        result = self.exercise(_LIBRARY.replace("OFFSET", "1").replace("position == 2", "position == 3"))
        self.assertEqual(result["status"], "caught", result)
        self.assertEqual(result["missing_labels"], [])
        self.assertEqual(result["fact"]["label"], "resume-3")
        self.assertEqual(result["fact"]["expected"]["length"], 3)
        self.assertEqual(result["fact"]["observed"]["length"], 2)


if __name__ == "__main__":
    unittest.main()
