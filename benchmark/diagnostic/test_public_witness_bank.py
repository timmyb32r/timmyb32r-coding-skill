"""Public witness generation and reference-validation regressions."""

import tempfile
from pathlib import Path
from threading import Lock
import unittest
from unittest.mock import patch

import public_witness_bank as bank


REQUIREMENTS = ["Print a count.", "The count excludes empty lines."]
TASK = {"id": "sample", "name": "sample"}
HISTORY = {"sample": {"1": [], "2": [1]}}


def witness(identifier="count", requirement="count excludes empty lines"):
    return {"id": identifier, "requirement": requirement, "description": "Count nonempty lines",
            "code": "result = run_cli('input.txt')\ncheck(result.stdout == '1', '1', result.stdout)"}


class WitnessBankTest(unittest.TestCase):
    def test_prompt_uses_selected_public_requirements(self):
        with (patch.object(bank.feedback_inputs, "PILOT_TASKS", {"sample": 2}),
              patch.object(bank.slop, "load_tasks", return_value=[TASK]),
              patch.object(bank.slop, "stage", side_effect=lambda task, n: {
                  "requirement": REQUIREMENTS[n - 1], "hidden": "SECRET", "candidate": "PRIVATE"}),
              patch.object(bank, "reference_files", side_effect=AssertionError("reference read"))):
            stages = list(bank.public_stages(HISTORY))
        prompt = bank.generation_prompt(stages[1][2])
        self.assertIn(REQUIREMENTS[0], prompt)
        self.assertIn(REQUIREMENTS[1], prompt)
        self.assertNotIn("SECRET", prompt)
        self.assertNotIn("PRIVATE", prompt)
        self.assertNotIn(REQUIREMENTS[1], bank.generation_prompt(stages[0][2]))

    def test_invalid_and_duplicate_witnesses_are_excluded(self):
        invalid = witness("wrong", "invented guarantee")
        duplicate = witness("different")
        accepted, rejected = bank.select_witnesses(
            {"witnesses": [invalid, witness(), duplicate, witness("extra")]}, REQUIREMENTS)
        self.assertEqual([witness()], accepted)
        self.assertEqual(3, len(rejected))
        self.assertIn("quote", rejected[0]["reason"])
        self.assertIn("Duplicate", rejected[1]["reason"])
        self.assertIn("limit", rejected[2]["reason"])

    def test_vacuous_script_excluded(self):
        for code in ("pass", "check(True, 1, 1)", "run_cli('input.txt')", "check("):
            with self.subTest(code=code):
                draft = witness() | {"code": code}
                accepted, rejected = bank.select_witnesses({"witnesses": [draft]}, REQUIREMENTS)
                self.assertEqual([], accepted)
                self.assertEqual(1, len(rejected))

    def test_reference_stages_only_implementation(self):
        with tempfile.TemporaryDirectory() as tmp:
            upstream = Path(tmp)
            solution = upstream / "sample/solutions/checkpoint_2"
            solution.mkdir(parents=True)
            for name in ("entry.py", "test_hidden.py", "tests/hidden.txt", "fixtures/answer.txt"):
                path = solution / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("implementation" if name == "entry.py" else "SECRET")
            with (patch.object(bank.slop, "UPSTREAM", upstream),
                  patch.object(bank.slop, "_metadata", return_value={"sample": {"entry_file": "entry"}})):
                files = bank.reference_files(TASK, 2)
            self.assertEqual({"entry.py", "main.py"}, set(files))
            self.assertIn("runpy.run_module('entry'", files["main.py"])
            self.assertNotIn("SECRET", str(files))

    def test_reference_failure_is_excluded_without_evidence_leak(self):
        first, second = witness(), witness("other")
        with (patch.object(bank, "reference_files", return_value={"main.py": "implementation"}),
              patch.object(bank.slop, "read_assets", return_value={}),
              patch.object(bank.slop, "_assets", return_value=[]),
              patch.object(bank.slop, "resolve_image", return_value="image"),
              patch.object(bank.slop, "task_environment", return_value={}),
              patch.object(bank.public_witness, "evaluate", return_value=[
                  {"id": "count", "status": "ok"},
                  {"id": "other", "status": "caught", "evidence": "PRIVATE"}]) as evaluate):
            accepted, rejected = bank.check_reference(TASK, 2, REQUIREMENTS, [first, second])
        self.assertEqual([first], accepted)
        self.assertEqual([{"id": "other", "reason": "reference caught"}], rejected)
        self.assertEqual(REQUIREMENTS[:-1], evaluate.call_args.args[1]["prior_specs"])

    def test_unavailable_reference_stops_validation(self):
        with (patch.object(bank, "reference_files", side_effect=ValueError("unavailable")),
              self.assertRaisesRegex(ValueError, "unavailable")):
            bank.check_reference(TASK, 2, REQUIREMENTS, [witness()])

    def test_reference_read_failure_stops_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            solution = Path(tmp) / "sample/solutions/checkpoint_2"
            solution.mkdir(parents=True)
            (solution / "main.py").write_text("implementation")
            with (patch.object(bank.slop, "UPSTREAM", Path(tmp)),
                  patch.object(Path, "read_text", side_effect=OSError("read failed")),
                  self.assertRaisesRegex(OSError, "read failed")):
                bank.check_reference(TASK, 2, REQUIREMENTS, [witness()])

    def test_reference_asset_read_failure_stops_validation(self):
        with (patch.object(bank, "reference_files", return_value={"main.py": "implementation"}),
              patch.object(bank.slop, "read_assets", side_effect=OSError("asset failed")),
              self.assertRaisesRegex(OSError, "asset failed")):
            bank.check_reference(TASK, 2, REQUIREMENTS, [witness()])

    def test_resume_reuses_result_with_no_model_call(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(bank.model, "quota_managed", return_value=False),
              patch.object(bank.model, "sample", return_value={"answer": {"witnesses": [witness()]}}) as sample,
              patch.object(bank, "check_reference", return_value=([witness()], []))):
            output = Path(tmp)
            result = bank.generate_stage(output, TASK, 2, REQUIREMENTS, Lock())
            self.assertEqual(result, bank.generate_stage(output, TASK, 2, REQUIREMENTS, Lock()))
            sample.assert_called_once()
            with self.assertRaisesRegex(ValueError, "input changed"):
                bank.generate_stage(output, TASK, 2, ["new requirements"], Lock())

    def test_infrastructure_failure_resumes_reference_validation_without_model_call(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(bank.model, "quota_managed", return_value=False),
              patch.object(bank.model, "isolated_call") as call,
              patch.object(bank, "check_reference", side_effect=[RuntimeError("Docker offline"),
                                                                 ([witness()], [])]) as validate):
            output = Path(tmp)
            call.return_value = {"answer": {"witnesses": [witness()]},
                                 "prompt_sha256": bank.model.digest(bank.generation_prompt(REQUIREMENTS))}
            with self.assertRaisesRegex(RuntimeError, "Docker offline"):
                bank.generate_stage(output, TASK, 2, REQUIREMENTS, Lock())
            self.assertTrue((output / "sample/2/sample.json").exists())
            self.assertFalse((output / "sample/2/result.json").exists())
            result = bank.generate_stage(output, TASK, 2, REQUIREMENTS, Lock())
            self.assertEqual([witness()], result["witnesses"])
            call.assert_called_once()
            self.assertEqual(2, validate.call_count)

    def test_interrupted_model_call_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            bank.record(output / "sample/2/intent.json", {"prompt_sha256": "sha"})
            with (patch.object(bank.model, "sample") as sample,
                  self.assertRaisesRegex(ValueError, "reconciliation")):
                bank.generate_stage(output, TASK, 2, REQUIREMENTS, Lock())
            sample.assert_not_called()

    def test_frozen_bank_rejects_changed_image(self):
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(bank.slop, "pin_images", side_effect=[{"default": "sha256:one"},
                                                                {"default": "sha256:two"}]) as pin):
            path = Path(tmp) / "bank.json"
            bank.record(path, {"provenance": bank.provenance(), "inputs": {}})
            with self.assertRaisesRegex(ValueError, "provenance differs"):
                bank.load_bank(path, {})
            self.assertEqual(2, pin.call_count)
            pin.assert_called_with(True, families={"default", "dynamic_buffer"})

    def test_frozen_bank_rejects_changed_public_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bank.json"
            entry = {"public_sha256": bank.digest(REQUIREMENTS), "witnesses": [witness()], "rejected": []}
            data = {"provenance": {"version": 1}, "inputs": {"sample": {"2": entry}}}
            bank.record(path, data)
            with (patch.object(bank, "provenance", return_value={"version": 1}),
                  patch.object(bank, "public_stages", return_value=[(TASK, 2, REQUIREMENTS)])):
                self.assertEqual(data, bank.load_bank(path, {"sample": {"2": [1]}}))
                with patch.object(bank, "public_stages", return_value=[(TASK, 2, ["changed"])]):
                    with self.assertRaisesRegex(ValueError, "input differs"):
                        bank.load_bank(path, {"sample": {"2": [1]}})


if __name__ == "__main__":
    unittest.main()
