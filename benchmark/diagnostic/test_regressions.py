"""Check failure selection, full ancestry and non-green accounting."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import regressions
from unittest.mock import patch


class CodexFixtureMixin:
    """The archived fixtures predate clients and belong to the Codex series."""

    def setUp(self):
        self._client = patch.object(regressions.diagnostic.model, "CLIENT", "codex")
        self._client.start()
        self.addCleanup(self._client.stop)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def sample_corpus():
    tasks = [{"id": "chain", "group": "slop", "stages": 4},
             {"id": "exercise", "group": "ex-go", "stages": 1},
             {"id": "clean", "group": "ex-python", "stages": 1}]
    stages = []
    for task in tasks:
        for number in range(1, task["stages"] + 1):
            kind = {("chain", 2): "official_failure", ("chain", 4): "official_failure",
                    ("exercise", 1): "invalid_submission", ("chain", 3): "judge_only"}.get((task["id"], number))
            stages.append({"task": task["id"], "checkpoint": number, "source": task["group"],
                           "regression": kind, "grade": {"total": 2}})
    return {"tasks": tasks, "stages": stages, "model": "model", "effort": "medium"}


def write_manifest(root, corpus, scope, arm="current"):
    write(root / "manifest.json", {"tasks": corpus["tasks"], "arm": arm,
                                  "model": corpus["model"], "effort": corpus["effort"], "client": "codex",
                                  "skill_sha": "sha", "skill_digest": "digest", "scope": scope})


def write_stage(root, task, number, before, after, grade=None):
    stage = root / "tasks" / task / str(number)
    write(stage / "input.json", {"requirement": "public task", "files": {"source": before}})
    write(stage / "candidate.json", {"files": {"source": after}, "invalid": None})
    if grade is not None:
        write(stage / "grade.json", grade)


def complete_supplemental_runs(root, corpus):
    for profile, prefix in (("v2", "current"), ("v3", "v3-full")):
        for scope in ("host", "slop"):
            run = root / f"{prefix}-{scope}"
            write_manifest(run, corpus, scope)
            manifest_path = run / "manifest.json"
            manifest = regressions.read_json(manifest_path)
            manifest.update(skill_digest=profile, provenance={"runner": scope})
            write(manifest_path, manifest)
            for task in corpus["tasks"]:
                if (task["group"] == "slop") != (scope == "slop"):
                    continue
                previous = "starter"
                for number in range(1, task["stages"] + 1):
                    key = task["id"], number
                    bad = key == ("chain", 1) or (profile == "v3" and key in (("chain", 3), ("clean", 1)))
                    grade = {"status": "tested", "passed": 0 if bad else 2, "total": 2}
                    if profile == "v3" and key == ("clean", 1):
                        grade = {"status": "invalid_submission"}
                    current = f"candidate-{number}"
                    write_stage(run, task["id"], number, previous, current, grade)
                    folder = run / "tasks" / task["id"] / str(number)
                    verdict = {"findings": [], "strength": "reviewed"}
                    alias = f"{task['id']}-{number}"
                    write(folder / "result.json", {"identity": alias, "outcome": grade["status"],
                                                   "initial": verdict, "second": None})
                    write(run / "blind" / f"{alias}.json", {"answer": verdict})
                    previous = current


class SupplementalTests(CodexFixtureMixin, unittest.TestCase):
    def test_exact_union_preserves_historical_report_and_whole_chains(self):
        corpus = sample_corpus()
        with TemporaryDirectory() as name:
            root = Path(name)
            complete_supplemental_runs(root, corpus)
            supplemental = regressions.build_supplemental(corpus, root)
            self.assertEqual(regressions.build_supplemental(corpus, root), supplemental)
            self.assertEqual(regressions.validate_supplemental(corpus, supplemental),
                             {("chain", 1), ("chain", 3), ("clean", 1)})
            self.assertEqual(supplemental["profiles"]["v2"]["new_non_green"], 1)
            self.assertEqual(supplemental["profiles"]["v3"]["new_non_green"], 3)
            self.assertEqual(regressions.plan(corpus)["target_stages"], 3)
            selected = regressions.plan(corpus, supplemental)
            self.assertEqual(selected, {"tasks": ["chain", "clean", "exercise"], "target_stages": 6, "replay_stages": 6})
            command = regressions.replay_command(corpus, "current", Path("output"), 2, supplemental=supplemental)
            self.assertEqual(command[-6:], ["--task", "chain", "--task", "clean", "--task", "exercise"])
            roots = [root / "current-host", root / "current-slop"]
            historical = regressions.report(corpus, roots)
            extended = regressions.report(corpus, roots, supplemental)
            self.assertEqual(extended["counts"], historical["counts"])
            self.assertEqual(extended["stages"], historical["stages"])
            self.assertEqual(extended["supplemental_counts"], {"passed": 2, "failed": 1, "missing": 0})

    def test_missing_canonical_receipt_and_tampered_index_are_rejected(self):
        corpus = sample_corpus()
        with TemporaryDirectory() as name:
            root = Path(name)
            complete_supplemental_runs(root, corpus)
            supplemental = regressions.build_supplemental(corpus, root)
            supplemental["stages"][0]["failed_profiles"] = []
            with self.assertRaisesRegex(ValueError, "no matching failure"):
                regressions.validate_supplemental(corpus, supplemental)
            missing = root / "v3-full-host/tasks/clean/1/result.json"
            missing.unlink()
            with self.assertRaisesRegex(ValueError, "Missing canonical result"):
                regressions.build_supplemental(corpus, root)

    def test_checked_in_supplemental_index_preserves_all_declared_new_targets(self):
        corpus = regressions.read_json(regressions.ROOT / "corpus.json")
        supplemental = regressions.read_json(regressions.SUPPLEMENTAL_FILE)
        self.assertEqual(len(regressions.validate_supplemental(corpus, supplemental)), 16)
        self.assertEqual(regressions.plan(corpus)["target_stages"], 207)
        self.assertEqual(regressions.plan(corpus, supplemental)["target_stages"], 223)


class RegressionTests(CodexFixtureMixin, unittest.TestCase):
    def test_select_whole_chains_and_ignore_green_tasks(self):
        corpus = sample_corpus()
        selected = regressions.plan(corpus)
        self.assertEqual({"tasks": ["chain", "exercise"], "target_stages": 3, "replay_stages": 5}, selected)
        command = regressions.replay_command(corpus, "current", Path("example-output"), 12)
        self.assertEqual(["--task", "chain", "--task", "exercise"], command[-4:])
        self.assertIn("all", command)
        self.assertIn("-B", command)

    def test_counts_only_official_green_results_with_complete_ancestry(self):
        corpus = sample_corpus()
        with TemporaryDirectory() as folder:
            host, slop = Path(folder) / "host", Path(folder) / "slop"
            write_manifest(host, corpus, "host")
            write_manifest(slop, corpus, "slop")
            write_stage(slop, "chain", 1, "starter", "first")
            write_stage(slop, "chain", 2, "first", "second", {"status": "tested", "passed": 2, "total": 2})
            write_stage(slop, "chain", 3, "second", "third", {"status": "tested", "passed": 2, "total": 2})
            write_stage(host, "exercise", 1, "", "bad", {"status": "invalid_submission"})
            result = regressions.report(corpus, [slop, host])
            self.assertEqual({"passed": 1, "failed": 1, "missing": 1, "pending_verification": 1}, result["counts"])
            write_stage(slop, "chain", 4, "unrelated", "fourth", {"status": "tested", "passed": 2, "total": 2})
            result = regressions.report(corpus, [slop, host])
            self.assertIn("Candidate ancestry differs", result["stages"][-2]["reason"])
            write_stage(slop, "chain", 4, "third", "fourth", {"status": "tested", "passed": 1, "total": 1})
            self.assertEqual(1, regressions.report(corpus, [slop, host])["counts"]["missing"])
            write_stage(slop, "chain", 4, "third", "fourth", {"status": "tested", "passed": 1, "total": 2})
            self.assertEqual(2, regressions.report(corpus, [slop, host])["counts"]["failed"])

    def test_skipped_and_bad_receipts_cannot_pass(self):
        corpus = sample_corpus()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            write_manifest(root, corpus, "host")
            target = {"status": "tested", "passed": 1, "total": 1, "skipped": 1}
            write_stage(root, "exercise", 1, "", "draft", target)
            row = next(r for r in regressions.report(corpus, [root])["stages"] if r["task"] == "exercise")
            self.assertEqual("missing", row["status"])
            write_stage(root, "exercise", 1, "", "draft", {"status": "tested", "passed": True, "total": 2})
            row = next(r for r in regressions.report(corpus, [root])["stages"] if r["task"] == "exercise")
            self.assertEqual("missing", row["status"])
            write_stage(root, "exercise", 1, "", "draft", {"status": "tested", "passed": 2, "total": 2, "suite_ok": False})
            row = next(r for r in regressions.report(corpus, [root])["stages"] if r["task"] == "exercise")
            self.assertEqual("failed", row["status"])
            historical = {"checkpoint": 1, "grade": {"total": 1, "skipped": 1}}
            write_stage(root, "exercise", 1, "", "fixed", {"status": "tested", "passed": 2, "total": 2})
            self.assertEqual("passed", regressions.target_result(historical, root / "tasks/exercise")[0])

    def test_reject_cross_arm_or_overlap(self):
        corpus = sample_corpus()
        with TemporaryDirectory() as folder:
            host, slop = Path(folder) / "host", Path(folder) / "slop"
            write_manifest(host, corpus, "host")
            write_manifest(slop, corpus, "slop", arm="baseline")
            with self.assertRaisesRegex(ValueError, "one arm"):
                regressions.report(corpus, [host, slop])
            write_manifest(slop, corpus, "host")
            with self.assertRaisesRegex(ValueError, "Overlapping"):
                regressions.report(corpus, [host, slop])


if __name__ == "__main__":
    unittest.main()
