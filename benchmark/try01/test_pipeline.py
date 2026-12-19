"""Simulate the complete workflow without authenticating or running generated code."""

import json
import os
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
            patch.dict("os.environ", {"TRY01_MAX_USED": "85"}),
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
                patch.dict("os.environ", {"TRY01_MAX_USED": "85"}),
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
            patch.object(experiment.model, "quota_managed", return_value=True),
            patch.object(experiment.quota, "weekly_usage", return_value=85),
            patch("builtins.print"),
            self.assertRaises(RuntimeError),
        ):
            experiment.parallel([()], lambda: self.fail("must not start"), 1)

    def test_quota_ceiling_checked_only_when_set(self):
        with patch.object(model, "quota_managed", return_value=True), \
                patch.dict("os.environ", {"TRY01_MAX_USED": "85"}):
            self.assertEqual(experiment.quota_ceiling(), (85, None))
        for value in ("", "101", "abc"):
            with patch.object(model, "quota_managed", return_value=True), \
                    patch.dict("os.environ", {"TRY01_MAX_USED": value}):
                _, error = experiment.quota_ceiling()
                self.assertIsNotNone(error)
        # Unset is the documented manual mode for Codex and the default for deepclaude.
        for managed in (True, False):
            with patch.object(model, "quota_managed", return_value=managed), \
                    patch.dict("os.environ", {"TRY01_MAX_USED": "85"}):
                os.environ.pop("TRY01_MAX_USED")
                self.assertEqual(experiment.quota_ceiling(), (None, None))
        with patch.object(model, "quota_managed", return_value=False), \
                patch.dict("os.environ", {"TRY01_MAX_USED": "85"}):
            self.assertEqual(experiment.quota_ceiling(), (None, None))
        # Required mode for repeat-style scripts.
        with patch.object(model, "quota_managed", return_value=True), \
                patch.dict("os.environ", {"TRY01_MAX_USED": "85"}):
            os.environ.pop("TRY01_MAX_USED")
            _, error = experiment.quota_ceiling(required=True)
            self.assertIsNotNone(error)

    def test_client_pin_freezes_series_and_rejects_switches(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            with patch.object(model, "CLIENT", "codex"), \
                    patch.object(model, "client_endpoint", return_value=None):
                experiment.pin_client(run)
                self.assertEqual(json.loads((run / "client.json").read_text()),
                                 {"client": "codex", "model": model.MODEL, "effort": model.EFFORT})
                with patch.object(model, "MODEL", "other-model"):
                    with self.assertRaisesRegex(RuntimeError, "client, endpoint, model or effort changed"):
                        experiment.pin_client(run)
                with patch.object(model, "CLIENT", "deepclaude"):
                    with self.assertRaisesRegex(RuntimeError, "client, endpoint, model or effort changed"):
                        experiment.pin_client(run)
                experiment.pin_client(run)

    def test_client_pin_rejects_switching_a_legacy_series_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            (run / "first").mkdir()
            (run / "first" / "timmy.json").write_text("{}")
            with patch.object(model, "CLIENT", "deepclaude"), \
                    patch.object(model, "client_endpoint", return_value="https://a.test/anthropic"):
                with self.assertRaisesRegex(RuntimeError, "legacy Codex series"):
                    experiment.pin_client(run)
            with patch.object(model, "CLIENT", "codex"), \
                    patch.object(model, "client_endpoint", return_value=None), \
                    patch.object(model, "MODEL", "other-model"):
                with self.assertRaisesRegex(RuntimeError, "legacy Codex series"):
                    experiment.pin_client(run)
            with patch.object(model, "CLIENT", "codex"), \
                    patch.object(model, "MODEL", "gpt-6.2-sol"), \
                    patch.object(model, "client_endpoint", return_value=None):
                experiment.pin_client(run)
            self.assertEqual(json.loads((run / "client.json").read_text())["client"], "codex")

    def test_client_pin_preserves_concurrent_publisher(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            received = {"client": "deepclaude", "model": "other", "effort": "low"}

            def concurrent_publish(path, value, **kwargs):
                path.write_text(json.dumps(received))
                raise FileExistsError(path)

            with patch.object(model, "CLIENT", "codex"), \
                    patch.object(experiment, "write_json_exclusive", side_effect=concurrent_publish):
                with self.assertRaisesRegex(RuntimeError, "client, endpoint, model or effort changed"):
                    experiment.pin_client(run)
            self.assertEqual(received, json.loads((run / "client.json").read_text()))

    def test_client_pin_ignores_cache_only_directories(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            (run / "cache").mkdir()
            with patch.object(model, "CLIENT", "deepclaude"), \
                    patch.object(model, "client_endpoint", return_value="https://a.test/anthropic"):
                experiment.pin_client(run)
            self.assertEqual(json.loads((run / "client.json").read_text())["client"], "deepclaude")

    def test_prepare_pins_the_series_before_downloads(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict("os.environ", {"TRY01_MAX_USED": "85"}), \
                patch.object(model, "quota_managed", return_value=True), \
                patch("sys.argv", ["run.py", folder, "prepare"]), \
                patch.object(experiment.sources, "prepare"), \
                patch.object(experiment.scb, "prepare"), \
                patch.object(fx, "prepare"):
            experiment.main()
            self.assertTrue((Path(folder) / "client.json").is_file())

    def test_client_pin_rejects_endpoint_switch(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder) / "nested" / "run"
            with patch.object(model, "CLIENT", "deepclaude"), \
                    patch.object(model, "client_endpoint", return_value="https://a.test/anthropic"):
                experiment.pin_client(run)
                self.assertEqual(json.loads((run / "client.json").read_text())["endpoint"],
                                 "https://a.test/anthropic")
            with patch.object(model, "CLIENT", "deepclaude"), \
                    patch.object(model, "client_endpoint", return_value="https://b.test/anthropic"):
                with self.assertRaisesRegex(RuntimeError, "client, endpoint, model or effort changed"):
                    experiment.pin_client(run)
