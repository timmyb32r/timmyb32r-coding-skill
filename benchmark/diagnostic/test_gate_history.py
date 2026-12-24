import json
import unittest

from gate_history import compare_history


def check(identity, fingerprint=None):
    return {"id": identity, "fingerprint": fingerprint or f"code-{identity}"}


def change(identity, action, stage=2, reason="public contract", fingerprint=None):
    return {**check(identity, fingerprint), "action": action, "stage": stage, "reason": reason}


def observed(identity, status, fingerprint=None):
    return {**check(identity, fingerprint), "status": status}


class GateHistoryTests(unittest.TestCase):
    def test_loss_survives_missing_check_and_restart_until_recovery(self):
        first = compare_history([], [change("x", "add", 1), change("z", "add", 1)],
                                [observed("x", "ok"), observed("z", "ok")])
        self.assertEqual(first, {
            "retained": [], "lost": [], "unverified": [], "retired": [],
            "added": ["x", "z"], "next_protected": [check("x"), check("z")],
        })
        second = compare_history(first["next_protected"], [change("z", "retire"), change("y", "add")],
                                 [observed("y", "ok")])
        self.assertEqual(second, {
            "retained": [], "lost": [], "unverified": ["x"], "retired": ["z"],
            "added": ["y"], "next_protected": [check("x"), check("y")],
        })
        history = json.loads(json.dumps([first, second]))
        third = compare_history(history[-1]["next_protected"], [],
                                [observed("x", "caught"), observed("y", "ok")])
        self.assertEqual(third, {
            "retained": ["y"], "lost": ["x"], "unverified": [], "retired": [],
            "added": [], "next_protected": [check("x"), check("y")],
        })
        history.append(third)
        recovered = compare_history(history[-1]["next_protected"], [],
                                    [observed("x", "ok"), observed("y", "ok")])
        self.assertEqual(recovered, {
            "retained": ["x", "y"], "lost": [], "unverified": [], "retired": [],
            "added": [], "next_protected": [check("x"), check("y")],
        })
        history.append(recovered)
        self.assertEqual(history[2]["lost"], ["x"])

    def test_prior_obligation_survives_all_unverified_outcomes(self):
        for observations in ([], [observed("x", "timeout")], [observed("x", "unrunnable")],
                             [observed("x", "inconclusive")]):
            with self.subTest(observations=observations):
                result = compare_history([check("x")], [], observations)
                self.assertEqual(result, {
                    "retained": [], "lost": [], "unverified": ["x"], "retired": [],
                    "added": [], "next_protected": [check("x")],
                })
                self.assertEqual(compare_history(result["next_protected"], [], [observed("x", "caught")])["lost"], ["x"])

    def test_toggle_replacement_retires_old_fingerprint_and_checks_new(self):
        original = [check("toggle", "rising-edge")]
        changes = [change("toggle", "replace", 3, "Every true event now toggles", "every-true")]
        for status in (None, "timeout", "caught", "ok"):
            with self.subTest(status=status):
                observations = [] if status is None else [observed("toggle", status, "every-true")]
                result = compare_history(original, changes, observations)
                self.assertEqual(result, {
                    "retained": [], "lost": [], "unverified": [], "retired": ["toggle"],
                    "added": ["toggle"] if status == "ok" else [],
                    "next_protected": [check("toggle", "every-true")] if status == "ok" else [],
                })

    def test_add_only_protects_successful_new_checks(self):
        changes = [change("new_ok", "add"), change("new_failure", "add"),
                   change("new_unknown", "add"), change("new_absent", "add"), change("prior", "retain")]
        observations = [observed("prior", "ok"), observed("new_ok", "ok"),
                        observed("new_failure", "caught"), observed("new_unknown", "timeout")]
        self.assertEqual(compare_history([check("prior")], changes, observations), {
            "retained": ["prior"], "lost": [], "unverified": [], "retired": [],
            "added": ["new_ok"], "next_protected": [check("new_ok"), check("prior")],
        })

    def test_result_is_deterministic_without_mutating_inputs(self):
        prior = [check("z"), check("x")]
        changes = [change("z", "retain"), change("y", "add")]
        observations = [observed("z", "ok"), observed("y", "ok"), observed("x", "caught")]
        before = json.dumps([prior, changes, observations])
        result = compare_history(prior, changes, observations)
        self.assertEqual(result, {
            "retained": ["z"], "lost": ["x"], "unverified": [], "retired": [],
            "added": ["y"], "next_protected": [check("x"), check("y"), check("z")],
        })
        self.assertEqual(result, compare_history(prior[::-1], changes[::-1], observations[::-1]))
        self.assertEqual(json.dumps([prior, changes, observations]), before)

    def test_duplicate_and_contradictory_identities_rejected(self):
        base = [check("x")]
        for prior, changes, observations in (
            ([check("x"), check("x")], [], []),
            ([check("x"), check("x", "other")], [], []),
            (base, [change("x", "retire"), change("x", "retain")], []),
            (base, [change("x", "retain"), change("x", "retain")], []),
            (base, [], [observed("x", "ok"), observed("x", "ok")]),
            (base, [], [observed("x", "ok"), observed("x", "caught")]),
            (base, [], [observed("x", "ok", "other")]),
            (base, [change("x", "retain", fingerprint="other")], []),
            (base, [change("x", "retire", fingerprint="other")], []),
            (base, [change("x", "replace")], []),
            (base, [change("x", "replace", fingerprint="other")], [observed("x", "ok")]),
            (base, [change("x", "retire")], [observed("x", "ok")]),
            (base, [change("x", "add")], []),
            (base, [change("y", "retire")], []),
            (base, [change("y", "replace", fingerprint="other")], []),
            (base, [change("y", "retain")], []),
            (base, [], [observed("y", "ok")]),
        ):
            with self.subTest(prior=prior, changes=changes, observations=observations):
                with self.assertRaises(ValueError):
                    compare_history(prior, changes, observations)

    def test_missing_evidence_and_unknown_policy_rejected(self):
        for decision in (
            {**change("x", "retire"), "stage": 0},
            {**change("x", "retire"), "stage": True},
            {**change("x", "retire"), "reason": " "},
            change("x", "ignore"),
        ):
            with self.subTest(decision=decision):
                with self.assertRaises(ValueError):
                    compare_history([check("x")], [decision], [])
        for outcome in ({"id": "x", "status": "ok"}, observed("x", "unsupported")):
            with self.subTest(outcome=outcome):
                with self.assertRaises(ValueError):
                    compare_history([check("x")], [], [outcome])


if __name__ == "__main__":
    unittest.main()
