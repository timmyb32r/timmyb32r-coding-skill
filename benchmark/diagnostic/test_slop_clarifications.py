"""Offline checks for a common, versioned benchmark amendment."""

import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import slop
import slop_clarifications as clarifications


class ClarificationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.upstream = self.root / "upstream"
        self.task = {"name": "sequence", "id": "scb-sequence"}
        self.task_root = self.upstream / "sequence"
        self.task_root.mkdir(parents=True)
        steps = {}
        for number in (1, 2, 3):
            spec = f"Public checkpoint {number}\n"
            source = self.task_root / f"checkpoint_{number}.md"
            source.write_text(spec)
            steps[str(number)] = {
                "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "notes": [{"reason": "Inferred ambiguity", "addition": f"Explicit rule {number}."}],
            }
        tests = self.task_root / "tests"
        tests.mkdir()
        old = tests / "test_checkpoint_2.py"
        old.write_text("def test_changed():\n    assert True\n\ndef test_preserved():\n    assert True\n")
        self.patch_file = self.root / "patch.json"
        self.data = {
            "version": "v1", "upstream_revision": slop.REVISION,
            "tasks": {"sequence": steps},
            "superseded_test": {"task": "sequence", "path": "tests/test_checkpoint_2.py", "from_checkpoint": 3,
                                "sha256": hashlib.sha256(old.read_bytes()).hexdigest(), "function": "test_changed"},
        }
        self.patch_file.write_text(json.dumps(self.data))
        for context in (
            patch.dict(clarifications.PATCH_FILES, {"v1": self.patch_file}),
            patch.object(slop, "UPSTREAM", self.upstream),
            patch.object(slop, "_assets", return_value=[]),
            patch.object(slop, "_asset_mapping", return_value={}),
            patch.object(slop, "_test_modules", return_value=["test_checkpoint_2.py"]),
            patch.dict("os.environ", {clarifications.ENVIRONMENT_VARIABLE: "v1"}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def test_original_mode_leaves_requirements_and_tests_unchanged(self):
        with patch.dict("os.environ", {clarifications.ENVIRONMENT_VARIABLE: ""}):
            self.assertNotIn("Explicit rule", slop.stage(self.task, 3)["requirement"])
            self.assertIsNone(clarifications.provenance(self.upstream, slop.REVISION))
            self.assertIsNone(clarifications.superseded_test(self.upstream, slop.REVISION, "sequence", "checkpoint_3"))

    def test_prior_clarifications_follow_later_checkpoints_for_every_profile(self):
        with patch.dict("os.environ", {"TIMMY_DIAGNOSTIC_ARM": "vanilla"}):
            vanilla = slop.stage(self.task, 2)
        with patch.dict("os.environ", {"TIMMY_DIAGNOSTIC_ARM": "current"}):
            current = slop.stage(self.task, 2)
        self.assertEqual(vanilla, current)
        self.assertIn("Explicit rule 1", current["requirement"])
        self.assertIn("Explicit rule 2", current["requirement"])
        self.assertNotIn("Explicit rule 3", current["requirement"])
        self.assertEqual({"version": "v1", "sha256": hashlib.sha256(self.patch_file.read_bytes()).hexdigest(),
                          "upstream_revision": slop.REVISION}, clarifications.provenance(self.upstream, slop.REVISION))

    def test_upstream_change_is_rejected(self):
        (self.task_root / "checkpoint_1.md").write_text("Edited")
        with self.assertRaisesRegex(ValueError, "changed upstream file"):
            slop.stage(self.task, 2)
        with self.assertRaisesRegex(ValueError, "changed upstream file"):
            clarifications.provenance(self.upstream, slop.REVISION)

    def test_revision_and_version_drift_fail(self):
        with self.assertRaisesRegex(ValueError, "different benchmark revision"):
            clarifications.provenance(self.upstream, "next-release")
        with patch.dict("os.environ", {clarifications.ENVIRONMENT_VARIABLE: "v3"}):
            with self.assertRaisesRegex(ValueError, "Unknown"):
                slop.stage(self.task, 1)

    def test_archive_correction_is_local_and_changes_only_superseded_function(self):
        original = (self.task_root / "tests/test_checkpoint_2.py").read_bytes()
        for checkpoint in (2, 3):
            destination = self.root / str(checkpoint)
            destination.mkdir()
            payload = slop._prepare_input("sequence", f"checkpoint_{checkpoint}", destination, {"main.py": "pass"})
            with tarfile.open(payload) as archive:
                name = "tests/test_checkpoint_2.py"
                self.assertEqual(archive.getnames().count(name), 1)
                content = archive.extractfile(name).read()
                expected = original if checkpoint == 2 else original.replace(b"def test_changed(", b"def superseded_test_changed(")
                self.assertEqual(expected, content)
        self.assertEqual(original, (self.task_root / "tests/test_checkpoint_2.py").read_bytes())

    def test_changed_grader_is_rejected(self):
        (self.task_root / "tests/test_checkpoint_2.py").write_text("def test_changed():\n    pass\n")
        with self.assertRaisesRegex(ValueError, "changed upstream file"):
            clarifications.superseded_test(self.upstream, slop.REVISION, "sequence", "checkpoint_3")

    def test_v2_is_opt_in_and_cumulative(self):
        v2_path = self.root / "v2.json"
        version_two = json.loads(self.patch_file.read_text())
        version_two["version"] = "v2"
        version_two["tasks"]["sequence"]["2"]["notes"].append(
            {"reason": "Ambiguous output", "addition": "New explicit rule."})
        v2_path.write_text(json.dumps(version_two))
        with patch.dict(clarifications.PATCH_FILES, {"v2": v2_path}):
            historical = slop.stage(self.task, 2)
            with patch.dict("os.environ", {clarifications.ENVIRONMENT_VARIABLE: "v2"}):
                for arm in ("vanilla", "baseline", "current"):
                    with patch.dict("os.environ", {"TIMMY_DIAGNOSTIC_ARM": arm}):
                        stage = slop.stage(self.task, 2)
                        self.assertIn("Local contract clarification v2", stage["requirement"])
                        self.assertIn("Explicit rule 1", stage["requirement"])
                        self.assertIn("New explicit rule.", stage["requirement"])
                self.assertNotIn("New explicit rule.", slop.stage(self.task, 1)["requirement"])
                self.assertEqual("v2", clarifications.provenance(self.upstream, slop.REVISION)["version"])
            self.assertEqual(historical, slop.stage(self.task, 2))
            self.assertNotIn("New explicit rule.", historical["requirement"])
