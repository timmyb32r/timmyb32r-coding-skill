"""Offline controls for preflight causality and frozen independent fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
import io
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run as runner

ROOT = Path(__file__).parent
SPEC = importlib.util.spec_from_file_location(
    "new_reference", ROOT / "new_reference.py"
)
reference = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reference)


def expect_error(operation):
    with unittest.TestCase().assertRaises(ValueError):
        operation()


def packet():
    ids = list(runner.PROFILE["rules"])[:2]
    return {
        "contracts": ["Return one item"],
        "test_scenarios": ["Use one item"],
        "rule_ids": ids,
    }


class FrozenFixtureTests(unittest.TestCase):
    def test_reference(self):
        raw = (ROOT / "new_tasks.json").read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            "1f56a0c06fc8e3b0dbd9bbce16ed39efb7792909cbe8bbcc10665bcce6d9ad31",
        )
        tasks = json.loads(raw)
        self.assertEqual(len(tasks), 4)
        for task in tasks:
            for i, check in enumerate(task["stages"][0]["checks"]):
                with self.subTest(task=task["id"], check=i):
                    namespace = vars(reference).copy()
                    namespace["expect_error"] = expect_error
                    exec(check, namespace)


class PrivateOutputTests(unittest.TestCase):
    def test_rejects_checkout_and_public_output_before_model_or_docker(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            public = root / "public"
            public.mkdir(mode=0o755)
            (public / "hard").mkdir(mode=0o755)
            cases = (
                {"TIMMY_PREFLIGHT_OUTPUT": str(runner.BENCHMARK.parent / "experiment")},
                {"TIMMY_PREFLIGHT_OUTPUT": str(public)},
                {"TIMMY_PREFLIGHT_OUTPUT": str(root / "private"), "TIMMY_PREFLIGHT_DOCKER_DIR": str(public)},
                {"TIMMY_PREFLIGHT_OUTPUT": str(root / "private"), "TIMMY_PREFLIGHT_DOCKER_DIR": str(runner.BENCHMARK.parent / "docker")},
            )
            for overrides in cases:
                with self.subTest(overrides=overrides), patch.dict(os.environ, overrides, clear=True), \
                        patch.object(runner.model, "CLIENT", "codex"), \
                        patch.object(sys, "argv", ["run.py"]), redirect_stderr(io.StringIO()), \
                        patch.object(runner.integrity, "image_id") as image:
                    with self.assertRaises(SystemExit) as result:
                        runner.main()
                    self.assertEqual(result.exception.code, 2)
                    image.assert_not_called()
            self.assertFalse((runner.BENCHMARK.parent / "experiment").exists())


class ExperimentTests(unittest.TestCase):
    def test_valid_distinct_ids(self):
        value = packet()
        self.assertIs(runner.require_preflight(value), value)
        for invalid in (
            {**value, "rule_ids": ["not-a-rule", "another"]},
            {**value, "rule_ids": [value["rule_ids"][0]] * 2},
            {**value, "contracts": []},
        ):
            with self.assertRaises(ValueError):
                runner.require_preflight(invalid)

    def test_shared_preflight_and_distinct_ancestry(self):
        with (
            tempfile.TemporaryDirectory() as name,
            patch.object(runner, "ROOT", Path(name)),
            patch.object(runner.hard, "sample", return_value=packet()) as sample,
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                rows = list(
                    pool.map(lambda _: runner.preflight(["requirement"], {}), range(2))
                )
            self.assertEqual(rows[0], rows[1])
            self.assertEqual(sample.call_count, 1)
            other = runner.preflight(["requirement"], {"code": "x=1", "self_tests": ""})
            self.assertNotEqual(other[0], rows[0][0])
            self.assertEqual(sample.call_count, 2)

    def test_author_prompts_differ_only_in_retrieved_details(self):
        candidate = {"code": "answer=1", "self_tests": "", "requested_rules": []}
        with (
            tempfile.TemporaryDirectory() as name,
            patch.object(runner.hard, "sample", return_value=candidate) as sample,
        ):
            runner.author("preflight-only", Path(name), ["requirement"], {}, packet())
            runner.author(
                "preflight-details", Path(name), ["requirement"], {}, packet()
            )
            one, two = (call.args[1] for call in sample.call_args_list)
            self.assertEqual(
                one.split("<selected_details>")[0], two.split("<selected_details>")[0]
            )
            self.assertTrue(one.endswith("<selected_details>[]</selected_details>"))
            self.assertNotEqual(one, two)
            for rule in packet()["rule_ids"]:
                self.assertIn(runner.PROFILE["rules"][rule]["A"], two)


if __name__ == "__main__":
    unittest.main()
