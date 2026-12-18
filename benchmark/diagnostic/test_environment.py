import json
from pathlib import Path
import re
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock

import exercises


ROOT = Path(__file__).parent


class EnvironmentLockTest(unittest.TestCase):
    def test_observed_images_have_pinned_python_dependencies(self):
        images = json.loads((ROOT / 'environment.lock.json').read_text())
        self.assertEqual(set(images), {'pilot', 'full', 'dynamic', 'translator'})
        dockerfile = (ROOT / 'Dockerfile').read_text()
        for image in images.values():
            self.assertRegex(image['image_id'], r'^sha256:[0-9a-f]{64}$')
            lock = image['python_requirements']
            self.assertIn(f'COPY {lock}', dockerfile)
            dependencies = (ROOT / lock).read_text().splitlines()
            self.assertTrue(dependencies)
            names = []
            for dependency in dependencies:
                self.assertRegex(dependency, r'^[A-Za-z0-9_.-]+==[^\s]+$')
                names.append(re.sub(r'[-_.]+', '-', dependency.split('==')[0]).lower())
            self.assertEqual(len(names), len(set(names)))


    def test_paasio_fixed_exclusion_applies_only_to_official_tests(self):
        grader = Mock()
        grader._compile.return_value = True
        metadata = {"solution": ["solution.go"], "test": []}
        with TemporaryDirectory() as name:
            for exercise_name, candidate_tests, expected_skip in (
                ("paasio", None, "^TestMultiThreaded$"),
                ("paasio", "package example", ""),
                ("other", None, ""),
            ):
                with self.subTest(exercise=exercise_name, candidate_tests=candidate_tests):
                    exercise = Path(name) / exercise_name
                    exercise.mkdir(exist_ok=True)
                    (exercise / "go.mod").write_text("module example\ngo 1.26\n")
                    with patch.object(exercises, "_graders", return_value=(None, None, grader)), \
                            patch.object(exercises, "_go_execution", return_value=(True, {"TestExample"}, "")) as execute:
                        exercises._go_run(exercise, metadata, "package example", candidate_tests)
                    self.assertEqual(execute.call_args.kwargs["skip"], expected_skip)


if __name__ == '__main__':
    unittest.main()
