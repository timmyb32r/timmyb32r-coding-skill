"""Offline comparison and arm identity checks."""

from contextlib import redirect_stdout
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import compare
import diagnostic
from test_compare_full import write_stage, grade, finding


class ComparisonTest(unittest.TestCase):
    def test_only_shared_completed_stages_count(self):
        manifests = []
        with TemporaryDirectory() as folder:
            roots = []
            for arm in ("current", "baseline", "vanilla"):
                root = Path(folder) / arm
                roots.append(root)
                root.mkdir()
                task = {"id": "example", "group": "ex-go", "stages": 2}
                manifest = {"arm": arm, "model": "model", "tasks": [task]}
                diagnostic.record(root / "manifest.json", manifest)
                manifests.append(manifest)
                for number in range(1, 3 if arm != "vanilla" else 2):
                    write_stage(root, task["id"], number, grade(1, 1))
            output = io.StringIO()
            with redirect_stdout(output):
                compare.compare(roots)
            self.assertIn("Matched completed stages: 1", output.getvalue())
            self.assertIn("| current | 2 | 1/1 |", output.getvalue())
            self.assertIn("| vanilla | 1 | 1/1 |", output.getvalue())
            changed = manifests[0] | {"model": "different"}
            (roots[0] / "manifest.json").unlink()
            diagnostic.record(roots[0] / "manifest.json", changed)
            with self.assertRaisesRegex(ValueError, "Different comparison setting: model"):
                compare.compare(roots)
            (roots[0] / "manifest.json").unlink()
            diagnostic.record(roots[0] / "manifest.json", manifests[0] | {"author_workflow": "plan"})
            with self.assertRaisesRegex(ValueError, "Different comparison setting: author_workflow"):
                compare.compare(roots)

    def test_missing_receipt_is_rejected(self):
        for missing in ("candidate.json", "blind", "corroboration"):
            with self.subTest(missing=missing), TemporaryDirectory() as folder:
                root = Path(folder)
                diagnostic.record(root / "manifest.json", {"tasks": [{"id": "example", "group": "ex-go", "stages": 1}]})
                findings = [finding("critical")] if missing == "corroboration" else []
                write_stage(root, "example", 1, grade(1, 1), findings=findings)
                if missing == "blind":
                    next((root / "blind").glob("*.json")).unlink()
                elif missing == "candidate.json":
                    (root / "tasks" / "example" / "1" / missing).unlink()
                with self.assertRaises((ValueError, FileNotFoundError)):
                    compare.summarize(root)

    def test_cross_arm_author_receipts_rejected(self):
        base = {"skill_sha": "sha", "skill_digest": "digest", "arm": "baseline",
                "model": "model", "effort": "medium", "tasks": [], "client": "codex",
                "provenance": {"author_protocol": "protocol"}}
        diagnostic.validate_author_source(base, base)
        for field in ("arm", "skill_digest"):
            with self.assertRaisesRegex(ValueError, field):
                diagnostic.validate_author_source(base, base | {field: "different"})

    def test_vanilla_does_not_read_skill_or_return_details(self):
        with patch.object(diagnostic, "SKILL_MODE", "vanilla"):
            self.assertEqual("", diagnostic.skill("python"))
            self.assertEqual("none", diagnostic.skill_digest())

    def test_packet_preserves_grade_and_bounds_long_log(self):
        grade = {"passed": 1, "total": 4, "log": "a" * 60000 + "end"}
        material = {"requirement": "Task", "files": {}}
        packet = diagnostic.packet(material, {}, grade)
        self.assertEqual(4, packet["checks"]["total"])
        self.assertLess(len(packet["checks"]["log"]), len(grade["log"]))
        self.assertTrue(packet["checks"]["log"].endswith("end"))
        self.assertEqual(60003, len(grade["log"]))


if __name__ == "__main__":
    unittest.main()
