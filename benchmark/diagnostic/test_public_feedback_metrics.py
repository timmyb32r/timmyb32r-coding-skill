import unittest

from public_feedback_metrics import summarize


def grade(count):
    return {"grade": {"status": "tested", "passed": count, "total": 2},
            "cases": {"x": "pass" if count >= 1 else "fail", "y": "pass" if count == 2 else "fail"}}


def row(feedback, draft, control=1, treatment=1):
    return {"profile": "current", "feedback": feedback, "D": grade(draft) if draft is not None else None,
            "A": grade(control), "B": grade(treatment)}


class PublicFeedbackMetricsTest(unittest.TestCase):
    def test_unrunnable_and_unverified_exit_do_not_count_as_detection(self):
        feedback = {"commands": [{"status": "unrunnable"}, {"status": "ok", "expect": None, "exit": 1}]}
        result = summarize([row(feedback, 1)])["current"]
        self.assertEqual(result["coverage"]["red_with_signal"], 0)
        self.assertEqual(result["red_signal_fraction"], 0)
        self.assertEqual(result["check_statuses"]["commands"], {"unrunnable": 1, "ok": 1})

    def test_semantic_catches_and_green_disagreements_are_counted_separately(self):
        signal = {"semantic_witnesses": [{"id": "p", "status": "caught"},
                                         {"id": "q", "status": "caught"}]}
        result = summarize([row(signal, 1, 1, 2), row(signal, 2),
                            row({"semantic_witnesses": [{"status": "ok"}]}, 1)])["all"]
        self.assertEqual(result["coverage"]["red_with_signal"], 1)
        self.assertEqual(result["coverage"]["green_with_signal"], 1)
        self.assertEqual(result["red_signal_fraction"], 0.5)
        self.assertEqual(result["A_to_B"]["signal"],
                         {"win": 1, "tie": 1, "gained_checks": 1, "lost_checks": 0,
                          "incomplete_identities": 0})

    def test_equal_totals_do_not_hide_exchanged_checks(self):
        pair = row({"semantic_witnesses": [{"status": "caught"}]}, 1)
        pair["B"]["cases"] = {"x": "fail", "y": "pass"}
        transitions = summarize([pair])["current"]["A_to_B"]["signal"]
        self.assertEqual(transitions["tie"], 1)
        self.assertEqual(transitions["lost_checks"], 1)
        self.assertEqual(transitions["gained_checks"], 1)

    def test_unknown_draft_does_not_change_recall_denominator(self):
        result = summarize([row(None, None), row({"import": {"status": "caught"}}, 1)])["current"]
        self.assertEqual(result["coverage"]["unknown_draft"], 1)
        self.assertEqual(result["coverage"]["feedback_missing"], 1)
        self.assertEqual(result["red_signal_fraction"], 1)

    def test_missing_entry_and_invalid_submission_are_actionable(self):
        result = summarize([row({"entry": "missing"}, 0),
                            row({"submission": {"valid": False}}, 0)])["current"]
        self.assertEqual(result["red_signal_fraction"], 1)


if __name__ == "__main__":
    unittest.main()
