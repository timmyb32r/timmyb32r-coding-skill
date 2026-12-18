"""Check frozen holdout cases with a deliberately simple independent model."""

import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).parent
SPEC = importlib.util.spec_from_file_location(
    "holdout_reference", ROOT / "reference.py"
)
reference = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(reference)


def expect_error(operation):
    with unittest.TestCase().assertRaises(ValueError):
        operation()


class FrozenChecks(unittest.TestCase):
    def test_reference(self):
        tasks = json.loads((ROOT / "tasks.json").read_text())
        self.assertEqual(len(tasks), 6)
        self.assertEqual(sum(len(task["checks"]) for task in tasks), 30)
        for task in tasks:
            for index, check in enumerate(task["checks"]):
                with self.subTest(task=task["id"], check=index):
                    namespace = vars(reference).copy()
                    namespace["expect_error"] = expect_error
                    exec(check, namespace)


if __name__ == "__main__":
    unittest.main()
