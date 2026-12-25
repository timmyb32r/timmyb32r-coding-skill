import unittest

import gate_metrics as metrics


def draft(name):
    return dict(dataset="pilot", task_id=name, checkpoint=1, profile="p", repeat=1)


def signal(name, *, phase="semantic", step=1, observed=8):
    public = dict(step=step, property=name, expected=9, observed=observed)
    return dict(id=metrics.evidence_id(public, phase, "ordered"), phase=phase, stable=True,
                public=public, contract_fingerprint="ordered")


def rows(draft_name, component, *signals, applicable=True, check="one"):
    plan = dict(draft(draft_name), contract_fingerprint="ordered", source="base" if component == "B" else "extra",
                component=component, check=check, applicable=applicable)
    observation = dict(plan, observed=bool(signals), status="caught" if signals else "ok",
                       signals=list(signals), seconds=1, executions=1)
    return plan, observation


def report(pairs, *, green=(), unknown=(), overrides=None):
    planned, observations = zip(*pairs)
    names = {row["task_id"] for row in planned}
    grades = [dict(draft(name), grade=None if name in unknown else
                   dict(status="tested", passed=int(name in green), total=1)) for name in names]
    verdicts = {s["id"]: dict(verdict="confirmed", phase=s["phase"], contract_fingerprint="ordered")
                for row in observations for s in row["signals"]}
    for key, fields in (overrides or {}).items():
        verdicts[key].update(fields)
    return metrics.summarize(planned, observations, grades, verdicts)["datasets"]["pilot"]


class GateMetricsTest(unittest.TestCase):
    def test_contributions_distinguish_overlapping_and_unique_signals(self):
        pairs = [rows("one", "B", signal("base")), rows("one", "A", signal("same")),
                 rows("two", "A", signal("shared")), rows("two", "C", signal("shared")),
                 rows("three", "C", signal("unique")), rows("clean", "A", signal("warning"))]
        counts = metrics.contribution_counts(report(pairs, green=["clean"]))
        self.assertEqual(counts["B"]["observed"], {"red": 1, "green": 0})
        self.assertEqual(counts["A"]["observed"], {"red": 2, "green": 1})
        self.assertEqual(counts["A"]["standalone"], {"red": 1, "green": 1})
        self.assertEqual(counts["A"]["marginal"], {"red": 0, "green": 1})
        self.assertEqual(counts["C"]["marginal"], {"red": 1, "green": 0})

    def test_fifth_round_keeps_fourth_comparison_and_independent_contributions(self):
        hits = {"B": {"D1"}, "old": {"D2"}, "J": {"D3"},
                "K4": {"D4", "D5"}, "K5": {"D5"}}
        pairs = [rows(name, component, *([signal(name)] if name in found else []))
                 for component, found in hits.items()
                 for name in ("D1", "D2", "D3", "D4", "D5")]
        plans, observations = zip(*pairs)
        grades = [dict(draft(name), grade=dict(status="tested", passed=0, total=1))
                  for name in ("D1", "D2", "D3", "D4", "D5")]
        result = metrics.summarize(plans, observations, grades, {},
                                   additions=("J",), earlier_additions=("old",),
                                   fifth_additions=("K4", "K5"))["datasets"]["pilot"]
        self.assertEqual(1, result["next_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])
        latest = result["fifth_comparison"]
        self.assertEqual(3, latest["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(2, latest["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(1, latest["components"]["K4"]["marginal"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(0, latest["components"]["K5"]["marginal"]["groups"]["red"]["observed"]["delta"])

    def test_third_round_keeps_both_controls_on_same_population(self):
        hits = {"B": {"D1"}, "G": {"D2"}, "H": {"D3"}, "I": {"D4"}}
        pairs = [rows(name, component, *([signal(name)] if name in found else []))
                 for component, found in hits.items() for name in ("D1", "D2", "D3", "D4")]
        planned, observations = zip(*pairs)
        grades = [dict(draft(name), grade=dict(status="tested", passed=0, total=1))
                  for name in ("D1", "D2", "D3", "D4")]
        result = metrics.summarize(planned, observations, grades, {},
                                   additions=("I",), earlier_additions=("H",))["datasets"]["pilot"]
        self.assertEqual(2, result["earlier_comparison"]["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(3, result["next_comparison"]["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(1, result["next_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(2, result["earlier_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])

    def test_followup_compares_against_previous_full_gate(self):
        pairs = [rows(name, component, *([signal(name)] if name in hits else []))
                 for component, hits in {"B": {"D1"}, "old": {"D2"},
                                         "new": {"D2", "D3"}, "other": {"D3", "D4"}}.items()
                 for name in ("D1", "D2", "D3", "D4")]
        planned, observations = zip(*pairs)
        grades = [dict(draft(name), grade=dict(status="tested", passed=0, total=1))
                  for name in ("D1", "D2", "D3", "D4")]
        result = metrics.summarize(planned, observations, grades, {},
                                   additions=("new", "other"))["datasets"]["pilot"]["next_comparison"]
        self.assertEqual(2, result["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(2, result["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(1, result["components"]["new"]["standalone"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(0, result["components"]["new"]["marginal"]["groups"]["red"]["observed"]["delta"])

    def test_newly_admitted_carry_replaces_only_the_previous_unadmitted_row(self):
        baseline = bound_rows("D1", "B")
        previous = bound_rows("D1", "G2", admitted=False, carried=True)
        previous[1].update(status="not_run", executions=0)
        replacement = bound_rows("D1", "H11", carried=True, supersedes=["extra", "G2", "one"])
        plans, observations = zip(baseline, previous, replacement)
        grades = [dict(draft("D1"), grade=dict(status="tested", passed=0, total=1))]
        result = metrics.summarize(plans, observations, grades, {}, additions=("H11",))["datasets"]["pilot"]
        self.assertEqual([], result["full"]["not_admitted"])
        self.assertFalse(result["next_comparison"]["delta"]["complete"])
        self.assertEqual(1, len(result["components"]["H11"]["without"]["not_admitted"]))
        third = metrics.summarize(plans, observations, grades, {},
                                  additions=("I6",), earlier_additions=("H11",))
        value = third["datasets"]["pilot"]
        self.assertTrue(value["next_comparison"]["delta"]["complete"])
        self.assertFalse(value["earlier_comparison"]["delta"]["complete"])
        self.assertEqual("BLOCKED", third["status"])

    def test_complement_and_overlap(self):
        hits = {"B": {"D1"}, "A": {"D2", "D3"}, "C": {"D3", "D4"}}
        pairs = [rows(name, method, *([signal(name)] if name in hits[method] else []))
                 for method in hits for name in ("D1", "D2", "D3", "D4")]
        summary = report(pairs)
        self.assertEqual(summary, report(list(reversed(pairs))))
        self.assertEqual(4, summary["full"]["groups"]["red"]["deliverable"]["count"])
        self.assertEqual(3, summary["delta"]["groups"]["red"]["observed"]["delta"])
        for component in ("A", "C"):
            result = summary["components"][component]
            self.assertEqual(2, result["standalone"]["groups"]["red"]["confirmed"]["delta"])
            self.assertEqual(1, result["marginal"]["groups"]["red"]["confirmed"]["delta"])
        overlap = summary["overlaps"]["semantic"][0]["drafts"]
        self.assertEqual(["D3"], [key[1] for key in overlap])

    def test_duplicate_checks_false_positive_unknown_and_missing(self):
        bad = signal("clean")
        pairs = [rows("D1", "B", signal("first")), rows("D1", "A", signal("first")),
                 rows("D2", "A", signal("second")), rows("D2", "A", signal("second"), check="two"),
                 rows("D3", "B"), rows("D4", "A", bad), rows("D5", "B")]
        result = report(pairs, green={"D4"}, unknown={"D5"},
                        overrides={bad["id"]: {"verdict": "false_positive", "phase": "semantic"}})
        self.assertEqual((2, 3), tuple(result["full"]["groups"]["red"]["observed"][k] for k in ("count", "total")))
        self.assertEqual(1, result["full"]["groups"]["green"]["false_positive"]["count"])
        self.assertEqual(1, result["full"]["groups"]["unknown"]["observed"]["total"])
        self.assertFalse(result["delta"]["complete"])
        with self.assertRaises(ValueError):
            report([*pairs, pairs[0]])
        planned, observations = zip(*pairs)
        result = metrics.summarize(planned, observations[1:], [], {})["datasets"]["pilot"]
        self.assertFalse(result["full"]["complete"])
        self.assertEqual(1, len(result["full"]["missing"]))
        with self.assertRaises(ValueError):
            metrics.summarize(planned[1:], observations, [], {})

    def test_semantic_feedback_precedes_execution_failure(self):
        first = signal("exit", phase="execution", observed="x" * 3800)
        second = signal("result", step=2, observed="x" * 400)
        result = report([rows("D2", "A", first, second)])
        group = result["full"]["groups"]["red"]
        self.assertEqual(1, group["semantic"]["count"])
        self.assertEqual(1, group["deliverable"]["count"])
        delivery, = result["full"]["delivery"]
        self.assertEqual([second["id"]], delivery["selected"])
        self.assertEqual("method_already_selected", delivery["omissions"][0]["reason"])

    def test_displacement_and_no_applicability(self):
        good = signal("value", step=2, observed="x" * 350)
        bad = signal("other", step=1, observed="x" * 3800)
        result = report([rows("D1", "B", good), rows("D1", "A", bad),
                         rows("D1", "C", applicable=False)],
                        overrides={bad["id"]: {"verdict": "false_positive", "phase": "semantic"}})
        self.assertEqual(-1, result["delta"]["groups"]["red"]["deliverable"]["delta"])
        self.assertEqual("N/A", result["components"]["C"]["status"])
        self.assertEqual(0, result["delta"]["groups"]["red"]["observed"]["delta"])

    def test_missing_verdict_blocks_gain(self):
        plan, observation = rows("D1", "B", signal("value"))
        grades = [dict(draft("D1"), grade=dict(status="tested", passed=0, total=1))]
        result = metrics.summarize([plan], [observation], grades, {})["datasets"]["pilot"]
        self.assertFalse(result["delta"]["complete"])
        self.assertEqual(1, len(result["full"]["unresolved"]))

    def test_timeout_keeps_observation_but_blocks_conclusion(self):
        plan, observation = rows("D1", "B")
        observation["status"] = "timeout"
        result = report([(plan, observation)])
        self.assertEqual([], result["base"]["missing"])
        self.assertEqual(1, len(result["base"]["uncertain"]))
        self.assertFalse(result["delta"]["complete"])

    def test_confirmed_but_unstable_signal_blocks_conclusion(self):
        unstable = dict(signal("not repeated"), stable=False)
        result = report([rows("D1", "B", unstable)])
        self.assertEqual(1, result["base"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(0, result["base"]["groups"]["red"]["confirmed"]["count"])
        self.assertFalse(result["delta"]["complete"])


def bound_rows(name, component, *signals, contract="ordered", checkpoint=1, **fields):
    plan, observation = rows(name, component, *signals, applicable=fields.pop("applicable", True),
                             check=fields.pop("check", "one"))
    plan.update(fields, contract_fingerprint=contract, checkpoint=checkpoint)
    observation.update(plan)
    observation["signals"] = [dict(s, contract_fingerprint=contract,
                                   id=metrics.evidence_id(s["public"], s["phase"], contract))
                            for s in signals]
    return plan, observation


def relation(pair, state):
    plan, observation = pair
    return {**dict(zip(metrics.D_FIELDS, metrics.draft_key(plan))),
            "id": observation["signals"][0]["id"], "relation": state}


def bound_report(pairs, *, relations=(), green=(), verdicts=None, **comparison):
    planned, observations = zip(*pairs)
    drafts = {metrics.draft_key(row) for row in planned}
    grades = [dict(zip(metrics.D_FIELDS, key), grade=dict(status="tested", passed=int(key[1] in green), total=1))
              for key in drafts]
    if verdicts is None:
        verdicts = {s["id"]: dict(verdict="confirmed", phase=s["phase"],
                                  contract_fingerprint=s["contract_fingerprint"])
                    for row in observations for s in row["signals"]}
    return metrics.summarize(planned, observations, grades, verdicts, attribution=relations,
                             **comparison)["datasets"]["pilot"]


class ContractBoundMetricsTest(unittest.TestCase):
    def test_seventh_overlap_counts_only_gains_against_prepared_baseline(self):
        previous = bound_rows("already credited", "L4.schedule", signal("earlier"))
        additions = ("M4.transform", "M5.state")
        pairs = [previous, *(bound_rows(name, component, signal(component))
                             for name in ("already credited", "newly credited") for component in additions)]
        result = bound_report(pairs, relations=[relation(pair, "matched") for pair in pairs],
                              additions=("L4.schedule",), seventh_additions=additions)

        legacy_pair = next(overlap for overlap in result["overlaps"]["attributed"]
                           if overlap["components"] == list(additions))
        self.assertEqual(["already credited", "newly credited"],
                         [draft[1] for draft in legacy_pair["additional_drafts"]])
        seventh_pair, = result["seventh_comparison"]["overlaps"]["attributed"]
        self.assertEqual(list(additions), seventh_pair["components"])
        self.assertEqual(["newly credited"], [draft[1] for draft in seventh_pair["additional_drafts"]])

    def test_contract_and_per_d_attribution(self):
        reordered = signal("elements", observed=[2, 1])
        first = bound_rows("D1", "B", reordered)
        second = bound_rows("D2", "A", reordered)
        third = bound_rows("D3", "A", reordered, contract="unordered")
        self.assertEqual(first[1]["signals"][0]["id"], second[1]["signals"][0]["id"])
        self.assertNotEqual(first[1]["signals"][0]["id"], third[1]["signals"][0]["id"])
        same_id = first[1]["signals"][0]["id"]
        other_id = third[1]["signals"][0]["id"]
        verdicts = {same_id: dict(verdict="confirmed", phase="semantic", contract_fingerprint="ordered"),
                    other_id: dict(verdict="false_positive", phase="semantic", contract_fingerprint="unordered")}
        result = bound_report([first, second, third], green={"D3"}, verdicts=verdicts,
                              relations=[relation(first, "matched"), relation(second, "different_cause")])
        full = result["full"]
        self.assertEqual(2, full["groups"]["red"]["semantic"]["count"])
        self.assertEqual((1, 2), tuple(full["groups"]["red"]["attributed"][k] for k in ("count", "total")))
        self.assertEqual(1, full["groups"]["green"]["false_blocking"]["count"])
        self.assertEqual(1, len(full["attribution"]["different_cause"]))
        self.assertTrue(full["complete"])

        for state in (None, "insufficient_data"):
            relations = [relation(first, "matched")]
            if state:
                relations.append(relation(second, state))
            incomplete = bound_report([first, second], relations=relations)["full"]
            self.assertEqual(1, incomplete["groups"]["red"]["attributed"]["count"])
            self.assertFalse(incomplete["complete"])

        with self.assertRaisesRegex(ValueError, "fingerprint"):
            bound_report([first], verdicts={same_id: dict(verdict="confirmed", phase="semantic")})
        with self.assertRaisesRegex(ValueError, "Duplicate or invalid attribution"):
            bound_report([first], relations=[relation(first, "matched")] * 2)
        with self.assertRaisesRegex(ValueError, "outside observed facts"):
            bound_report([first], relations=[relation(second, "matched")])
        with self.assertRaisesRegex(ValueError, "Conflicting public contracts"):
            bound_report([first, bound_rows("D1", "A", reordered, contract="unordered")])
        first[1]["signals"][0]["public"] = {"property": "tampered"}
        with self.assertRaisesRegex(ValueError, "Evidence contract fingerprint"):
            bound_report([first])

    def test_unstable_false_positive_is_not_false_blocking(self):
        pair = bound_rows("D1", "A", dict(signal("value"), stable=False))
        pair[1]["status"] = "unstable"
        identity = pair[1]["signals"][0]["id"]
        report = bound_report([pair], green={"D1"}, verdicts={identity: {
            "verdict": "false_positive", "phase": "semantic", "contract_fingerprint": "ordered"}})
        group = report["full"]["groups"]["green"]
        self.assertEqual(group["false_positive"]["count"], 1)
        self.assertEqual(group["false_blocking"]["count"], 0)
        self.assertFalse(report["full"]["complete"])

    def test_execution_verdict_cannot_be_semantic(self):
        pair = bound_rows("D1", "B", signal("exit", phase="execution"))
        identity = pair[1]["signals"][0]["id"]
        with self.assertRaisesRegex(ValueError, "phase mismatch"):
            bound_report([pair], verdicts={identity: {"verdict": "confirmed", "phase": "semantic",
                                                      "contract_fingerprint": "ordered"}},
                         relations=[relation(pair, "matched")])

    def test_refused_component_blocks_its_own_comparison(self):
        refused = bound_rows("D1", "A", admitted=False)
        refused[1].update(status="not_run", executions=0)
        result = bound_report([refused, bound_rows("D1", "B"), bound_rows("D1", "C")])
        self.assertTrue(result["base"]["complete"])
        self.assertFalse(result["components"]["A"]["standalone"]["complete"])
        self.assertFalse(result["components"]["A"]["marginal"]["complete"])
        self.assertTrue(result["components"]["C"]["standalone"]["complete"])
        self.assertFalse(result["full"]["complete"])

    def test_switch_group_carry_and_repeated_fact(self):
        public = signal("same fact")
        current = bound_rows("D1", "A", public, switch_group="X")
        carried = bound_rows("D1", "A", public, checkpoint=2, carried=True, switch_group="X")
        independent = bound_rows("D2", "C", public, switch_group="X")
        base = bound_rows("D1", "B", checkpoint=1)
        other = bound_rows("D1", "Y", public, checkpoint=2)
        items = [current, carried, independent, base, other]
        result = bound_report(items, relations=[relation(item, "matched") for item in (current, carried, independent)])
        self.assertEqual(["A", "C"], result["components"]["X"]["members"])
        self.assertEqual(3, result["full"]["groups"]["red"]["attributed"]["count"])
        self.assertEqual(3, result["components"]["X"]["only"]["groups"]["red"]["attributed"]["count"])
        self.assertEqual(1, result["components"]["X"]["without"]["groups"]["red"]["attributed"]["count"])
        self.assertEqual(3, result["carry"]["current_full"]["groups"]["red"]["attributed"]["count"])
        result = bound_report(items[:-1], relations=[relation(item, "matched") for item in (current, carried, independent)])
        self.assertEqual(2, result["carry"]["current_full"]["groups"]["red"]["attributed"]["count"])
        self.assertEqual(1, result["carry"]["full_delta"]["groups"]["red"]["attributed"]["delta"])

    def test_calibration_without_observation_and_property_counts(self):
        refused = bound_rows("D1", "A", admitted=False, properties=["sum"])
        refused[1].update(status="not_run", executions=0)
        available = bound_rows("D1", "B", properties=["total", "exit"])
        available[1]["properties"] = {"exit": "reached", "total": "compared"}
        refused[1]["properties"] = {}
        result = bound_report([refused, available, bound_rows("D1", "N", applicable=False)])
        self.assertEqual("not admitted", result["components"]["A"]["status"])
        self.assertEqual("N/A", result["components"]["N"]["status"])
        self.assertEqual(0, result["full"]["groups"]["red"]["observed"]["count"])
        counts = result["full"]["property_counts"]
        self.assertEqual((1, 2, 1), tuple(counts[k] for k in ("missing", "reached", "compared")))
        self.assertFalse(result["admission"]["unfiltered"]["complete"])
        no_red = bound_report([bound_rows("green", "B")], green={"green"})
        self.assertIsNone(no_red["full"]["groups"]["red"]["attributed"]["fraction"])

    def test_shared_execution_cost_and_report_status(self):
        fact = signal("effect")
        owner = bound_rows("D1", "A", fact)
        shared = bound_rows("D1", "C", fact)
        shared[1].update(shared_execution=list(metrics.row_key(owner[0])), seconds=0, executions=0)
        result = bound_report([owner, shared], relations=[relation(owner, "matched")])
        self.assertEqual(1, result["full"]["executions"])
        self.assertEqual(1, result["components"]["C"]["only"]["executions"])
        self.assertEqual(1, len(result["overlaps"]["confirmed_causes"][0]["causes"]))
        grades = [dict(draft("D1"), grade=dict(status="tested", passed=0, total=1))]
        summary = metrics.summarize([owner[0]], [owner[1]], grades, {}, attribution=[])
        self.assertEqual("BLOCKED", summary["status"])


if __name__ == "__main__":
    unittest.main()
