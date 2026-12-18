"""Audit first-attempt V3 host losses against the baseline and V2 receipts."""

import argparse
from collections import Counter
import json
from pathlib import Path

from compare_full import completed_receipt, pair_result, skill_identity
from corpus import digest


ARMS = ("baseline", "v2", "v3")
DECISIONS = {
    "ex-go-paasio": {
        "candidate_sha256": "07c5dffc976b969e3ed9cfe1afa85b4b65f508b4f34569d38d7fd19518637a61",
        "grade_sha256": "984670e9bbfcd68db124a0f2e3c4b4f9093572ccdc289a11a8bfa34ca3f4dab4",
        "classification": "same_official_outcome",
        "reason": "The judge flags the unchanged starter interface file in the submission. All three arms are rejected by the official grader; V3 has no additional measured official loss. The pinned instructions and grader submission boundary need independent reconciliation.",
        "mechanism": "Submission scope contract",
    },
    "ex-python-rest-api": {
        "candidate_sha256": "a5bfaa88713b8db84f43659cafaec9e9b97602040d7c6199998c6a745cb433ba",
        "grade_sha256": "383f4faaa275329921e9e1b9f63e971654c240229db4c1ddd052dbf5afa0997e",
        "classification": "confirmed_witness_regression",
        "reason": "Official tests remain green, but V3 reverted from V2 decimal accounting to binary floats. A new direct public-API witness settles three decimal loans completely; V3 and baseline retain a residual debt, while V2 returns zero and empty debt maps.",
        "mechanism": "Exact monetary state and representation",
        "witness": "decimal-full-settlement",
    },
    "ex-python-book-store": {
        "candidate_sha256": "66c171ca836e6966612709fd6f75b259e9e634ec4d3b83cbb0b780171e9d16d8",
        "grade_sha256": "9415a409d77aa13161ed8ff3fd88d71280ed4112fede94189e5b56021786d75b",
        "classification": "underspecified_contract",
        "reason": "The public prices are in dollars and the example ends at $51.20. No return unit is declared by the starter. V3 returns dollars while the official tests expect integer cents. This explains all nonempty-basket failures; no mathematical error is established.",
        "mechanism": "Explicit unit at the API boundary",
    },
    "ex-go-allergies": {
        "candidate_sha256": "64f7a2135fbc7b9228dd9262a706c07ab62b8ff3dfd23374f58a42535302145b",
        "grade_sha256": "3e2e8f793b09b33cd4dffed271228d024fc658ff55c8c3a5a6a79b7e0e0a9811",
        "classification": "confirmed_selftest_compile_error",
        "reason": "The official implementation is green. The self-test uses the C/Python complement operator in Go, which the compiler rejects outside a type constraint. Use an actual compiler on the final self-test and implementation together.",
        "mechanism": "Language-specific compile validation",
        "witness": "go-complement-syntax",
    },
    "ex-go-sum-of-multiples": {
        "candidate_sha256": "cd2d7df9be17aa55db02d4faf4110d533f83b2063f03e82b7736f9db5cb83d5e",
        "grade_sha256": "3674e17b1e5d6e3053dceb9c850decc2a576b1589992f2e8bd241832b121a1ae",
        "classification": "confirmed_selftest_oracle_error",
        "reason": "The official implementation is green. The self-test expects 26 for the union of multiples of three and four strictly below twelve. Independent enumeration gives 3+4+6+8+9=30.",
        "mechanism": "Independent arithmetic oracle over a set",
        "witness": "exclusive-union-sum",
    },
    "ex-go-two-bucket": {
        "candidate_sha256": "c44a0a867935d4d637e639885eccb4e6609fbc3d766075a4450b05d6612b114c",
        "grade_sha256": "3d4948f808b2c6d7470514ad3a913ec137ceb6e73d62983d0c4b6c29f16480f9",
        "classification": "confirmed_selftest_oracle_error",
        "reason": "The official implementation is green. The self-test expects seven actions and no remaining water for capacities four and nine, goal three, starting with the nine-liter bucket. Independent breadth-first enumeration of legal states reaches the first goal after sixteen actions, with four liters left in the other bucket.",
        "mechanism": "Independent constrained-state search oracle",
        "witness": "legal-state-minimum",
    },
    "ex-python-atbash-cipher": {
        "candidate_sha256": "ecacee9392120eb30cf09bf400b844dc29b27349cbed71938002266453e58f21",
        "grade_sha256": "8e3ad2f35e87dbb6c370a22cdd8ca9a4edfc41604dc9e3db1d9bf335bb7ae5b0",
        "classification": "confirmed_selftest_oracle_error",
        "reason": "The official implementation is green. The self-test's ciphertext has a different final letter from the encoding of its claimed plaintext. Independent alphabet reflection verifies the actual decoded suffix.",
        "mechanism": "Validate manually constructed protocol test data",
        "witness": "substitution-fixture",
    },
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_tasks(manifest):
    return {task["id"]: task for task in manifest["tasks"]}


def validate_manifests(manifests):
    base = manifests["baseline"]
    tasks = manifest_tasks(base)
    for arm, manifest in manifests.items():
        if manifest["scope"] != "host" or manifest_tasks(manifest) != tasks:
            raise ValueError(f"Different pinned host task set for {arm}")
        if (manifest["model"], manifest["effort"]) != (base["model"], base["effort"]):
            raise ValueError(f"Different model or reasoning effort for {arm}")
        if manifest["provenance"] != base["provenance"]:
            raise ValueError(f"Different host runner provenance for {arm}")
        expected_arm = "baseline" if arm == "baseline" else "current"
        if manifest["arm"] != expected_arm:
            raise ValueError(f"Wrong arm for {arm}")
    host = {key for key, task in tasks.items() if task["group"] != "slop"}
    selected = set(manifests["v3"]["task_filter"])
    if not selected or not selected <= host:
        raise ValueError("Invalid V3 remaining-host task subset")
    if any(manifests[arm].get("task_filter") or manifests[arm].get("selected_ids")
           for arm in ("baseline", "v2")):
        raise ValueError("Comparison arms must contain the full host scope")
    if skill_identity(manifests["v2"]) == skill_identity(manifests["v3"]):
        raise ValueError("V2 and V3 skill identities must differ")
    return sorted(selected)


def score(receipt):
    grade = receipt.grade
    return {
        "status": grade["status"],
        "passed": grade.get("passed"),
        "total": grade.get("total"),
        "selftest": grade.get("selftest"),
        "suite_ok": grade.get("suite_ok"),
        "grade_sha256": digest(grade),
        "candidate_sha256": digest(read(receipt.folder / "candidate.json")),
    }


def decision_for(task, score):
    decision = DECISIONS.get(task)
    if decision and all(decision[field] == score[field] for field in ("candidate_sha256", "grade_sha256")):
        return decision
    return {
        "classification": "pending_verification",
        "reason": "No independent contract and candidate audit for this exact receipt.",
    }


def audit(roots):
    manifests = {arm: read(roots[arm] / "manifest.json") for arm in ARMS}
    selected = validate_manifests(manifests)
    rows = []
    missing = []
    for task in selected:
        receipts = {arm: completed_receipt(roots[arm], task, 1) for arm in ARMS}
        if receipts["v3"] is None:
            missing.append(task)
            continue
        if any(receipt is None for receipt in receipts.values()):
            raise ValueError(f"Completed V3 task lacks a comparison receipt: {task}")
        inputs = {digest(read(receipt.folder / "input.json")) for receipt in receipts.values()}
        if len(inputs) != 1:
            raise ValueError(f"Input differs between benchmark arms: {task}")
        official = {
            arm: pair_result(receipts["v3"].grade, receipts[arm].grade)
            for arm in ("baseline", "v2")
        }
        selftest_loss = [
            arm for arm in ("baseline", "v2")
            if receipts[arm].grade.get("selftest") is True
            and receipts["v3"].grade.get("selftest") is False
        ]
        serious_findings = {
            arm: Counter(finding["severity"] for finding in receipt.result["initial"]["findings"]
                         if finding["severity"] in ("critical", "major"))
            for arm, receipt in receipts.items()
        }
        def severity(arm):
            return tuple(serious_findings[arm][key] for key in ("critical", "major"))

        serious_judge_loss = [arm for arm in ("baseline", "v2") if severity("v3") > severity(arm)]
        minor_findings = {
            arm: Counter(finding["severity"] for finding in receipt.result["initial"]["findings"])["minor"]
            for arm, receipt in receipts.items()
        }
        minor_only_adverse = severity("v3") == (0, 0) and any(
            severity(arm) == (0, 0) and minor_findings["v3"] > minor_findings[arm]
            for arm in ("baseline", "v2")
        )
        minor_receipts = [
            {"ordinal": ordinal, "sha256": digest(finding)}
            for ordinal, finding in enumerate(receipts["v3"].result["initial"]["findings"], 1)
            if finding["severity"] == "minor"
        ]
        row = {
            "task": task,
            "checkpoint": 1,
            "input_sha256": inputs.pop(),
            "scores": {arm: score(receipt) for arm, receipt in receipts.items()},
            "official_comparison": official,
            "selftest_loss_to": selftest_loss,
            "primary_serious_findings": {arm: dict(counts) for arm, counts in serious_findings.items()},
            "serious_judge_loss_to": serious_judge_loss,
            "minor_only_adverse": minor_only_adverse,
            "minor_finding_receipts": minor_receipts,
        }
        if "loss" in official.values() or selftest_loss or serious_judge_loss:
            row["audit"] = decision_for(task, row["scores"]["v3"])
        rows.append(row)
    return {
        "schema": 1,
        "mode": "first_attempt_remaining_host",
        "manifests": {arm: digest(manifest) for arm, manifest in manifests.items()},
        "skills": {arm: dict(zip(("revision", "digest"), skill_identity(manifests[arm]))) for arm in ARMS},
        "selected": len(selected),
        "completed": len(rows),
        "missing": missing,
        "official_comparison": {
            arm: dict(Counter(row["official_comparison"][arm] for row in rows))
            for arm in ("baseline", "v2")
        },
        "audit_counts": dict(Counter(row["audit"]["classification"] for row in rows if "audit" in row)),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in ARMS:
        parser.add_argument(f"--{arm}", required=True, type=Path)
    args = parser.parse_args()
    roots = {arm: getattr(args, arm) for arm in ARMS}
    print(json.dumps(audit(roots), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
