import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gate_m_portfolio as m
import gate_calibration
import gate_metrics
import gate_l_power
import gate_portfolio
import gate_replay
from test_gate_metrics import draft, rows, signal
from test_gate_k_commands import evaluate
from test_gate_portfolio import proposal


class SeventhPortfolioTest(unittest.TestCase):
    def test_registration_rejects_multiple_confirmatory_comparisons(self):
        flags = dict.fromkeys(("coverage_next", "coverage_third", "coverage_fourth", "coverage_fifth",
                               "coverage_sixth", "coverage_seventh"), True)
        first = dict(id="first", kind="new", evaluation_role="confirmatory", **flags)
        second = dict(first, id="second")
        with patch("gate_third_report.validate_family_design"), patch.object(m, "validate_design"):
            with self.assertRaisesRegex(ValueError, "one confirmatory comparison"):
                gate_portfolio.registration([first, second])
            self.assertIn("seventh_comparison",
                          gate_portfolio.registration([first, dict(second, evaluation_role="development")]))

    def test_comparison_excludes_m_from_previous_rounds(self):
        hits = {"B": {"D1"}, "J": {"D2"}, "K": {"D3"}, "L4": {"D4"},
                "M1": {"D5"}, "M4": {"D6", "D7"}, "M5": {"D7"}}
        names = [f"D{i}" for i in range(1, 8)]
        plans, observations = zip(*[rows(name, component, *([signal(name)] if name in found else []))
            for component, found in hits.items() for name in names])
        grades = [dict(draft(name), grade={"status": "tested", "passed": 0, "total": 1}) for name in names]
        results = gate_metrics.summarize(plans, observations, grades, {}, additions=("J",),
            fifth_additions=("K",), sixth_additions=("L4",), seventh_additions=("M4", "M5"),
            seventh_preparation=("M1",))["datasets"]["pilot"]
        self.assertEqual(1, results["sixth_comparison"]["delta"]["groups"]["red"]["observed"]["delta"])
        card = results["seventh_comparison"]
        self.assertEqual(4, card["preceding"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(5, card["baseline"]["groups"]["red"]["observed"]["count"])
        self.assertEqual(2, card["delta"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(1, card["components"]["M4"]["marginal"]["groups"]["red"]["observed"]["delta"])
        self.assertEqual(0, card["components"]["M5"]["marginal"]["groups"]["red"]["observed"]["delta"])

    def test_late_proposal_cannot_replace_shared_stage(self):
        requirements = ["Return the total."]
        current = gate_portfolio.propose("new-example", 1, requirements, fourth_round=True)
        self.assertIn("J1.stage", current)
        entry = proposal("shared")
        entry["improvement"] = "J3.data"
        with patch.object(gate_portfolio.public_witness_bank, "validate_witness"):
            result = m.stage_registration(current, [entry], requirements)
        self.assertNotIn("J1.stage", result)
        self.assertEqual("proposed", result["J3.data"][0]["status"])
        with self.assertRaises(ValueError):
            m.stage_registration(current, [dict(entry, improvement="M4.transform")], requirements)
        self.assertIn("J1.stage", current)
        self.assertIn("J1.stage", m.stage_registration(current, [], requirements))

    def test_common_command_is_present_in_base_composition(self):
        pair = dict(draft("D"), prior_specs=[], input={"requirements": ["public"]})
        material = gate_portfolio.contract(pair["task_id"], pair["checkpoint"], ["public"])
        witness = proposal("prepared")["witness"]
        binding = {"argv": ["--input", "fixture"], "origin": "current", "expect": 0}
        bank = {"contract": material, "extras": {"M0.commands": [{"check": "prepared",
                "status": "accepted", "witness": witness, "required_labels": ["count"], "command_binding": binding}]}}
        work = list(gate_replay._work(pair, bank))
        row = next(identity for identity, _, _ in work if identity["check"] == "prepared")
        self.assertEqual("base", row["source"])
        self.assertEqual(binding, row["command_binding"])

    def test_partial_property_does_not_add_compared_draft(self):
        row = dict(draft("D"), source="extra", component="M4.transform", check="state",
                   applicable=True, admitted=True, properties=["sum", "transition"], contract_fingerprint="v1",
                   precondition_labels=["sum"], answer_labels=["transition"])
        observation = dict(row, status="caught", properties={"sum": "compared", "transition": "missing"},
                           signals=[], executions=1, seconds=0)
        grade = dict(draft("D"), grade={"status": "tested", "passed": 0, "total": 1})
        result = m.describe_properties([row], [observation], [grade], {}, [], {})[0]
        self.assertEqual(1, result["stages"]["precondition_reached"]["red"]["drafts"])
        self.assertEqual(0, result["stages"]["answer_reached"]["red"]["drafts"])
        self.assertEqual(1, result["labels"]["sum"]["compared"]["red"]["drafts"])
        self.assertEqual(0, result["labels"]["transition"]["compared"]["red"]["drafts"])
        self.assertEqual(0, result["stages"]["compared"]["red"]["drafts"])
        complete = dict(observation, status="ok", properties={"sum": "compared", "transition": "compared"})
        updated = m.describe_properties([row], [complete], [grade], {}, [], {})[0]
        self.assertEqual(1, updated["stages"]["compared"]["red"]["drafts"])
        wrong = dict(complete, status="caught", signals=[{"id": "precondition", "stable": True, "phase": "semantic",
                    "public": {"property": "sum"}}])
        failed = m.describe_properties([row], [wrong], [grade], {}, [], {})[0]
        self.assertEqual(0, failed["stages"]["precondition_reached"]["red"]["drafts"])
        self.assertEqual(0, failed["stages"]["compared"]["red"]["drafts"])
        self.assertEqual(1, failed["labels"]["sum"]["stable_semantic"]["red"]["drafts"])
        self.assertFalse(m.target_fact(row, {"label": "sum", "phase": "semantic"}))
        self.assertTrue(m.target_fact(row, {"label": "transition", "phase": "semantic"}))
        fact = {"label": "transition", "phase": "semantic"}
        attempt = {"verdict": {"fact": fact, "missing_labels": ["sum"]}}
        result = {"stable": True, "fact": fact, "attempts": [attempt, attempt]}
        self.assertFalse(m.target_comparison(row, result))
        attempt["verdict"]["missing_labels"] = []
        self.assertTrue(m.target_comparison(row, result))

    def test_opportunity_deduplicates_and_accounts_for_family_concentration(self):
        grades = [dict(draft(str(i)), task_id=name, grade={"status": "tested", "passed": 0, "total": 1})
                  for i, name in enumerate(["a", "b", "c"])]
        keys = [list(gate_metrics.draft_key(grades[0]))]
        result = m.opportunity([{"compared_drafts": keys}, {"compared_drafts": keys}], grades, [], [], {})
        self.assertEqual(1, result["available"])
        self.assertEqual(1, result["required"])
        self.assertEqual(0, result["optimistic_interval"][0])

    def test_completed_comparison_survives_timeout_at_later_property(self):
        labels = ["sum", "transition"]
        row = dict(draft("D"), source="extra", component="M4.transform", check="state", applicable=True)
        row = gate_portfolio.bind_row(row, gate_portfolio.contract("D", 1, ["public"]), properties=labels)
        witness = {"id": "state", "code": 'check(True, 3, 3, label="sum")\n'
                   'run_cli("transition", timeout=.05)\ncheck(True, 1, 1, label="transition")'}
        raw = gate_calibration.observe(row, {"main.py": "import time\ntime.sleep(2)"},
                                       {}, witness, labels, evaluate=evaluate)
        observation = gate_portfolio.bind_observation(row, raw)
        self.assertEqual("timeout", observation["status"])
        self.assertEqual({"sum": "reached", "transition": "missing"}, observation["properties"])
        grade = dict(draft("D"), grade={"status": "tested", "passed": 0, "total": 1})
        result, = m.describe_properties([row], [observation], [grade], {}, [], {})
        self.assertEqual(1, result["labels"]["sum"]["compared"]["red"]["drafts"])
        self.assertEqual(0, result["labels"]["transition"]["compared"]["red"]["drafts"])
        self.assertEqual(0, result["stages"]["compared"]["red"]["drafts"])

    def test_own_calibration_requires_alternative_control(self):
        identity = {"task_id": "a", "checkpoint": 1, "check": "case", "mutation": "drop"}
        contrast = [dict(identity, control={"component": "public"}, clean="ok", mutant="ok", alternative="ok"),
                    dict(identity, control={"component": "prior"}, clean="ok", mutant="ok", alternative="caught")]
        addition = [{"mutation": "drop", "target_label": "count", "contract": "v1", "siblings": []}]
        calibration = {"contrasts": contrast, "addition_comparisons": addition}
        self.assertEqual(set(), m._own_targets(calibration))
        contrast[1]["alternative"] = "ok"
        self.assertEqual({("drop", "count", "v1")}, m._own_targets(calibration))

    def test_comparative_readiness_binds_property_version_and_own_mutation(self):
        contract = gate_portfolio.fingerprint({})
        own = {"mutation": "drop", "target_label": "after-rollback", "contract": contract, "siblings": []}
        review = {"own_mutation": "drop", "own_mechanism": "clear-register",
                  "holdout_mechanism": "reuse-stale-copy"}
        held = {"fixture_fingerprint": ["clean", "mutant"], "detected": True, "independently_predicted": True,
                "complete_control_missed": True, "target_label": "after-reapply", "contract": contract,
                "mechanism_review": review}
        contrast = {"task_id": "family", "checkpoint": 1, "check": "case", "mutation": "drop",
                    "control": {"component": "prior"}, "clean": "ok", "mutant": "ok", "alternative": "ok"}
        entry = {"check": "case", "status": "accepted", "contrasts": [contrast],
                 "addition_comparisons": [own], "independent_contrasts": [held]}
        bank = {"archive": {"family": {"1": {"extras": {"M5.state": [entry]}}}}}
        for label, version, mutation, expected in (
                ("after-reapply", contract, "drop", []),
                ("after-rollback", "old", "drop", []),
                ("after-rollback", contract, "different-mutation", []),
                ("after-rollback", contract, "drop", ["after-rollback"])):
            with self.subTest(label=label, version=version, mutation=mutation):
                held.update(target_label=label, contract=version, mechanism_review=dict(review, own_mutation=mutation))
                result = m.bank_readiness(bank)
                property_result, = result["seventh_property_calibration"]["archive"]
                self.assertEqual(expected, property_result["comparative_target_labels"])
                self.assertEqual(bool(expected), result["seventh_comparative_ready"]["M5.state"])
                self.assertEqual(2, result["seventh_independent_calibration"]["reviewed_mechanisms"])

    def test_fresh_property_gaps_are_per_population(self):
        entry = {"check": "case", "status": "accepted"}
        stages = {"family": {"1": {"extras": {"M4.transform": [entry]}}}}
        descriptor = {"id": "fresh", "kind": "new", "seventh_design": {"properties": ["M4.transform:case"]}}
        result = m.bank_readiness({"fresh": {}, "dev": stages}, [descriptor])
        self.assertFalse(result["seventh_design_ready"])
        self.assertEqual(["M4.transform:case"], result["seventh_design_gaps"]["fresh"]["missing"])

    def test_preparation_does_not_read_drafts_with_unregistered_fresh_property(self):
        descriptor = {"id": "fresh", "kind": "new", "tasks": {"family": 1}, "evaluation_role": "confirmatory",
                      "coverage_version": gate_portfolio.VERSION, "seventh_design": {
                          "properties": ["M4.transform:missing"], "minimum_green_per_property": 1,
                          "minimum_green_families_per_property": 1},
                      **dict.fromkeys(("coverage_next", "coverage_third", "coverage_fourth", "coverage_fifth",
                                       "coverage_sixth", "coverage_seventh"), True)}
        with patch.object(m, "validate_design"), patch("gate_third_report.validate_family_design"):
            plan = {"run_id": "test", "datasets": [descriptor], "coverage_registration": gate_portfolio.registration([descriptor])}
            bank = {"family": {"1": {"extras": {}}}}
            with tempfile.TemporaryDirectory() as path, patch.object(gate_replay.gate_inputs, "load_pairs") as pairs, \
                    patch.object(gate_replay.gate_inputs, "load_grades") as grades:
                result = gate_replay.run(plan, Path(path), preflight=lambda: {}, screen_bank=lambda *_: bank,
                                         prepare_only=True)
                self.assertEqual("BLOCKED", result["status"])
                self.assertEqual(["M4.transform:missing"], result["readiness"]["seventh_design_gaps"]["fresh"]["missing"])
                pairs.assert_not_called()
                grades.assert_not_called()

    def test_unreviewed_clause_blocks_an_otherwise_ready_design(self):
        contrast = {"task_id": "family", "checkpoint": 1, "check": "case", "mutation": "drop",
                    "control": {"component": "prior"}, "clean": "ok", "mutant": "ok", "alternative": "ok"}
        contract = gate_portfolio.fingerprint({})
        independent = {"fixture_fingerprint": ["clean", "mutant"], "detected": True,
                       "independently_predicted": True, "complete_control_missed": True,
                       "target_label": "count", "contract": contract}

        def scenarios(value, mechanism="drop-row"):
            reviewed = dict(independent, mechanism_review={"own_mutation": "drop", "own_mechanism": mechanism})
            return {owner: [{"check": "case", "status": "accepted", "contrasts": [contrast],
                             "independent_contrasts": [reviewed], "public_input": {"value": value},
                             "addition_comparisons": [{"mutation": "drop", "target_label": "count",
                                                       "contract": contract, "siblings": []}],
                             "witness": {"code": f"compare({value})"}}] for owner in m.COMPONENTS}

        stage = {"extras": scenarios(1), "seventh_inventory": {"clauses": [{"id": "unreviewed", "review": None}]}}
        descriptor = {"id": "fresh", "kind": "new", "coverage_seventh": True,
                      "independent_families": {"family-a": ["a"], "family-b": ["b"]},
                      "seventh_design": {"properties": [owner + ":case" for owner in m.COMPONENTS]}}
        second = {"extras": scenarios(2), "seventh_inventory": {"clauses": [{"id": "reviewed", "review": {
            "status": "covered", "checks": ["M4.transform:case"]}}]}}
        bank = {"fresh": {"a": {"1": stage}, "b": {"1": second}}}
        result = m.bank_readiness(bank, [descriptor])
        self.assertTrue(all(result["seventh_comparative_ready"].values()))
        self.assertFalse(result["seventh_design_ready"])
        self.assertEqual(1, result["seventh_design_gaps"]["fresh"]["unreviewed_clauses"])
        stage["seventh_inventory"]["clauses"][0]["review"] = {"status": "covered", "checks": ["M4.transform:case"]}
        self.assertTrue(m.bank_readiness(bank, [descriptor])["seventh_design_ready"])
        second["extras"] = scenarios(1)
        duplicate = m.bank_readiness(bank, [descriptor])
        self.assertFalse(duplicate["seventh_design_ready"])
        self.assertEqual(sorted(m.COMPONENTS), duplicate["seventh_design_gaps"]["fresh"]["missing_transfers"])
        second["extras"] = scenarios(2, mechanism="duplicate-row")
        unrelated = m.bank_readiness(bank, [descriptor])
        self.assertFalse(unrelated["seventh_design_ready"])
        self.assertEqual(sorted(m.COMPONENTS), unrelated["seventh_design_gaps"]["fresh"]["missing_transfers"])
        bank["fresh"].pop("b")
        self.assertFalse(m.bank_readiness(bank, [descriptor])["seventh_design_ready"])

    def test_prospective_draws_require_both_property_and_component_green_counts(self):
        keys = ["M4.transform:case", "M4.transform"]
        family = {"red": 5, "green": 1, "gained": 2, "lost": 0, "false_blocking": 0,
                  "complete": True, "green_by_component": dict.fromkeys(keys, 1)}
        minimums = {"minimum_red_families": 2, "minimum_red_drafts": 10, "minimum_green_drafts": 2,
                    "minimum_green_per_component": 10, "minimum_green_by_key": {keys[0]: 1, keys[1]: 10}}
        result = gate_l_power.estimate([family, family], 2, minimums, keys, draws=20)
        self.assertEqual(1, result["numeric_probability"])
        self.assertEqual(0, result["joint_probability"])

    def test_green_control_unions_distinct_families_across_versions(self):
        def observed(owner, family, version):
            return {"component": owner, "check": "same", "origin_contract_sha256": version,
                    "compared_green_drafts": [["fresh", family, 1, "p", 1]],
                    "stages": {"compared": {"green": {"families": [family]}}}}
        rows = [observed(owner, family, version) for owner in m.COMPONENTS
                for family, version in (("a", "contract-a"), ("b", "contract-b"))]
        design = {"properties": [owner + ":same" for owner in m.COMPONENTS],
                  "minimum_green_per_property": 2, "minimum_green_families_per_property": 2}
        power = {"minimum_green_per_component": 2}
        self.assertTrue(m._green_ready(rows, design, power))
        self.assertFalse(m._green_ready(rows[:-1] + [rows[-2]], design, power))
        property_minimums = dict(design, minimum_green_per_property=1, minimum_green_families_per_property=1)
        group_minimums = {"minimum_green_per_component": 1, "minimum_green_families_per_component": 2}
        self.assertTrue(m._green_ready(rows, property_minimums, group_minimums))
        self.assertFalse(m._green_ready(rows[::2], property_minimums, group_minimums))

    def test_development_registration_has_no_independent_target(self):
        m.validate_design({"kind": "new", "evaluation_role": "development"})
        with self.assertRaises(ValueError):
            m.validate_design({"kind": "new"})
        acceptance = m.acceptance({}, [{"id": "x", "kind": "new", "evaluation_role": "development"}], None,
                                  complete=True)
        self.assertEqual("not met", acceptance["status"])


if __name__ == "__main__":
    unittest.main()
