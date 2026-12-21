"""Offline checks for the pilot manifest fingerprint."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pilot_manifest


class EmitTest(unittest.TestCase):
    def test_manifest_contains_the_stand_fingerprint_and_the_rules(self):
        with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                patch("pilot_manifest.slop.pin_images", return_value={"default": "img1"})):
            manifest = pilot_manifest.emit()
        self.assertEqual(1, manifest["schema"])
        self.assertEqual("corpus", manifest["stand"]["corpus_sha256"])
        self.assertEqual("img1", manifest["stand"]["image_ids"]["default"])
        self.assertIn("gate_runner_sha256", manifest["stand"])
        self.assertIn("manifest_sha256", manifest["stand"])
        self.assertIn("runner", manifest)
        self.assertIn("plan_pilot12_sha256", manifest)
        self.assertIn("plan_rules_sha256", manifest)
        self.assertNotIn("plan_todo_sha256", manifest)
        self.assertIn("transferia_replay.py", manifest["runner"])
        for name in ("feedback_inputs.py", "feedback_run.py", "feedback_report.py", "feedback_spec.md",
                     "public_witness.py", "public_witness_driver.py", "public_witness_bank.py",
                     "witness_methods_bank.py", "witness_methods_driver.py", "witness_methods_scenario.py",
                     "witness_methods_execution.py", "witness_methods_statistics.py",
                     "public_feedback_metrics.py", "slop_clarifications.py"):
            self.assertEqual(pilot_manifest.digest_file(Path(pilot_manifest.__file__).parent / name),
                             manifest["runner"][name])

    def test_clarification_mode_and_patch_revision_are_frozen(self):
        variant = {"version": "v1", "sha256": "a", "upstream_revision": "revision"}
        with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
              patch("pilot_manifest.slop.pin_images", return_value={}),
              patch("pilot_manifest.slop.clarification_provenance", return_value=variant) as provenance):
            manifest = pilot_manifest.emit()
            self.assertEqual(variant, manifest["stand"]["slop_clarifications"])
            for changed in (None, {**variant, "sha256": "b"}):
                provenance.return_value = changed
                self.assertIn("stand differs", pilot_manifest.verify(manifest))
            provenance.return_value = variant
            original = pilot_manifest.digest_file
            with patch("pilot_manifest.digest_file", side_effect=lambda path:
                       "changed" if path.name == "slop_clarifications.py" else original(path)):
                self.assertIn("runner differs", pilot_manifest.verify(manifest))

    def test_tool_versions_record_a_missing_tool(self):
        with patch("pilot_manifest.subprocess.check_output",
                   side_effect=FileNotFoundError):
            versions = pilot_manifest.tool_versions()
        self.assertIn("unavailable", versions.values())

class DigestTreeTest(unittest.TestCase):
    def test_digest_tree_excludes_service_files_and_walks_nested(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sub").mkdir()
            (root / "sub" / "case.go").write_text("package fx")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "x.pyc").write_bytes(b"x")
            (root / ".DS_Store").write_text("x")
            (root / "backup~").write_text("x")
            runner = {}
            pilot_manifest.digest_tree(root, "p_", runner)
        self.assertEqual(["p_sub/case.go"], list(runner))

    def test_digest_tree_raises_on_a_missing_directory(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "missing"):
                pilot_manifest.digest_tree(Path(directory) / "nope", "p_", {})


class PublishTest(unittest.TestCase):
    def test_second_emit_is_refused_and_the_original_survives(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "manifest.json"
            with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                    patch("pilot_manifest.slop.pin_images", return_value={})):
                with patch("sys.argv", ["pilot_manifest.py", "emit", str(target)]):
                    self.assertEqual(0, pilot_manifest.main())
            original = target.read_bytes()
            with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                    patch("pilot_manifest.slop.pin_images", return_value={})):
                with patch("sys.argv", ["pilot_manifest.py", "emit", str(target)]):
                    self.assertEqual(2, pilot_manifest.main())
            self.assertEqual(original, target.read_bytes())
            self.assertEqual([], list(Path(directory).glob("*.tmp-*")))


class VerifyTest(unittest.TestCase):
    def _manifest(self):
        with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                patch("pilot_manifest.slop.pin_images", return_value={"default": "img1"})):
            return pilot_manifest.emit()

    def test_unchanged_manifest_verifies(self):
        with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                patch("pilot_manifest.slop.pin_images", return_value={"default": "img1"})):
            self.assertEqual([], pilot_manifest.verify(self._manifest()))

    def test_diverged_feedback_runner_or_spec_is_reported(self):
        manifest = self._manifest()
        digest_file = pilot_manifest.digest_file
        for name in ("feedback_run.py", "feedback_inputs.py", "feedback_report.py", "feedback_spec.md"):
            with (
                self.subTest(name=name),
                patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                patch("pilot_manifest.slop.pin_images", return_value={"default": "img1"}),
                patch("pilot_manifest.digest_file", side_effect=lambda path:
                      "changed" if path.name == name else digest_file(path)),
            ):
                self.assertIn("runner differs", pilot_manifest.verify(manifest))

    def test_diverged_gate_is_reported(self):
        manifest = self._manifest()
        manifest["stand"]["gate_sha256"] = "0" * 64
        with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                patch("pilot_manifest.slop.pin_images", return_value={"default": "img1"})):
            problems = pilot_manifest.verify(manifest)
        self.assertIn("stand differs", problems)

    def test_diverged_plan_or_runner_is_reported(self):
        manifest = self._manifest()
        manifest["plan_pilot12_sha256"] = "0" * 64
        manifest["plan_rules_sha256"] = "0" * 64
        manifest["runner"]["transferia_replay.py"] = "0" * 64
        with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                patch("pilot_manifest.slop.pin_images", return_value={"default": "img1"})):
            problems = pilot_manifest.verify(manifest)
        self.assertIn("plan_pilot12_sha256 differs", problems)
        self.assertIn("plan_rules_sha256 differs", problems)
        self.assertIn("runner differs", problems)

    def test_rules_slice_starts_at_section_eight(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            todo = Path(directory) / "TODO.md"
            todo.write_text("## 7. Оптимизировать\nне правила\n## 8. Решить\nправила\n",
                            encoding="utf-8")
            self.assertEqual("## 8. Решить\nправила",
                             pilot_manifest.plan_rules_slice(todo))

    def test_rules_slice_stops_at_the_next_section_and_ignores_checkbox_state(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            todo = Path(directory) / "TODO.md"
            body = ("## 8. Решить\n"
                    "- [x] Правило один\n"
                    "- [ ] Правило два\n"
                    "## 9. Дальше\nвне правил\n")
            todo.write_text(body, encoding="utf-8")
            self.assertEqual("## 8. Решить\n- [ ] Правило один\n- [ ] Правило два",
                             pilot_manifest.plan_rules_slice(todo))

    def test_cli_emit_and_verify_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "manifest.json"
            with (patch("pilot_manifest.slop.verify_source", return_value="corpus"),
                    patch("pilot_manifest.slop.pin_images", return_value={})):
                with patch("sys.argv", ["pilot_manifest.py", "emit", str(target)]):
                    self.assertEqual(0, pilot_manifest.main())
                with patch("sys.argv", ["pilot_manifest.py", "verify", str(target)]):
                    self.assertEqual(0, pilot_manifest.main())
            recorded = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual("corpus", recorded["stand"]["corpus_sha256"])


if __name__ == "__main__":
    unittest.main()
