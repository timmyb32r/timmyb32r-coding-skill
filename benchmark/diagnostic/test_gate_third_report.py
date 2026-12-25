import unittest
from unittest.mock import patch

import gate_third_report
from test_gate_metrics import draft


class ThirdReportTest(unittest.TestCase):
    def test_fifth_round_requires_green_control_for_target(self):
        descriptor = {"id": "pilot", "kind": "new",
                      "tasks": {"D1": 1, "D2": 1},
                      "independent_families": {"A": ["D1"], "B": ["D2"]},
                      "power_registration": {"adequate": True, "calculation": "synthetic example",
                                             "minimum_red_families": 2, "minimum_red_drafts": 2}}
        with self.assertRaisesRegex(ValueError, "green control"):
            gate_third_report.validate_family_design(descriptor)
        descriptor["evaluation_role"] = "confirmatory"
        descriptor["power_registration"]["minimum_green_drafts"] = 1
        descriptor["power_registration"]["minimum_green_per_component"] = 1
        grades = [dict(draft(name), grade={"status": "tested", "passed": 0, "total": 1})
                  for name in ("D1", "D2")]
        comparison = {"delta": {"complete": True, "groups": {"red": {
            "attributed": {"gained": [list(draft(name).values()) for name in ("D1", "D2")],
                           "lost": []}}}}}
        full = {"groups": {"green": {"false_blocking": {"count": 0, "total": 0}}}}
        with patch("gate_l_power.validate"):
            result = gate_third_report.family_estimate(descriptor, grades, comparison, full)
        self.assertFalse(result["target_met"])
        self.assertFalse(result["power_registered_as_adequate"])

    def test_whole_family_pairs_and_exploratory_status(self):
        descriptor = {"id": "pilot", "kind": "new", "tasks": {"D1": 1, "D2": 1},
                      "independent_families": {"A": ["D1"], "B": ["D2"]},
                      "power_registration": {"adequate": False}}
        grades = [dict(draft(name), grade={"status": "tested", "passed": 0, "total": 1})
                  for name in ("D1", "D2")]
        def key(name):
            return list(draft(name).values())
        comparison = {"delta": {"complete": True, "groups": {"red": {
            "attributed": {"gained": [key("D1")], "lost": [key("D2")]}}}}}
        full = {"groups": {"green": {"false_blocking": {"count": 0}}}}
        with patch("gate_l_power.validate"):
            result = gate_third_report.family_estimate(descriptor, grades, comparison, full)
        self.assertEqual(0, result["percentage_points"])
        self.assertEqual([-100, 100], result["interval_95"])
        self.assertEqual([-100, 100], [row["percentage_points"] for row in result["leave_one_family_out"]])
        self.assertFalse(result["target_met"])
        self.assertEqual("exploratory", result["status"])
        descriptor["power_registration"] = {"adequate": True, "calculation": "synthetic example",
                                            "minimum_red_families": 2, "minimum_red_drafts": 2,
                                            "minimum_green_drafts": 2, "minimum_green_per_component": 1}
        full["groups"]["green"]["false_blocking"]["total"] = 1
        grades[1]["grade"]["passed"] = 1
        comparison["delta"]["groups"]["red"]["attributed"]["lost"] = []
        with patch("gate_l_power.validate"):
            result = gate_third_report.family_estimate(descriptor, grades, comparison, full)
        self.assertEqual(100, result["percentage_points"])
        self.assertFalse(result["target_met"])
        self.assertFalse(result["power_registered_as_adequate"])

    def test_unadmitted_reason_and_missing_properties_retained(self):
        row = dict(draft("D1"), source="extra", component="I6.carry", check="example",
                   admitted=False, applicable=True, reason="Reference disagrees")
        key = list(row[field] for field in ("dataset", "task_id", "checkpoint", "profile", "repeat",
                                            "source", "component", "check"))
        coverage = {"not_admitted": [key], "unresolved": ["id"], "incomplete_evidence": [],
                    "property_counts": {"missing_properties": [key + ["value"]]}}
        result = gate_third_report.admission_gaps([row], [], coverage)
        self.assertEqual("Reference disagrees", result["unadmitted"][0]["reason"])
        self.assertEqual([key], result["unadmitted"][0]["rows"])
        self.assertEqual([key + ["value"]], result["missing_comparisons"])
        self.assertEqual("missing", result["unresolved_details"][0]["assessment"])

    def test_family_registration_rejects_duplicate_members_and_unsubstantiated_power(self):
        descriptor = {"tasks": {"D1": 1, "D2": 1},
                      "independent_families": {"A": ["D1"], "B": ["D1", "D2"]}}
        with self.assertRaisesRegex(ValueError, "partition"):
            gate_third_report.validate_family_design(descriptor)
        descriptor["independent_families"]["B"] = ["D2"]
        descriptor["power_registration"] = {"adequate": True}
        with self.assertRaisesRegex(ValueError, "calculation"):
            gate_third_report.validate_family_design(descriptor)

    def test_reviewed_old_client_disposition_preserves_obligation(self):
        row = dict(draft("scb-execution-server"), checkpoint=4, source="extra",
                   component="G2.carry-control", check="control-1-timeout_stats-8aa6efb70828",
                   admitted=False, applicable=True, reason="Review needed")
        key = list(row[field] for field in ("dataset", "task_id", "checkpoint", "profile", "repeat",
                                            "source", "component", "check"))
        coverage = {"not_admitted": [key], "unresolved": [], "incomplete_evidence": [],
                    "property_counts": {"missing_properties": []}}
        result = gate_third_report.admission_gaps([row], [], coverage)
        self.assertIn("statistics", result["unadmitted"][0]["reviewed_disposition"])
        self.assertEqual([key], result["unadmitted"][0]["rows"])


if __name__ == "__main__":
    unittest.main()
