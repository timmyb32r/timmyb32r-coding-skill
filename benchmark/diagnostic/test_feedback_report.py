import json
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import feedback_report as report
import slop


def receipt(*passed, failed=(), skipped=()):
    cases = {**{name: "pass" for name in passed}, **{name: "fail" for name in failed},
             **{name: "skipped" for name in skipped}}
    return {"snapshot_id": "sample", "cases": cases,
            "grade": {"status": "tested", "passed": len(passed),
                      "total": len(passed) + len(failed), "skipped": len(skipped)}}


def row(task, stage, draft, control=None, feedback=None, repeat=1):
    return {"task_id": task, "checkpoint": stage, "profile": "current", "repeat": repeat,
            "D": draft, "A": control if control is not None else draft,
            "B": feedback if feedback is not None else draft}


class FeedbackReportTest(unittest.TestCase):
    def test_equal_totals_can_hide_a_loss(self):
        before = receipt("x", "y", failed=("z",))
        after = receipt("x", "z", failed=("y",))
        change = report.compare_pair(before, after)
        self.assertEqual(change["outcome"], "tie")
        self.assertEqual(change["gained"], ["z"])
        self.assertEqual(change["lost"], ["y"])
        summary = report.summarize([row("test", 1, before, feedback=after)])
        result = summary["profiles"]["current"]["transitions"]["D_to_B"]
        self.assertEqual(result["lost_check_fraction"], .5)
        self.assertFalse(summary["contract_contrast"]["eligible_for_independent_validation"])

    def test_skip_is_a_loss(self):
        change = report.compare_pair(receipt("x", "y"), receipt("x", skipped=("y",)))
        self.assertEqual(change["outcome"], "incomparable")
        self.assertEqual(change["lost"], ["y"])
        self.assertEqual(change["reason"], "skipped")

    def test_missing_and_changed_check_sets_block_no_loss_claim(self):
        before = receipt("x", "y")
        after = receipt("x", "z")
        change = report.compare_pair(before, after)
        self.assertEqual(change["missing"], ["y"])
        self.assertEqual(change["added"], ["z"])
        self.assertFalse(change["identities_complete"])
        self.assertEqual(change["reason"], "different_case_sets")

    def test_unknown_receipt_blocks_decision(self):
        stages = row("test", 1, receipt("x"))
        stages["B"] = None
        summary = report.summarize([stages])
        self.assertFalse(summary["complete"])
        self.assertFalse(summary["contract_contrast"]["eligible_for_independent_validation"])
        self.assertEqual(summary["profiles"]["current"]["metrics"]["B"]["statuses"], {"missing": 1})
        json.dumps(summary, sort_keys=True)

    def test_partial_chain_is_unknown_not_red(self):
        green = receipt("x")
        red = receipt(failed=("x",))
        infra = {"cases": {}, "grade": {"status": "infrastructure_error"}}
        for missing in (None, infra):
            for prefix, expect_first, expect_chain in ((green, "unknown", None), (red, "1", 0)):
                with self.subTest(missing=missing, prefix=prefix):
                    rows = [row("test", 1, prefix), row("test", 2, green)]
                    rows[1]["B"] = missing
                    summary = report.summarize(rows)
                    metrics = summary["profiles"]["current"]["metrics"]["B"]
                    self.assertFalse(summary["complete"])
                    self.assertEqual(metrics["green_stages"], int(prefix is green))
                    self.assertEqual(metrics["failed_stages"], int(prefix is red))
                    self.assertEqual(metrics["unknown_stages"], 1)
                    self.assertIsNone(metrics["green_stage_fraction"])
                    self.assertIsNone(metrics["green_last_stage_fraction"])
                    self.assertIsNone(metrics["normalized_pass_fraction"])
                    self.assertEqual(metrics["observed_comparable_pass_fraction"], int(prefix is green))
                    self.assertEqual(metrics["green_chain_fraction"], expect_chain)
                    self.assertEqual(metrics["first_failure"], {expect_first: 1})
                    if expect_chain is None:
                        self.assertIsNone(summary["contract_contrast"]["difference"])
                        self.assertIsNone(summary["contract_contrast"]["bootstrap_95"])
                    self.assertFalse(summary["contract_contrast"]["eligible_for_independent_validation"])
                    json.dumps(summary, sort_keys=True)

    def test_later_red_stage_does_not_determine_first_failure_after_unknown(self):
        rows = [row("test", 1, receipt("x")), row("test", 2, receipt(failed=("x",)))]
        rows[0]["B"] = None
        metrics = report.summarize(rows)["profiles"]["current"]["metrics"]["B"]
        self.assertEqual(metrics["green_chain_fraction"], 0)
        self.assertIsNone(metrics["green_stage_fraction"])
        self.assertEqual(metrics["green_last_stage_fraction"], 0)
        self.assertEqual(metrics["first_failure"], {"unknown": 1})

    def test_tasks_have_equal_weight_and_checkpoint_test_sets_can_change(self):
        stages = [row("short", 1, receipt("x", failed=("y",))),
                  row("long", 1, receipt("x", failed=("y", "z", "q"))),
                  row("long", 2, receipt("different", failed=("a", "b", "c")))]
        result = report.summarize(stages)["profiles"]["current"]
        for branch in report.BRANCHES:
            self.assertEqual(result["metrics"][branch]["normalized_pass_fraction"], .375)
            self.assertEqual(result["metrics"][branch]["green_chain_fraction"], 0)
        self.assertEqual(result["excluded_normalized_stages"], {})

    def test_repeat_and_chain_averages_and_leave_one_out(self):
        red = receipt(failed=("x",))
        green = receipt("x")
        rows = [row(task, 1, red, feedback=green, repeat=repeat)
                for task in ("a", "b", "c", "d") for repeat in (1, 2, 3)]
        summary = report.summarize(rows)
        contrast = summary["contract_contrast"]
        self.assertEqual(contrast["difference"], 1)
        self.assertEqual(contrast["bootstrap_95"], [1, 1])
        self.assertEqual(contrast["leave_one_chain_out"], dict.fromkeys("abcd", 1))
        self.assertTrue(contrast["eligible_for_independent_validation"])

    def test_incomplete_or_incomparable_other_profiles_block_decision(self):
        red = receipt(failed=("x",))
        green = receipt("x")
        rows = [row(task, 1, red, feedback=green) for task in ("a", "b", "c", "d")]
        self.assertTrue(report.summarize(rows)["contract_contrast"]["eligible_for_independent_validation"])
        for profile in ("vanilla", "baseline"):
            for bad in (None, receipt(skipped=("x",), failed=("y",)), receipt("different")):
                with self.subTest(profile=profile, bad=bad):
                    other_rows = [{**entry, "profile": profile} for entry in rows]
                    other_rows[0]["B"] = bad
                    summary = report.summarize(rows + other_rows)
                    self.assertFalse(summary["contract_contrast"]["eligible_for_independent_validation"])
                    self.assertEqual(summary["contract_contrast"]["difference"], 1)

    def test_invalid_is_an_unsuccessful_submission(self):
        invalid = {"cases": {}, "grade": {"status": "invalid_submission"}}
        summary = report.summarize([row("bad", 1, invalid, feedback=receipt("x"))])
        self.assertTrue(summary["complete"])
        metrics = summary["profiles"]["current"]["metrics"]
        self.assertEqual(metrics["A"]["normalized_pass_fraction"], 0)
        self.assertEqual(metrics["B"]["normalized_pass_fraction"], 1)

    def test_invalid_submission_loses_all_previously_passing_checks(self):
        invalid = {"cases": {}, "grade": {"status": "invalid_submission"}}
        result = report.compare_pair(receipt("x"), invalid)
        self.assertEqual(result["outcome"], "loss")
        self.assertTrue(result["identities_complete"])
        self.assertEqual(result["lost"], ["x"])
        reverse = report.compare_pair(invalid, receipt("x"))
        self.assertTrue(reverse["identities_complete"])
        self.assertEqual(reverse["gained"], ["x"])
        self.assertEqual(reverse["lost"], [])

    def test_evaluate_routes_same_workspace_to_different_checkpoint(self):
        task = {"id": "test", "name": "test", "stages": 2}
        files = {"main.py": "pass"}
        def grade(task, checkpoint, files, include_cases=False):
            self.assertTrue(include_cases)
            names = {str(checkpoint): "pass"}
            return {"passed": 1, "total": 1, "skipped": 0, "cases": names}
        with patch.object(slop, "load_tasks", return_value=[task]), patch.object(slop, "grade", side_effect=grade):
            snapshots = [report.evaluate({"task_id": "test", "checkpoint": checkpoint,
                                          "snapshot_id": str(checkpoint), "files": files, "invalid": None})
                         for checkpoint in (1, 2)]
        self.assertEqual(snapshots[0]["cases"], {"1": "pass"})
        self.assertEqual(snapshots[1]["cases"], {"2": "pass"})
        self.assertEqual(snapshots[0]["grade"]["status"], "tested")
        self.assertNotIn("cases", snapshots[0]["grade"])

    def test_docker_failure_is_unknown(self):
        task = {"id": "test", "name": "test", "stages": 1}
        with patch.object(slop, "load_tasks", return_value=[task]), \
                patch.object(slop, "grade", side_effect=RuntimeError("Docker failed")):
            result = report.evaluate({"task_id": "test", "checkpoint": 1, "snapshot_id": "x",
                                      "files": {}, "invalid": None})
        self.assertEqual(result["grade"]["status"], "infrastructure_error")
        self.assertEqual(result["cases"], {})


class CaseIdentityTest(unittest.TestCase):
    def test_opt_in_preserves_old_grade_format(self):
        data = b'<testsuite><testcase file="test_module.py" classname="module.Test" name="test_x[1]"/><testcase file="test_module.py" classname="module.Test" name="test_x[2]"><failure/></testcase><testcase file="test_module.py" classname="module.Test" name="test_y"><skipped/></testcase></testsuite>'
        original = slop._read_report("test", data, "")
        detailed = slop._read_report("test", data, "", include_cases=True)
        self.assertEqual(detailed.pop("cases"), {
            json.dumps(["test_module.py", "module.Test", "test_x[1]"]): "pass",
            json.dumps(["test_module.py", "module.Test", "test_x[2]"]): "fail",
            json.dumps(["test_module.py", "module.Test", "test_y"]): "skipped",
        })
        self.assertEqual(detailed, original)

    def test_pinned_pytest_empty_classname_preserves_parameter_identity(self):
        suite = ET.Element("testsuite")
        for value in ("basic", "groupby"):
            ET.SubElement(suite, "testcase", file="test_checkpoint_1.py", classname="", name=f"test_checkpoint_1_core[{value}]")
        result = slop._read_report("file_query_tool", ET.tostring(suite), "", include_cases=True)
        self.assertEqual(result["cases"], {
            json.dumps(["test_checkpoint_1.py", "", "test_checkpoint_1_core[basic]"]): "pass",
            json.dumps(["test_checkpoint_1.py", "", "test_checkpoint_1_core[groupby]"]): "pass",
        })

    def test_same_test_name_in_different_checkpoint_modules(self):
        suite = ET.Element("testsuite")
        for filename in ("test_checkpoint_1.py", "test_checkpoint_2.py"):
            ET.SubElement(suite, "testcase", file=filename, classname="", name="test_core[basic]")
        result = slop._read_report("circuit_eval", ET.tostring(suite), "", include_cases=True)
        self.assertEqual(len(result["cases"]), 2)
        self.assertEqual(set(result["cases"]), {
            json.dumps([filename, "", "test_core[basic]"])
            for filename in ("test_checkpoint_1.py", "test_checkpoint_2.py")
        })

    def test_candidate_startup_error_is_a_case_outcome(self):
        suite = ET.Element("testsuite")
        case = ET.SubElement(suite, "testcase", file="test_startup.py", classname="test", name="startup")
        ET.SubElement(case, "error", message='failed on setup with "RuntimeError: Server exited before readiness"')
        result = slop._read_report("trajectory_api", ET.tostring(suite), "", include_cases=True)
        self.assertEqual(result["cases"], {json.dumps(["test_startup.py", "test", "startup"]): "error"})
        self.assertEqual(result["passed"], 0)

    def test_duplicate_missing_and_empty_ids_are_rejected(self):
        testcase = b'<testcase file="test_module.py" classname="module" name="case"/>'
        for body in (testcase * 2, b'<testcase name="case"/>', b'<testcase classname="module"/>', b''):
            with self.subTest(body=body), self.assertRaises(RuntimeError):
                slop._read_report("test", b"<testsuite>" + body + b"</testsuite>", "", include_cases=True)


if __name__ == "__main__":
    unittest.main()
