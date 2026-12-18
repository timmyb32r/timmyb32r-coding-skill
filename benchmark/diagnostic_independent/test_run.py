import contextlib
import io
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

import build_profiles
import regrade_self_tests
import repair_self_tests
import run


def candidate(code, rules=()):
    return {"code": code, "self_tests": "", "requested_rules": list(rules)}


class RunTest(unittest.TestCase):
    def test_regrade_reads_completed_candidates_once_and_preserves_receipts(self):
        manifest = {"docker_image_id": "image"}
        original = candidate("x = 1")
        revised = {**original, "self_tests": "assert x == 1"}
        with tempfile.TemporaryDirectory() as output:
            source = Path(output)
            folder = source / "receipts" / "task" / "arm" / "1" / "1"
            folder.mkdir(parents=True)
            result = {
                "task": "task", "arm": "arm", "repeat": 1, "checkpoint": 1,
                "manifest_sha256": run.integrity.value_digest(manifest),
                "first": {"candidate_sha256": run.integrity.candidate_digest(original), "grade": run.integrity.grade_from_rows([{"pass": True}], 1)},
                "final": {"candidate_sha256": run.integrity.candidate_digest(revised), "grade": run.integrity.grade_from_rows([{"pass": True}], 1)},
            }
            for path, value in (
                (source / "manifest.json", manifest),
                (folder / "author.retry1.json", {"answer": original}),
                (folder / "details.retry2.json", {"answer": revised}),
                (folder / "result.json", result),
            ):
                path.write_text(json.dumps(value))
            before = (folder / "result.json").read_bytes()
            grade = run.integrity.grade_from_rows([{"pass": True}], 1)
            with patch.object(run.integrity, "image_id", return_value="image"), \
                 patch.object(run, "grade_self_tests", side_effect=[None, grade]) as grade_tests, \
                 patch.object(run.holdout, "SHARED"):
                summary = regrade_self_tests.regrade(source, source / "docker")
            self.assertEqual(summary["counts"]["arm"]["first"], {"passed": 0, "failed": 0, "absent": 1})
            self.assertEqual(summary["counts"]["arm"]["final"], {"passed": 1, "failed": 0, "absent": 0})
            self.assertEqual(grade_tests.call_count, 2)
            self.assertEqual((folder / "result.json").read_bytes(), before)
            tasks = [{"id": "task", "stages": [{"requirement": "public", "checks": ["assert True"]}]}]
            profiles = {"arm": {"guidance": "", "rules": {}}}
            snapshots = list(repair_self_tests.read_snapshots(source, tasks, profiles, "final", result["manifest_sha256"]))
            self.assertEqual(snapshots[0][-2], revised)


    def test_timeout_retry_survives_resumption_and_import(self):
        answer = candidate("x = 1")
        prefix = "Text-only task. No tools, shell, delegation, edits or plan calls. Return JSON directly.\n"
        receipt = {"prompt_sha256": run.model.digest(prefix + "prompt"), "answer": answer}
        with tempfile.TemporaryDirectory() as output:
            source = Path(output) / "source"
            target = Path(output) / "target"
            folder = source / "receipts/task/arm/1/1"
            folder.mkdir(parents=True)
            target.mkdir()
            for root in (source, target):
                (root / "manifest.json").write_text(json.dumps({"runner_sha256": str(root.name)}))
            path = folder / "author.json"
            with patch.object(run.model, "isolated_call", side_effect=[subprocess.TimeoutExpired("codex", 1), receipt]) as call:
                self.assertEqual(run.sample(path, "prompt", {}), answer)
                self.assertEqual(run.sample(path, "prompt", {}), answer)
                run.reuse_authors(source, target)
                self.assertEqual(run.sample(target / "receipts/task/arm/1/1/author.json", "prompt", {}), answer)
                self.assertEqual(call.call_count, 2)
                with self.assertRaisesRegex(ValueError, "input changed"):
                    run.sample(path, "different", {})
            self.assertFalse(path.exists())
            self.assertTrue(path.with_suffix(".retry1.json").exists())

    def test_self_tests_isolate_grader_globals_and_support_unittest_main(self):
        solution = types.ModuleType("solution")
        solution.answer = 42
        source = """
import unittest
result = answer
class Test(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(result, 42)
if __name__ == "__main__":
    unittest.main()
"""
        namespace = {"result": []}
        previous_main = sys.modules["__main__"]
        with patch.dict(sys.modules, {"solution": solution}), patch.object(sys, "argv", ["self_tests.py"]):
            with contextlib.redirect_stderr(io.StringIO()) as stderr:
                exec(run.self_test_script(source), namespace)
            self.assertIn("Ran 1 test", stderr.getvalue())
            self.assertEqual(namespace["result"], [])
            self.assertIs(sys.modules["__main__"], previous_main)
            with self.assertRaises(AssertionError):
                with contextlib.redirect_stderr(io.StringIO()):
                    exec(run.self_test_script(source.replace("42", "41")), namespace)
            self.assertIs(sys.modules["__main__"], previous_main)

    def test_error_helper_supports_both_forms_without_extra_checks(self):
        checks = [
            "with expect_error(ValueError):\n    raise ValueError('bad')",
            "expect_error(lambda: int('bad'))",
        ]
        prepared = run.with_check_helper(checks)
        self.assertEqual(len(prepared), len(checks))
        namespace = {}
        for check in prepared:
            exec(check, namespace)
        with self.assertRaises(AssertionError):
            exec("with expect_error(ValueError):\n    pass", namespace)
        with self.assertRaises(TypeError):
            exec("with expect_error(ValueError):\n    raise TypeError", namespace)

    def test_frozen_inputs(self):
        source = Path(__file__).parent
        expected = json.loads((source / "frozen_inputs.json").read_text())
        data = build_profiles.frozen_profiles()
        self.assertEqual(set(json.loads(data)), {"previous", "v2", "contract", "checklist"})
        for part, digest in expected["fixtures_sha256"].items():
            self.assertEqual(run.integrity.file_digest(source / part / "tasks.json"), digest)

    def test_on_demand_rules_and_judge_is_blind(self):
        first = candidate("# timmy-code-style", ["r", "r", "missing"])
        final = candidate("x = 1")
        verdict = dict(correctness=20, architecture=21, readability=22, tests=23, finding="")
        with patch.object(run.holdout, "sample", side_effect=[first, final, verdict]) as sample:
            actual = run.author(
                Path("sample"), {"guidance": "guidance", "rules": {"r": {"A": "detail"}}},
                ["requirement"], {},
            )
            self.assertEqual(actual, (first, final))
            self.assertIn("r: detail", sample.call_args_list[1].args[1])
            run.review(Path("sample"), ["requirement"], first, final)
            judge_prompt = sample.call_args_list[2].args[1]
            self.assertNotIn("timmy-code-style", judge_prompt)
            self.assertNotIn("guidance", judge_prompt)
            self.assertIn("[anonymous]", judge_prompt)

    def test_cumulative_checks_and_resume(self):
        task = {"id": "test", "stages": [
            {"requirement": "one", "checks": ["assert True"]},
            {"requirement": "two", "checks": ["assert False"]},
        ]}
        arm = "generic"
        profile = {"guidance": "", "rules": {}}
        verdict = dict(correctness=20, architecture=21, readability=22, tests=23, finding="")
        with tempfile.TemporaryDirectory() as output:
            def grade(checks, code, image):
                return run.integrity.grade_from_rows(
                    [{"pass": True} for _ in checks], len(checks)
                )

            with patch.object(run, "author", return_value=(candidate("x=1"), candidate("x=1"))), \
                 patch.object(run.holdout, "grade", side_effect=grade) as graded, \
                 patch.object(run, "review", return_value=verdict):
                first = run.run_chain(Path(output), task, arm, profile, 1, "image", "manifest")
                self.assertEqual([row["first"]["grade"]["total"] for row in first], [1, 2])
                self.assertEqual(graded.call_count, 2)
                second = run.run_chain(Path(output), task, arm, profile, 1, "image", "manifest")
                self.assertEqual(first, second)
                self.assertEqual(graded.call_count, 2)

    def test_task_balanced_aggregation(self):
        verdict = dict(correctness=20, architecture=21, readability=22, tests=23, finding="")
        rows = []
        for arm in ("a", "b"):
            for task, stages in (("x", 1), ("y", 3)):
                for _ in range(stages):
                    passed = arm == "a" or task == "y"
                    evaluation = {
                        "grade": {"passed": int(passed), "total": 1}, "judge": verdict,
                    }
                    rows.append({"task": task, "arm": arm, "first": evaluation})
        summary = run.summarize(rows, ["a", "b"], ["x", "y"])
        self.assertEqual(summary["averages"]["a"]["correctness"], 1)
        self.assertEqual(summary["averages"]["b"]["correctness"], 0.5)
        self.assertEqual(summary["averages"]["b"]["green"], 3)
        difference = summary["pairs"]["a minus b"]["correctness"]
        self.assertEqual(difference["mean"], 0.5)
        self.assertEqual(difference["task_differences"], {"x": 1, "y": 0})


if __name__ == "__main__":
    unittest.main()
