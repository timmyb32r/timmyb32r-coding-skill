"""Known-fault corpus construction and scoring regressions."""
import unittest
import model_based_stress as stress
import reference


def expect_error(operation):
    with unittest.TestCase().assertRaises(ValueError):
        operation()


class StressTests(unittest.TestCase):
    def test_each_mutant_non_equivalent_to_clean_on_fixed_holdout(self):
        fair = {"code": "from reference import reference_fair as allocate"}
        for task in stress.pilot.TASKS:
            kind = task["id"]
            for repeat in stress.pilot.REPEATS:
                with self.subTest(kind=kind, repeat=repeat):
                    mutant = stress.make_mutant(kind, repeat, fair)
                    clean = fair["code"] if kind == "fair-capacity" else stress.domain_source(kind)
                    self.assertNotEqual(clean, mutant)
                    failures = 0
                    for check in stress.pilot.checks(kind, "holdout", repeat, 12):
                        namespace = {"expect_error": expect_error}
                        exec(clean, namespace)
                        exec(check, namespace)
                        namespace = {"expect_error": expect_error}
                        exec(mutant, namespace)
                        try:
                            exec(check, namespace)
                        except (AssertionError, ValueError):
                            failures += 1
                    self.assertGreater(failures, 0)
                    self.assertNotIn("TASKS =", clean)

    def test_selection_quality_then_detection_and_cost(self):
        def row(passed, detected, false, tokens):
            return {"official": {"passed": passed}, "supplemental": {"passed": passed},
                    "detected": detected, "false_positive": false,
                    "revision_tokens": tokens, "revision": detected}
        rows = [{"outcomes": {"A": row(2, False, False, 0),
                              "B": row(3, True, False, 100),
                              "C": row(3, True, True, 50)}}]
        self.assertEqual(stress.summarize(rows, {})["winner"], "B")


if __name__ == "__main__":
    unittest.main()
