"""Synthetic, offline checks for the registered comparison."""

import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

from measurement import POINTS, contributions, measure, schedule


def registration():
    common = dict(model="model", client="cli", profile="config", tools="tools",
                  limits=dict(seconds=120, tokens=1000))
    return dict(seed=82431, repeats=2,
                tasks={"one": dict(family="first", project="v1", requirements="base"),
                       "two": dict(family="second", project="v2", requirements="base")},
                arms={"A": dict(common, workflow="current"), "B": dict(common, workflow="gate")})


def saved_cycles(plan):
    return {
        run: dict(snapshots=dict.fromkeys(POINTS[:5], "working"),
                  protocol=True, tokens=20, seconds=4, cost=1)
        for run in schedule(plan)
    }


def lookup(plan, task, arm, repeat):
    return next(run for run, args in schedule(plan).items()
                if (args["task"], args["arm"], args["repeat"]) == (task, arm, repeat))


class MeasurementTests(unittest.TestCase):
    def setUp(self):
        self.plan = registration()
        self.cycles = saved_cycles(self.plan)
        self.scores = {"base": {"working": True, "broken": False}}

    def test_registered_comparison_and_fixed_example(self):
        run = lookup(self.plan, "one", "A", 1)
        self.cycles[run]["snapshots"]["P4"] = "broken"
        report = measure(self.plan, self.cycles, self.scores)
        self.assertEqual(report["arms"]["A"]["successful"], 3)
        self.assertEqual(report["arms"]["B"]["successful"], 4)
        comparison = report["comparison"]
        self.assertEqual(comparison["by_task_pp"], {"one": 50, "two": 0})
        self.assertEqual(comparison["effect_pp"], 25)
        self.assertEqual(comparison["bootstrap95_pp"], [0, 50])
        self.assertEqual(comparison["without_family_pp"], {"first": 0, "second": 50})

    def test_equal_answers_tie_and_order_is_irrelevant(self):
        original = measure(self.plan, self.cycles, self.scores)
        self.assertEqual(original["comparison"]["effect_pp"], 0)
        self.assertEqual(original["comparison"]["ties"], 2)
        self.assertEqual(original["comparison"]["bootstrap95_pp"], [0, 0])
        reversed_cycles = dict(reversed(self.cycles.items()))
        self.assertEqual(original, measure(self.plan, reversed_cycles, self.scores))

    def test_blind_fixture_detects_damage_regardless_of_side(self):
        # The evaluator sees only the output of the saved CLI fixture.
        outputs = {"left": '{"id":7}', "right": '{"id":7}', "damaged": '{"id":"7"}'}
        for order in (list(outputs), list(reversed(outputs))):
            scores = {name: json.loads(outputs[name]) == {"id": 7} for name in order}
            self.assertEqual(scores, {"left": True, "right": True, "damaged": False})
            run = lookup(self.plan, "one", "B", 1)
            cycles = copy.deepcopy(self.cycles)
            for cycle in cycles.values():
                cycle["snapshots"] = dict.fromkeys(POINTS[:5], "left")
            cycles[run]["snapshots"]["P4"] = "damaged"
            self.assertEqual(measure(self.plan, cycles, {"base": scores})["comparison"]["effect_pp"], -25)

    def test_family_bootstrap_keeps_derived_tasks_together(self):
        self.plan["tasks"]["two"]["family"] = "first"
        cycles = saved_cycles(self.plan)
        cycles[lookup(self.plan, "one", "A", 1)]["snapshots"]["P4"] = "broken"
        comparison = measure(self.plan, cycles, self.scores)["comparison"]
        self.assertEqual(comparison["bootstrap95_pp"], [25, 25])
        self.assertEqual(comparison["without_family_pp"], {})

    def test_only_workflow_may_differ_and_versions_pin_resume(self):
        assignments = schedule(self.plan)
        self.assertEqual(len(assignments), 8)
        self.assertEqual(len({point for row in assignments.values()
                              for point in row["points"].values()}), 48)
        self.assertEqual([row["arm"] for row in assignments.values()][::2].count("A"), 2)
        for field in ("client", "limits", "profile", "tools", "model"):
            altered = copy.deepcopy(self.plan)
            altered["arms"]["B"][field] = "different"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "conditions"):
                schedule(altered)
        self.plan["arms"]["B"]["workflow"] = "other build"
        with self.assertRaisesRegex(ValueError, "registered"):
            measure(self.plan, self.cycles, self.scores)

    def test_resume_and_reassessment_use_existing_snapshots(self):
        missing = lookup(self.plan, "one", "B", 1)
        saved = self.cycles.pop(missing)
        incomplete = measure(self.plan, self.cycles, self.scores)
        self.assertEqual(incomplete["missing_cycles"], [missing])
        self.assertEqual(incomplete["arms"]["B"]["resources"]["tokens"]["total"], 60)
        comparison = incomplete["comparison"]
        self.assertEqual(comparison["effect_pp"], -25)
        self.assertEqual(comparison["comparable_pp"], 0)
        self.assertEqual(comparison["missing_bounds_pp"], [-25, 0])
        self.cycles[missing] = saved
        self.cycles[missing]["snapshots"]["P4"] = "pending"
        before = copy.deepcopy(self.cycles)
        pending = measure(self.plan, self.cycles, self.scores)
        self.assertEqual(pending["missing_cycles"], [])
        self.assertEqual(pending["arms"]["B"]["reasons"], {"missing assessment": 1})
        self.scores["base"]["pending"] = True
        resumed = measure(self.plan, self.cycles, self.scores)
        self.assertEqual(resumed["comparison"]["effect_pp"], 0)
        self.assertEqual(resumed["arms"]["B"]["resources"]["tokens"]["total"], 80)
        self.assertEqual(self.cycles, before)

    def test_false_block_distinguished_from_bad_code(self):
        run = lookup(self.plan, "one", "B", 1)
        self.cycles[run].update(protocol=False, reason="false block")
        arm = measure(self.plan, self.cycles, self.scores)["arms"]["B"]
        self.assertEqual(arm["correct_code"], 4)
        self.assertEqual(arm["completed_protocol"], 3)
        self.assertEqual(arm["successful"], 3)
        self.assertEqual(arm["false_block_rate"], 0.25)

    def test_regression_and_repair_are_separate_from_final_success(self):
        run = lookup(self.plan, "one", "B", 1)
        self.cycles[run]["snapshots"]["P3"] = "broken"
        arm = measure(self.plan, self.cycles, self.scores)["arms"]["B"]
        self.assertEqual(arm["transitions"]["P2->P3"], {"tie": 3, "regressed": 1})
        self.assertEqual(arm["transitions"]["P3->P4"], {"tie": 3, "fixed": 1})
        self.assertEqual(arm["successful"], 4)

    def chain_cycles(self):
        self.plan["tasks"]["one"].update(chain=True, followup_requirements="next")
        cycles = saved_cycles(self.plan)
        for run, row in schedule(self.plan).items():
            if row["task"] == "one":
                cycles[run]["snapshots"]["P5"] = "working"
        return cycles

    def test_chain_requires_both_final_and_follow_up_success(self):
        cycles = self.chain_cycles()
        self.scores["next"] = {"working": True, "broken": False}
        cycles[lookup(self.plan, "one", "B", 1)]["snapshots"]["P5"] = "broken"
        cycles[lookup(self.plan, "one", "B", 2)]["snapshots"]["P4"] = "broken"
        self.assertEqual(measure(self.plan, cycles, self.scores)["arms"]["B"]["successful"], 2)

    def test_same_snapshot_requires_separate_follow_up_assessment(self):
        cycles = self.chain_cycles()
        report = measure(self.plan, cycles, self.scores)
        self.assertEqual(report["arms"]["A"]["successful"], 2)
        self.assertEqual(report["arms"]["A"]["reasons"], {"missing assessment": 2})
        self.scores["next"] = {"working": False}
        report = measure(self.plan, cycles, self.scores)
        self.assertEqual(report["arms"]["A"]["successful"], 2)
        self.assertEqual(report["arms"]["A"]["transitions"]["P4->P5"]["regressed"], 2)
        self.scores["next"]["working"] = True
        self.assertEqual(measure(self.plan, cycles, self.scores)["arms"]["A"]["successful"], 4)

    def test_failed_final_stage_cannot_succeed_with_missing_follow_up(self):
        cycles = self.chain_cycles()
        self.scores["next"] = {"working": True}
        cycle = cycles[lookup(self.plan, "one", "B", 1)]
        cycle["snapshots"].update(P4="broken", P5="unassessed")
        comparison = measure(self.plan, cycles, self.scores)["comparison"]
        self.assertEqual(comparison["missing_bounds_pp"], [-25, -25])
        cycle["snapshots"].pop("P5")
        cycle["protocol"] = False
        comparison = measure(self.plan, cycles, self.scores)["comparison"]
        self.assertEqual(comparison["missing_bounds_pp"], [-25, -25])

    def test_chain_requires_distinct_registered_requirements(self):
        self.plan["tasks"]["one"]["chain"] = True
        with self.assertRaisesRegex(ValueError, "requirements"):
            schedule(self.plan)
        self.plan["tasks"]["one"]["followup_requirements"] = "base"
        with self.assertRaisesRegex(ValueError, "requirements"):
            schedule(self.plan)

    def test_contributions_retain_sources_without_double_counting(self):
        signal = dict(snapshot="broken", cause="bad output", verdict="confirmed")
        signals = [dict(signal, source="project"), dict(signal, source="independent"),
                   dict(signal, source="independent", cause="missing field")]
        self.cycles[lookup(self.plan, "one", "B", 1)]["signals"] = signals
        original = copy.deepcopy(self.cycles)
        expected = {"verdicts": {"confirmed": 3}, "defects": 2, "overlap": 1,
                    "by_source": {"project": {"detected": 1, "lost_without": 0},
                                  "independent": {"detected": 2, "lost_without": 1}}}
        self.assertEqual(contributions(self.cycles), expected)
        output = subprocess.check_output(
            [sys.executable, "-B", str(Path(__file__).with_name("measurement.py")), "--contributions"],
            input=json.dumps({"cycles": self.cycles}).encode(),
        )
        self.assertEqual(json.loads(output), expected)
        self.assertEqual(self.cycles, original)
