import unittest
from unittest.mock import patch
from pathlib import Path
import tempfile

import gate_k_portfolio as fifth
import gate_metrics
import gate_portfolio
import gate_replay
from test_gate_portfolio import proposal
from test_gate_metrics import bound_rows, draft, relation, signal


class FifthPortfolioTest(unittest.TestCase):
    def test_new_family_can_supply_its_own_stage_bank(self):
        first = {**proposal("first"), "improvement": "K4a.boundaries"}
        second = {**proposal("second"), "improvement": "K4b.values"}
        first_contract = gate_portfolio.contract("new-family", 1, ["public"])
        second_contract = gate_portfolio.contract("new-family", 2, ["public", "new"])
        stages = gate_portfolio.carry_portfolio([
            {"contract": first_contract, "proposals": fifth.proposals("new-family", 1, ["public"], [first])},
            {"contract": second_contract, "proposals": fifth.proposals("new-family", 2, ["public", "new"], [first, second])},
        ])
        self.assertEqual(["first"], [row["check"] for row in stages[1]["proposals"]["K4a.boundaries"]])
        self.assertEqual("second", stages[1]["proposals"]["K4b.values"][0]["check"])
        self.assertRaises(ValueError, fifth.proposals, "new-family", 1, ["public"],
                          [{**first, "status": "accepted"}])

    def test_only_exact_command_is_resolved_and_original_receipt_is_preserved(self):
        command = {"argv": ["example"], "origin": "prior", "expect": None, "status": "unrunnable"}
        unmatched = {**command, "argv": ["other"]}
        row = {"source": "base", "component": "public", "status": "unrunnable",
               "uncertain": True, "observed": False, "attempts": [{"public": {"commands": [command, unmatched]}}]}
        key = (("example",), "prior", None)
        self.assertTrue(gate_metrics._prepared_public_result(row, {key})["uncertain"])
        result = gate_metrics._prepared_public_result(row, {key, (("other",), "prior", None)})
        self.assertEqual("ok", result["status"])
        self.assertFalse(result["uncertain"])
        self.assertEqual("unrunnable", row["status"])
        row["attempts"][0]["public"]["commands"] = [{**command, "status": "timeout"}]
        self.assertTrue(gate_metrics._prepared_public_result(row, {key})["uncertain"])

    def test_power_sensitivity_is_conditional_on_readiness(self):
        result = fifth.design_sensitivity(20, .5, .99)
        self.assertEqual(8, result["required_successes"])
        self.assertAlmostEqual(.8684, result["numeric_probability"], places=4)
        self.assertAlmostEqual(.7103, result["numeric_and_complete_probability"], places=4)

    def test_acceptance_requires_registered_fresh_target_and_resolved_global_comparisons(self):
        def result(target, blocked):
            return {"fifth_round_family_estimate": {"target_met": target},
                    "fifth_round": {"components": {
                        name: {"contrast_readiness": {"ready": True}} for name in fifth.COMPONENTS}},
                    "full": {"groups": {"green": {"false_blocking": {"count": blocked}}}}}
        datasets = {"history": result(False, 0), "fresh": result(True, 0)}
        descriptors = [{"id": "history", "kind": "historical"}, {"id": "fresh", "kind": "new"}]
        self.assertEqual("met", fifth.acceptance(datasets, descriptors, complete=True)["status"])
        self.assertEqual("not met", fifth.acceptance(datasets, descriptors, complete=False)["status"])
        datasets["history"] = result(False, 1)
        self.assertEqual("not met", fifth.acceptance(datasets, descriptors, complete=True)["status"])
        descriptors[1]["evaluation_role"] = "development"
        self.assertFalse(fifth.acceptance(datasets, descriptors, complete=True)["independent_target_met"])

    def test_partial_control_contrast_cannot_claim_full_readiness(self):
        record = {"task_id": "family", "checkpoint": 1, "check": "new", "mutation": "mutant"}
        measured = {**record, "control": {"check": "old"}, "clean": "ok", "mutant": "ok"}
        other = {**record, "control": None, "clean": "not_run", "mutant": "not_run"}
        result = fifth.contrast_readiness([measured, other])
        self.assertEqual(1, len(result["selected_controls_missed"]))
        self.assertFalse(result["ready"])
        self.assertTrue(fifth.contrast_readiness([measured])["ready"])
        self.assertFalse(fifth.contrast_readiness([measured, {**other, "missing_controls": ["more"]}])
                         ["selected_controls_missed"])

    def test_ordinary_control_is_executed_and_indeterminate_example_blocks_mutant(self):
        clean = {"syntax": {"status": "ok", "evidence": []}, "import": {"status": "ok"},
                 "commands": [], "entry": "main.py"}
        mutant = {**clean, "commands": [{"argv": ["example"], "status": "ok", "expect": None}]}
        with patch.object(gate_replay.gate, "gate_from_context", side_effect=[clean, clean, mutant, mutant]) as run:
            result = gate_replay._ordinary_contrast({"main.py": ""}, {"main.py": "pass"}, {})
        self.assertEqual(4, run.call_count)
        self.assertEqual("ok", result["clean"]["status"])
        self.assertEqual("inconclusive", result["mutation"]["status"])

    def test_comparative_runner_can_prove_full_control_miss(self):
        witness = proposal("old")["witness"]
        old = {"check": "old", "status": "accepted", "witness": witness, "required_labels": ["count"]}
        added = {"check": "new", "status": "accepted", "witness": witness, "fingerprint": "new",
                 "control_checks": ["old"], "calibration": {"reference": {"main.py": "pass"},
                     "mutations": [{"id": "m", "files": {"main.py": "print(1)"}}]},
                 "screening": {"mutations": [{"id": "m", "status": "detected"}]}}
        stage = {"contract": {"task_id": "family", "checkpoint": 1},
                 "extras": {"J2.state": [old], "K4a.boundaries": [added]},
                 "witnesses": [], "model_witnesses": [], "method_witnesses": []}
        clean = {"status": "ok", "attempts": [{"seconds": 0.1}], "stable": False, "fact": None}
        compared = {"clean": clean, "mutation": clean}
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay, "_ordinary_contrast", return_value=compared), \
                patch.object(gate_replay.gate_calibration, "compare_mutation", return_value=compared):
            gate_replay._portfolio_contrasts(Path(path), stage, {}, [], fifth=True)
            self.assertTrue(fifth.contrast_readiness(added["contrasts"])["ready"])
        stage["rejected"] = [{"id": "base-gap", "reason": "not admitted"}]
        stage["extras"]["J3.data"] = [{"check": "prior-gap", "status": "inconclusive",
                                        "reason": "not admitted"}]
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay, "_ordinary_contrast", return_value=compared), \
                patch.object(gate_replay.gate_calibration, "compare_mutation", return_value=compared):
            gate_replay._portfolio_contrasts(Path(path), stage, {}, [], fifth=True)
            readiness = fifth.contrast_readiness(added["contrasts"])
            self.assertFalse(readiness["ready"])
            self.assertTrue(readiness["selected_controls_missed"])
        stage["extras"]["K7.carry"] = [{**old, "check": "replacement",
                                        "supersedes": ["extra", "J3.data", "prior-gap"]}]
        _, unassessed = gate_replay._fourth_controls(stage, fifth=True)
        self.assertEqual(["base-gap"], [row["check"] for row in unassessed])
        with tempfile.TemporaryDirectory() as path, \
                patch.object(gate_replay, "_ordinary_contrast",
                             return_value={"clean": {**clean, "status": "inconclusive"}, "mutation": None}), \
                patch.object(gate_replay.gate_calibration, "compare_mutation", return_value=compared):
            gate_replay._portfolio_contrasts(Path(path), stage, {}, [], fifth=True)
            self.assertFalse(fifth.contrast_readiness(added["contrasts"])["ready"])

    def test_confirmed_semantic_failure_still_completes_prepared_command(self):
        binding = {"argv": ["example"], "origin": "current", "expect": None}
        ordinary = bound_rows("D1", "public", source="base")
        ordinary[1].update(status="unrunnable", uncertain=True, attempts=[
            {"public": {"commands": [{**binding, "status": "unrunnable"}]}}])
        prepared = bound_rows("D1", "K2.baseline", signal("effect"),
                              command_binding=binding, properties=["data"])
        prepared[1]["properties"] = {"data": "compared"}
        plans, observations = zip(ordinary, prepared)
        observation = prepared[1]["signals"][0]
        verdicts = {observation["id"]: {"verdict": "confirmed", "phase": "semantic",
                                       "contract_fingerprint": observation["contract_fingerprint"]}}
        grades = [dict(draft("D1"), grade={"status": "tested", "passed": 0, "total": 1})]
        report = gate_metrics.summarize(plans, observations, grades, verdicts,
                                        attribution=[relation(prepared, "matched")],
                                        additions=("J",), fifth_additions=fifth.COMPONENTS,
                                        fifth_preparation=fifth.PREPARATIONS)["datasets"]["pilot"]
        self.assertFalse(report["fifth_comparison"]["preceding"]["complete"])
        self.assertTrue(report["fifth_comparison"]["baseline"]["complete"])
        self.assertTrue(report["full"]["complete"])
        self.assertEqual(1, report["fifth_comparison"]["preparation_components"]["K2.baseline"]
                         ["standalone"]["groups"]["red"]["attributed"]["delta"])
        self.assertEqual(1, report["full"]["groups"]["red"]["attributed"]["count"])
        self.assertEqual("unrunnable", ordinary[1]["status"])


if __name__ == "__main__":
    unittest.main()
