import copy
import unittest

import witness_methods_statistics as stats


def make_row(task, method, status="passed", *, checkpoint=1, repeat=1, message="example"):
    row = {
        "task_id": task, "checkpoint": checkpoint, "profile": "p",
        "repeat": repeat, "method": method, "status": status, "seconds": 1,
    }
    if status in stats.SIGNALS:
        row["stable"] = True
        row["signals"] = [{
            "class": status, "step": 1, "property": "value",
            "expected": 7, "observed": 9, "message": message,
        }]
    return row


class StatisticsTest(unittest.TestCase):
    def test_timeout_keeps_a_comparison_already_reached(self):
        for reached in (False, True):
            row = make_row("task", "M01", "timeout")
            row["observations"] = [{"kind": "operation"}]
            if reached:
                row["observations"].append({"kind": "comparison", "matched": True})
            summary = stats.summarize([row], methods=("M01",))["methods"]["M01"]
            self.assertEqual(int(reached), summary["reached_comparison"])
            self.assertEqual(1, summary["statuses"]["timeout"])

    def test_intersection_and_duplicate_contribution(self):
        rows = [
            make_row("a", "M01", "semantic", repeat=1),
            make_row("a", "M01", "semantic", repeat=2),
            make_row("a", "M02", "semantic", repeat=2),
            make_row("a", "M02", "execution", repeat=3),
            make_row("a", "M03", "semantic", repeat=2),
        ]
        result = stats.summarize(rows, methods=("M01", "M02", "M03"))
        self.assertEqual(result["intersections"]["semantic"]["M01"]["M02"], 1)
        full = next(item for item in result["combinations"] if len(item["methods"]) == 3)
        self.assertEqual(full["semantic"], 2)
        self.assertEqual(full["any"], 3)
        self.assertEqual(full["unique_semantic"]["M03"], 0)
        self.assertEqual(result["selections"]["all"]["methods"], ["M01", "M02"])

    def test_held_out_family_cannot_change_selection(self):
        methods = ("C0", "M01", "M02")
        rows = [
            make_row("training", "M01", "semantic"),
            make_row("training", "M02"),
            make_row("held", "M01"),
            make_row("held", "M02", "semantic"),
        ]
        first = stats.summarize(rows, methods=methods)
        changed = copy.deepcopy(rows)
        changed[-2:] = [make_row("held", "M01", "semantic"), make_row("held", "M02")]
        second = stats.summarize(changed, methods=methods)
        self.assertEqual(first["selections"]["held"]["methods"], ["M01"])
        self.assertEqual(second["selections"]["held"]["methods"], ["M01"])
        self.assertNotEqual(first["selections"]["held"]["methods_held_out"],
                            second["selections"]["held"]["methods_held_out"])

    def test_no_signals_selects_empty_and_calibration_excludes_false_positive(self):
        row = make_row("task", "M01", "semantic")
        alternative = {**row, "kind": "alternative", "case_id": "good"}
        self.assertEqual(
            stats.summarize([row], [alternative], methods=("M01",))["selections"]["all"]["methods"],
            [],
        )
        self.assertEqual(
            stats.summarize([make_row("task", "M01")], methods=("M01",))["selections"]["all"]["methods"],
            [],
        )

    def test_exact_mutant_attribution(self):
        row = make_row("task", "M01", "semantic")
        calibration = [
            {**row, "kind": "mutant", "case_id": "exact", "detected": True},
            {**row, "kind": "mutant", "case_id": "other", "detected": False},
        ]
        report = stats.summarize([row], calibration, methods=("M01",))
        self.assertEqual(report["methods"]["M01"]["mutants"], ["exact"])
        self.assertEqual(report["methods"]["M01"]["unconfirmed_mutants"], ["other"])

    def test_tied_methods_skip_token_comparison_when_any_stage_cost_is_missing(self):
        rows = [make_row("task", method, "semantic", checkpoint=stage)
                for method in ("M01", "M02") for stage in (1, 2)]
        bank = [
            {"task_id": "task", "checkpoint": 1, "method": "M01", "tokens": 100},
            {"task_id": "task", "checkpoint": 2, "method": "M01", "tokens": 100},
            {"task_id": "task", "checkpoint": 1, "method": "M02", "tokens": 1},
        ]
        report = stats.summarize(rows, bank=bank, methods=("M01", "M02"))
        self.assertEqual(report["selections"]["all"]["methods"], ["M01"])
        bank.append({"task_id": "task", "checkpoint": 2, "method": "M02", "tokens": 1})
        report = stats.summarize(rows, bank=bank, methods=("M01", "M02"))
        self.assertEqual(report["selections"]["all"]["methods"], ["M02"])

    def test_partial_matrix_and_duplicate_rejection(self):
        row = make_row("task", "M01")
        keys = [stats.pair_key(row), ("task", 1, "p", 2)]
        report = stats.summarize([row], expected_keys=keys, methods=("M01", "M02"))
        self.assertEqual(report["methods"]["M01"]["missing"], 1)
        self.assertEqual(report["methods"]["M02"]["missing"], 2)
        with self.assertRaises(ValueError):
            stats.summarize([row, row], methods=("M01",))

    def test_feedback_order_and_size_limit(self):
        rows = [
            make_row("task", "M01", "execution", message="a" * 2500),
            make_row("task", "M02", "semantic", message="b" * 2500),
            make_row("task", "M03", "semantic", message="small"),
        ]
        result = stats.feedback_details(rows, ["M01", "M02", "M03"])
        self.assertLessEqual(len(result["text"]), 4000)
        self.assertEqual(result["methods"], ["M02", "M03"])
        self.assertEqual(result, stats.feedback_details(list(reversed(rows)), ["M03", "M01", "M02"]))
        self.assertIsNone(stats.feedback([make_row("task", "M01", "semantic", message="x" * 5000)], ["M01"]))
        self.assertIsNone(stats.feedback([make_row("task", "M01")], ["M01"]))

    def test_blind_packets_deduplicate_without_profile_or_method(self):
        rows = [make_row("task", "M01", "semantic"), make_row("task", "M02", "semantic")]
        result = stats.blind_packets(rows)
        self.assertEqual(len(result["packets"]), 1)
        packet = result["packets"][0]
        self.assertNotIn("profile", packet)
        self.assertNotIn("method", packet)
        self.assertEqual(len(result["links"][packet["id"]]), 2)

    def test_reviewed_findings_separate_green_and_red(self):
        red = make_row("task", "M01", "semantic", repeat=1)
        green = make_row("task", "M01", "semantic", repeat=2)
        green["signals"][0]["observed"] = 10
        keys = [stats.pair_key(red), stats.pair_key(green)]
        packet = stats.blind_packets([red])["packets"][0]["id"]
        result = stats.reviewed_coverage(
            [red, green], keys, dict(zip(keys, [False, True])),
            {packet: "confirmed"}, methods=("M01",),
        )["M01"]
        self.assertEqual(result["groups"]["red"]["confirmed_semantic"]["count"], 1)
        self.assertEqual(result["groups"]["green"]["any"]["count"], 1)
        self.assertEqual(result["groups"]["green"]["confirmed"]["count"], 0)
        self.assertFalse(result["review_complete"])
        self.assertTrue(result["recommendation_blocked"])

    def test_audit_correction_does_not_change_raw_semantic_coverage(self):
        row = {"task_id": "a", "checkpoint": 1, "profile": "current", "repeat": 1,
               "method": "M01", "status": "semantic", "stable": True,
               "signals": [{"class": "semantic", "expected": 0, "observed": 1}]}
        key = stats.pair_key(row)
        packet = stats.blind_packets([row])["packets"][0]["id"]
        result = stats.reviewed_coverage(
            [row], [key], {key: False}, {packet: "confirmed"},
            classes={packet: "execution"}, methods=("M01",),
        )["M01"]["groups"]["red"]
        self.assertEqual(result["semantic"]["count"], 1)
        self.assertEqual(result["confirmed_semantic"]["count"], 0)
        self.assertEqual(result["confirmed"]["count"], 1)

    def test_all_subsets(self):
        report = stats.summarize([])
        self.assertEqual(len(report["combinations"]), 65535)
        self.assertEqual(len({tuple(row["methods"]) for row in report["combinations"]}), 65535)

    def test_unknown_blind_verdict_is_not_approval(self):
        row = make_row("task", "M09", "execution")
        packet = stats.blind_packets([row])["packets"][0]["id"]
        with self.assertRaisesRegex(ValueError, "verdict"):
            stats.reviewed_coverage([row], [stats.pair_key(row)], {}, {packet: "unconfirmed"})

    def test_supplement_does_not_spend_a_slot_on_prior_coverage(self):
        rows = [make_row("prior", "M01", "execution"),
                make_row("new", "M02", "execution"),
                make_row("new", "M03", "execution"),
                make_row("other", "M04", "execution"),
                make_row("control", "C0", "execution")]
        summary = {
            "methods": {row["method"]: {"false_positives": [], "mutants": []} for row in rows},
            "reviewed": {row["method"]: {"recommendation_blocked": False} for row in rows},
        }
        summary["methods"]["M03"]["mutants"] = ["boundary"]
        result = stats.complements(rows, summary, {stats.pair_key(rows[0])})
        self.assertEqual(result["smallest_sets"], [["M03", "M04"]])
        self.assertEqual(result["extra"], 2)
        summary["reviewed"]["M03"]["recommendation_blocked"] = True
        summary["methods"]["M04"]["false_positives"] = ["allowed"]
        result = stats.complements(rows, summary, {stats.pair_key(rows[0])})
        self.assertEqual(result["smallest_sets"], [["M02"]])
        self.assertEqual(result["extra"], 1)


if __name__ == "__main__":
    unittest.main()
