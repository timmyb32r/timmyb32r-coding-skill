import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import gate_metrics
import gate_portfolio
import gate_replay
from test_gate_replay import pair, fake_observation


def witness(name="example"):
    return {"id": name, "requirement": "public", "description": "Compare",
            "code": 'run_cli()\ncheck(True, 1, 1, label="count")'}


def proposal(name="example"):
    return {"witness": witness(name), "required_labels": ["count"]}


def stage(component_entries):
    material = gate_portfolio.contract("task", 1, ["public"])
    return {"contract": material, "extras": component_entries}


def accepted(name="example"):
    row, = gate_portfolio.proposal_list([proposal(name)], "G3", ["public"])
    return {**row, "status": "accepted"}


class PortfolioTest(unittest.TestCase):
    def test_third_registration_retains_earlier_comparison(self):
        descriptor = {"id": "pilot", "kind": "historical", "coverage_next": True,
                      "coverage_third": True}
        registration = gate_portfolio.registration([descriptor])
        self.assertEqual("H1–H12", registration["comparison"]["baseline"])
        self.assertEqual("G0–G9", registration["comparison"]["earlier_baseline"])
        self.assertEqual(gate_portfolio.third_improvements(), registration["comparison"]["additions"])
        self.assertEqual(gate_portfolio.next_improvements(), registration["comparison"]["earlier_additions"])

    def test_third_proposals_leave_prior_groups_intact(self):
        import gate_sql
        import gate_sql_third
        first = {**proposal("previous"), "improvement": "H1.sql-order"}
        new = {**proposal("additional"), "improvement": "I1.sql-order"}
        with patch.object(gate_sql, "propose", return_value=[proposal("old")]), \
                patch.object(gate_sql, "propose_next", return_value=[first]), \
                patch.object(gate_sql_third, "propose", return_value=[new]):
            preceding = gate_portfolio.propose("scb-file-query-tool", 1, ["public"], next_round=True)
            full = gate_portfolio.propose("scb-file-query-tool", 1, ["public"], third_round=True)
        self.assertEqual(preceding, {key: full[key] for key in preceding})
        self.assertEqual("additional", full["I1.sql-order"][0]["check"])

    def test_third_carry_registers_one_distinct_reviewed_obligation(self):
        import gate_third_carry
        import witness_methods_bank

        old = witness("old")
        task = "scb-mvvault"
        stages = [
            {"contract": gate_portfolio.contract(task, 1, ["public"]),
             "control": {"witnesses": [old]}},
            {"contract": gate_portfolio.contract(task, 2, ["public", "extension"]),
             "control": {"witnesses": []}},
        ]
        reviewed = {(task, 1, old["id"], witness_methods_bank.digest(old["code"])): ([2], "compatible")}
        with patch.object(gate_third_carry, "THIRD_CONTROL_CARRY", reviewed):
            preceding = gate_portfolio.control_carry(task, stages, next_round=True)[1]
            full = gate_portfolio.control_carry(task, stages, next_round=True, third_round=True)[1]
        self.assertEqual(preceding, {field: full[field] for field in preceding})
        replacement, = full["third_additions"]
        self.assertEqual("proposed", replacement["status"])
        self.assertEqual(["extra", "G2.carry-control", full["rows"][0]["check"]], replacement["supersedes"])
        self.assertEqual(full["rows"][0]["history_id"], replacement["history_id"])

    def test_followup_carry_keeps_history_of_the_original_obligation(self):
        from test_gate_metrics import bound_rows
        initial = bound_rows("D1", "B", properties=["result"], origin_stage=1, carried=False, admitted=True,
                             scenario_fingerprint="same", history_id="obligation")
        previous = bound_rows("D1", "G2.carry-control", checkpoint=2,
                              properties=["result"], origin_stage=1, scenario_fingerprint="same",
                              history_id="obligation", carried=True, admitted=False)
        replacement = bound_rows("D1", "H11.carry", checkpoint=2,
                                 properties=["result"], origin_stage=1, scenario_fingerprint="same",
                                 history_id="obligation", carried=True, admitted=True,
                                 supersedes=["extra", "G2.carry-control", "one"])
        initial[1]["properties"] = {"result": "compared"}
        previous[1].update(status="not_run", properties={"result": "missing"})
        replacement[1].update(status="caught", properties={"result": "compared"},
                              attempts=[{"verdict": {"fact": {"label": "result"}}}])
        plans, observations = zip(initial, previous, replacement)
        result, = gate_portfolio.history(plans, observations)
        self.assertEqual(["initial_success", "new_loss"], [r["transition"] for r in result["observations"]])
        replacement[0]["admitted"] = replacement[1]["admitted"] = False
        replacement[1].update(status="not_run", properties={"result": "missing"})
        result, = gate_portfolio.history(plans, observations)
        self.assertEqual(["initial_success", "uncompared"], [r["transition"] for r in result["observations"]])

    def test_followup_keeps_previous_bank_and_independently_groups_checks(self):
        import gate_sql
        first = {**proposal("ordered"), "improvement": "H1.sql-order"}
        next_check = {**proposal("joined"), "improvement": "H2.sql-membership"}
        with patch.object(gate_sql, "propose", return_value=[proposal("old")]), \
                patch.object(gate_sql, "propose_next", return_value=[first, next_check]):
            control = gate_portfolio.propose("scb-file-query-tool", 1, ["public"])
            full = gate_portfolio.propose("scb-file-query-tool", 1, ["public"], next_round=True)
        self.assertEqual(control["G6.sql"], full["G6.sql"])
        self.assertEqual("ordered", full["H1.sql-order"][0]["check"])
        self.assertEqual("joined", full["H2.sql-membership"][0]["check"])
        self.assertEqual("not_applicable", full["H3.sql-client"][0]["status"])
        self.assertNotIn("H1.sql-order", control)

    def test_multiple_scenarios_share_only_identical_execution(self):
        bank = {"task": {"1": stage({"G3": [accepted(), accepted("other")], "G4": [accepted()]})}}
        calls = []
        source = pair()

        def observe(identity, *_):
            calls.append(gate_metrics.row_key(identity))
            return fake_observation(identity)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            plan, observations = gate_replay.capture_population(output, [source], bank, capture=observe)
            self.assertEqual(len(plan), 4)
            self.assertEqual(len(calls), 3)
            self.assertEqual(sum(row["executions"] for row in observations), 3)
            self.assertIn("shared_execution", observations[-1])
            self.assertEqual((plan, observations), gate_replay.capture_population(output, [source], bank,
                                                                                   capture=observe))
            self.assertEqual(len(calls), 3)

    def test_duplicate_and_empty_generators(self):
        with self.assertRaisesRegex(ValueError, "Repeated"):
            gate_portfolio.proposal_list([proposal(), proposal()], "G3", ["public"])
        result, = gate_portfolio.proposal_list([], "G3", ["public"])
        self.assertEqual(result["status"], "inconclusive")
        bank = {"task": {"1": stage({"G3": [accepted(), accepted()]})}}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "Duplicate planned observation"):
                gate_replay.capture_population(Path(directory), [pair()], bank,
                                               capture=lambda *_: self.fail("Unexpected execution"))

    def test_contract_fingerprint_binds_packet_and_phase(self):
        material = gate_portfolio.contract("task", 1, ["public"])
        identity = gate_portfolio.bind_row({"component": "G3"}, material)
        public = {"property": "count", "expected": 2, "observed": 1}
        signal = {"id": gate_metrics.evidence_id(public, "semantic"), "phase": "semantic",
                  "stable": True, "public": public}
        observation = gate_portfolio.bind_observation(identity, {"signals": [signal]})
        packet, = gate_replay._blind_packets([observation])
        self.assertEqual(packet["contract"], material)
        self.assertNotEqual(packet["id"], signal["id"])
        changed = copy.deepcopy(observation)
        changed["contract"]["requirements"] = ["another version"]
        with self.assertRaisesRegex(ValueError, "Evidence does not match"):
            gate_replay._blind_packets([changed])

    def test_hypothesis_without_carry_origin_does_not_block_work(self):
        entry = {**accepted(), "status": "hypothesis", "origin_stage": 1}
        work = list(gate_replay._work(pair(), stage({"G5": [entry]})))
        self.assertEqual(work[1][0]["source"], "hypothesis")
        self.assertNotIn("scenario_fingerprint", work[1][0])

    def test_mixed_contract_and_legacy_packets_rejected(self):
        material = gate_portfolio.contract("task", 1, ["public"])
        bound = gate_portfolio.bind_observation(gate_portfolio.bind_row({}, material), {"signals": []})
        with self.assertRaisesRegex(ValueError, "Mixed legacy"):
            gate_replay._blind_packets([bound, {"signals": []}])

    def test_absent_original_control_is_explicitly_carried_for_review(self):
        material = gate_portfolio.contract("task", 1, ["public"])
        later = gate_portfolio.contract("task", 2, ["public", "updated"])
        first, second = gate_portfolio.control_carry("task", [
            {"contract": material, "control": {"witnesses": [witness()]}},
            {"contract": later, "control": {}},
        ])
        self.assertEqual(first["rows"][0]["status"], "not_applicable")
        carried, = second["rows"]
        self.assertEqual(carried["status"], "inconclusive")
        self.assertTrue(carried["carried"])
        self.assertEqual(carried["history_id"], first["lineage"]["witness:example"]["history_id"])

    def test_registration_reports_available_new_and_clarified_populations(self):
        registration = gate_portfolio.registration([
            {"id": "fresh", "kind": "new", "independent_families": ["independent group"], "power_registration": 20},
            {"id": "revised", "kind": "new", "clarifications": "v2"}])
        self.assertEqual(registration["fresh_families"][0]["power_registration"], 20)
        self.assertEqual(registration["clarified_populations"], [{"id": "revised", "clarifications": "v2"}])

    def test_failure_strata_excludes_unknown_grade(self):
        from test_gate_metrics import bound_report, bound_rows, draft
        summary = bound_report([bound_rows("D1", "B")])
        grades = [{**draft("D1"), "grade": {"status": "infrastructure_error"}}]
        result = gate_portfolio.failure_strata({"pilot": summary}, grades)["pilot"]
        self.assertEqual(result["unknown count"]["total"], 0)

    def test_failure_strata_includes_seventh_round_controls(self):
        from test_gate_metrics import draft

        grade = {**draft("D1"), "grade": {"status": "tested", "passed": 9, "total": 10}}
        key = list(gate_metrics.draft_key(grade))
        empty = {"groups": {"red": {metric: {"drafts": []} for metric in ("observed", "attributed")}}}
        credited = {"groups": {"red": {metric: {"drafts": [key]} for metric in ("observed", "attributed")}}}
        summary = {"base": empty, "full": credited, "components": {},
                   "seventh_comparison": {"preceding": empty, "baseline": credited}}
        close = gate_portfolio.failure_strata({"pilot": summary}, [grade])["pilot"]["1–3 failures"]
        counts = close["compositions"]
        self.assertEqual(0, counts["base"]["attributed"])
        self.assertEqual(0, counts["L_prime"]["attributed"])
        self.assertEqual(1, counts["B"]["attributed"])
        self.assertEqual(1, counts["full"]["attributed"])

    def test_carry_requires_explicit_review_when_proposal_disappears(self):
        first = gate_portfolio.contract("task", 1, ["public"])
        second = gate_portfolio.contract("task", 2, ["public", "extra"])
        a, b = gate_portfolio.carry_portfolio([
            {"contract": first, "proposals": {"G3": gate_portfolio.proposal_list([proposal()], "G3", ["public"])}},
            {"contract": second, "proposals": {"G3": gate_portfolio.proposal_list("different API", "G3", ["public"])}}
        ])
        self.assertEqual(a["proposals"]["G3"][0]["origin_stage"], 1)
        self.assertEqual(b["proposals"]["G3"][1]["status"], "inconclusive")
        self.assertTrue(b["proposals"]["G3"][1]["carried"])


if __name__ == "__main__":
    unittest.main()
