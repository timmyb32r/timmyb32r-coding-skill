"""Prove that a reference mismatch is insufficient to credit arbitrary assertions."""

import unittest

from oracle_evidence import IndependentEvidence, adjudicate


OK = {"status": "ok", "evidence": "expected observation"}
WRONG = {"status": "caught", "evidence": "different observation"}


class OracleEvidenceTest(unittest.TestCase):
    def test_two_reference_successes_admit(self):
        self.assertEqual(adjudicate([OK, OK])["status"], "accepted")
        self.assertEqual(adjudicate([OK])["status"], "inconclusive")

    def test_reference_disagreement_does_not_admit_model_claim(self):
        result = adjudicate([WRONG, WRONG], {
            "source": "model claim", "observation": OK, "contract_verified": True,
        })
        self.assertEqual(result["status"], "inconclusive")
        self.assertTrue(result["reference_disagreement"])
        self.assertEqual(result["reference_observations"], [WRONG, WRONG])

    def test_independent_public_oracle_may_override_reference(self):
        proof = IndependentEvidence("integer arithmetic", "sum of inputs",
                                    OK, contract_verified=True)
        result = adjudicate([WRONG, WRONG], proof)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["independent_observation"]["observation"], OK)
        self.assertTrue(result["reference_disagreement"])

    def test_missing_semantic_evidence_does_not_admit(self):
        for verified, identifiable in ((False, True), (True, False)):
            with self.subTest(verified=verified, identifiable=identifiable):
                proof = IndependentEvidence("sample fit", "inferred operation", OK,
                                            verified, identifiable)
                self.assertEqual(adjudicate([WRONG, OK], proof)["status"], "inconclusive")

    def test_verified_independent_disproof_rejects_even_reference_agreement(self):
        proof = IndependentEvidence("direct calculation", "sum of inputs", WRONG, True)
        result = adjudicate([OK, OK], proof)
        self.assertEqual(result["status"], "rejected")
        self.assertTrue(result["reference_disagreement"])


if __name__ == "__main__":
    unittest.main()
