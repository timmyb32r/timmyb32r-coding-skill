"""Exercise the selected public checks, including the path to the author."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import feedback_inputs
import feedback_run
import public_feedback_metrics
import public_witness_bank
import witness_methods_bank as methods
import witness_methods_execution as execution
import witness_compare
from diagnostic import model, record


TASK = {"id": "delivery", "name": "delivery"}
HISTORY = {"delivery": {"1": []}}
CONTRACT = ["A ticket costs 7. Both order forms return the total."]


def answer(method):
    first, second = methods.METHODS[method][1]
    data = {"roles": {first: [1], second: [2]}}
    if method == "M09":
        data["delta"] = 7
    return {
        "status": "ready", "reason": "", "requirement": "A ticket costs 7.",
        "requirement_stage": 1, "description": "Check the total",
        "code": "observe('total', 7, int(run_cli('1').stdout))\n"
                + ("observe('total', 14, int(run_cli('2').stdout))" if method == "M09"
                   else "observe('total', 7, int(run_cli('--count=1').stdout))"),
        "method_data": json.dumps(data),
    }


def run_result(second, *, failed=False):
    return {"status": "semantic" if failed else "passed", "evidence": "detail", "seconds": 1,
            "observations": [
                {"kind": "operation", "step": 1, "input": "1"},
                {"kind": "comparison", "step": 1, "label": "total", "observed": 7,
                 "expected": 7, "matched": True},
                {"kind": "operation", "step": 2, "input": "2" if second != 7 else "--count=1"},
                {"kind": "comparison", "step": 2, "label": "total", "observed": second,
                 "expected": 14 if failed else second, "matched": not failed},
            ]}


class WitnessPipelineTest(unittest.TestCase):
    def setUp(self):
        private = TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        self.base = {"id": "ticket", "description": "One ticket", "requirement": "A ticket costs 7.",
                     "code": "check(run_cli('1').stdout.strip() == '7', '7', 'actual')"}
        self.enterContext(patch.object(public_witness_bank, "public_stages", return_value=[(TASK, 1, CONTRACT)]))
        self.enterContext(patch.object(public_witness_bank, "provenance", return_value={"provider": "fake"}))
        self.enterContext(patch.object(public_witness_bank, "reference_files", return_value={"main.py": "PRIVATE"}))
        self.enterContext(patch.object(public_witness_bank, "check_reference", return_value=([self.base], [])))
        self.enterContext(patch.object(public_witness_bank, "reference_context", return_value={}))
        self.enterContext(patch.object(model, "quota_managed", return_value=False))
        self.sample = self.enterContext(patch.object(model, "isolated_call", side_effect=self.generate_answer))

    def generate_answer(self, prompt, schema, timeout):
        self.assertNotIn("PRIVATE", prompt)
        if "witnesses" in schema["properties"]:
            value = {"witnesses": [self.base]}
        else:
            method = next(m for m in ("M08", "M09", "M12") if methods.METHODS[m][0] in prompt)
            value = answer(method)
        return {"prompt_sha256": model.digest(prompt), "answer": value, "seconds": 1, "usage": {}}

    def build(self):
        def verify(files, context, witness):
            return run_result(14 if witness["id"] == "M09" else 7)

        with patch.object(execution, "execute_once", side_effect=verify) as execute:
            bank = public_witness_bank.generate(self.root, HISTORY, 1, max_calls=4)
        self.assertEqual(4, self.sample.call_count)
        self.assertEqual(6, execute.call_count)
        return bank

    def test_selected_checks_share_one_bank_and_resume_without_payment(self):
        bank = self.build()
        entry = bank["inputs"]["delivery"]["1"]
        self.assertEqual(entry["witnesses"], [self.base])
        self.assertEqual([x["id"] for x in entry["method_witnesses"]], ["M08", "M09", "M12"])
        self.assertEqual(public_witness_bank.generate(self.root, HISTORY, 1, max_calls=0), bank)
        self.assertEqual(self.sample.call_count, 4)
        checks = entry["method_witnesses"][0].pop("reference_checks")
        incomplete = self.root / "missing-check.json"
        record(incomplete, bank)
        with self.assertRaisesRegex(ValueError, "reference comparisons"):
            public_witness_bank.load_bank(incomplete, HISTORY)
        entry["method_witnesses"][0]["reference_checks"] = checks
        entry["method_witnesses"][0]["requirement"] = "not in the contract"
        path = self.root / "different.json"
        record(path, bank)
        with self.assertRaises(ValueError):
            public_witness_bank.load_bank(path, HISTORY)

    def test_small_budget_rejected_before_sampling(self):
        with self.assertRaisesRegex(ValueError, "budget"):
            public_witness_bank.generate(self.root, HISTORY, 1, max_calls=3)
        self.sample.assert_not_called()

    def test_timeout_stops_later_stages_including_on_resume(self):
        stages = [(TASK, 1, CONTRACT), (TASK, 2, CONTRACT * 2)]
        history = {"delivery": {"1": [], "2": [1]}}

        def timeout(prompt, schema, seconds):
            if self.sample.call_count == 2:
                raise subprocess.TimeoutExpired("client", seconds)
            return self.generate_answer(prompt, schema, seconds)

        self.sample.side_effect = timeout
        with (patch.object(public_witness_bank, "public_stages", return_value=stages),
              patch.object(execution, "execute_once", return_value=run_result(7))):
            with self.assertRaises(subprocess.TimeoutExpired):
                public_witness_bank.generate(self.root, history, 1, max_calls=8)
            self.assertEqual(self.sample.call_count, 2)
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                public_witness_bank.generate(self.root, history, 1, max_calls=8)
            self.assertEqual(self.sample.call_count, 2)

    def test_timeout_in_base_generator_also_requires_reconciliation(self):
        self.sample.side_effect = subprocess.TimeoutExpired("client", 300)
        with self.assertRaises(subprocess.TimeoutExpired):
            public_witness_bank.generate(self.root, HISTORY, 1, max_calls=4)
        with self.assertRaisesRegex(ValueError, "Unconfirmed"):
            public_witness_bank.generate(self.root, HISTORY, 1, max_calls=4)
        self.sample.assert_called_once()

    def test_loss_while_another_worker_reads_quota_prevents_the_next_intent(self):
        stopped = Event()
        reading = Event()
        stages = [(TASK, 1, CONTRACT), (TASK, 2, CONTRACT * 2)]
        history = {"delivery": {"1": [], "2": [1]}}

        def block_second_check():
            if usage.call_count == 2:
                reading.set()
                self.assertTrue(stopped.wait(timeout=3))
            return 0

        def lose_answer(*args):
            self.assertTrue(reading.wait(timeout=3))
            raise RuntimeError("response lost")

        self.sample.side_effect = lose_answer
        with (patch.object(model, "quota_managed", return_value=True),
              patch.object(public_witness_bank, "public_stages", return_value=stages),
              patch.object(public_witness_bank, "Event", return_value=stopped),
              patch.object(public_witness_bank.diagnostic, "weekly_usage", side_effect=block_second_check) as usage,
              self.assertRaises(RuntimeError)):
            public_witness_bank.generate(self.root, history, 2, max_calls=2, base_only=True)
        self.sample.assert_called_once()
        self.assertEqual(len(list(self.root.rglob("intent.json"))), 1)

    def test_revision_admission_rechecks_stop_after_reading_quota(self):
        budget = feedback_run.Budget(self.root, 2)

        def lose_previous_answer():
            budget.stopped.set()
            return 0

        with (patch.object(model, "quota_managed", return_value=True),
              patch.object(feedback_run.diagnostic, "weekly_usage", side_effect=lose_previous_answer),
              patch.object(model, "sample", side_effect=AssertionError("unexpected revision")) as sample):
            self.assertIsNone(feedback_run.refine(self.root, "A", "prompt", budget))
            sample.assert_not_called()
        self.assertFalse((self.root / "A-intent.json").exists())

    def test_private_detections_and_delivered_feedback_have_distinct_counts(self):
        rows = []
        for repeat in (1, 2):
            key = {"task_id": "delivery", "checkpoint": 1, "profile": "current", "repeat": repeat}
            folder = feedback_run.pair_directory(self.root, key)
            record(folder / "feedback.json", {} if repeat == 1 else {"method_feedback": "total is wrong"})
            record(folder / "method-observations.json", {"observed": True})
            rows.append({**key, "D": {"grade": {"status": "tested", "passed": 0, "total": 1}},
                         "A": None, "B": None})
        with patch.object(public_feedback_metrics, "read_grade_rows", return_value=rows):
            summary = public_feedback_metrics.summarize(public_feedback_metrics.read_rows(self.root))["all"]
        self.assertEqual(1, summary["red_signal_fraction"])
        self.assertEqual(2, summary["coverage"]["red_with_signal"])
        self.assertEqual(1, summary["coverage"]["deliverable"])
        for group in ("signal", "no_signal"):
            self.assertEqual(1, summary["A_to_B"][group]["incomparable"])

    def test_candidate_cannot_skip_second_comparison(self):
        witness = methods.validate_answer("M09", answer("M09"), CONTRACT)["witness"]
        skipped = run_result(14)
        skipped["observations"].pop()
        with patch.object(execution, "evaluate", return_value=skipped):
            result = execution.run_cell({}, {}, {"witness": witness, "status": "ready"})
        self.assertEqual("inconclusive", result["status"])
        self.assertEqual([], result["signals"])

    def test_empty_submission_is_one_entry_failure_in_both_pipelines(self):
        key = {"task_id": "delivery", "checkpoint": 1, "profile": "current", "repeat": 1}
        bank = self.build()
        suite = bank["inputs"]["delivery"]["1"]
        for index, files in enumerate(({}, {"helper.py": "pass"})):
            draft = {"requirements": CONTRACT, "draft_files": files, "draft_invalid": False}
            pair = {**key, **suite, "task": TASK, "prior_specs": [], "input": draft}
            root = self.root / str(index)
            with (patch.object(feedback_inputs, "draft_context", side_effect=AssertionError("no program")),
                  patch.object(witness_compare, "calibration_cases", return_value=[]),
                  patch.object(witness_compare, "run_cell", side_effect=AssertionError("no program"))):
                result = feedback_run.diagnose(root / "compact", [pair], 1)
                self.assertEqual(result["signals"], 1)
                self.assertEqual(result["method_signals"], 0)
                saved = feedback_run.pair_directory(root / "compact", key) / "feedback.json"
                self.assertEqual("missing", feedback_run.read(saved)["entry"])
                entries = {("delivery", 1, method): {} for method in witness_compare.METHODS}
                plan = {"seed": 1, "container_jobs": 1, "pairs": [{"key": key}]}
                rows, _ = witness_compare.populate(root, [pair], [("delivery", 1, {})], entries, plan)
                self.assertEqual(len(rows), len(witness_compare.METHODS))
                self.assertTrue(all(not row["stable"] and row["status"] == "invalid" for row in rows))
                selected = {"delivery": {"methods": list(methods.DEFAULT_METHODS)}}
                self.assertEqual(0, witness_compare.freeze_feedback(root, plan, rows, selected))

    def test_skipped_reference_comparison_is_not_a_repair(self):
        entry = self.build()["inputs"]["delivery"]["1"]
        for witness in entry["method_witnesses"]:
            if witness["id"] == "M09":
                continue
            result = run_result(7)
            # A different check still succeeded on both paths, but the original total is missing.
            for item in result["observations"]:
                if item["kind"] == "comparison":
                    item["label"] = "count"
            with patch.object(execution, "evaluate", return_value=result):
                cell = execution.run_cell({}, {}, {"witness": witness, "status": "ready"})
                self.assertEqual("inconclusive", cell["status"])

    def test_long_detection_counted_privately_and_not_delivered(self):
        witness = methods.validate_answer("M09", answer("M09"), CONTRACT)["witness"]
        witness["code"] += "\n#" + "x" * 5000
        material = {"requirements": CONTRACT, "draft_files": {"main.py": "draft"}, "draft_invalid": False}
        pair = {"task": TASK, "task_id": "delivery", "checkpoint": 1, "input": material,
                "prior_specs": [], "profile": "current", "repeat": 1,
                "witnesses": [], "method_witnesses": [witness]}
        with (patch.object(feedback_inputs.slop, "public_context", return_value={}),
              patch.object(feedback_inputs.gate, "gate_from_context", return_value={"commands": []}),
              patch.object(feedback_inputs.gate, "feedback", return_value={"commands": []}),
              patch.object(execution, "execute_once", return_value=run_result(9, failed=True)) as execute):
            for _ in range(2):
                result = feedback_run.diagnose(self.root, [pair], 1)
                self.assertEqual(1, result["signals"])
                self.assertEqual(1, result["additional"])
                self.assertEqual(0, result["deliverable"])
            self.assertFalse(feedback_run.run_pairs(self.root, {"max_calls": 2}, [pair], {}, 1, 1))
            self.assertEqual(2, execute.call_count)
        self.sample.assert_not_called()
        folder = feedback_run.pair_directory(self.root, feedback_run.key(pair))
        report = feedback_run.read(folder / "method-observations.json")
        self.assertEqual("length_limit", report["omissions"][0]["reason"])
        self.assertNotIn("method_feedback", feedback_run.read(folder / "feedback.json"))

    def test_legacy_and_new_signals_reach_author_without_private_data(self):
        bank = self.build()
        material = {"requirements": CONTRACT, "draft_files": {"main.py": "draft"}, "draft_invalid": False}
        pair = {"task": TASK, "task_id": "delivery", "checkpoint": 1, "input": material,
                "prior_specs": [], "profile": "current", "repeat": 1, "origin": {}, "asset_roots": []}
        output = self.root / "feedback"
        record(output / "registration.json", {})
        with (patch.object(feedback_run, "registration", return_value={}),
              patch.object(feedback_run, "load_witness_bank", return_value=bank),
              patch.object(feedback_inputs, "load_pairs", return_value=[pair]),
              patch.object(feedback_run, "load_guidance", return_value={})):
            _, pairs, _ = feedback_run.prepare({"seed": 1, "max_calls": 2}, output)
        for legacy, found in (("caught", True), ("ok", True), ("ok", False)):
            with self.subTest(legacy=legacy, found=found):
                attempts = [run_result(7), run_result(13, failed=True),
                            run_result(13, failed=True) if found else run_result(14), run_result(7)]
                with (patch.object(feedback_inputs.slop, "public_context", return_value={}),
                      patch.object(feedback_inputs.gate, "gate_from_context", return_value={"commands": []}),
                      patch.object(feedback_inputs.gate, "feedback", return_value={"commands": []}),
                      patch.object(feedback_inputs.public_witness, "evaluate", return_value=[
                          {"id": "ticket", "status": legacy, "evidence": "old result"}]),
                      patch.object(execution, "execute_once", side_effect=attempts)):
                    public = feedback_run.capture_feedback(
                        self.root / f"{legacy}-{found}", pairs[0], feedback_run.Semaphore(1))
                self.assertEqual(public["semantic_witnesses"][0]["status"], legacy)
                self.assertEqual(public_feedback_metrics.has_signal(public), found or legacy == "caught")
                prompt = feedback_run.refinement_prompt("", material, public)
                self.assertNotIn("PRIVATE", prompt)
                self.assertNotIn("M09", prompt)
                if found:
                    self.assertNotIn('"class"', public["method_feedback"])
                    self.assertIn('"observed":13', public["method_feedback"])
                    self.assertIn('"expected":14', public["method_feedback"])
                else:
                    self.assertNotIn("method_feedback", public)

    def test_diagnose_saves_unique_additional_signals_without_revisions(self):
        pairs = [{"task_id": "sample", "checkpoint": 1, "profile": "current", "repeat": n}
                 for n in range(1, 5)]
        caught = {"import": {"status": "caught"}}
        extra = {"method_feedback": "observed 9, expected 7"}
        responses = [caught, extra, {**caught, **extra}, {}]
        with patch.object(feedback_inputs, "public_feedback", side_effect=responses) as execute:
            for _ in range(2):
                result = feedback_run.diagnose(self.root, pairs, 1)
                self.assertEqual(result, {"drafts": 4, "signals": 3, "method_signals": 2,
                                          "additional": 1, "deliverable": 3})
            self.assertEqual(4, execute.call_count)
        self.sample.assert_not_called()

    def test_no_evidence_keeps_prompts_identical(self):
        material = {"requirements": CONTRACT, "draft_files": {"main.py": "draft"}, "draft_invalid": False}
        pair = {"task_id": "sample", "checkpoint": 1, "profile": "current", "repeat": 1,
                "input": material, "method_witnesses": []}
        entry = {"key": feedback_run.key(pair), "order": ["B", "A"], "asset_roots": []}
        with (patch.object(feedback_inputs, "public_feedback", return_value={"commands": [{"status": "timeout"}]}),
              patch.object(feedback_run, "refine", return_value={"files": {}}) as revise,
              patch.object(feedback_run, "evaluate_pair", return_value=True)):
            feedback_run.run_pair(self.root, pair, entry, {"current": "guide"},
                                  feedback_run.Budget(self.root, 2), feedback_run.Semaphore(1))
        self.assertEqual(2, revise.call_count)
        self.assertEqual(revise.call_args_list[0].args[2], revise.call_args_list[1].args[2])
        self.assertNotIn("public_feedback", revise.call_args.args[2])
