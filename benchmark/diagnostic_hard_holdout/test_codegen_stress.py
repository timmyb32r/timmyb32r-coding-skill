"""Verify clean generator and semantic mutation detection without model calls."""
from pathlib import Path
import tempfile
import unittest
import shutil
import sys

from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parent), *sys.path]):
    import codegen_stress as stress
    from public_witness_driver import run_witness


def local_check(domain, mutation, witness):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name, content in stress.source(domain, mutation)["files"].items():
            (root / name).write_text(content)
        return run_witness(root, witness["code"])["status"]


class StressTest(unittest.TestCase):
    def test_clean_python_reference_and_legacy_mutation(self):
        for domain in stress.pilot.DOMAINS:
            witness = next(w for w in stress.evaluator_bank(domain, 0)
                           if "python-1" in w["id"])
            self.assertEqual(local_check(domain, None, witness), "ok")
            self.assertEqual(local_check(domain, "legacy-shape", witness), "caught")

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_real_js_artifact_and_unexpanded_binding(self):
        witness = next(w for w in stress.evaluator_bank("freight", 0)
                       if "javascript-2" in w["id"])
        self.assertEqual(local_check("freight", None, witness), "ok")
        self.assertEqual(local_check("freight", "unexpanded-js", witness), "caught")

    def test_known_mutations_are_distinct_and_frozen(self):
        for domain in stress.pilot.DOMAINS:
            fingerprints = {stress.run.digest(stress.source(domain, mutation))
                            for mutation in (None, *stress.MUTATIONS)}
            self.assertEqual(len(fingerprints), len(stress.MUTATIONS) + 1)
            self.assertEqual(stress.evaluator_bank(domain, 0), stress.evaluator_bank(domain, 0))

    def test_policy_selection_uses_false_positive_guard_and_prefers_a_tie(self):
        def row(domain, mutation, a, b):
            return {"domain": domain, "mutation": mutation, "non_equivalent": mutation is not None,
                    "holdout_complete": True, "detected": {"A": a, "B": b, "C": b}}
        clean = [row(domain, None, False, False) for domain in stress.pilot.DOMAINS]
        self.assertEqual(stress.summary(clean + [row("freight", "predicate", False, True)])["winner"], "B")
        self.assertEqual(stress.summary(clean + [row("freight", "predicate", True, True)])["winner"], "A")
        clean[0]["detected"]["B"] = True
        self.assertEqual(stress.summary(clean + [row("freight", "predicate", False, True)])["winner"], "A")


if __name__ == "__main__":
    unittest.main()
