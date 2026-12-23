import copy
import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_k_carry as carry
from public_witness_driver import run_witness


def _stage(checkpoint=6):
    return {"contract": {"checkpoint": checkpoint, "requirements": [carry._QUOTE, carry._ENVIRONMENT, carry._RETAINED]}}


def _control():
    row = {"check": "control-3-w1-3eb5966885a0", "history_id": "control-3-w1-3eb5966885a0",
           "fingerprint": carry._ORIGINAL, "origin_stage": 3, "origin_contract_sha256": "original-contract",
           "carried": True, "required_labels": ["public-result"], "status": "inconclusive", "kind": "none",
           "reason": "Earlier obligation needs current public client/input review"}
    return {"rows": [row, {**row, "check": "control-2-other", "fingerprint": "other", "origin_stage": 2},
                     {**row, "check": "control-1-reviewed", "fingerprint": "reviewed", "origin_stage": 1}],
            "additions": [{"supersedes": ["extra", "G2.carry-control", "control-1-reviewed"],
                           "reason": "Earlier reviewed compatibility"}], "third_additions": []}


def _evaluate(files, context, witnesses, *, required_labels):
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for path, content in files.items():
            (workspace / path).write_text(content, encoding="utf-8")
        return [{"id": witness["id"], **run_witness(workspace, witness["code"], required_labels=required_labels)}
                for witness in witnesses]


class KCarryTests(unittest.TestCase):
    def test_exact_review_preserves_original_plan_and_other_unresolved_obligations(self):
        control = _control()
        original = copy.deepcopy(control)
        row, = carry.proposals(carry._TASK, _stage(), control)
        self.assertEqual(row["status"], "proposed")
        self.assertEqual(row["supersedes"], ["extra", "G2.carry-control", original["rows"][0]["check"]])
        self.assertEqual(row["origin_stage"], 3)
        self.assertEqual(row["history_id"], original["rows"][0]["history_id"])
        self.assertNotEqual(row["fingerprint"], original["rows"][0]["fingerprint"])
        self.assertEqual(row["previous_fingerprint"], original["rows"][0]["fingerprint"])
        self.assertEqual(row["required_labels"], original["rows"][0]["required_labels"])
        dispositions = carry.dispositions(carry._TASK, _stage(), control)
        self.assertEqual([row["check"] for row in dispositions], [row["check"] for row in original["rows"]])
        self.assertEqual([row["disposition"] for row in dispositions],
                         ["adaptation_proposed", "unresolved", "earlier_review"])
        self.assertEqual(control, original)

    def test_different_script_stage_and_public_contract_are_not_attested(self):
        control = _control()
        for task, stage, changed in (
            ("other-task", _stage(), {}), (carry._TASK, _stage(5), {}),
            (carry._TASK, {"contract": {"checkpoint": 6, "requirements": [carry._QUOTE]}}, {}),
            (carry._TASK, _stage(), {"fingerprint": "changed"}),
            (carry._TASK, _stage(), {"status": "proposed"}),
            (carry._TASK, _stage(), {"required_labels": ["other"]}),
        ):
            with self.subTest(task=task, stage=stage, changed=changed):
                alternative = copy.deepcopy(control)
                alternative["rows"][0].update(changed)
                row, = carry.proposals(task, stage, alternative)
                self.assertEqual(row["status"], "not_applicable")
                self.assertTrue(row["reason"])
                self.assertNotIn("supersedes", row)

    def test_existing_review_is_preserved_instead_of_proposing_a_second_replacement(self):
        control = _control()
        control["third_additions"] = [{"supersedes": ["extra", "G2.carry-control", control["rows"][0]["check"]],
                                       "reason": "Another complete adaptation"}]
        proposal, = carry.proposals(carry._TASK, _stage(), control)
        self.assertEqual(proposal["status"], "not_applicable")
        disposition = carry.dispositions(carry._TASK, _stage(), control)[0]
        self.assertEqual(disposition["disposition"], "earlier_review")
        self.assertEqual(disposition["reason"], "Another complete adaptation")
        changed = control["rows"][1]
        changed["check"] = "control-1-timeout_stats-8aa6efb70828"
        disposition = carry.dispositions(carry._TASK, _stage(4), control)[1]
        self.assertEqual(disposition["disposition"], "contract_changed")
        self.assertIn("statistics", disposition["reason"])
        self.assertEqual(disposition["original_reason"], changed["reason"])

    def test_public_adaptation_runs_real_calibration_and_rejects_bad_reference(self):
        stage = _stage()
        row, = carry.proposals(carry._TASK, stage, _control())
        witness, labels, case = (row[key] for key in ("witness", "required_labels", "calibration"))
        clean = gate_calibration.screen(witness, labels, stage["contract"]["requirements"], {},
                                        case=case, reference_files=case["alternative"], evaluate=_evaluate,
                                        require_transfer=True)
        self.assertEqual(clean["status"], "accepted", clean)
        self.assertEqual(clean["transfer"]["status"], "ok")
        self.assertEqual([item["status"] for item in clean["mutations"]], ["detected", "detected"])
        bad = gate_calibration.screen(witness, labels, stage["contract"]["requirements"], {},
                                      case=case, reference_files=case["mutations"][0]["files"], evaluate=_evaluate,
                                      require_transfer=True)
        self.assertEqual(bad["status"], "inconclusive", bad)
        self.assertEqual(bad["conflict"]["status"], "unresolved")


if __name__ == "__main__":
    unittest.main()
