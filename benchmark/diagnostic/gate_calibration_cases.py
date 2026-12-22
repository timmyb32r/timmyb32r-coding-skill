"""Validate independently registered calibration fixtures for the coverage mode."""

from witness_methods_bank import digest


def validate(case, labels):
    """Both non-equivalent mutations must demonstrate separate concrete facts."""
    if not isinstance(case, dict):
        raise ValueError("Missing independent calibration case")
    for variant in ("reference", "alternative"):
        if not isinstance(case.get(variant), dict) or not case[variant]:
            raise ValueError("Missing clean or alternative calibration implementation")
    if digest(case["reference"]) == digest(case["alternative"]):
        raise ValueError("Calibration alternative repeats the clean implementation")
    assigned = [item for item in case.get("mutations", []) if not item.get("equivalent")]
    facts = {digest(item["fact"]) for item in assigned}
    implementations = {digest(item["files"]) for item in assigned if item.get("files")}
    if len(assigned) < 2 or len(facts) != len(assigned) or len(implementations) != len(assigned):
        raise ValueError("Calibration needs two distinct non-equivalent mutations")
    for mutation in assigned:
        fact = mutation["fact"]
        if (fact["phase"] != "semantic" or fact["label"] not in labels or not fact["complete"]
                or digest(fact["expected"]) == digest(fact["observed"])):
            raise ValueError("Mutation must demonstrate a required semantic fact")
    transfer = case.get("transfer")
    if not isinstance(transfer, dict) or not transfer.get("files") or not transfer.get("explanation"):
        raise ValueError("Missing independent transfer example")
    return transfer
