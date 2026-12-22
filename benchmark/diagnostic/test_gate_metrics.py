import unittest

import gate_metrics as metrics


def draft(name):
    return dict(dataset="pilot", task_id=name, checkpoint=1, profile="p", repeat=1)


def signal(name, *, phase="semantic", step=1, observed=8):
    public = dict(step=step, property=name, expected=9, observed=observed)
    return dict(id=metrics.evidence_id(public, phase), phase=phase, stable=True, public=public)


def rows(draft_name, component, *signals, applicable=True, check="one"):
    plan = dict(draft(draft_name), source="base" if component == "B" else "extra",
                component=component, check=check, applicable=applicable)
    observation = dict(plan, observed=bool(signals), status="caught" if signals else "ok",
                       signals=list(signals), seconds=1, executions=1)
    return plan, observation


def report(pairs, *, green=(), unknown=(), overrides=None):
    planned, observations = zip(*pairs)
    names = {row["task_id"] for row in planned}
    grades = [dict(draft(name), grade=None if name in unknown else
                   dict(status="tested", passed=int(name in green), total=1)) for name in names]
    verdicts = {s["id"]: dict(verdict="confirmed", phase=s["phase"])
                for row in observations for s in row["signals"]}
    verdicts.update(overrides or {})
    return metrics.summarize(planned, observations, grades, verdicts)["datasets"]["pilot"]


class GateMetricsTest(unittest.TestCase):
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

    def test_reviewed_phase_and_budget(self):
        first = signal("exit", observed="x" * 3800)
        second = signal("result", step=2, observed="x" * 400)
        result = report([rows("D2", "A", first, second)],
                        overrides={first["id"]: {"verdict": "confirmed", "phase": "execution"}})
        group = result["full"]["groups"]["red"]
        self.assertEqual(1, group["semantic"]["count"])
        self.assertEqual(0, group["deliverable"]["count"])
        self.assertEqual("method_already_selected", result["full"]["delivery"][0]["omissions"][0]["reason"])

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


if __name__ == "__main__":
    unittest.main()
