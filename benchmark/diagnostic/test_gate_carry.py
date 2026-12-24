import json
import unittest

from gate_carry import compare_stages, plan_stages


def decision(identity, action, fingerprint=None, **fields):
    row = {"id": identity, "action": action, "fingerprint": fingerprint or f"code-{identity}",
           "reason": "Public parcel processing contract"}
    if action != "retire":
        row["compatible"] = True
    if action in ("add", "replace"):
        row.update(scenario={"component": "parcels", "check": identity, "input": [7, 7, 2]},
                   required_labels=["count"])
    row.update(fields)
    return row


def stage(number, *changes, contract=None):
    return {"stage": number, "contract_sha256": contract or f"contract-{number}", "changes": list(changes)}


def observation(number, identity, status, *, label="count", fingerprint=None, contract=None):
    return {"stage": number, "id": identity, "fingerprint": fingerprint or f"code-{identity}",
            "contract_sha256": contract or f"contract-{number}", "label": label, "status": status}


def by_property(rows):
    return {(row["stage"], row["id"], row["label"]): row for row in rows}


class GateCarryTests(unittest.TestCase):
    def test_four_stages_include_prior_failures_losses_gaps_and_replacement(self):
        planned = plan_stages([
            stage(1, decision("multiplicity", "add", required_labels=["count", "order"]),
                  decision("delivery", "add")),
            stage(2, decision("multiplicity", "retain"), decision("delivery", "retain")),
            stage(3, decision("multiplicity", "retain"), decision("delivery", "retain")),
            stage(4, decision("multiplicity", "retain"),
                  decision("delivery", "replace", "new-delivery", reason="Delivery destination changed")),
        ])
        self.assertEqual([[check["id"] for check in item["checks"]] for item in planned],
                         [["delivery", "multiplicity"]] * 4)
        self.assertEqual([[check["carried"] for check in item["checks"]] for item in planned],
                         [[False, False], [True, True], [True, True], [False, True]])
        # Count fails from the start, order fails only once; delivery changes contract at 4.
        observed = [
            observation(1, "multiplicity", "caught"), observation(1, "multiplicity", "ok", label="order"),
            observation(1, "delivery", "ok"),
            observation(2, "multiplicity", "caught"), observation(2, "multiplicity", "caught", label="order"),
            observation(2, "delivery", "ok"),
            observation(4, "multiplicity", "ok"), observation(4, "multiplicity", "ok", label="order"),
            observation(4, "delivery", "caught", fingerprint="new-delivery"),
        ]
        result = by_property(compare_stages(json.loads(json.dumps(planned)), observed))
        self.assertEqual(len(result), 12)
        self.assertEqual([result[(n, "multiplicity", "count")]["transition"] for n in range(1, 5)],
                         ["initial_failure", "repeated_failure", "uncompared", "recovered"])
        self.assertEqual([result[(n, "multiplicity", "order")]["transition"] for n in range(1, 5)],
                         ["initial_success", "new_loss", "uncompared", "recovered"])
        self.assertEqual(result[(3, "multiplicity", "order")]["status"], "unknown")
        self.assertEqual(result[(4, "multiplicity", "order")]["previous_stage"], 2)
        self.assertEqual(result[(4, "delivery", "count")]["transition"], "initial_failure")
        self.assertIsNone(result[(4, "delivery", "count")]["previous_stage"])

    def test_omitted_decision_retains_obligation_with_current_compatibility_review(self):
        planned = plan_stages([
            stage(1, decision("x", "add")),
            stage(2, contract="contract-1"),
            stage(3),
            stage(4, decision("x", "retain", reason="Client still valid after API change")),
        ])
        checks = [item["checks"][0] for item in planned]
        self.assertEqual([check["compatible"] for check in checks], [True, True, None, True])
        self.assertEqual([check["origin_stage"] for check in checks], [1, 1, 1, 1])
        self.assertEqual([check["origin_contract_sha256"] for check in checks], ["contract-1"] * 4)
        self.assertTrue(planned[2]["changes"][0]["implicit"])
        self.assertIn("compatibility review", checks[2]["reason"])
        self.assertEqual([row["status"] for row in compare_stages(planned, [])], ["unknown"] * 4)
        with self.assertRaisesRegex(ValueError, "unverified client/input"):
            compare_stages(planned, [observation(3, "x", "ok")])

    def test_omission_in_same_contract_preserves_failing_obligation(self):
        planned = plan_stages([stage(1, decision("x", "add")), stage(2, contract="contract-1")])
        rows = compare_stages(planned, [observation(1, "x", "caught"),
                                        observation(2, "x", "caught", contract="contract-1")])
        self.assertEqual([row["transition"] for row in rows], ["initial_failure", "repeated_failure"])

    def test_explicit_retirement_and_later_addition_end_old_history(self):
        planned = plan_stages([stage(1, decision("x", "add")), stage(2, decision("x", "retire")),
                               stage(3, decision("x", "add"))])
        self.assertEqual(planned[1]["checks"], [])
        rows = compare_stages(planned, [observation(1, "x", "caught"), observation(3, "x", "ok")])
        self.assertEqual([row["transition"] for row in rows], ["initial_failure", "initial_success"])

    def test_current_stage_registration_remains_when_carry_is_disabled(self):
        planned = plan_stages([stage(1, decision("x", "add"), decision("y", "add")),
                               stage(2, decision("x", "retain", current=True), decision("y", "retain"))])
        current = [(check["stage"], check["id"]) for item in planned for check in item["checks"]
                   if not check["carried"]]
        self.assertEqual(current, [(1, "x"), (1, "y"), (2, "x")])
        self.assertEqual(planned[1]["checks"][0]["scenario"], planned[0]["checks"][0]["scenario"])

    def test_incompatible_client_remains_visible_without_comparison(self):
        planned = plan_stages([stage(1, decision("x", "add")),
                               stage(2, decision("x", "retain", compatible=False, reason="Missing public API"))])
        self.assertEqual(planned[1]["checks"][0]["reason"], "Missing public API")
        for status in ("timeout", "unrunnable", "inconclusive", "infrastructure_error", "unstable", "not_run"):
            with self.subTest(status=status):
                rows = compare_stages(planned, [observation(1, "x", "caught"), observation(2, "x", status)])
                self.assertEqual(rows[1]["transition"], "uncompared")
                self.assertEqual(rows[1]["observed_status"], status)

    def test_invalid_decisions_do_not_silently_change_obligations(self):
        initial = stage(1, decision("x", "add"))
        for changes in (
            [decision("x", "add")], [decision("x", "retain", "changed")],
            [decision("x", "replace")], [decision("x", "retire", "changed")],
            [decision("unknown", "retain")], [decision("x", "retain"), decision("x", "retire")],
            [decision("x", "retain", reason="")], [decision("x", "retain", compatible=None)],
            [decision("x", "retain", required_labels=["different"])],
            [decision("x", "replace", "changed", required_labels=["count", "count"])],
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    plan_stages([initial, stage(2, *changes)])
        with self.assertRaises(ValueError):
            plan_stages([initial, stage(3)])

    def test_invalid_observations_cannot_establish_a_comparison(self):
        planned = plan_stages([stage(1, decision("x", "add"))])
        valid = observation(1, "x", "ok")
        for observed in (
            [valid, valid], [observation(1, "x", "ok", fingerprint="other")],
            [observation(1, "x", "caught", contract="other")], [observation(1, "x", "ok", label="order")],
            [observation(1, "y", "ok")], [observation(2, "x", "ok")], [observation(1, "x", "unexpected")],
            [dict(valid, stage=True)],
        ):
            with self.subTest(observed=observed):
                with self.assertRaises(ValueError):
                    compare_stages(planned, observed)

    def test_compare_rejects_duplicate_planned_property(self):
        planned = plan_stages([stage(1, decision("x", "add"))])
        planned[0]["checks"].append(planned[0]["checks"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate planned property"):
            compare_stages(planned, [])

    def test_registry_copies_origin_scenario_and_prior_snapshots(self):
        stages = [stage(1, decision("x", "add")), stage(2, decision("x", "retain"))]
        before = json.dumps(stages)
        planned = plan_stages(stages)
        self.assertEqual(json.dumps(stages), before)
        planned[1]["checks"][0]["scenario"]["input"].append(99)
        self.assertEqual(planned[0]["checks"][0]["scenario"]["input"], [7, 7, 2])
        self.assertEqual(json.dumps(stages), before)


if __name__ == "__main__":
    unittest.main()
