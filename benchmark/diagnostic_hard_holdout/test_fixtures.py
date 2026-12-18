"""Validate hidden fixtures and frozen skill packets without model calls."""

import hashlib
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).parent
SPEC = importlib.util.spec_from_file_location("hard_reference", ROOT / "reference.py")
reference = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reference)
TASK_SHA = "045d66be587e527c467322a854f1e8eba6fb501c0b1f598ba23bc6c208775115"


def expect_error(operation):
    with unittest.TestCase().assertRaises(ValueError):
        operation()


class FrozenChecks(unittest.TestCase):
    def test_reference(self):
        raw = (ROOT / "tasks.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), TASK_SHA)
        tasks = json.loads(raw)
        self.assertEqual(len(tasks), 6)
        self.assertEqual(sum(len(task["stages"]) for task in tasks), 8)
        count = 0
        for task in tasks:
            checks = []
            for checkpoint, stage in enumerate(task["stages"], 1):
                checks.extend(stage["checks"])
                for index, check in enumerate(checks):
                    with self.subTest(
                        task=task["id"], checkpoint=checkpoint, check=index
                    ):
                        namespace = vars(reference).copy()
                        namespace["expect_error"] = expect_error
                        exec(check, namespace)
                        count += 1
        self.assertEqual(count, 59)

    def test_profiles(self):
        profiles = json.loads((ROOT / "profiles.json").read_text())
        self.assertEqual(set(profiles), {"v2", "v3"})
        for profile in profiles.values():
            self.assertEqual(
                hashlib.sha256(profile["guidance"].encode()).hexdigest(),
                profile["guidance_sha256"],
            )
            self.assertGreater(len(profile["rules"]), 200)


if __name__ == "__main__":
    unittest.main()
