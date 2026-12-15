"""Small offline regression tests. Running real Go projects remains opt-in."""

import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

SUITE = Path(__file__).resolve().parents[1] / "bench/transferia"
with patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules):
    replay = runpy.run_path(str(SUITE / "replay.py"))
    gates = sys.modules["gates"]


class ProjectCatalogTests(unittest.TestCase):
    def test_project_and_step_contracts(self):
        projects = json.loads((SUITE / "projects.json").read_text())
        self.assertEqual(
            [f"P{index:02}" for index in range(1, 31)], [p["id"] for p in projects]
        )
        self.assertEqual(len(projects), len({project["head"] for project in projects}))
        chains = json.loads((SUITE / "chains.json").read_text())
        self.assertEqual(
            {"E01": 4, "E02": 4, "E03": 4, "L01": 21},
            {case["id"]: len(case["steps"]) for case in chains},
        )
        for case in projects + chains:
            self.assertRegex(case["base"], "^[0-9a-f]{40}$")
            previous = case["base"]
            for step in replay["stages"](case):
                self.assertRegex(step["head"], "^[0-9a-f]{40}$")
                self.assertNotEqual(previous, step["head"])
                previous = step["head"]
                self.assertGreater(len(step["prompt"]), 60)
                self.assertNotIn(previous[:8], step["prompt"])
                self.assertGreaterEqual(len(step["checks"]), 2)
                self.assertTrue(step["tests"] and step["paths"])
                for path in [*step["paths"], *step["tests"], step["package"]]:
                    self.assertFalse(Path(path).is_absolute())
                    self.assertNotIn("..", Path(path).parts)
                for test in step["tests"]:
                    self.assertTrue(test.endswith("_test.go"))

    def test_no_future_fixture_or_reference_solution_in_prompt(self):
        chain = replay["catalog"]()["L01"]
        self.assertEqual({}, replay["fixtures"](Path(), chain))
        case = replay["catalog"]()["P01"]
        with patch.dict(replay["fixtures"].__globals__, git=lambda *args: b"content"):
            files = replay["fixtures"](Path(), case)
        self.assertEqual(set(case["tests"]) | {"go.mod", "go.sum"}, set(files))
        self.assertFalse(set(case["paths"]) & set(files))

    def test_reference_code_cannot_be_substituted_for_a_missing_test(self):
        initial = {"service.go": b"old", "test_test.go": b"test", "go.mod": b"module x"}
        changed = dict(initial, **{"service.go": b"new"})
        replay["verify_candidate"](initial, changed)
        for key in ["test_test.go", "go.mod"]:
            with self.assertRaises(ValueError):
                replay["verify_candidate"](initial, {**changed, key: b"modified"})
        with self.assertRaises(ValueError):
            replay["verify_candidate"](
                initial, {**initial, "more_test.go": b"only tests"}
            )

    def test_duplicate_checkpoint_or_unchanged_tree_is_not_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            case = replay["catalog"]()["E01"]
            with self.assertRaisesRegex(ValueError, "own checkpoint"):
                replay["chain_result"](None, case, [tree, tree], True)
            with patch.dict(
                replay["chain_result"].__globals__, prepare=lambda *args: None
            ):
                with self.assertRaisesRegex(ValueError, "unchanged"):
                    replay["chain_result"](None, case, [tree], True)

    def test_changed_location_of_test_is_not_a_deletion(self):
        method = "func TestStore(t *testing.T) {}"
        changes = {"old_test.go": (method, ""), "new_test.go": ("", method)}
        self.assertEqual([], replay["lost_tests"](changes))
        del changes["new_test.go"]
        self.assertEqual(["TestStore"], replay["lost_tests"](changes))

    def test_stronger_replay_check_is_separate_and_cannot_replace_a_candidate_test(
        self,
    ):
        check = replay["zero_index_result"]
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            with patch.dict(
                check.__globals__, run_tests=lambda *args, **kwargs: kwargs
            ):
                plan = check(tree, True)
                source = plan["injected_test"]
                self.assertEqual(
                    gates.test_names(source.read_text()),
                    {"TestReplayZeroIndexTailFailure"},
                )
                self.assertNotIn(
                    "TestReplayZeroIndexTailFailure", replay["extra_test"]("P02")
                )
                target = tree / "pkg/middlewares/offsetdedup" / source.name
                self.assertEqual(
                    plan["overrides"], {str(target.resolve()): str(source)}
                )
                target.parent.mkdir(parents=True)
                target.touch()
                with self.assertRaisesRegex(ValueError, "already exists"):
                    check(tree, True)


class GoGateTests(unittest.TestCase):
    def status(self, *events, returncode=0):
        output = "\n".join(json.dumps(event) for event in events)
        return gates.assess(output, returncode, {"TestSave"})["status"]

    def test_exit_zero_and_no_coverage_cannot_pass(self):
        suite = {"Action": "pass"}
        success = {"Action": "pass", "Test": "TestSave"}
        self.assertEqual("passed", self.status(success, suite))
        self.assertEqual("incomplete", self.status(suite))
        self.assertEqual(
            "incomplete",
            self.status(success, {"Action": "skip", "Test": "TestSave/nested"}, suite),
        )
        self.assertEqual("blocked", self.status(success))
        self.assertEqual("blocked", self.status(success, suite, returncode=1))
        self.assertEqual(
            "failed", self.status({"Action": "fail", "Test": "TestSave"}, suite)
        )

    def test_escaped_marker_in_stdout_is_not_test_success(self):
        payload = json.dumps({"Action": "pass", "Test": "TestSave"})
        self.assertEqual(
            "incomplete",
            self.status({"Action": "output", "Output": payload}, {"Action": "pass"}),
        )

    def test_overlay_only_synchronizes_the_known_racy_producer(self):
        fixture = "func TestFake() {\n\t\t\tgo func() {\n\t\t\t\t_, _ = wout.Write(data)\n}()\ncheck()\n}"
        self.assertEqual(
            fixture.replace("go func()", "func()"), gates.synchronize_fixture(fixture)
        )
        for unknown in ["missing", fixture * 2]:
            with self.assertRaises(ValueError):
                gates.synchronize_fixture(unknown)

    def test_temporary_export_overlay_preserves_disk_and_neighbors(self):
        with (
            tempfile.TemporaryDirectory() as target,
            tempfile.TemporaryDirectory() as scratch,
        ):
            directory = Path(target) / "pkg/abstract"
            directory.mkdir(parents=True)
            regular = directory / "runtime.go"
            regular.write_text("package abstract")
            k8s = directory / "k8s_runtime.go"
            k8s.write_text("return K8sRuntimeType")
            self.assertEqual(
                {str(k8s): ""}, gates.repair_export(Path(target), Path(scratch))
            )
            self.assertEqual("return K8sRuntimeType", k8s.read_text())
            self.assertEqual("package abstract", regular.read_text())
