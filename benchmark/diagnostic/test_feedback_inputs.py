import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import feedback_inputs as inputs


FULL_PILOT = dict(inputs.PILOT_TASKS)
FULL_REPEATS = inputs.REPEATS


TASK = {"id": "scb-example", "name": "example", "stages": 2, "lang": "python", "group": "slop"}


def stage(task, number):
    return {"requirement": f"Public checkpoint {number}", "files": {}}


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class FeedbackInputsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for target, value in (("PILOT_TASKS", {TASK["id"]: 2}), ("REPEATS", (1, 2))):
            mock = patch.object(inputs, target, value)
            mock.start()
            self.addCleanup(mock.stop)
        for target, kwargs in (("load_tasks", {"return_value": [TASK]}), ("stage", {"side_effect": stage}),
                               ("_assets", {"return_value": []})):
            mock = patch.object(inputs.slop, target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)
        self.plan = self.create_plan(self.root, [TASK])

    def create_plan(self, root, tasks):
        runs = []
        for profile in inputs.PROFILES:
            for repeat in inputs.REPEATS:
                run_id = f"{profile}-{repeat}"
                folder = root / run_id
                save(folder / "run_id.json", {"run_id": run_id})
                save(folder / "manifest.json", {"arm": profile, "scope": "slop", "skill_sha": inputs.PROFILES[profile],
                                               "skill_digest": "none" if profile == "vanilla" else "0" * 64,
                                               "tasks": tasks, "model": "model", "effort": "medium", "client": "fake"})
                for task in tasks:
                    previous = {}
                    for number in range(1, task["stages"] + 1):
                        step = folder / "tasks" / task["id"] / str(number)
                        save(step / "input.json", {"requirement": stage(task, number)["requirement"], "files": previous})
                        previous = {"main.py": f"# draft {number}"}
                        save(step / "candidate.json", {"files": previous, "invalid": None})
                runs.append({"directory": str(folder), "profile": profile, "repeat": repeat, "run_id": run_id})
        return {"runs": runs, "prior_checkpoints": inputs.default_prior_checkpoints()}

    def create_archived_source(self):
        first = self.plan["runs"][0]
        original = self.root / "archive"
        shutil.copytree(first["directory"], original)
        save(original / "run_id.json", {"run_id": "archive"})
        descriptor = {"directory": str(original), "run_id": "archive",
                      "profile": first["profile"], "repeat": first["repeat"],
                      "manifest_sha256": inputs._manifest_digest(original)}
        return descriptor

    def import_checkpoint(self, number, descriptor):
        root = Path(self.plan["runs"][0]["directory"])
        folder = root / "tasks" / TASK["id"] / str(number)
        save(folder / "author_source.json", {"directory": descriptor["directory"],
                                              "manifest_sha256": descriptor["manifest_sha256"]})

    def test_full_pilot_has_189_unique_pairs_and_63_per_profile(self):
        tasks = [dict(TASK, id=task_id, name=task_id.removeprefix("scb-"), stages=count)
                 for task_id, count in FULL_PILOT.items()]
        with (patch.object(inputs, "PILOT_TASKS", FULL_PILOT),
              patch.object(inputs, "REPEATS", FULL_REPEATS),
              patch.object(inputs.slop, "load_tasks", return_value=tasks)):
            plan = self.create_plan(self.root / "full", tasks)
            pairs = inputs.load_pairs(plan)
        keys = {(pair["task_id"], pair["checkpoint"], pair["profile"], pair["repeat"])
                for pair in pairs}
        self.assertEqual(len(keys), 189)
        self.assertEqual(len(pairs), 189)
        for profile in inputs.PROFILES:
            self.assertEqual(sum(pair["profile"] == profile for pair in pairs), 63)

    def test_pre_generation_registry_remains_stable_after_manifest_creation(self):
        tasks = [dict(TASK, id=task_id, name=task_id.removeprefix("scb-"), stages=count)
                 for task_id, count in FULL_PILOT.items()]
        with (patch.object(inputs, "PILOT_TASKS", FULL_PILOT),
              patch.object(inputs, "REPEATS", FULL_REPEATS)):
            plan = self.create_plan(self.root / "full", tasks)
            before = inputs.validate_plan_sources(plan)
            for run in plan["runs"]:
                root = Path(run["directory"])
                (root / "manifest.json").unlink()
                shutil.rmtree(root / "tasks")
            self.assertEqual(inputs.validate_plan_sources(plan), before)
        self.assertEqual(len(before), 9)
        self.assertEqual(json.loads(json.dumps(before)), before)

    def test_pre_generation_rejects_missing_repeat(self):
        self.plan["runs"].pop()
        with self.assertRaisesRegex(ValueError, "one source per profile and repeat"):
            inputs.validate_plan_sources(self.plan)

    def test_pre_generation_rejects_bad_public_history(self):
        del self.plan["prior_checkpoints"][TASK["id"]]["1"]
        with self.assertRaisesRegex(ValueError, "Public history"):
            inputs.validate_plan_sources(self.plan)

    def test_pre_generation_rejects_directory_alias(self):
        first, second = self.plan["runs"][:2]
        alias = self.root / "alias"
        alias.symlink_to(first["directory"], target_is_directory=True)
        second.update(directory=str(alias), run_id=first["run_id"])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            inputs.validate_plan_sources(self.plan)

    def test_pre_generation_registry_detects_alias_retargeting(self):
        first = self.plan["runs"][0]
        original = Path(first["directory"])
        alternate = self.root / "alternate"
        shutil.copytree(original, alternate)
        alias = self.root / "alias"
        alias.symlink_to(original, target_is_directory=True)
        first["directory"] = str(alias)
        before = inputs.validate_plan_sources(self.plan)
        alias.unlink()
        alias.symlink_to(alternate, target_is_directory=True)
        after = inputs.validate_plan_sources(self.plan)
        self.assertNotEqual(before, after)
        self.assertIn(str(original.resolve()), before)
        self.assertIn(str(alternate.resolve()), after)

    def test_pre_generation_detects_changed_archive_manifest(self):
        original = self.create_archived_source()
        self.plan["original_runs"] = [original]
        path = Path(original["directory"]) / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["effort"] = "high"
        save(path, manifest)
        with self.assertRaisesRegex(ValueError, "manifest has changed"):
            inputs.validate_plan_sources(self.plan)

    def test_registered_source_must_be_continuous_within_chain(self):
        original = self.create_archived_source()
        self.plan["original_runs"] = [original]
        self.import_checkpoint(2, original)
        with self.assertRaisesRegex(ValueError, "Mixed original run within chain"):
            inputs.load_pairs(self.plan)

    def test_unregistered_source_is_rejected(self):
        original = self.create_archived_source()
        self.import_checkpoint(1, original)
        self.import_checkpoint(2, original)
        with self.assertRaisesRegex(ValueError, "Unregistered original author run"):
            inputs.load_pairs(self.plan)

    def test_registered_full_chain_import_is_valid(self):
        original = self.create_archived_source()
        self.plan["original_runs"] = [original]
        self.import_checkpoint(1, original)
        self.import_checkpoint(2, original)
        pairs = inputs.load_pairs(self.plan)
        self.assertEqual([pair["origin"]["run_id"] for pair in pairs[:2]], ["archive", "archive"])

    def test_complete_pairs_keep_previous_draft_and_no_future_spec(self):
        pairs = inputs.load_pairs(self.plan)
        self.assertEqual(len(pairs), 12)
        self.assertEqual(pairs[0]["input"]["requirements"], ["Public checkpoint 1"])
        self.assertEqual(pairs[1]["input"]["input_files"], {"main.py": "# draft 1"})
        self.assertEqual(pairs[1]["prior_specs"], ["Public checkpoint 1"])
        self.assertEqual(len({(p["profile"], p["repeat"], p["checkpoint"]) for p in pairs}), 12)

    def test_alias_source_is_rejected(self):
        first, second = self.plan["runs"][:2]
        second.update(directory=first["directory"], run_id=first["run_id"])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            inputs.load_pairs(self.plan)

    def test_same_import_origin_is_rejected(self):
        first, second = self.plan["runs"][:2]
        for number in (1, 2):
            folder = Path(second["directory"]) / "tasks" / TASK["id"] / str(number)
            save(folder / "author_source.json", {"directory": first["directory"],
                                                  "manifest_sha256": inputs._manifest_digest(Path(first["directory"]))})
        with self.assertRaisesRegex(ValueError, "Original author run reused"):
            inputs.load_pairs(self.plan)

    def test_wrong_ancestry_is_rejected(self):
        step = Path(self.plan["runs"][0]["directory"]) / "tasks" / TASK["id"] / "2"
        save(step / "input.json", {"requirement": "Public checkpoint 2", "files": {}})
        with self.assertRaisesRegex(ValueError, "ancestry"):
            inputs.load_pairs(self.plan)

    def test_grader_staging_rejection_is_known_before_public_feedback(self):
        step = Path(self.plan["runs"][0]["directory"]) / "tasks" / TASK["id"] / "2"
        for files, roots in (({"x" * 256: "long filename"}, []),
                             ({"data/input.txt": "overlap"}, ["data"]),
                             ({"main.py": "\ud800"}, [])):
            with self.subTest(files=files, roots=roots), patch.object(inputs.slop, "_assets", return_value=roots):
                save(step / "candidate.json", {"files": files, "invalid": None})
                pair = inputs.load_pairs(self.plan)[1]
                self.assertEqual(pair["input"]["draft_files"], {})
                self.assertTrue(pair["input"]["draft_invalid"])
                with patch.object(inputs.gate, "gate_from_context") as gate_run:
                    self.assertFalse(inputs.public_feedback(pair)["submission"]["valid"])
                    gate_run.assert_not_called()

    def test_invalid_previous_workspace_is_sanitized_after_ancestry_check(self):
        folder = Path(self.plan["runs"][0]["directory"]) / "tasks" / TASK["id"]
        invalid = {"x" * 256: "long filename"}
        save(folder / "1" / "candidate.json", {"files": invalid, "invalid": None})
        save(folder / "2" / "input.json", {"requirement": stage(TASK, 2)["requirement"], "files": invalid})
        first, second = inputs.load_pairs(self.plan)[:2]
        self.assertTrue(first["input"]["draft_invalid"])
        self.assertEqual(second["input"]["input_files"], {})
        self.assertFalse(second["input"]["draft_invalid"])
        self.assertEqual(second["input"]["draft_files"], {"main.py": "# draft 2"})

    def test_invalid_draft_is_safe_and_does_not_run_gate(self):
        step = Path(self.plan["runs"][0]["directory"]) / "tasks" / TASK["id"] / "2"
        save(step / "candidate.json", {"files": {"../outside": "secret"}, "invalid": None})
        pair = inputs.load_pairs(self.plan)[1]
        self.assertEqual(pair["input"]["draft_files"], {})
        self.assertTrue(pair["input"]["draft_invalid"])
        with patch.object(inputs.gate, "gate_from_context") as gate_run:
            self.assertFalse(inputs.public_feedback(pair)["submission"]["valid"])
            gate_run.assert_not_called()

    def test_hidden_context_and_cancelled_prior_are_excluded(self):
        self.plan["prior_checkpoints"][TASK["id"]]["2"] = []
        pair = inputs.load_pairs(self.plan)[1]
        context = {"prior_specs": ["hidden-derived sentinel"], "requirement": "hidden-derived requirement"}
        with (patch.object(inputs.slop, "public_context", return_value=context),
              patch.object(inputs.gate, "gate_from_context", return_value={"raw_log": "secret"}) as execute,
              patch.object(inputs.gate, "feedback", return_value={"summary": "public only"})):
            feedback = inputs.public_feedback(pair)
        self.assertEqual(execute.call_args.args[1], {"prior_specs": [], "requirement": "Public checkpoint 2"})
        self.assertEqual(feedback, {"summary": "public only"})
        self.assertEqual(pair["input"]["requirements"], ["Public checkpoint 1", "Public checkpoint 2"])

    def test_enhanced_feedback_distinguishes_verified_and_unknown_behavior(self):
        pair = inputs.load_pairs(self.plan)[1]
        pair["witnesses"] = [
            {"id": name, "description": f"Check {name}", "requirement": "Public checkpoint 2",
             "code": f"# {name}"}
            for name in ("caught", "ok", "timeout", "inconclusive")
        ]
        verdict = {"entry": "present", "syntax": {"status": "ok", "evidence": []},
                   "import": {"status": "ok", "evidence": ""}, "commands": [
                       {"argv": ["unknown-failed"], "expect": None, "status": "ok", "exit": 1},
                       {"argv": ["unknown-zero"], "expect": None, "status": "ok", "exit": 0},
                       {"argv": ["expected-zero"], "expect": 0, "status": "ok", "exit": 0},
                       {"argv": ["wrong-exit"], "expect": 0, "status": "caught", "exit": 1,
                        "evidence": "reproduction failed"},
                   ]}
        results = [{"id": witness["id"], "status": witness["id"], "evidence": "public evidence",
                    "private": "must not be forwarded"} for witness in pair["witnesses"]]
        with (patch.object(inputs.slop, "public_context", return_value={"prior_specs": ["unused"]}),
              patch.object(inputs.gate, "gate_from_context", return_value=verdict),
              patch.object(inputs.public_witness, "evaluate", return_value=results) as evaluate):
            feedback = inputs.public_feedback(pair)
        self.assertEqual([command["status"] for command in feedback["commands"]],
                         ["inconclusive", "inconclusive", "ok", "caught"])
        self.assertEqual(feedback["commands"][3]["evidence"], "reproduction failed")
        self.assertEqual(evaluate.call_args.args,
                         (pair["input"]["draft_files"], {"prior_specs": ["Public checkpoint 1"],
                          "requirement": "Public checkpoint 2"}, pair["witnesses"]))
        witnesses = feedback["semantic_witnesses"]
        self.assertEqual(witnesses[0]["code"], "# caught")
        self.assertEqual(witnesses[0]["requirement"], "Public checkpoint 2")
        self.assertEqual([witness["status"] for witness in witnesses],
                         ["caught", "ok", "timeout", "inconclusive"])
        self.assertTrue(all("code" not in witness and "requirement" not in witness for witness in witnesses[1:]))
        self.assertTrue(all("private" not in witness for witness in witnesses))

    def test_invalid_draft_reports_witnesses_as_inconclusive_without_execution(self):
        pair = inputs.load_pairs(self.plan)[1]
        pair["input"]["draft_invalid"] = True
        pair["witnesses"] = [{"id": "w1", "description": "Check contract"}]
        with (patch.object(inputs.gate, "gate_from_context") as gate_run,
              patch.object(inputs.public_witness, "evaluate") as evaluate):
            feedback = inputs.public_feedback(pair)
        self.assertFalse(feedback["submission"]["valid"])
        self.assertEqual(feedback["semantic_witnesses"][0]["status"], "inconclusive")
        gate_run.assert_not_called()
        evaluate.assert_not_called()

    def test_public_history_controls_actual_command_selection(self):
        previous = "| Syntax | `python3 main.py old` |\n"
        current = "| Syntax | `python3 main.py new` |\n"
        files = {"main.py": ""}
        active, _ = inputs.gate._plan_commands(current, [previous], files, {})
        cancelled, _ = inputs.gate._plan_commands(current, [], files, {})
        self.assertEqual([command["argv"] for command in active], [["old"], ["new"]])
        self.assertEqual([command["argv"] for command in cancelled], [["new"]])


if __name__ == "__main__":
    unittest.main()
