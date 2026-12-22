import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import feedback_run
import gate_inputs


def pinned(directory, name, value):
    path = directory / name
    content = json.dumps(value).encode()
    path.write_bytes(content)
    return {"path": str(path), "sha256": hashlib.sha256(content).hexdigest()}


def example_pair(checkpoint, prior, files):
    requirements = ["first", "second"][:checkpoint]
    material = dict(requirements=requirements, input_files=prior, draft_files=files, draft_invalid=False)
    return dict(task_id="task", checkpoint=checkpoint, profile="p", repeat=1,
                task=dict(id="task", name="example", stages=2, secret="hidden"),
                asset_roots=[], prior_specs=requirements[:-1], input=material,
                origin={"run_id": "run"}, input_sha256=feedback_run.fingerprint(material))


class GateInputsTest(unittest.TestCase):
    def test_population_grade_separation_and_ancestry(self):
        first = example_pair(1, {}, {"main.py": "pass"})
        second = example_pair(2, first["input"]["draft_files"], {"main.py": "print(1)"})
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            descriptor = dict(id="new", kind="new", tasks={"task": 2}, profiles=["p"], repeats=[1],
                              pairs=pinned(directory, "pairs.json", [second, first]))
            catalog = dict(id="task", name="example", stages=2)
            with patch.object(gate_inputs.slop, "load_tasks", return_value=[catalog]), \
                    patch.object(gate_inputs.slop, "stage", side_effect=lambda _, i: {"requirement": ("first", "second")[i-1]}), \
                    patch.object(gate_inputs.slop, "_assets", return_value=[]):
                pairs = gate_inputs.load_pairs(descriptor)
                wrong = dict(pairs[0], task=dict(catalog, name="different"))
                with self.assertRaisesRegex(ValueError, "catalog"):
                    gate_inputs.validate_public_contexts([wrong], gate_inputs.public_history(descriptor))
            self.assertEqual([1, 2], [pair["checkpoint"] for pair in pairs])
            self.assertNotIn("hidden", json.dumps(pairs))
            grades = [dict(feedback_run.key(first), grade=dict(status="tested", passed=1, total=1),
                           input_sha256=first["input_sha256"], judge="secret")]
            descriptor["grades"] = pinned(directory, "grades.json", grades)
            self.assertNotIn("secret", json.dumps(pairs))
            result = gate_inputs.load_grades(descriptor, pairs)
            self.assertEqual(1, result[0]["grade"]["passed"])
            self.assertIsNone(result[1]["grade"])
            self.assertIsNotNone(result[1]["missing_reason"])
            second["input"]["input_files"] = {}
            second["input_sha256"] = feedback_run.fingerprint(second["input"])
            descriptor["pairs"] = pinned(directory, "pairs.json", [first, second])
            with self.assertRaisesRegex(ValueError, "ancestry"):
                gate_inputs.load_pairs(descriptor)

    def test_pinned_input_and_bank_changes_fail(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            descriptor = {"kind": "new", "bank": pinned(directory, "bank.json", {"inputs": {}})}
            self.assertEqual({"inputs": {}}, gate_inputs.load_bank(descriptor))
            Path(descriptor["bank"]["path"]).write_text("{}")
            with self.assertRaisesRegex(ValueError, "changed"):
                gate_inputs.load_bank(descriptor)

    def test_duplicate_population_rejected(self):
        first = example_pair(1, {}, {"main.py": "pass"})
        with tempfile.TemporaryDirectory() as root:
            descriptor = dict(id="new", kind="new", tasks={"task": 2}, profiles=["p"], repeats=[1],
                              pairs=pinned(Path(root), "pairs.json", [first, first]))
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                gate_inputs.load_pairs(descriptor)

    def test_historical_alias_mismatch(self):
        pair = example_pair(1, {}, {"main.py": "pass"})
        with tempfile.TemporaryDirectory() as root:
            output = Path(root)
            folder = feedback_run.pair_directory(output, feedback_run.key(pair))
            folder.mkdir(parents=True)
            aliases = {"D": "a" * 32, "A": "b" * 32, "B": "c" * 32}
            pinned(folder, "aliases.json", aliases)
            pinned(folder, "D-candidate.json", {
                "files": pair["input"]["draft_files"], "invalid": False,
                "files_sha256": feedback_run.fingerprint(pair["input"]["draft_files"])})
            evaluations = folder / "evaluations"
            evaluations.mkdir()
            pinned(evaluations, aliases["D"] + ".json", {
                "snapshot_id": aliases["A"], "grade": {"status": "tested", "passed": 1, "total": 1}})
            with self.assertRaisesRegex(ValueError, "Mismatched"):
                gate_inputs._historical_grades(output, [pair])

    def test_new_chain_can_inherit_accepted_or_restored_tree(self):
        for invalid in (False, True):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as root:
                first = example_pair(1, {"main.py": "prior"}, {"main.py": "draft"})
                if invalid:
                    first["input"]["draft_files"] = {}
                    first["input"]["draft_invalid"] = True
                    first["input_sha256"] = feedback_run.fingerprint(first["input"])
                carried = {"main.py": "prior" if invalid else "accepted"}
                first.update(carry_files=carried, carry_sha256=feedback_run.fingerprint(carried))
                second = example_pair(2, carried, {"main.py": "next"})
                descriptor = dict(id="new", kind="new", tasks={"task": 2}, profiles=["p"], repeats=[1],
                                  pairs=pinned(Path(root), "pairs.json", [first, second]))
                pairs = gate_inputs.load_new(descriptor)
                self.assertEqual(carried, pairs[1]["input"]["input_files"])
                self.assertNotIn("carry_files", pairs[0])
                first["carry_files"] = {}
                descriptor["pairs"] = pinned(Path(root), "pairs.json", [first, second])
                with self.assertRaisesRegex(ValueError, "carried tree"):
                    gate_inputs.load_new(descriptor)


if __name__ == "__main__":
    unittest.main()
