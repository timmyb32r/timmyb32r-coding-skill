import unittest

import gate_j_report
import gate_metrics
import gate_portfolio
import gate_replay
from test_gate_metrics import draft, rows, signal


class FourthRoundTest(unittest.TestCase):
    def test_registered_comparisons_keep_all_three_controls(self):
        hits = {"B": {"D1"}, "G": {"D2"}, "H": {"D3"}, "I": {"D4"},
                "J2": {"D5", "D6"}, "J3": {"D6"}, "J0": {"D7"}}
        pairs = [rows(name, component, *([signal(name)] if name in found else []))
                 for component, found in hits.items() for name in sorted(set().union(*hits.values()))]
        planned, observations = zip(*pairs)
        grades = [dict(draft(name), grade={"status": "tested", "passed": 0, "total": 1})
                  for name in sorted(set().union(*hits.values()))]
        report = gate_metrics.summarize(planned, observations, grades, {},
                                        additions=("J2", "J3"), earlier_additions=("H", "I"),
                                        intermediate_additions=("I",), shared_preparation=("J0",))["datasets"]["pilot"]
        self.assertEqual(2, report["earlier_comparison"]["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(3, report["intermediate_comparison"]["baseline"]["groups"]["red"]["observed"]["count"])
        comparison = report["next_comparison"]
        self.assertEqual(4, report["preparation_comparison"]["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(1, report["preparation_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(5, comparison["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(2, comparison["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(1, comparison["components"]["J2"]["marginal"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(0, comparison["components"]["J3"]["marginal"]["groups"]["red"]["observed"]["delta"])

    def test_stage_inventory_distinguishes_carry_and_unadmitted(self):
        first, _ = rows("D1", "J2")
        carried = dict(first, checkpoint=2, carried=True)
        refused = dict(first, checkpoint=3, admitted=False, reason="unavailable")
        report = gate_j_report.describe([first, carried, refused], [], {},
                                        {"components": {"J2": {}}})
        self.assertEqual(2, report["stages_without_current_check"])
        self.assertEqual(["one"], report["stages"][1]["carried"])
        self.assertEqual(["one"], report["stages"][2]["missing"])

    def test_unknown_family_explicitly_reports_missing_review(self):
        proposals = gate_portfolio.propose("previously-unseen", 1, ["A new requirement."],
                                           fourth_round=True)
        self.assertEqual("inconclusive", proposals["J1.stage"][0]["status"])
        contract = gate_portfolio.contract("previously-unseen", 1, ["A new requirement."])
        inventory = gate_j_report.public_inventory({"contract": contract, "proposals": proposals})
        self.assertEqual(gate_portfolio.fingerprint(contract), inventory["contract_fingerprint"])
        self.assertEqual(7, len(inventory["obligations"]))
        self.assertEqual(1, sum(row["status"] == "inconclusive" for row in inventory["obligations"]))
        self.assertEqual([{"text": "A new requirement.", "checks": [], "prepared_control_checks": [],
                          "review_status": "unreviewed"}],
                         inventory["public_clauses"])

    def test_inference_stage_replaces_previous_rowwise_contract(self):
        import gate_j_inference
        requirements = [gate_j_inference._ROWWISE]
        stages = []
        for stage in range(1, 4):
            if stage == 2:
                requirements.append(gate_j_inference._STATEFUL)
            if stage == 3:
                requirements.append("Further stage")
            stages.append({"contract": gate_portfolio.contract("scb-dynamic-buffer", stage, list(requirements)),
                           "proposals": gate_portfolio.propose("scb-dynamic-buffer", stage, requirements,
                                                                fourth_round=True)})
        results = gate_portfolio.carry_portfolio(stages)
        first, second, third = [stage["proposals"]["J6.inference"] for stage in results]
        self.assertEqual(1, len(first))
        self.assertEqual(1, len(second))
        self.assertEqual(1, len(third))
        self.assertIn("known-row-consistency", first[0]["required_labels"])
        self.assertNotIn("known-row-consistency", second[0]["required_labels"])
        self.assertEqual("proposed", third[0]["status"])
        self.assertTrue(third[0]["carried"])

    def test_environment_client_replaces_previous_execution_request(self):
        import gate_j_transitions
        requirements = [gate_j_transitions._TRACKED]
        stages = []
        for stage in range(1, 7):
            if stage == 6:
                requirements.append(gate_j_transitions._ENVIRONMENT)
            stages.append({"contract": gate_portfolio.contract("scb-execution-server", stage, list(requirements)),
                           "proposals": gate_portfolio.propose("scb-execution-server", stage, requirements,
                                                                fourth_round=True)})
        results = gate_portfolio.carry_portfolio(stages)
        final = results[-1]["proposals"]["J5.transitions"]
        self.assertEqual(1, len(final))
        self.assertEqual("proposed", final[0]["status"])
        self.assertIn("persisted-content", final[0]["required_labels"])
        self.assertFalse(final[0]["carried"])

    def test_comparative_controls_preserve_client_labels_and_identity(self):
        witness = {"id": "public-probe", "requirement": "A rule.", "description": "Check result.",
                   "code": "check(True, 1, 1)"}
        stage = {"witnesses": [witness], "model_witnesses": [], "method_witnesses": [],
                 "extras": {"G2.carry-control": [{"check": "previous", "kind": "legacy_witness",
                                                 "status": "accepted", "witness": witness,
                                                 "required_labels": ["public-result"]}],
                            "J2.state": []}}
        controls, unassessed = gate_replay._fourth_controls(stage)
        self.assertEqual([[], []], [labels for _, _, labels in controls])
        self.assertNotEqual(controls[0][0], controls[1][0])
        self.assertEqual("previous", controls[1][0]["check"])
        self.assertEqual("ordinary", unassessed[0]["check"])

    def test_fifth_contrast_includes_both_preparations_but_no_fifth_additions(self):
        witness = {"id": "public-probe", "requirement": "A rule.", "description": "Check result.",
                   "code": "check(True, 1, 1)"}
        extras = {name: [{"check": name, "status": "accepted", "witness": witness,
                          "required_labels": ["result"]}]
                  for name in ("J0.baseline", "J2.state", "K2.baseline", "K7.carry", "K4a.boundaries")}
        stage = {"witnesses": [], "model_witnesses": [], "method_witnesses": [], "extras": extras}
        controls, _ = gate_replay._fourth_controls(stage, fifth=True)
        self.assertEqual(["J0.baseline", "J2.state", "K2.baseline", "K7.carry"],
                         [identity["check"] for identity, _, _ in controls])


if __name__ == "__main__":
    unittest.main()
