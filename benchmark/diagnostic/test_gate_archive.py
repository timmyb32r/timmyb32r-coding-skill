"""Synthetic relocated receipts verify the archive adapter without executing code."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import feedback_inputs
import feedback_run
import gate_archive


def write(root, relative, value):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.r1 = self.root / "r1"
        self.r2 = self.root / "r2"
        self.r3 = self.root / "r3"
        self.old = Path("/original-machine/r1")
        self.old2 = Path("/original-machine/r2")
        self.task = {"id": "task", "name": "task", "stages": 1}
        self.requirement = "A public requirement"
        self.key = {"task_id": "task", "checkpoint": 1, "profile": "vanilla", "repeat": 1}
        self.folder = Path("pairs") / feedback_run.fingerprint(self.key)
        self.material = {"requirements": [self.requirement], "input_files": {},
                         "draft_files": {"main.py": "pass"}, "draft_invalid": False}
        for name, value in (("PILOT_TASKS", {"task": 1}), ("PROFILES", {"vanilla": "none"}), ("REPEATS", (1,))):
            mock = patch.object(feedback_inputs, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        mock = patch.object(gate_archive, "METHODS", ())
        mock.start()
        self.addCleanup(mock.stop)
        self.create_archive()

    def create_archive(self):
        digest = feedback_run.fingerprint
        source = str(self.old / "run")
        manifest = {"arm": "vanilla", "skill_sha": "none", "skill_digest": "none", "scope": "slop",
                    "tasks": [self.task]}
        manifest_path = write(self.r1, "run/manifest.json", manifest)
        write(self.r1, "run/run_id.json", {"run_id": "original"})
        write(self.r1, "run/tasks/task/1/input.json", {"requirement": self.requirement, "files": {}})
        write(self.r1, "run/tasks/task/1/candidate.json", {"files": {"main.py": "pass"}, "invalid": None})
        plan = {"runs": [{"directory": source, "run_id": "original", "profile": "vanilla", "repeat": 1}],
                "prior_checkpoints": {"task": {"1": []}}, "seed": 1,
                "witness_bank": str(self.old2 / "witness-bank/bank.json"),
                "pilot_manifest": str(self.old2 / "pilot-manifest.json")}
        pilot = {"pilot": "historical"}
        bank = {"provenance": {"source": "historical"}, "inputs": {"task": {"1": {
            "public_sha256": digest([self.requirement]), "witnesses": []}}}}
        registration = {"plan_sha256": digest(plan), "pilot_sha256": digest(pilot),
                        "witness_bank_sha256": digest(bank), "sources": {source: {
                            "run_id": "original", "manifest_sha256": None, "owner": ["vanilla", 1]}}}
        entry = {"key": self.key, "source": {"directory": source, "run_id": "original",
                                            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest()},
                 "asset_roots": [], "input_sha256": digest(self.material), "prior_sha256": digest([]),
                 "witnesses_sha256": digest([])}
        frozen = {"registration_sha256": digest(registration), "pairs": [entry]}
        later = {"source": str(self.old2), "source_sha256": digest(plan), "archived_plan_sha256": digest(frozen),
                 "pairs": [entry], "seed": 1, "provenance": bank["provenance"]}
        write(self.r2, "feedback-plan.json", plan)
        write(self.r2, "pilot-manifest.json", pilot)
        write(self.r2, "witness-bank/bank.json", bank)
        write(self.r2, "feedback/registration.json", registration)
        write(self.r2, "feedback/plan.json", frozen)
        write(self.r3, "plan.json", later)
        for root, letters in ((self.r2 / "feedback", "abc"), (self.r3, "def")):
            aliases = dict(zip("DAB", [letter * 32 for letter in letters]))
            write(root, self.folder / "input.json", self.material)
            write(root, self.folder / "D-candidate.json", {"files": self.material["draft_files"], "invalid": False,
                                                             "files_sha256": digest(self.material["draft_files"])})
            write(root, self.folder / "aliases.json", aliases)
            write(root, self.folder / "evaluations" / (aliases["D"] + ".json"), {
                "snapshot_id": aliases["D"], "grade": {"status": "tested", "passed": 1, "total": 2}, "cases": {}})
        self.descriptor = gate_archive.descriptor(self.r1, self.r2, self.r3)

    def archive_bytes(self):
        return {entry: entry.read_bytes() for entry in self.root.rglob("*") if entry.is_file()}

    def test_relocation_keeps_frozen_receipts_and_grade_identity(self):
        before = self.archive_bytes()
        pairs = gate_archive.load_pairs(self.descriptor)
        self.assertEqual(self.material, pairs[0]["input"])
        self.assertNotIn("origin", pairs[0])
        grades = gate_archive.load_grades(self.descriptor, pairs)
        self.assertEqual(1, grades[0]["grade"]["passed"])
        self.assertEqual(before, self.archive_bytes())

    def test_wrong_mapping_and_symlink_escape_fail(self):
        self.descriptor["archive_roots"].pop(str(self.old))
        with self.assertRaisesRegex(ValueError, "explicit mapping"):
            gate_archive.load_pairs(self.descriptor)
        self.descriptor["archive_roots"][str(self.old)] = str(self.r1)
        path = self.r1 / "run/tasks/task/1/input.json"
        path.rename(self.root / "outside.json")
        path.symlink_to(self.root / "outside.json")
        with self.assertRaisesRegex(ValueError, "escaped"):
            gate_archive.load_pairs(self.descriptor)

    def test_original_and_r3_candidate_changes_rejected(self):
        candidate = self.r1 / "run/tasks/task/1/candidate.json"
        original = candidate.read_bytes()
        write(candidate.parent, candidate.name, {"files": {"main.py": "changed"}, "invalid": None})
        with self.assertRaisesRegex(ValueError, "public input differs"):
            gate_archive.load_pairs(self.descriptor)
        candidate.write_bytes(original)
        write(self.r3, self.folder / "D-candidate.json", {"files": {"main.py": "changed"}, "invalid": False})
        with self.assertRaisesRegex(ValueError, "D candidate differs"):
            gate_archive.load_pairs(self.descriptor)

    def test_grade_receipts_read_only_in_grading(self):
        receipt = self.r2 / "feedback" / self.folder / "evaluations" / ("a" * 32 + ".json")
        write(receipt.parent, receipt.name, {"snapshot_id": "b" * 32})
        pairs = gate_archive.load_pairs(self.descriptor)
        with self.assertRaisesRegex(ValueError, "grade snapshot identity"):
            gate_archive.load_grades(self.descriptor, pairs)

    def test_missing_grade_receipt_preserves_other_known_pairs(self):
        first, = gate_archive.load_pairs(self.descriptor)
        second = {**first, "repeat": 2}
        folder = Path("pairs") / feedback_run.fingerprint(feedback_run.key(second))
        for root, letters in ((self.r2 / "feedback", "123"), (self.r3, "456")):
            aliases = dict(zip("DAB", [letter * 32 for letter in letters]))
            write(root, folder / "aliases.json", aliases)
            write(root, folder / "evaluations" / (aliases["D"] + ".json"), {
                "snapshot_id": aliases["D"], "grade": {"status": "tested", "passed": 2, "total": 2}, "cases": {}})
        receipts = ((self.r2 / "feedback" / self.folder / "evaluations" / ("a" * 32 + ".json"), "R2"),
                    (self.r3 / self.folder / "evaluations" / ("d" * 32 + ".json"), "R3"))
        pairs = [first, second]
        # Isolate grade reading from the independently tested public population reader.
        with patch.object(gate_archive, "load_pairs", return_value=pairs):
            for receipt, archive in receipts:
                original = receipt.read_bytes()
                receipt.unlink()
                grades = gate_archive.load_grades(self.descriptor, pairs)
                self.assertIsNone(grades[0]["grade"])
                self.assertIn(archive, grades[0]["missing_reason"])
                self.assertEqual(2, grades[1]["grade"]["passed"])
                self.assertIsNone(grades[1]["missing_reason"])
                receipt.write_bytes(original)

    def test_bank_uses_registered_public_requirements_without_candidate(self):
        candidate = self.r1 / "run/tasks/task/1/candidate.json"
        candidate.unlink()
        stages = [(self.task, 1, [self.requirement])]
        with patch.object(gate_archive.public_witness_bank, "public_stages", return_value=stages):
            bank = gate_archive.load_bank(self.descriptor)
        self.assertEqual({"public_sha256": feedback_run.fingerprint([self.requirement]), "witnesses": [],
                          "method_witnesses": []}, bank["inputs"]["task"]["1"])
        stages = [(self.task, 1, ["Different requirement"])]
        with patch.object(gate_archive.public_witness_bank, "public_stages", return_value=stages):
            with self.assertRaisesRegex(ValueError, "public requirements"):
                gate_archive.load_bank(self.descriptor)

    def test_registered_method_bank_bytes_are_pinned(self):
        folder = self.r3 / "bank/task/1/M08"
        for name in ("intent.json", "sample.json", "result.json", "reference.json"):
            write(folder, name, {"original": name})
        with patch.object(gate_archive, "METHODS", ("M08",)):
            descriptor = gate_archive.descriptor(self.r1, self.r2, self.r3)
            write(folder, "reference.json", {"changed": True})
            with self.assertRaisesRegex(ValueError, "Registered R3 bank changed"):
                gate_archive.load_bank(descriptor)


if __name__ == "__main__":
    unittest.main()
