"""Regression cases for four-profile comparison and normalized task weighting."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import diagnostic_results as results
import compare_full
import design_compare
import report_diagnostic


def grade(passed, total=1, **extra):
    return {"status": "tested", "passed": passed, "total": total, **extra}


class AggregateTests(unittest.TestCase):
    def test_long_chain_does_not_overweight_task_macro(self):
        keys = {("long", 1), ("long", 2), ("long", 3), ("short", 1)}
        v2 = {key: grade(int(key[0] == "long")) for key in keys}
        v3 = {key: grade(int(key[0] == "short")) for key in keys}
        result = results.summarize_group(keys, {"v2": v2, "v3": v3})
        self.assertEqual(result["matched_stages"], 4)
        self.assertEqual(result["fully_normalized_tasks"], 2)
        self.assertEqual(result["profiles"]["v2"]["normalized_pass_fraction"], {"stage": .75, "task": .5})
        self.assertEqual(result["profiles"]["v3"]["normalized_pass_fraction"], {"stage": .25, "task": .5})
        self.assertEqual(results.paired(keys, v3, v2), {"win": 1, "loss": 3, "tie": 0, "incomparable": 0})

    def test_unequal_denominator_and_skipped_excluded_invalid_counts_zero(self):
        keys = {(name, 1) for name in ("equal", "different", "skipped", "invalid")}
        v2 = {("equal", 1): grade(1, 2), ("different", 1): grade(1, 2),
              ("skipped", 1): grade(1, 2), ("invalid", 1): grade(2, 2)}
        v3 = {("equal", 1): grade(2, 2), ("different", 1): grade(2, 3),
              ("skipped", 1): grade(2, 2, skipped=1), ("invalid", 1): {"status": "invalid_submission"}}
        result = results.summarize_group(keys, {"v2": v2, "v3": v3})
        self.assertEqual(result["matched_stages"], 4)
        self.assertEqual(result["equal_denominator_stages"], 1)
        self.assertEqual(result["normalized_stages"], 2)
        self.assertEqual(result["profiles"]["v2"]["checks_passed_equal_denominator"], 1)
        self.assertEqual(result["profiles"]["v3"]["checks_passed_equal_denominator"], 2)
        self.assertEqual(result["profiles"]["v2"]["normalized_pass_fraction"]["stage"], .75)
        self.assertEqual(result["profiles"]["v3"]["normalized_pass_fraction"]["stage"], .5)
        self.assertEqual(results.paired(keys, v3, v2), {"win": 1, "loss": 1, "tie": 0, "incomparable": 2})

    def test_missing_stage_keeps_observed_and_paired_counts_distinct(self):
        keys = {("task", 1), ("task", 2), ("other", 1)}
        v2 = {key: grade(1) for key in keys}
        v3 = {("task", 1): grade(0), ("other", 1): grade(1)}
        result = results.summarize_group(keys, {"v2": v2, "v3": v3})
        self.assertEqual(result["matched_stages"], 2)
        self.assertEqual(result["normalized_tasks"], 2)
        self.assertEqual(result["fully_normalized_tasks"], 1)
        self.assertEqual(result["profiles"]["v2"]["green_observed"], 3)
        self.assertEqual(result["profiles"]["v2"]["green_matched"], 2)
        self.assertEqual(result["profiles"]["v3"]["missing"], 1)
        self.assertEqual(results.paired(keys, v3, v2), {"win": 0, "loss": 1, "tie": 1, "incomparable": 0})

    def test_failed_runtime_suite_does_not_count_as_green(self):
        key = ("stage", 1)
        v2, v3 = {key: grade(1)}, {key: grade(1, suite_ok=False)}
        result = results.summarize_group({key}, {"v2": v2, "v3": v3})
        self.assertEqual(result["profiles"]["v3"]["green_matched"], 0)
        self.assertEqual(result["profiles"]["v3"]["normalized_pass_fraction"]["stage"], 1)
        self.assertEqual(results.paired({key}, v3, v2)["loss"], 1)

    def test_invalid_tested_receipt_cannot_be_hidden_by_skip_filter(self):
        for malformed in (grade(3, 2), grade(True, 2), grade(1, 2, skipped=-1)):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                results.comparable_normalized([malformed, grade(1)])

    def test_empty_pair_has_no_macro(self):
        result = results.summarize_group({("stage", 1)}, {"v2": {}, "v3": {}})
        self.assertEqual(result["normalized_stages"], 0)
        self.assertEqual(result["profiles"]["v2"]["normalized_pass_fraction"], {"stage": None, "task": None})


class LoadRunsSeriesTest(unittest.TestCase):
    def test_load_runs_rejects_roots_from_different_clients(self):
        import json as _json
        with TemporaryDirectory() as folder:
            root = Path(folder)
            common = {"skill_sha": "s", "model": "m", "effort": "low",
                      "tasks": [], "scope": "host", "client": "codex"}
            first, second = root / "first", root / "second"
            for name, extra in (("first", {}),
                                ("second", {"client": "dsh",
                                            "provenance": {"endpoint": "https://a.test/anthropic"}})):
                target = first if name == "first" else second
                target.mkdir()
                (target / "manifest.json").write_text(_json.dumps({**common, **extra}))
            with self.assertRaisesRegex(ValueError, "Разные параметры запуска"):
                report_diagnostic.load_runs([first, second])
            (second / "manifest.json").write_text(_json.dumps(common))
            report_diagnostic.load_runs([first, second])


class DesignSummaryTests(unittest.TestCase):
    def test_design_summary_preserves_missing_and_excludes_evidence_text(self):
        selected = [("one", 1), ("two", 1)]
        manifests = {
            label: {"host": {"arm": arm, "skill_sha": label, "skill_digest": label}}
            for label, arm in (("vanilla", "vanilla"), ("baseline", "baseline"), ("v3", "current"))
        }
        identities = {
            arm: [arm, label, label]
            for arm, label in (("vanilla", "vanilla"), ("baseline", "baseline"), ("current", "v3"))
        }
        manifest = {"selection": [list(key) for key in selected], "identities": identities,
                    "model": "same", "effort": "medium", "corpus_sha256": "hash"}
        score = {criterion: 3 for criterion in design_compare.CRITERIA}
        stage = {"task": "one", "stage": 1, "all_green": True,
                 "scores": {arm: {**score, "evidence": "unpublished detail"} for arm in identities}}
        summary = {**design_compare.summary([stage]), "selected": 2,
                   "missing": [["two", 1]], "errors": [], "stages": [stage]}
        corpus = {"model": "same", "effort": "medium"}
        with TemporaryDirectory() as name, patch.object(design_compare, "selected", return_value=selected):
            folder = Path(name)
            (folder / "manifest.json").write_text(json.dumps(manifest))
            path = folder / "summary.json"
            path.write_text(json.dumps(summary))
            stages = {}
            records = {}
            for arm, label in (("vanilla", "vanilla"), ("baseline", "baseline"), ("current", "v3")):
                candidate_folder = folder / label
                candidate_folder.mkdir()
                material = {"requirement": "public task", "files": {"main.py": "starter"}}
                candidate = {"files": {"main.py": label}, "invalid": None}
                (candidate_folder / "input.json").write_text(json.dumps(material))
                (candidate_folder / "candidate.json").write_text(json.dumps(candidate))
                receipt = compare_full.Receipt(folder, candidate_folder, grade(1), {})
                stages[label] = {("one", 1): (receipt, receipt)}
                records[arm] = {"requirement": material["requirement"], "previous": material["files"],
                                "files": candidate["files"], "grade": receipt.grade}
            case = folder / "cases/one/1"
            case.mkdir(parents=True)
            assignment = design_compare.blind_order("design:one:1")
            (case / "assignment.json").write_text(json.dumps(assignment))
            assessment_path = case / "assessment.json"
            assessment = {"prompt_sha256": design_compare.model.digest(design_compare.prompt(records, assignment)),
                          "answer": {alias: stage["scores"][arm] for alias, arm in assignment.items()}}
            assessment_path.write_text(json.dumps(assessment))
            report = results.design_summary(folder, corpus, "hash", manifests, "v3", stages)
            self.assertEqual(report["matched"], 1)
            self.assertEqual(report["missing"], 1)
            self.assertEqual(report["all_green_matched"], 1)
            self.assertNotIn("unpublished detail", json.dumps(report))
            summary["matched"] = 2
            path.write_text(json.dumps(summary))
            with self.assertRaisesRegex(ValueError, "summary differs"):
                results.design_summary(folder, corpus, "hash", manifests, "v3", stages)
            summary["matched"] = 1
            path.write_text(json.dumps(summary))
            original_hash = assessment["prompt_sha256"]
            assessment["prompt_sha256"] = "wrong"
            assessment_path.write_text(json.dumps(assessment))
            with self.assertRaisesRegex(ValueError, "prompt does not match"):
                results.design_summary(folder, corpus, "hash", manifests, "v3", stages)
            assessment["prompt_sha256"] = original_hash
            assessment["answer"] = {alias: dict(score) for alias, score in assessment["answer"].items()}
            assessment["answer"][next(iter(assignment))]["boundaries"] = 2
            assessment_path.write_text(json.dumps(assessment))
            with self.assertRaisesRegex(ValueError, "scores differ from blind receipt"):
                results.design_summary(folder, corpus, "hash", manifests, "v3", stages)
            (case / "assignment.json").write_text(json.dumps({next(iter(assignment)): "wrong"}))
            with self.assertRaisesRegex(ValueError, "blind assignment differs"):
                results.design_summary(folder, corpus, "hash", manifests, "v3", stages)


if __name__ == "__main__":
    unittest.main()
