import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_j_baseline as baseline
import gate_j_data as data
import gate_j_errors as errors
import gate_j_transitions as transitions
import gate_k_state as state
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class ModeAndStateTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                (workspace / name).write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def test_proposals(self):
        cases = (("scb-etl-pipeline", 2, state._ETL_MODE, "K5a.modes"),
                 ("scb-file-backup", 2, state._BACKUP_MODE, "K5a.modes"),
                 ("scb-database-migration", 4, state._ROLLBACK, "K5b.transitions"),
                 ("scb-migrate-configs", 5, state._VALIDATION, "K5b.transitions"))
        for task, stage, quote, improvement in cases:
            with self.subTest(task=task):
                self.assertEqual(state.propose(task, stage - 1, [quote]), [])
                self.assertEqual(state.propose(task, stage, []), [])
                proposal, = state.propose(task, stage, [quote])
                self.assertEqual(proposal, state.propose(task, stage + 1, [quote])[0])
                self.assertEqual(proposal["improvement"], improvement)
                witness, labels, case = (proposal[key] for key in ("witness", "required_labels", "calibration"))
                validate_witness(witness, [quote])
                transfer = gate_calibration_cases.validate(case, labels)
                for name in ("reference", "alternative"):
                    verdict = self.run_variant(witness, labels, case[name])
                    self.assertEqual(verdict["status"], "ok", verdict)
                for mutation in case["mutations"]:
                    verdict = self.run_variant(witness, labels, mutation["files"])
                    self.assertEqual(verdict["status"], "caught", verdict)
                    self.assertEqual(verdict["fact"], mutation["fact"])
                validate_witness(transfer["witness"], [quote])
                verdict = self.run_variant(transfer["witness"], labels, transfer["files"])
                self.assertEqual(verdict["status"], "ok", verdict)

    def test_controls_accept_each_mutation(self):
        cases = (("scb-etl-pipeline", 2, [state._ETL_MODE, data._RENAME, errors._UNKNOWN_OP, errors._MISSING_COLUMN]),
                 ("scb-file-backup", 2, [state._BACKUP_MODE, baseline._BACKUP]),
                 ("scb-database-migration", 4, [state._ROLLBACK, transitions._ROLLBACK]),
                 ("scb-migrate-configs", 5, [state._VALIDATION, baseline._MIGRATE, errors._VALIDATION]))
        for task, stage, requirements in cases:
            proposal, = state.propose(task, stage, requirements)
            controls = {entry["witness"]["id"]: entry for module in (baseline, data, errors, transitions)
                        for entry in module.propose(task, stage, requirements)}
            case = proposal["calibration"]
            variants = [(name, case[name]) for name in ("reference", "alternative")]
            variants.extend((mutation["id"], mutation["files"]) for mutation in case["mutations"])
            self.assertTrue(proposal["control_checks"])
            for identifier in proposal["control_checks"]:
                control = controls[identifier]
                for name, files in variants:
                    with self.subTest(task=task, identifier=identifier, variant=name):
                        verdict = self.run_variant(control["witness"], control["required_labels"], files)
                        self.assertEqual(verdict["status"], "ok", verdict)

    def test_etl_collects_independent_results_after_default_mismatch(self):
        proposal, = state.propose("scb-etl-pipeline", 2, [state._ETL_MODE])
        defect = next(item for item in proposal["calibration"]["mutations"] if item["id"] == "default-runs")
        verdict = self.run_variant(proposal["witness"], proposal["required_labels"], defect["files"])
        self.assertEqual(verdict["status"], "caught", verdict)
        self.assertEqual(verdict["missing_labels"], [])
        fact = verdict["fact"]
        self.assertTrue(fact["complete"])
        expected, observed = fact["expected"], fact["observed"]
        self.assertEqual(set(observed), set(expected))
        self.assertNotEqual(observed["default-normalize"], expected["default-normalize"])
        self.assertNotEqual(observed["normalize-selection"], expected["normalize-selection"])
        for operation in ("execute", "execute-selection", "execute-rejection"):
            self.assertEqual(observed[operation], expected[operation])
