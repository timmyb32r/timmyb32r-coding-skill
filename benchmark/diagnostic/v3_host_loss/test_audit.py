"""Regression tests for the remaining-host audit's evidence and scope checks."""

import json
from pathlib import Path
import tempfile
import unittest

from v3_host_loss.audit import ARMS, DECISIONS, audit, decision_for, validate_manifests
from v3_host_loss.replay_witnesses import load_witnesses


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class AuditTests(unittest.TestCase):
    def setup_runs(self, root):
        tasks = [
            {"id": "ex-go-allergies", "group": "ex-go", "lang": "go", "stages": 1},
            {"id": "other", "group": "ex-python", "lang": "python", "stages": 1},
        ]
        manifests = {}
        roots = {}
        for arm in ARMS:
            roots[arm] = root / arm
            manifest = {
                "scope": "host", "tasks": tasks, "arm": "baseline" if arm == "baseline" else "current",
                "model": "same", "effort": "medium", "provenance": {"runner": "same"},
                "skill_sha": arm, "skill_digest": arm,
            }
            if arm == "v3":
                manifest["task_filter"] = ["ex-go-allergies", "other"]
            manifests[arm] = manifest
            write(roots[arm] / "manifest.json", manifest)
        return roots, manifests

    def stage(self, root, task, passed=2, selftest=True, files=None):
        folder = root / "tasks" / task / "1"
        write(folder / "input.json", {"requirement": "public task", "files": files or {"code": "starter"}})
        write(folder / "candidate.json", {"files": {"code": "candidate"}, "invalid": None})
        write(folder / "grade.json", {"status": "tested", "passed": passed, "total": 2, "selftest": selftest})
        verdict = {"findings": [], "strength": "reviewed"}
        write(folder / "result.json", {"identity": task, "outcome": "tested", "initial": verdict, "second": None})
        write(root / "blind" / f"{task}.json", {"answer": verdict})

    def test_frozen_audit_covers_every_selected_task_and_adverse_minor_finding(self):
        folder = Path(__file__).parent
        frozen = json.loads((folder / "audit.json").read_text())
        self.assertEqual(frozen["completed"], frozen["selected"])
        self.assertEqual(frozen["missing"], [])
        self.assertEqual(len({row["task"] for row in frozen["rows"]}), frozen["selected"])
        expected = {
            (row["task"], finding["ordinal"]): (finding["sha256"],
                row["scores"]["v3"]["candidate_sha256"], row["scores"]["v3"]["grade_sha256"])
            for row in frozen["rows"] if row["minor_only_adverse"]
            for finding in row["minor_finding_receipts"]
        }
        annotations = json.loads((folder / "minor_annotations.json").read_text())["annotations"]
        actual = {
            (row["task"], row["ordinal"]): (row["finding_sha256"], row["candidate_sha256"], row["grade_sha256"])
            for row in annotations
        }
        self.assertEqual(len(actual), len(annotations))
        self.assertEqual(actual, expected)
        for row in frozen["rows"]:
            if "audit" in row:
                self.assertEqual(decision_for(row["task"], row["scores"]["v3"]), row["audit"])

    def test_recorded_rest_witness_proves_only_v2_passed(self):
        folder = Path(__file__).parent
        witnesses = {row["id"]: row for row in load_witnesses()}
        receipt = json.loads((folder / "witness_results.json").read_text())
        self.assertTrue(receipt["python_image_id"].startswith("sha256:"))
        results = receipt["results"]
        self.assertEqual({row["arm"]: row["status"] for row in results},
                         {"baseline": "failed", "v2": "passed", "v3": "failed"})
        for row in results:
            self.assertEqual(row["task"], witnesses[row["id"]]["task"])
            self.assertEqual(row["test_sha256"], witnesses[row["id"]]["test_sha256"])

    def test_partial_scope_keeps_missing_and_selftest_separate(self):
        with tempfile.TemporaryDirectory() as name:
            roots, _ = self.setup_runs(Path(name))
            for arm, root in roots.items():
                self.stage(root, "ex-go-allergies", selftest=arm != "v3")
            result = audit(roots)
            self.assertEqual(result["completed"], 1)
            self.assertEqual(result["missing"], ["other"])
            self.assertEqual(result["official_comparison"]["baseline"], {"tie": 1})
            self.assertEqual(result["audit_counts"], {"pending_verification": 1})
            self.assertEqual(result["rows"][0]["selftest_loss_to"], ["baseline", "v2"])

    def test_confirmed_decision_is_bound_to_exact_receipt(self):
        task = "ex-go-allergies"
        expected = DECISIONS[task]
        self.assertEqual(decision_for(task, expected)["classification"], "confirmed_selftest_compile_error")
        changed = {**expected, "candidate_sha256": "different"}
        self.assertEqual(decision_for(task, changed)["classification"], "pending_verification")

    def test_unknown_losses_are_not_marked_confirmed(self):
        with tempfile.TemporaryDirectory() as name:
            roots, _ = self.setup_runs(Path(name))
            for arm, root in roots.items():
                self.stage(root, "other", passed=1 if arm == "v3" else 2)
            result = audit(roots)
            self.assertEqual(result["official_comparison"]["baseline"], {"loss": 1})
            self.assertEqual(result["audit_counts"], {"pending_verification": 1})

    def test_incompatible_inputs_are_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            roots, _ = self.setup_runs(Path(name))
            for arm, root in roots.items():
                self.stage(root, "other", files={"code": "different" if arm == "v3" else "same"})
            with self.assertRaisesRegex(ValueError, "Input differs"):
                audit(roots)

    def test_different_runner_or_source_scope_is_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            _, manifests = self.setup_runs(Path(name))
            manifests["v3"]["provenance"] = {"runner": "different"}
            with self.assertRaisesRegex(ValueError, "runner provenance"):
                validate_manifests(manifests)
            manifests["v3"]["provenance"] = manifests["baseline"]["provenance"]
            manifests["v3"]["task_filter"] = ["not-in-scope"]
            with self.assertRaisesRegex(ValueError, "task subset"):
                validate_manifests(manifests)


if __name__ == "__main__":
    unittest.main()
