import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import contract_process as process


class ContractProcessTest(unittest.TestCase):
    def test_preflight_checks_the_actual_execution_path(self):
        with patch.object(process.run, "grade", return_value={"passed": 0, "total": 1}) as grade:
            with self.assertRaisesRegex(RuntimeError, "before model calls"):
                process.preflight("image")
        self.assertEqual(grade.call_args.args[2], "image")
        with patch.object(process.run, "grade", return_value={"passed": 1, "total": 1}):
            process.preflight("image")

    def test_hidden_checks_are_used_only_by_the_grader(self):
        candidate = {"code": "x = 1", "self_tests": "", "requested_rules": []}
        hidden = "assert x == 739"
        task = {"id": "example", "stages": [{"requirement": "public", "checks": [hidden]}]}
        with tempfile.TemporaryDirectory() as output, \
             patch.object(process, "ask", side_effect=[{"notes": "plan", "checks": []}, candidate,
                                                      {"findings": "none"}, candidate]) as ask, \
             patch.object(process, "diagnose", return_value={}), \
             patch.object(process.run, "grade", return_value={"passed": 1, "total": 1}) as grade, \
             patch.object(process.run, "review", return_value={}) as review:
            process.chain(Path(output), task, "contract_checks", "skill", "image")
        self.assertTrue(all(hidden not in str(call.args) for call in ask.call_args_list))
        self.assertNotIn(hidden, str(review.call_args.args))
        self.assertIn(hidden, grade.call_args.args[0][0])

    def test_planner_cannot_see_draft_or_hidden_assertions(self):
        candidate = {"code": "x = 1", "self_tests": "", "requested_rules": []}
        plan = {"notes": "meaning", "checks": ["assert x == 1", "assert ("]}
        with tempfile.TemporaryDirectory() as output, \
             patch.object(process, "ask", side_effect=[plan, candidate, {"findings": "none"}, candidate]) as ask, \
             patch.object(process, "diagnose", return_value={"independent_checks": {"passed": 1}}):
            draft, final, checks, _, _ = process.solve_stage(
                Path(output), "contract_checks", "skill", ["public"], {}, [], "image")
        self.assertEqual(draft, final)
        self.assertEqual(checks, ["assert x == 1"])
        self.assertNotIn("candidate", ask.call_args_list[0].args[3])
        self.assertNotIn("public_diagnostics", ask.call_args_list[1].args[3])
        self.assertEqual(ask.call_args_list[2].args[3]["candidate"]["code"], "x = 1")
        self.assertEqual(ask.call_args_list[3].args[3]["review"], {"findings": "none"})

    def test_baseline_has_equal_calls_without_independent_executable_checks(self):
        candidate = {"code": "x = 1", "self_tests": "", "requested_rules": []}
        plan = {"notes": "plan", "checks": ["assert False"]}
        with tempfile.TemporaryDirectory() as output, \
             patch.object(process, "ask", side_effect=[plan, candidate, {"findings": "none"}, candidate]) as ask, \
             patch.object(process, "diagnose", return_value={}) as diagnose:
            _, _, checks, _, _ = process.solve_stage(Path(output), "previous", "skill", ["public"], {}, [], "image")
        self.assertEqual(ask.call_count, 4)
        self.assertEqual(checks, [])
        self.assertEqual(diagnose.call_args.args[1], [])

    def test_task_selection_is_complete_and_preserves_prior_checks(self):
        tasks = [task for task in json.loads(process.TASKS.read_text()) if task["id"] in process.TASK_IDS]
        self.assertEqual({task["id"] for task in tasks}, set(process.TASK_IDS))
        self.assertEqual(sum(len(task["stages"]) for task in tasks), 5)
        candidate = {"code": "x = 1", "self_tests": "", "requested_rules": []}
        with tempfile.TemporaryDirectory() as output, \
             patch.object(process, "ask", side_effect=[{"notes": "new", "checks": ["assert x"]}, candidate,
                                                      {"findings": "none"}, candidate]), \
             patch.object(process, "diagnose", return_value={}):
            _, _, checks, _, _ = process.solve_stage(Path(output), "contract_checks", "skill", ["public"], {},
                                                      ["assert x == 1"], "image")
        self.assertEqual(checks, ["assert x == 1", "assert x"])
