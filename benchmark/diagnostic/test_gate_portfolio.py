import copy
from pathlib import Path
import tempfile
import unittest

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
