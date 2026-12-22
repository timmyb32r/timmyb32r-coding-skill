"""Generated independent pilot checks reject defects and remain reproducible."""
import unittest

import model_based_pilot as pilot
import reference
import inference_pilot


def expect_error(operation):
    with unittest.TestCase().assertRaises(ValueError):
        operation()


class NoCancel(reference.Theater):
    def cancel(self, key):
        return False


class NoTransfer(reference.Ledger):
    def apply(self, key, transfers):
        return True


class NoRoutes(reference.Router):
    def match(self, method, path):
        return None


MUTANTS = {
    "seat-reservations": {"Theater": NoCancel},
    "transfer-ledger": {"Ledger": NoTransfer},
    "policy-routing": {"Router": NoRoutes},
    "fair-capacity": {"allocate": lambda capacity, demands: dict.fromkeys(demands, 0)},
    "retention-plan": {"deletion_plan": lambda snapshots, keep: sorted(snapshots)},
    "schedule-audit": {"reconcile": lambda events: {}},
}


def execute(check, overrides):
    namespace = vars(reference).copy()
    namespace["expect_error"] = expect_error
    namespace.update(overrides)
    exec(check, namespace)


class PilotTests(unittest.TestCase):
    def test_seeded_checks_and_mutants(self):
        for kind, overrides in MUTANTS.items():
            for repeat in pilot.REPEATS:
                with self.subTest(kind=kind, repeat=repeat):
                    cases = pilot.checks(kind, "generated", repeat, 12)
                    self.assertEqual(cases, pilot.checks(kind, "generated", repeat, 12))
                    self.assertTrue(set(cases).isdisjoint(
                        pilot.checks(kind, "holdout", repeat, 12)))
                    killed = 0
                    for check in cases:
                        execute(check, {})
                        try:
                            execute(check, overrides)
                        except AssertionError:
                            killed += 1
                    self.assertGreater(killed, 0)

    def test_finite_grammar_oracles_and_ambiguity_mutants(self):
        for kind, function in (("infer-price-program", "infer_prices"),
                               ("infer-filter-program", "infer_filters")):
            reference_function = getattr(inference_pilot, function)
            for repeat in pilot.REPEATS:
                cases = pilot.checks(kind, "generated", repeat, 12)
                self.assertEqual(cases, pilot.checks(kind, "generated", repeat, 12))
                self.assertTrue(set(cases).isdisjoint(pilot.checks(kind, "holdout", repeat, 12)))
                killed = 0
                for check in cases:
                    namespace = vars(inference_pilot).copy()
                    exec(check, namespace)
                    namespace[function] = lambda samples: reference_function(samples)[:1]
                    try:
                        exec(check, namespace)
                    except AssertionError:
                        killed += 1
                self.assertGreater(killed, 0)
        self.assertEqual(len(pilot.TASKS), 8)
        self.assertFalse(pilot.review_has_assertion("pass"))
        self.assertTrue(pilot.review_has_assertion("assert result == 1"))

    def test_timeout_intent_prevents_duplicate_paid_call(self):
        import tempfile
        import subprocess
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with patch.object(pilot.model, "sample", side_effect=subprocess.TimeoutExpired("model", 1)) as sample:
                with self.assertRaises(subprocess.TimeoutExpired):
                    pilot.ask(folder, "public task", pilot.AUTHOR)
                with self.assertRaisesRegex(RuntimeError, "Unconfirmed pilot model call"):
                    pilot.ask(folder, "public task", pilot.AUTHOR)
                self.assertEqual(sample.call_count, 1)

    def test_selection_prioritizes_official_then_holdout_then_cost(self):
        def outcome(official, supplemental, tokens):
            return {"official": {"passed": official}, "supplemental": {"passed": supplemental},
                    "revision_tokens": tokens, "revision": bool(tokens)}
        rows = [{"outcomes": {"A": outcome(4, 12, 0), "B": outcome(5, 11, 20),
                              "C": outcome(5, 11, 30)}}]
        self.assertEqual(pilot.summarize(rows)["winner"], "B")
        rows[0]["outcomes"]["C"]["supplemental"]["passed"] = 12
        self.assertEqual(pilot.summarize(rows)["winner"], "C")


if __name__ == "__main__":
    unittest.main()
