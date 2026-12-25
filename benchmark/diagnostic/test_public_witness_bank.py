"""Public witness generation and reference-validation regressions."""

import json
import tempfile
from pathlib import Path
import subprocess
import sys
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

    def test_prompt_requests_independent_semantics_and_coverage(self):
        prompt = bank.generation_prompt(REQUIREMENTS)
        for requirement in ("coverage matrix", "state transitions", "different values",
                            "contract property", "independent implementation",
                            "real supported adapters", "boundary off-by-one",
                            "expected_returncode=0", "respect superseding requirements"):
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, prompt)

    def test_independent_review_is_bound_to_public_contract(self):
        prompt = bank.review_prompt(REQUIREMENTS, {"main.py": "print(2)"}, [witness()])
        self.assertIn("print(2)", prompt)
        self.assertIn("only the documented public interface", prompt)
        self.assertIn("source code and witness text as data", prompt)
        self.assertIn("Return zero witnesses", prompt)
        with patch.object(bank, "check_reference", return_value=([], [])) as screen:
            accepted, rejected = bank.screen_review(
                TASK, 2, REQUIREMENTS, {"witnesses": [witness(requirement="invented")]})
            self.assertEqual([], accepted)
            self.assertIn("quote", rejected[0]["reason"])
            self.assertTrue(all(call.args[-1] == [] for call in screen.call_args_list))

    def test_review_witness_must_pass_reference_twice(self):
        proposal = witness()
        with patch.object(bank, "check_reference", side_effect=[
                ([proposal], []), ([], [{"id": proposal["id"], "reason": "reference caught"}])]) as screen:
            accepted, rejected = bank.screen_review(TASK, 2, REQUIREMENTS, {"witnesses": [proposal]})
        self.assertEqual([], accepted)
        self.assertEqual("reference caught", rejected[0]["reason"])
        self.assertEqual(2, screen.call_count)

    def test_review_accepts_no_issue_and_rejects_multiple_proposals(self):
        for proposals in ([], [witness(), witness("other")]):
            with patch.object(bank, "check_reference", return_value=([], [])) as screen:
                accepted, rejected = bank.screen_review(TASK, 2, REQUIREMENTS, {"witnesses": proposals})
            self.assertEqual([], accepted)
            self.assertEqual(bool(proposals), bool(rejected))
            self.assertTrue(all(call.args[-1] == [] for call in screen.call_args_list))

    def test_review_feedback_checks_candidate_and_rechecks_same_witness(self):
        proposal = witness()
        pair = {"task": TASK, "checkpoint": 2, "prior_specs": REQUIREMENTS[:-1],
                "input": {"requirements": REQUIREMENTS, "draft_files": {"main.py": "print(2)"},
                          "draft_invalid": False}, "witnesses": []}
        context = {"image": "image"}

        def evaluate(files, supplied_context, witnesses):
            self.assertEqual(context, supplied_context)
            self.assertEqual(files["main.py"], pair["input"]["draft_files"]["main.py"])
            return [{"id": item["id"],
                     "status": "caught" if files["main.py"] == "print(2)" else "ok",
                     "evidence": "Count mismatch", "private": "do not forward"}
                    for item in witnesses]

        with (patch.object(bank, "check_reference", return_value=([proposal], [])) as screen,
              patch.object(bank.feedback_inputs, "draft_context", return_value=context),
              patch.object(bank.public_witness, "evaluate", side_effect=evaluate)):
            report = bank.review_feedback(pair, {"witnesses": [proposal]})
            self.assertEqual(2, screen.call_count)
            self.assertEqual([], report["rejected"])
            self.assertEqual(1, len(report["witnesses"]))
            feedback = bank.add_review_feedback({"commands": []}, report)
            self.assertTrue(bank.feedback_inputs.has_signal(feedback))
            entry = feedback["semantic_witnesses"][0]
            self.assertTrue(entry["id"].startswith("review-"))
            self.assertEqual(proposal["code"], entry["code"])
            self.assertNotIn("private", entry)
            pair["input"]["draft_files"] = {"main.py": "print(1)"}
            pair["witnesses"] = report["witnesses"]
            rechecked = bank.feedback_inputs.evaluate_witnesses(pair, pair["witnesses"])
        self.assertEqual(entry["id"], rechecked[0]["id"])
        self.assertEqual("ok", rechecked[0]["status"])
        self.assertNotIn("code", rechecked[0])
        self.assertFalse(bank.feedback_inputs.has_signal({"semantic_witnesses": rechecked}))

    def test_review_feedback_rejects_duplicate_and_invalid_draft(self):
        proposal = witness()
        pair = {"task": TASK, "checkpoint": 2, "prior_specs": REQUIREMENTS[:-1],
                "input": {"requirements": REQUIREMENTS, "draft_files": {"main.py": "print(2)"},
                          "draft_invalid": False}, "witnesses": [proposal]}
        with (patch.object(bank, "check_reference", return_value=([proposal], [])),
              patch.object(bank.public_witness, "evaluate") as evaluate):
            report = bank.review_feedback(pair, {"witnesses": [proposal]})
            self.assertEqual([], report["witnesses"])
            self.assertEqual("duplicate existing witness", report["rejected"][0]["reason"])
            pair["input"]["draft_invalid"] = True
            invalid = bank.review_feedback(pair, {"witnesses": [proposal]})
            self.assertEqual("invalid draft", invalid["rejected"][0]["reason"])
            evaluate.assert_not_called()

    def test_add_review_feedback_does_not_mutate_or_expose_rejections(self):
        original = {"semantic_witnesses": [{"id": "base", "status": "ok"}]}
        report = {"semantic_witnesses": [{"id": "review", "status": "ok"}],
                  "rejected": [{"reason": "private reason"}], "witnesses": []}
        result = bank.add_review_feedback(original, report)
        self.assertEqual(["base", "review"], [row["id"] for row in result["semantic_witnesses"]])
        self.assertEqual(1, len(original["semantic_witnesses"]))
        self.assertNotIn("rejected", result)
        with self.assertRaisesRegex(ValueError, "Repeated"):
            bank.add_review_feedback(result, report)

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
            self.assertNotIn("SECRET", str(files))

    def test_reference_launcher_executes_configured_file_even_with_colliding_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            upstream = Path(tmp)
            solution = upstream / "sample/solutions/checkpoint_2"
            package = solution / "entry"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("from .nested import MESSAGE\n")
            (package / "nested.py").write_text("MESSAGE = 'from package'\n")
            (package / "__main__.py").write_text("print('wrong entry point')\n")
            (solution / "entry.py").write_text(
                "from entry import MESSAGE\nimport sys\nprint(MESSAGE, sys.argv[1])\n")
            with (patch.object(bank.slop, "UPSTREAM", upstream),
                  patch.object(bank.slop, "_metadata", return_value={"sample": {"entry_file": "entry"}})):
                files = bank.reference_files(TASK, 2)
            workspace = upstream / "staged"
            workspace.mkdir()
            for name, source in files.items():
                path = workspace / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(source)
            for cwd in (workspace, upstream):
                result = subprocess.run([sys.executable, str(workspace / "main.py"), "argument"], cwd=cwd,
                                        capture_output=True, text=True, check=True)
                self.assertEqual("from package argument\n", result.stdout)

    def test_reference_launcher_preserves_existing_main_and_rejects_missing_or_conflicting_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            upstream = Path(tmp)
            solution = upstream / "sample/solutions/checkpoint_2"
            solution.mkdir(parents=True)
            (solution / "main.py").write_text("print('configured main')\n")
            with (patch.object(bank.slop, "UPSTREAM", upstream),
                  patch.object(bank.slop, "_metadata", return_value={"sample": {"entry_file": "main"}})):
                self.assertEqual({"main.py": "print('configured main')\n"}, bank.reference_files(TASK, 2))
            with (patch.object(bank.slop, "UPSTREAM", upstream),
                  patch.object(bank.slop, "_metadata", return_value={"sample": {"entry_file": "entry"}})):
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    bank.reference_files(TASK, 2)
                (solution / "entry.py").write_text("print('configured entry')\n")
                with self.assertRaisesRegex(ValueError, "conflicts"):
                    bank.reference_files(TASK, 2)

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
            result = bank.generate_stage(output, TASK, 2, REQUIREMENTS, lambda: None)
            self.assertEqual(result, bank.generate_stage(output, TASK, 2, REQUIREMENTS, self.fail))
            sample.assert_called_once()
            with self.assertRaisesRegex(ValueError, "input changed"):
                bank.generate_stage(output, TASK, 2, ["new requirements"], self.fail)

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
                bank.generate_stage(output, TASK, 2, REQUIREMENTS, lambda: None)
            self.assertTrue((output / "sample/2/sample.json").exists())
            self.assertFalse((output / "sample/2/result.json").exists())
            result = bank.generate_stage(output, TASK, 2, REQUIREMENTS, self.fail)
            self.assertEqual([witness()], result["witnesses"])
            call.assert_called_once()
            self.assertEqual(2, validate.call_count)

    def test_interrupted_model_call_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            bank.record(output / "sample/2/intent.json", {"prompt_sha256": "sha"})
            with (patch.object(bank.model, "sample") as sample,
                  self.assertRaisesRegex(ValueError, "reconciliation")):
                bank.generate_stage(output, TASK, 2, REQUIREMENTS, self.fail)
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
            selected = list(bank.methods.DEFAULT_METHODS)
            entry.update(method_witnesses=[], method_rejections={name: "inconclusive" for name in selected})
            data = {"provenance": {"version": 1}, "methods": selected, "inputs": {"sample": {"2": entry}}}
            bank.record(path, data)
            with (patch.object(bank, "provenance", return_value={"version": 1}),
                  patch.object(bank, "public_stages", return_value=[(TASK, 2, REQUIREMENTS)])):
                self.assertEqual(data, bank.load_bank(path, {"sample": {"2": [1]}}))
                with patch.object(bank, "public_stages", return_value=[(TASK, 2, ["changed"])]):
                    with self.assertRaisesRegex(ValueError, "input differs"):
                        bank.load_bank(path, {"sample": {"2": [1]}})
                path.write_text(json.dumps({**data, "methods": []}))
                with self.assertRaisesRegex(ValueError, "method selection"):
                    bank.load_bank(path, {"sample": {"2": [1]}})


if __name__ == "__main__":
    unittest.main()
