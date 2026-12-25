"""Consolidated comparison, completeness and correction provenance tests."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import compare_full as comparison


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def corpus():
    tasks = ({"id": "single", "group": "ex-go", "stages": 1},
             {"id": comparison.DAG_TASK, "group": "slop", "stages": 3})
    stages = [{"task": task["id"], "checkpoint": number,
               "regression": "official_failure" if number == 1 else None}
              for task in tasks for number in range(1, task["stages"] + 1)]
    return {"tasks": list(tasks), "stages": stages, "skill_revision": "baseline-rev", "model": "model", "effort": "medium"}


def root_manifest(arm, scope, tasks):
    return {"arm": arm, "scope": scope, "tasks": tasks, "client": "codex", "model": "model", "effort": "medium",
            "skill_sha": "none" if arm == "vanilla" else "baseline-rev",
            "skill_digest": {"vanilla": "none", "baseline": "b", "current": "c"}[arm],
            "provenance": {"local_runner": {"diagnostic.py": "same", "slop.py": scope},
                           "system": "system", "slop_archive_sha256": "pin", "slop_image_ids": {"default": "image"}}}


def finding(severity):
    return {"severity": severity, "category": "contract", "location": "main.py",
            "scenario": "input", "consequence": "wrong result", "minimal_change": "fix"}


def write_stage(root, task, number, grade, alias_prefix="original", findings=None):
    folder = root / "tasks" / task / str(number)
    initial = {"findings": findings or [], "strength": "reviewed"}
    alias = f"{alias_prefix}-{task}-{number}"
    write(folder / "input.json", {"requirement": "public task", "files": {"main.py": f"candidate-{number-1}"}})
    write(folder / "candidate.json", {"files": {"main.py": f"candidate-{number}"}, "invalid": None})
    write(folder / "grade.json", grade)
    write(folder / "result.json", {"outcome": grade["status"], "identity": alias, "initial": initial, "second": None})
    write(folder / "writer.json", {"usage": {"input_tokens": 30, "output_tokens": 1}})
    write(root / "blind" / f"{alias}.json", {"answer": initial, "usage": {"input_tokens": 40, "output_tokens": 2}})


def grade(passed, total=2):
    return {"status": "tested", "passed": passed, "total": total, "environment": "image"}


def prepare(base, data):
    roots = {}
    for arm in comparison.ARMS:
        for scope in comparison.SCOPES:
            roots[arm, scope] = root = base / f"{arm}-{scope}"
            write(root / "manifest.json", root_manifest(arm, scope, data["tasks"]))
        write_stage(roots[arm, "host"], "single", 1, grade(1 if arm == "current" else 2))
        for number in range(1, 4):
            write_stage(roots[arm, "slop"], comparison.DAG_TASK, number, grade(0))
    return roots


class FullComparisonTest(unittest.TestCase):
    def test_mixed_author_workflow_is_rejected(self):
        with TemporaryDirectory() as path:
            data = corpus()
            roots = prepare(Path(path), data)
            manifest_path = roots["current", "host"] / "manifest.json"
            manifest = comparison.read_json(manifest_path)
            write(manifest_path, manifest | {"author_workflow": "plan"})
            with self.assertRaisesRegex(ValueError, "Author workflow mismatch"):
                comparison.verify_full_manifests(roots, data)

    def test_full_report_refuses_mixed_providers_across_scopes(self):
        for slop_client, slop_endpoint in (("codex", None), ("deepclaude", "https://a.test/anthropic"), ("dsh", "https://b.test/anthropic")):
            with self.subTest(client=slop_client, endpoint=slop_endpoint), TemporaryDirectory() as path:
                data = corpus()
                roots = prepare(Path(path), data)
                for (arm, scope), root in roots.items():
                    manifest_path = root / "manifest.json"
                    manifest = comparison.read_json(manifest_path)
                    manifest["client"] = "dsh" if scope == "host" else slop_client
                    manifest["provenance"]["endpoint"] = "https://a.test/anthropic" if scope == "host" else slop_endpoint
                    write(manifest_path, manifest)
                with self.assertRaisesRegex(ValueError, "Client or endpoint differs"):
                    comparison.verify_full_manifests(roots, data)

    def test_partial_matched_stage_and_original_regression_metrics(self):
        with TemporaryDirectory() as path:
            data = corpus()
            roots = prepare(Path(path), data)
            (roots["current", "slop"] / "tasks" / comparison.DAG_TASK / "3" / "result.json").unlink()
            result = comparison.consolidate(roots, data)
            totals = result["groups"]["all"]
            self.assertEqual(4, totals["expected"])
            self.assertEqual(3, totals["matched"])
            self.assertEqual(1, totals["arms"]["current"]["missing"])
            self.assertEqual(6, totals["arms"]["current"]["checks_total"])
            self.assertEqual(1, totals["current_vs"]["baseline"]["loss"])
            self.assertEqual(1, len(result["current_worse"]))
            self.assertEqual(2, result["groups"]["original_failures"]["matched"])
            self.assertEqual(6, totals["arms"]["current"]["usage_completed_stage_receipts"]["calls"])
            self.assertEqual(210, totals["arms"]["current"]["usage_completed_stage_receipts"]["input_tokens"])
            self.assertNotIn(path, json.dumps(result))

    def test_mixed_denominators_and_invalid_are_explicit(self):
        with TemporaryDirectory() as path:
            data = corpus()
            roots = prepare(Path(path), data)
            write_stage(roots["baseline", "host"], "single", 1, grade(2, 3))
            write_stage(roots["vanilla", "slop"], comparison.DAG_TASK, 1, {"status": "invalid_submission"})
            result = comparison.consolidate(roots, data)
            group = result["groups"]["all"]
            self.assertEqual(2, group["matched_comparable_check_stages"])
            self.assertEqual(1, group["current_vs"]["baseline"]["incomparable"])
            self.assertEqual(1, group["arms"]["vanilla"]["invalid_matched"])
            self.assertEqual(4, group["arms"]["current"]["checks_total"])

    def test_skip_is_incomparable_and_failed_suite_is_not_green(self):
        with TemporaryDirectory() as path:
            data = corpus()
            roots = prepare(Path(path), data)
            write_stage(roots["current", "host"], "single", 1, grade(2) | {"skipped": 1})
            result = comparison.consolidate(roots, data)["groups"]["ex-go"]
            self.assertEqual(0, result["arms"]["current"]["green_matched"])
            self.assertEqual(0, result["matched_comparable_check_stages"])
            self.assertEqual(1, result["current_vs"]["baseline"]["incomparable"])
            write_stage(roots["current", "host"], "single", 1, grade(2) | {"suite_ok": False})
            result = comparison.consolidate(roots, data)["groups"]["ex-go"]
            self.assertEqual(0, result["arms"]["current"]["green_matched"])
            self.assertEqual(1, result["current_vs"]["baseline"]["loss"])

    def test_completed_stage_requires_corroboration_of_critical_and_hypothesis(self):
        for severity in ("critical", "hypothesis"):
            with self.subTest(severity=severity), TemporaryDirectory() as path:
                root = Path(path)
                write_stage(root, "single", 1, grade(2), findings=[finding(severity)])
                with self.assertRaisesRegex(ValueError, "Missing required corroboration"):
                    comparison.completed_receipt(root, "single", 1)

    def test_completed_stage_rejects_matching_but_malformed_verdict(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            write_stage(root, "single", 1, grade(2))
            marker = root / "tasks/single/1/result.json"
            result = comparison.read_json(marker)
            result["initial"] = None
            write(marker, result)
            write(root / "blind" / f"{result['identity']}.json", {"answer": None})
            with self.assertRaisesRegex(ValueError, "Invalid blind verdict"):
                comparison.completed_receipt(root, "single", 1)

    def test_completed_stage_rejects_invalid_official_counts(self):
        for malformed in (grade(2, 1), grade(0, 0), grade(True, 1), grade(1) | {"status": "unknown"}):
            with self.subTest(grade=malformed), TemporaryDirectory() as path:
                root = Path(path)
                write_stage(root, "single", 1, malformed)
                with self.assertRaisesRegex(ValueError, "official"):
                    comparison.completed_receipt(root, "single", 1)

    def test_completed_stage_rejects_missing_author_fields(self):
        for name, value in (("input.json", {"files": {}}), ("candidate.json", {"files": {}})):
            with self.subTest(name=name), TemporaryDirectory() as path:
                root = Path(path)
                write_stage(root, "single", 1, grade(2))
                write(root / "tasks/single/1" / name, value)
                with self.assertRaisesRegex(ValueError, "Missing author"):
                    comparison.completed_receipt(root, "single", 1)

    def test_completed_stage_requires_input_and_candidate(self):
        for name in ("input.json", "candidate.json"):
            with self.subTest(name=name), TemporaryDirectory() as path:
                root = Path(path)
                write_stage(root, "single", 1, grade(2))
                (root / "tasks/single/1" / name).unlink()
                with self.assertRaisesRegex(ValueError, f"Completed stage lacks {name}"):
                    comparison.completed_receipt(root, "single", 1)

    def test_rejected_author_receipt_cannot_be_graded_as_accepted(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            write_stage(root, "single", 1, grade(2))
            write(root / "tasks/single/1/candidate.json", {"files": {}, "invalid": "bad path"})
            with self.assertRaisesRegex(ValueError, "Rejected author receipt"):
                comparison.completed_receipt(root, "single", 1)
            # A grader may independently reject an accepted author submission.
            write_stage(root, "single", 1, {"status": "invalid_submission"})
            self.assertIsNotNone(comparison.completed_receipt(root, "single", 1))

    def test_blind_alias_is_checked_when_recorded(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            write_stage(root, "single", 1, grade(2))
            folder = root / "tasks/single/1"
            write(folder / "anonymous.json", {"id": "different"})
            with self.assertRaisesRegex(ValueError, "Blind receipt identity differs"):
                comparison.completed_receipt(root, "single", 1)
            result = comparison.read_json(folder / "result.json")
            result["identity"] = "../outside"
            write(folder / "result.json", result)
            with self.assertRaisesRegex(ValueError, "Invalid blind receipt identity"):
                comparison.completed_receipt(root, "single", 1)

    def test_usage_includes_author_preflight_receipt(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            write_stage(root, "single", 1, grade(2))
            write(root / "tasks/single/1/preflight.json", {"usage": {"input_tokens": 15}})
            receipt = comparison.completed_receipt(root, "single", 1)
            usage = comparison.model_usage([(receipt, receipt)])
            self.assertEqual(usage["calls"], 3)
            self.assertEqual(usage["input_tokens"], 85)

    def test_reject_incompatible_provenance(self):
        with TemporaryDirectory() as path:
            data = corpus()
            roots = prepare(Path(path), data)
            p = roots["current", "slop"] / "manifest.json"
            changed = comparison.read_json(p)
            changed["provenance"]["system"] = "different"
            write(p, changed)
            with self.assertRaisesRegex(ValueError, "provenance differs"):
                comparison.consolidate(roots, data)

    def test_dag_overlay_replaces_only_grading_and_keeps_original_totals(self):
        with TemporaryDirectory() as path:
            data = corpus()
            root = Path(path)
            roots = prepare(root, data)
            overlays = {}
            for arm in comparison.ARMS:
                overlays[arm] = overlay = root / f"corrected-{arm}"
                manifest = root_manifest(arm, "slop", data["tasks"])
                manifest["task_filter"] = [comparison.DAG_TASK]
                manifest["provenance"]["local_runner"]["slop.py"] = "fixed"
                write(overlay / "manifest.json", manifest)
                for number in range(1, 4):
                    write_stage(overlay, comparison.DAG_TASK, number, grade(2), alias_prefix="corrected")
            result = comparison.consolidate(roots, data, overlays)
            self.assertTrue(result["dag_correction_applied"])
            self.assertEqual(3, result["groups"]["slop"]["arms"]["current"]["green_matched"])
            self.assertEqual(0, result["groups_before_dag_correction"]["slop"]["arms"]["current"]["green_matched"])
            self.assertEqual(9, result["groups"]["slop"]["arms"]["current"]["usage_completed_stage_receipts"]["calls"])
            for overlay in overlays.values():
                manifest_path = overlay / "manifest.json"
                manifest = comparison.read_json(manifest_path)
                manifest["provenance"]["docker_resources"] = {"cpus": 1}
                write(manifest_path, manifest)
            with self.assertRaisesRegex(ValueError, "changed environment field docker_resources"):
                comparison.consolidate(roots, data, overlays)
            for overlay in overlays.values():
                manifest_path = overlay / "manifest.json"
                manifest = comparison.read_json(manifest_path)
                del manifest["provenance"]["docker_resources"]
                write(manifest_path, manifest)
            changed = overlays["current"] / "tasks" / comparison.DAG_TASK / "3" / "candidate.json"
            write(changed, {"files": {"main.py": "different"}, "invalid": None})
            with self.assertRaisesRegex(ValueError, "changed candidate.json"):
                comparison.consolidate(roots, data, overlays)

    def test_review_findings_separate_from_official_outcome(self):
        with TemporaryDirectory() as path:
            data = corpus()
            roots = prepare(Path(path), data)
            write_stage(roots["current", "host"], "single", 1, grade(1), findings=[finding("minor")])
            write_stage(roots["baseline", "host"], "single", 1, grade(2), findings=[finding("major")])
            result = comparison.consolidate(roots, data)
            group = result["groups"]["ex-go"]
            self.assertEqual(1, group["current_vs"]["baseline"]["loss"])
            self.assertEqual(1, group["primary_judge_current_vs"]["baseline"]["fewer"])


if __name__ == "__main__":
    unittest.main()
