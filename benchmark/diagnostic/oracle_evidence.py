"""Adjudicate public witness evidence without assuming the reference is infallible."""

from dataclasses import dataclass


@dataclass(frozen=True)
class IndependentEvidence:
    """Trusted evaluator-side proof, never constructed from a model response.

    The caller must compute the expected behavior with an independent oracle
    and establish it from the public contract. A compatible sample alone is
    insufficient for claims about unseen data.
    """

    source: str
    requirement: str
    observation: dict
    contract_verified: bool
    identifiable: bool = True


def adjudicate(reference_observations, independent_observation=None):
    """Return a record retaining both kinds of evidence and a screening verdict.

    Admission means that a proposed public witness is justified. Candidate
    success or failure must still be measured separately.
    """
    references = list(reference_observations)
    statuses = [observation.get("status") for observation in references]
    trusted = isinstance(independent_observation, IndependentEvidence)
    independent = None
    if trusted:
        independent = {
            "source": independent_observation.source,
            "requirement": independent_observation.requirement,
            "observation": independent_observation.observation,
            "contract_verified": independent_observation.contract_verified,
            "identifiable": independent_observation.identifiable,
        }
    supported = (trusted and independent_observation.contract_verified
                 and independent_observation.identifiable
                 and bool(independent_observation.source.strip())
                 and bool(independent_observation.requirement.strip()))
    if supported and independent_observation.observation.get("status") == "ok":
        verdict = "accepted"
        reason = "independent public-contract oracle"
    elif supported and independent_observation.observation.get("status") == "caught":
        verdict = "rejected"
        reason = "independent oracle contradicts the proposed expectation"
    elif len(statuses) >= 2 and all(status == "ok" for status in statuses):
        verdict = "accepted"
        reason = "repeated reference agreement"
    else:
        verdict = "inconclusive"
        reason = "no independently verified expectation"
    return {
        "status": verdict,
        "reason": reason,
        "reference_observations": references,
        "independent_observation": independent,
        "reference_disagreement": (
            "caught" in statuses
            or (supported
                and independent_observation.observation.get("status") == "caught"
                and "ok" in statuses)
        ),
    }
