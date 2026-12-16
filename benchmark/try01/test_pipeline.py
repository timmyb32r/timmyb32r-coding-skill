"""Simulate the complete workflow without authenticating or running generated code."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import evaluate
import experiment
import fx
import judging
import model
import sources


def fake_call(prompt, schema, timeout):
    fields = schema["properties"]
    if "implementation" not in fields and not any(
        experiment.environment(task) in prompt for task in "AC"
    ):
        raise AssertionError(
            "Judges need the same runtime and file constraints as the authors"
        )
    if "implementation" in fields:
        answer = {"implementation": "print(0)", "tests": "pass"}
    elif "choice" in fields:
        answer = {"choice": "tie", "en": "Same outcome", "ru": "Одинаковый результат"}
    else:
        answer = {
            **{axis: {"score": 3, "reason": "example"} for axis in judging.AXES},
            "en": "example",
            "ru": "пример",
        }
    return {
        "answer": answer,
        "prompt_sha256": model.digest(prompt),
        "seconds": 1.1,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def fake_measure(run, task, alias):
    data = {"compiled": True, "selftest": False, "first": {"case": True}}
    if task != "C":
        data.update(retained={"case": True}, new={"case": True})
    else:
        data["first"] = dict.fromkeys(fx.GROUPS, True)
    evaluate.store(run / "grade" / (alias + ".json"), data)


class PipelineTests(unittest.TestCase):
    def test_blind_pipeline_reuses_pilot_without_charging_twice(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(model, "isolated_call", side_effect=fake_call) as caller,
            patch.object(sources, "bundle", return_value="example"),
            patch.object(experiment, "requirement", return_value="example"),
            patch.object(evaluate, "measure", side_effect=fake_measure),
            patch.object(experiment.quota, "weekly_usage", return_value=0),
            patch("builtins.print"),
        ):
            run = Path(folder).resolve()

            def stage(name):
                with patch("sys.argv", ["run.py", str(run), name]):
                    experiment.main()

            stage("pilot")
            self.assertEqual(caller.call_count, 3)
            stage("first")
            self.assertEqual(caller.call_count, 19)
            stage("handoff")
            self.assertEqual(caller.call_count, 31)
            for name in ("grade", "review", "pairs", "reverse", "report"):
                stage(name)
            # Equal scores require a second comparison of every pair.
            self.assertEqual(caller.call_count, 82)
            data = json.loads((run / "report/evidence.json").read_text())
            self.assertEqual(len(data["runs"]), 7)
            self.assertEqual(data["runs"]["fx"]["C"]["verdict"], "tie")
            self.assertNotIn("fx", data["sensitivity"]["default"])

    def test_task_selection_freezes_after_pilot_before_first_generation(self):
        for selected, other in [("ABC", "AC"), ("AC", "ABC")]:
            with (
                self.subTest(selected=selected),
                tempfile.TemporaryDirectory() as folder,
                patch.object(experiment, "parallel") as launch,
                patch.object(evaluate, "evaluate") as score,
            ):

                def stage(name, tasks):
                    with patch("sys.argv", ["run.py", folder, name, "--tasks", tasks]):
                        experiment.main()

                stage("pilot", "ABC")
                stage("first", selected)
                self.assertEqual(
                    {t for t, _, _ in launch.call_args.args[0]}, set(selected)
                )
                stage("report", selected)
                launch.reset_mock()
                score.reset_mock()
                for name in ("first", "handoff", "report"):
                    with self.assertRaisesRegex(ValueError, "Task selection"):
                        stage(name, other)
                launch.assert_not_called()
                score.assert_not_called()

    def test_no_model_calls_after_budget_ceiling(self):
        with (
            patch.dict("os.environ", {"TRY01_MAX_USED": "85"}),
            patch.object(experiment.quota, "weekly_usage", return_value=85),
            patch("builtins.print"),
            self.assertRaises(RuntimeError),
        ):
            experiment.parallel([()], lambda: self.fail("must not start"), 1)
