"""Offline regression tests for the paired refinement coordinator."""
import json
from pathlib import Path
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import diagnostic
import feedback_run as runner
from diagnostic import model, record


class FeedbackRunTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / "pairs" / "example"
        self.quota = patch.object(model, "quota_managed", return_value=False)
        self.quota.start()
        self.addCleanup(self.quota.stop)
        self.calls = []

    def sample(self, path, prompt, schema, timeout, *, allow_invalid=False):
        self.calls.append(prompt)
        return record(path, {"prompt_sha256": model.digest(prompt), "usage": {"output_tokens": 2},
                             "seconds": 1.0, "answer": {"files": [{"path": "main.py", "contents": "ok"}]}})

    def test_exactly_one_call_each_across_resume(self):
        with patch.object(model, "sample", side_effect=self.sample):
            budget = runner.Budget(self.root, 2)
            result_a = runner.refine(self.folder, "A", "same", budget)
            self.assertEqual(len(self.calls), 1)
            budget = runner.Budget(self.root, 2)
            self.assertEqual(runner.refine(self.folder, "A", "same", budget), result_a)
            runner.refine(self.folder, "B", "feedback", budget)
            self.assertEqual(len(self.calls), 2)
            budget = runner.Budget(self.root, 2)
            runner.refine(self.folder, "A", "same", budget)
            runner.refine(self.folder, "B", "feedback", budget)
            self.assertEqual(len(self.calls), 2)
            self.assertIsNone(runner.refine(self.folder, "C", "extra", budget))

    def test_changed_prompt_conflicts(self):
        with patch.object(model, "sample", side_effect=self.sample):
            runner.refine(self.folder, "A", "old", runner.Budget(self.root, 2))
            with self.assertRaises(ValueError):
                runner.refine(self.folder, "A", "new", runner.Budget(self.root, 2))
        self.assertEqual(len(self.calls), 1)

    def test_unconfirmed_payment_not_retried(self):
        record(self.folder / "A-intent.json", {"prompt_sha256": model.digest("same")})
        with patch.object(model, "sample") as sample, self.assertRaisesRegex(ValueError, "reconciliation"):
            runner.refine(self.folder, "A", "same", runner.Budget(self.root, 2))
        sample.assert_not_called()

    def test_timeout_is_terminal(self):
        with patch.object(model, "sample", side_effect=subprocess.TimeoutExpired("model", 900)) as sample:
            original = runner.refine(self.folder, "B", "feedback", runner.Budget(self.root, 2))
            recovered = runner.refine(self.folder, "B", "feedback", runner.Budget(self.root, 2))
        self.assertEqual(original["status"], "author_timeout")
        self.assertEqual(original, recovered)
        self.assertEqual(sample.call_count, 1)

    def test_budget_counts_failed_attempts(self):
        with patch.object(model, "sample", side_effect=RuntimeError("transport")):
            with self.assertRaises(RuntimeError):
                runner.refine(self.folder, "A", "same", runner.Budget(self.root, 1))
        with patch.object(model, "sample") as sample:
            self.assertIsNone(runner.refine(self.folder, "B", "other", runner.Budget(self.root, 1)))
            sample.assert_not_called()

    def test_output_has_no_second_writer(self):
        with diagnostic.acquire_output_lock(self.root):
            with self.assertRaises(ValueError):
                diagnostic.acquire_output_lock(self.root)

    def test_paired_prompts_only_differ_by_public_feedback(self):
        material = {"requirements": ["p"], "input_files": {}, "draft_files": {}, "draft_invalid": None}
        a = runner.refinement_prompt("guidance", material)
        feedback = {"semantic_witnesses": [{"id": "w1", "status": "caught", "code": "check()"}]}
        b = runner.refinement_prompt("guidance", material, feedback)
        preamble_a, data_a = a.split("\n", 1)
        preamble_b, data_b = b.split("\n", 1)
        payload = json.loads(data_b)
        self.assertEqual(payload.pop("public_feedback"), feedback)
        self.assertEqual(preamble_a, preamble_b)
        self.assertEqual(data_a, runner.canonical(payload))

    def test_invalid_submission_is_not_replaced_by_draft(self):
        for files in ([], [{"path": "../bad.py", "contents": "bad"}]):
            result = runner.normalize_answer({"files": files})
            self.assertEqual(result["files"], {})
            self.assertIsNotNone(result["invalid"])

    def test_evaluator_gets_no_arm_identity(self):
        pair_key = {"task_id": "scb-example", "checkpoint": 2, "profile": "current", "repeat": 1}
        candidate = {"files": {"main.py": "ok"}, "invalid": None}
        snapshots = dict.fromkeys(runner.SNAPSHOTS, candidate)
        evaluated = []

        def grade(snapshot):
            evaluated.append(snapshot)
            return {"snapshot_id": snapshot["snapshot_id"], "grade": {"status": "tested",
                    "passed": 1, "total": 1}, "cases": {"example": "pass"}}

        with patch.object(runner.feedback_report, "evaluate", side_effect=grade):
            runner.evaluate_pair(self.folder, pair_key, snapshots, runner.Semaphore(1))
            runner.evaluate_pair(self.folder, pair_key, snapshots, runner.Semaphore(1))
        self.assertEqual(len(evaluated), 3)
        self.assertEqual(len({entry["snapshot_id"] for entry in evaluated}), 3)
        for snapshot in evaluated:
            self.assertEqual(set(snapshot), {"snapshot_id", "task_id", "checkpoint", "files", "invalid"})
            self.assertEqual(snapshot["checkpoint"], 2)

    def test_failed_grading_is_retried_without_more_model_calls(self):
        pair_key = {"task_id": "scb-example", "checkpoint": 1, "profile": "current", "repeat": 1}
        folder = runner.pair_directory(self.root, pair_key)
        material = {"requirements": ["p"], "input_files": {}, "draft_files": {"main.py": "ok"},
                    "draft_invalid": False}
        pair = {**pair_key, "input": material}
        entry = {"key": pair_key, "order": ["A", "B"], "asset_roots": []}
        record(self.root / "plan.json", {"pairs": [entry]})
        calls = []

        def grade(snapshot):
            calls.append(snapshot["snapshot_id"])
            failure = len(calls) == 1
            return {"snapshot_id": snapshot["snapshot_id"],
                    "grade": {"status": "infrastructure_error"} if failure else
                             {"status": "tested", "passed": 1, "total": 1},
                    "cases": {} if failure else {"example": "pass"}}

        with (patch.object(model, "sample", side_effect=self.sample),
              patch.object(runner.feedback_inputs, "public_feedback", return_value={"status": "ok"}),
              patch.object(runner.feedback_report, "evaluate", side_effect=grade)):
            self.assertFalse(runner.run_pair(self.root, pair, entry, {"current": "frozen"},
                                            runner.Budget(self.root, 2), runner.Semaphore(1)))
            failed_identity = calls[0]
            attempt_dir = folder / "evaluations" / "attempts" / failed_identity
            self.assertEqual(diagnostic.read(attempt_dir / "1.json")["grade"]["status"], "infrastructure_error")
            partial = runner.report(self.root)
            self.assertFalse(partial["complete"])
            unknown = [metrics for metrics in partial["profiles"]["current"]["metrics"].values()
                       if metrics["unknown_stages"]]
            self.assertEqual(len(unknown), 1)
            self.assertIsNone(unknown[0]["green_chain_fraction"])
            self.assertFalse(partial["contract_contrast"]["eligible_for_independent_validation"])
            self.assertTrue(runner.run_pair(self.root, pair, entry, {"current": "frozen"},
                                           runner.Budget(self.root, 2), runner.Semaphore(1)))
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[-1], failed_identity)
            self.assertEqual(diagnostic.read(attempt_dir / "2.json")["grade"]["status"], "tested")
            self.assertEqual(diagnostic.read(attempt_dir / "1.json")["grade"]["status"], "infrastructure_error")
            recovered = runner.report(self.root)
            self.assertTrue(recovered["complete"])
            self.assertTrue(all(metrics["green_chain_fraction"] == 1
                                for metrics in recovered["profiles"]["current"]["metrics"].values()))

    def test_partial_report_keeps_known_author_failures_before_grading(self):
        pair_key = {"task_id": "scb-example", "checkpoint": 1, "profile": "current", "repeat": 1}
        material = {"requirements": ["p"], "input_files": {}, "draft_files": {}, "draft_invalid": True}
        pair = {**pair_key, "input": material}
        entry = {"key": pair_key, "order": ["A", "B"], "asset_roots": []}
        record(self.root / "plan.json", {"pairs": [entry]})
        with (patch.object(model, "sample", side_effect=subprocess.TimeoutExpired("model", 900)) as sample,
              patch.object(runner.feedback_inputs, "public_feedback", return_value={"status": "caught"}),
              patch.object(runner.feedback_report, "evaluate") as evaluate):
            self.assertFalse(runner.run_pair(self.root, pair, entry, {"current": "frozen"},
                                            runner.Budget(self.root, 1), runner.Semaphore(1)))
            result = runner.report(self.root)
        self.assertEqual(sample.call_count, 1)
        evaluate.assert_not_called()
        metrics = result["profiles"]["current"]["metrics"]
        self.assertEqual(metrics["D"]["failed_stages"], 1)
        self.assertEqual(metrics["A"]["failed_stages"], 1)
        self.assertEqual(metrics["B"]["unknown_stages"], 1)
        self.assertEqual(metrics["A"]["statuses"], {"author_timeout": 1})
        self.assertFalse(result["complete"])

    def test_invalid_staging_is_known_even_before_other_arm_or_candidate_write(self):
        cases = [
            ("long", [{"path": "x" * 300, "contents": "bad"}]),
            ("asset", [{"path": "assets/input.txt", "contents": "bad"}]),
            ("unicode", [{"path": "main.py", "contents": chr(0xD800)}]),
        ]
        for name, files in cases:
            with self.subTest(name=name), TemporaryDirectory() as output:
                output = Path(output)
                pair_key = {"task_id": "scb-example", "checkpoint": 1, "profile": "current", "repeat": 1}
                folder = runner.pair_directory(output, pair_key)
                material = {"requirements": ["p"], "input_files": {}, "draft_files": {"main.py": "ok"},
                            "draft_invalid": False}
                pair = {**pair_key, "input": material, "asset_roots": ["assets"]}
                entry = {"key": pair_key, "order": ["A", "B"], "asset_roots": ["assets"]}
                record(output / "plan.json", {"pairs": [entry]})

                def call(prompt, schema, timeout):
                    return {"prompt_sha256": model.digest(prompt), "answer": {"files": files},
                            "usage": {"output_tokens": 9}, "seconds": 2}

                with (patch.object(model, "isolated_call", side_effect=call) as isolated,
                      patch.object(runner.feedback_inputs, "public_feedback", return_value={"status": "ok"}),
                      patch.object(runner.feedback_report, "evaluate") as evaluate):
                    self.assertFalse(runner.run_pair(output, pair, entry, {"current": "frozen"},
                                                    runner.Budget(output, 1), runner.Semaphore(1)))
                    candidate = diagnostic.read(folder / "A-candidate.json")
                    self.assertTrue(candidate["invalid"])
                    self.assertEqual(candidate["files"], {})
                    self.assertEqual(candidate["usage"], {"output_tokens": 9})
                    result = runner.report(output)
                    self.assertEqual(result["profiles"]["current"]["metrics"]["A"]["statuses"],
                                     {"invalid_submission": 1})
                    # Simulate interruption between successful sample and normalized candidate publication.
                    (folder / "A-candidate.json").unlink()
                    self.assertEqual(runner.report(output), result)
                    self.assertFalse(runner.run_pair(output, pair, entry, {"current": "frozen"},
                                                    runner.Budget(output, 1), runner.Semaphore(1)))
                    self.assertEqual(diagnostic.read(folder / "A-candidate.json"), candidate)
                    self.assertEqual(isolated.call_count, 1)
                    evaluate.assert_not_called()

    def test_completed_invalid_sample_counts_in_partial_report_before_candidate_write(self):
        pair_key = {"task_id": "scb-example", "checkpoint": 1, "profile": "current", "repeat": 1}
        folder = runner.pair_directory(self.root, pair_key)
        record(self.root / "plan.json", {"pairs": [{"key": pair_key, "asset_roots": []}]})
        record(folder / "A-intent.json", {"prompt_sha256": "fixture"})
        record(folder / "A-sample.json", {"answer": None, "invalid": "Malformed response",
                                          "usage": {"output_tokens": 9}, "seconds": 2})
        result = runner.report(self.root)
        metrics = result["profiles"]["current"]["metrics"]
        self.assertEqual(metrics["A"]["failed_stages"], 1)
        self.assertEqual(metrics["B"]["unknown_stages"], 1)
        self.assertEqual(result["costs"]["A"]["tokens"], {"output_tokens": 9})

    def test_costs_include_transport_and_unprocessed_sample(self):
        pair_key = {"task_id": "scb-example", "checkpoint": 2, "profile": "current", "repeat": 1}
        folder = runner.pair_directory(self.root, pair_key)
        for branch in ("A", "B"):
            record(folder / f"{branch}-intent.json", {"prompt_sha256": "fixture"})
        record(folder / "A-transport.json", {"seconds": 5})
        record(folder / "B-sample.json", {"usage": {"output_tokens": 9}, "seconds": 8})
        costs = runner.receipt_costs(self.root, [{"key": pair_key}])
        self.assertEqual(costs["A"]["seconds"], 5)
        self.assertEqual(costs["A"]["unknown_usage"], 1)
        self.assertEqual(costs["B"]["seconds"], 8)
        self.assertEqual(costs["B"]["tokens"], {"output_tokens": 9})
        self.assertEqual(costs["B"]["unknown_usage"], 0)

    def test_completed_invalid_sample_counts_as_submission(self):
        invalid = {"answer": None, "invalid": "No structured answer", "seconds": 7,
                   "usage": {"output_tokens": 3}}
        with patch.object(model, "sample", return_value=invalid):
            candidate = runner.refine(self.folder, "A", "same", runner.Budget(self.root, 1))
        self.assertEqual(candidate["invalid"], "No structured answer")
        self.assertEqual(candidate["files"], {})
        self.assertEqual(candidate["usage"], {"output_tokens": 3})

    def test_pinned_skill_checkout_rejects_dirty_and_ignored_files(self):
        checkout = self.root / "skill"
        checkout.mkdir()

        def git(*args):
            return subprocess.check_output(["git", "-C", str(checkout), *args], text=True,
                                           stderr=subprocess.STDOUT).strip()

        git("init")
        scope = checkout / "skills" / "timmy-code-style"
        scope.mkdir(parents=True)
        guide = scope / "SKILL.md"
        guide.write_text("original")
        (checkout / ".gitignore").write_text("extra.md\n")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@localhost",
            "-c", "commit.gpgsign=false", "commit", "-m", "fixture")
        sha = git("rev-parse", "HEAD")
        with patch.dict(runner.feedback_inputs.PROFILES, {"current": sha}):
            self.assertEqual(runner.verify_skill_checkout(checkout, "current"), sha)
            guide.write_text("changed")
            self.assertEqual(git("rev-parse", "HEAD"), sha)
            with self.assertRaisesRegex(ValueError, "dirty"):
                runner.verify_skill_checkout(checkout, "current")
            guide.write_text("original")
            (scope / "extra.md").write_text("ignored")
            with self.assertRaisesRegex(ValueError, "dirty"):
                runner.verify_skill_checkout(checkout, "current")

    def test_registered_plan_must_match_before_importing_drafts(self):
        pilot = self.root / "pilot.json"
        record(pilot, {"stand": "fixture"})
        plan = {"pilot_manifest": str(pilot), "seed": 17, "runs": [],
                "max_calls": 4, "prior_checkpoints": {"task": {"2": [1]}}}
        with (patch.object(runner.pilot_manifest, "verify", return_value=[]),
              patch.object(runner.feedback_inputs, "validate_plan_sources", return_value={}),
              patch.object(runner.feedback_inputs, "load_pairs") as load,
              patch.object(model, "sample") as sample):
            with self.assertRaisesRegex(ValueError, "Register"):
                runner.prepare(plan, self.root)
            original = runner.registration(plan, 4, 2)
            record(self.root / "registration.json", original)
            changed = {**plan, "prior_checkpoints": {"task": {"2": []}}}
            with self.assertRaisesRegex(ValueError, "Registered experiment differs"):
                runner.prepare(changed, self.root)
            with self.assertRaisesRegex(ValueError, "Registered experiment differs"):
                runner.prepare(plan, self.root, jobs=3)
            with patch.object(runner.pilot_manifest, "digest_file", return_value="changed runner"):
                with self.assertRaisesRegex(ValueError, "Registered experiment differs"):
                    runner.prepare(plan, self.root)
            load.assert_not_called()
            sample.assert_not_called()
            self.assertEqual(diagnostic.read(self.root / "registration.json"), original)

    def test_public_witness_bank_is_frozen_before_drafts_are_imported(self):
        pilot = self.root / "pilot.json"
        record(pilot, {"stand": "fixture"})
        plan = {"pilot_manifest": str(pilot), "seed": 17, "runs": [],
                "max_calls": 4, "prior_checkpoints": {"scb-example": {"1": []}},
                "witness_bank": str(self.root / "bank.json")}
        witness = {"id": "w1", "description": "contract", "requirement": "p", "code": "check()"}
        witnesses = [witness]
        bank = {"inputs": {"scb-example": {"1": {"witnesses": witnesses}}}}
        pairs = [{"task_id": "scb-example", "checkpoint": 1, "profile": profile, "repeat": repeat,
                  "origin": {"run_id": f"{profile}-{repeat}"}, "prior_specs": [], "asset_roots": [],
                  "input": {"requirements": ["p"], "input_files": {}, "draft_files": {"main.py": "ok"},
                            "draft_invalid": False}}
                 for profile, repeat in (("current", 1), ("vanilla", 2))]
        with (patch.object(runner.pilot_manifest, "verify", return_value=[]),
              patch.object(runner.feedback_inputs, "validate_plan_sources", return_value={}),
              patch.object(runner.public_witness_bank, "load_bank", return_value=bank) as load_bank,
              patch.object(runner.feedback_inputs, "load_pairs", return_value=pairs) as load_pairs,
              patch.object(runner, "load_guidance", return_value={"current": "frozen", "vanilla": ""})):
            registered = runner.registration(plan, 4, 2)
            self.assertEqual(registered["witness_bank_sha256"], runner.fingerprint(bank))
            load_pairs.assert_not_called()
            load_bank.assert_called_with(Path(plan["witness_bank"]), plan["prior_checkpoints"])
            record(self.root / "registration.json", registered)
            frozen, loaded, _ = runner.prepare(plan, self.root)
            self.assertTrue(all(pair["witnesses"] == witnesses for pair in loaded))
            self.assertTrue(all(entry["witnesses_sha256"] == runner.fingerprint(witnesses)
                                for entry in frozen["pairs"]))
            load_pairs.reset_mock()
            witness["code"] = "different()"
            with self.assertRaisesRegex(ValueError, "Registered experiment differs"):
                runner.prepare(plan, self.root)
            load_pairs.assert_not_called()

    def test_draft_protocol_must_be_direct_and_match_registered_author(self):
        manifest = {"model": model.MODEL, "effort": model.EFFORT, "client": model.CLIENT,
                    "author_workflow": "details",
                    "provenance": {"author_protocol": "old"}}
        pairs = [{"profile": "vanilla", "repeat": 1, "manifest": manifest}]
        plan = {"runs": [{"profile": "vanilla", "repeat": 1}]}
        with (patch.object(runner.subprocess, "check_output", return_value="test"),
              patch.object(diagnostic, "author_protocol", return_value="current")):
            with self.assertRaisesRegex(ValueError, "Draft author protocol"):
                runner.load_guidance(plan, pairs)
            manifest["author_workflow"] = "direct"
            with self.assertRaisesRegex(ValueError, "Draft author protocol"):
                runner.load_guidance(plan, pairs)

    def test_plan_records_all_known_invalid_drafts_before_budget_truncation(self):
        plan = {"pilot_manifest": str(self.root / "pilot.json"), "seed": 17,
                "runs": [], "max_calls": 1}
        record(Path(plan["pilot_manifest"]), {"stand": "fixture"})
        pairs = [
            {"task_id": "scb-example", "checkpoint": cp, "profile": "current", "repeat": 1,
             "origin": {"run_id": "example"}, "prior_specs": [], "asset_roots": [],
             "input": {"requirements": ["p"] * cp, "input_files": {},
                       "draft_files": {} if cp == 2 else {"main.py": "ok"}, "draft_invalid": cp == 2}}
            for cp in (1, 2)
        ]
        with (patch.object(runner.pilot_manifest, "verify", return_value=[]),
              patch.object(runner.feedback_inputs, "validate_plan_sources", return_value={}),
              patch.object(runner.feedback_inputs, "load_pairs", return_value=pairs),
              patch.object(runner, "load_guidance", return_value={"current": "frozen"}),
              patch.object(runner.feedback_inputs, "public_feedback", return_value={"status": "caught"}),
              patch.object(model, "sample", side_effect=self.sample) as sample,
              patch.object(runner.feedback_report, "evaluate") as evaluate):
            record(self.root / "registration.json", runner.registration(plan, 4, 2))
            frozen, loaded, guidance = runner.prepare(plan, self.root)
            sample.assert_not_called()
            for before in (True, False):
                if not before:
                    self.assertFalse(runner.run_pairs(self.root, frozen, loaded, guidance, 1, 1))
                metrics = runner.report(self.root)["profiles"]["current"]["metrics"]["D"]
                self.assertEqual(metrics["failed_stages"], 1)
                self.assertEqual(metrics["unknown_stages"], 1)
                self.assertEqual(metrics["green_chain_fraction"], 0)
            self.assertEqual(sample.call_count, 1)
            evaluate.assert_not_called()

    def test_cli_plan_run_report_on_fixed_two_stage_chain(self):
        plan = self.root / "source-plan.json"
        pilot = self.root / "pilot.json"
        record(pilot, {"stand": "fixture"})
        record(plan, {"pilot_manifest": str(pilot), "seed": 17, "runs": [],
                      "max_calls": 4})
        output = self.root / "result"
        pairs = []
        previous = {}
        for checkpoint in (1, 2):
            draft = {"main.py": f"draft {checkpoint}"}
            pairs.append({"task_id": "scb-example", "checkpoint": checkpoint,
                          "profile": "current", "repeat": 1, "origin": {"run_id": "example"},
                          "prior_specs": [], "asset_roots": [], "input": {"requirements": ["p"] * checkpoint,
                          "input_files": previous, "draft_files": draft, "draft_invalid": False}})
            previous = draft

        def grade(snapshot):
            return {"snapshot_id": snapshot["snapshot_id"], "grade": {"status": "tested",
                    "passed": 1, "total": 1}, "cases": {"example": "pass"}}

        def invoke(mode, *arguments):
            stdout = StringIO()
            args = ["feedback_run", mode, "--plan", str(plan), "--output", str(output), *arguments]
            with patch.object(sys, "argv", args), redirect_stdout(stdout):
                status = runner.main()
            return status, json.loads(stdout.getvalue())

        with (patch.object(runner.pilot_manifest, "verify", return_value=[]),
              patch.object(runner.feedback_inputs, "validate_plan_sources", return_value={}),
              patch.object(runner.feedback_inputs, "load_pairs", return_value=pairs),
              patch.object(runner, "load_guidance", return_value={"current": "frozen"}),
              patch.object(runner.feedback_inputs, "public_feedback", return_value={"status": "caught"}),
              patch.object(model, "sample", side_effect=self.sample),
              patch.object(runner.feedback_report, "evaluate", side_effect=grade)):
            self.assertEqual(invoke("register"), (0, {"registered": True, "max_calls": 4}))
            self.assertEqual(invoke("plan"), (0, {"pairs": 2, "max_calls": 4}))
            self.assertEqual(self.calls, [])
            status, summary = invoke("run", "--max-calls", "4")
            self.assertEqual(status, 0)
            self.assertEqual(len(self.calls), 4)
            self.assertEqual(invoke("report"), (0, summary))
            self.assertEqual(invoke("run", "--max-calls", "4"), (0, summary))
            self.assertEqual(len(self.calls), 4)
        second_stage_payloads = [json.loads(prompt.split("\n", 1)[1]) for prompt in self.calls[2:]]
        self.assertTrue(all(payload["input"]["input_files"] == {"main.py": "draft 1"}
                            for payload in second_stage_payloads))
        self.assertNotIn("draft 1", json.dumps(summary))
        self.assertEqual(len(list((output / "private_reports").glob("*.json"))), 1)

if __name__ == "__main__":
    unittest.main()
