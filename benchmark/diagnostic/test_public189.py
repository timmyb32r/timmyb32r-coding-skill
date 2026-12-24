"""Check the frozen replay without a model, Docker or external downloads."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import feedback_run
import gate_inputs
import gate_replay
import grade_result
import public189


class PublicReplayTest(unittest.TestCase):
    def test_population_and_grade_bindings(self):
        descriptor = public189.descriptor()
        drafts = public189.load_drafts()
        self.assertEqual(len(drafts), 189)
        self.assertEqual(set(drafts), gate_inputs._expected({
            "tasks": gate_inputs.feedback_inputs.PILOT_TASKS,
            "profiles": gate_inputs.feedback_inputs.PROFILES,
            "repeats": gate_inputs.feedback_inputs.REPEATS,
        }))
        grades = public189.load_grades()
        self.assertEqual(len(grades), len(drafts))
        for row in grades:
            _, digest = drafts.pop(gate_inputs._key(row))
            self.assertEqual(row["input_sha256"], digest)
        self.assertEqual(sum(grade_result.is_green(row["grade"]) for row in grades), 69)
        self.assertEqual(sum(row["grade"]["passed"] for row in grades), 15254)
        self.assertEqual(sum(row["grade"]["total"] for row in grades), 16569)
        stages = [stage for task in gate_inputs.load_bank(descriptor)["inputs"].values()
                  for stage in task.values()]
        self.assertEqual(len(stages), 21)
        self.assertEqual(sum(len(stage["witnesses"]) for stage in stages), 50)
        self.assertEqual(sum(len(stage["method_witnesses"]) for stage in stages), 35)

    def test_changed_draft_bank_grade_and_manifest_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "data"
            shutil.copytree(public189.ROOT, root)
            with patch.object(public189, "ROOT", root):
                draft = next(root.glob("scb-*/*.json"))
                for path, read in ((draft, public189.load_drafts),
                                   (root / "bank.json", public189.load_bank),
                                   (root / "grades.json", public189.load_grades),
                                   (root / "manifest.json", public189.manifest)):
                    original = path.read_bytes()
                    path.write_bytes(original + b" ")
                    with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                        read()
                    path.write_bytes(original)

    def test_registration_is_historical_and_does_not_open_drafts_or_grades(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(public189, "load_drafts", side_effect=AssertionError), \
                patch.object(public189, "load_grades", side_effect=AssertionError):
            plan = Path(temp) / "plan.json"
            self.assertEqual(gate_replay.main(["--register-public", "--plan", str(plan)]), 0)
            descriptor, = json.loads(plan.read_text())["datasets"]
            self.assertEqual(descriptor["public_bundle"], public189.MANIFEST_SHA256)
            self.assertTrue(descriptor["coverage_seventh"])
            self.assertNotIn("source", descriptor)
            self.assertEqual(descriptor["evaluation_role"], "development")
            full = Path(temp) / "full.json"
            self.assertEqual(gate_replay.main(["--register-public", "--coverage-seventh", "--plan", str(full)]), 0)
            self.assertEqual(plan.read_bytes(), full.read_bytes())
            legacy = Path(temp) / "legacy.json"
            self.assertEqual(gate_replay.main(["--register-public", "--legacy", "--plan", str(legacy)]), 0)
            self.assertEqual(json.loads(legacy.read_text())["datasets"], [public189.descriptor()])
            older = Path(temp) / "older.json"
            self.assertEqual(gate_replay.main(["--register-public", "--coverage", "--plan", str(older)]), 0)
            self.assertNotIn("coverage_seventh", json.loads(older.read_text())["datasets"][0])
            with self.assertRaisesRegex(ValueError, "registration differs"):
                gate_inputs.load_bank(dict(descriptor, public_bundle="wrong"))
            with self.assertRaisesRegex(ValueError, "original conditions"):
                gate_inputs.load_bank(dict(descriptor, clarifications="v4"))

    def test_summary_checks_the_frozen_receipt_and_reports_only_observed_signals(self):
        grades = public189.load_grades()
        rows = []
        for row in grades:
            identity = {**feedback_run.key(row), "dataset": "historical", "source": "base",
                        "component": "public", "check": "ordinary", "applicable": True}
            red = not grade_result.is_green(row["grade"])
            rows.append({**identity, "observed": red, "status": "caught" if red else "ok",
                         "signals": [], "executions": 1})
        payload = {"planned": rows, "observations": rows, "grades": [
            {**row, "dataset": "historical"} for row in grades], "blocked": {}}
        receipt = {"payload": payload, "payload_sha256": feedback_run.fingerprint(payload)}
        with tempfile.TemporaryDirectory() as temp, patch("builtins.print") as output:
            path = Path(temp) / "observations.json"
            path.write_text(json.dumps(receipt))
            public189.summarize_capture(path.parent)
            counts = json.loads(output.call_args.args[0])["observed_signals_on_drafts"]
            self.assertEqual(counts["full"], {"red": 120, "green": 0})
            self.assertNotIn("contributions", json.loads(output.call_args.args[0]))
            with patch.object(public189.slop, "grade", side_effect=AssertionError):
                public189.summarize_capture(path.parent, contributions=True)
            detailed = json.loads(output.call_args.args[0])
            self.assertEqual(detailed["observed_signals_on_drafts"], counts)
            self.assertEqual(detailed["contributions"]["public"]["observed"], counts["full"])
            payload["observations"] = rows[:-1]
            path.write_text(json.dumps(receipt))
            with self.assertRaisesRegex(ValueError, "Changed capture"):
                public189.summarize_capture(path.parent)

    def test_regrade_flags_a_changed_result_even_when_both_are_red(self):
        pair = {"task": {}, "task_id": "sample", "checkpoint": 1, "profile": "current",
                "repeat": 1, "input": {"draft_files": {"main.py": ""}}}
        grade = {"status": "tested", "passed": 1, "total": 3, "skipped": 0}
        with patch.object(public189.slop, "verify_source"), \
                patch.object(public189.slop, "pin_images"), \
                patch.object(gate_inputs, "load_pairs", return_value=[pair]), \
                patch.object(gate_inputs, "load_grades", return_value=[{"grade": grade}]), \
                patch.object(public189.slop, "grade", return_value=dict(grade, passed=2)), \
                patch("builtins.print") as output:
            self.assertEqual(public189.regrade(1), 1)
            self.assertEqual(public189.regrade(1, compare_groups=True), 0)
            report = json.loads(output.call_args.args[0])
            self.assertEqual(report["mismatches"], [{"draft": feedback_run.key(pair),
                                                    "archived": grade, "actual": dict(grade, passed=2)}])
            self.assertEqual(report["group_changes"], [])
            with patch.object(public189.slop, "grade", return_value=dict(grade, passed=3)):
                self.assertEqual(public189.regrade(1, compare_groups=True), 1)
            self.assertEqual(json.loads(output.call_args.args[0])["group_changes"], [feedback_run.key(pair)])
