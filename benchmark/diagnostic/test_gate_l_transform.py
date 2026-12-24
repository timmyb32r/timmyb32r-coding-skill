import shutil
import tempfile
import unittest
from pathlib import Path

import gate_calibration_cases
import gate_l_transform as transform
from public_witness_bank import validate_witness
from public_witness_driver import run_witness


class StateTransitionTest(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def check_proposal(self, proposal, requirements):
        witness, labels, case = (proposal[key] for key in ("witness", "required_labels", "calibration"))
        validate_witness(witness, requirements)
        transfer = gate_calibration_cases.validate(case, labels)
        for variant in ("reference", "alternative"):
            with self.subTest(witness=witness["id"], variant=variant):
                verdict = self.run_variant(witness, labels, case[variant])
                self.assertEqual(verdict["status"], "ok", verdict)
        for mutation in case["mutations"]:
            with self.subTest(witness=witness["id"], variant=mutation["id"]):
                verdict = self.run_variant(witness, labels, mutation["files"])
                self.assertEqual(verdict["status"], "caught", verdict)
                self.assertEqual(verdict["fact"], mutation["fact"])
        validate_witness(transfer["witness"], requirements)
        verdict = self.run_variant(transfer["witness"], transfer["required_labels"], transfer["files"])
        self.assertEqual(verdict["status"], "ok", verdict)

    def test_python_replay_and_resume(self):
        requirements = [transform._STATEFUL, transform._BUFFER, transform._RESUME]
        proposals = transform.propose("scb-dynamic-buffer", 2, requirements)
        self.assertEqual(len(proposals), 3)
        for proposal in proposals:
            self.check_proposal(proposal, requirements)

    def test_stage_one_decimal_values(self):
        requirements = [transform._ROWWISE, transform._FRACTIONAL]
        proposals = transform.propose("scb-dynamic-buffer", 1, requirements)
        self.assertEqual(len(proposals), 2)
        for proposal in proposals:
            self.check_proposal(proposal, requirements)
        self.assertEqual([case["witness"]["id"] for case in transform.propose("scb-dynamic-buffer", 2, requirements)],
                         ["l5-decimal-replay"])
        later = transform.propose("scb-dynamic-buffer", 2, requirements + [transform._STATEFUL])
        retirement = next(case for case in later if case.get("retire"))
        self.assertEqual(retirement["check"], "l5-decimal-known-rows")

    def test_known_prefix_on_new_tail_and_retirement(self):
        requirement = [transform._NEIGHBOR]
        proposal, = transform.propose("scb-dynamic-buffer", 2, requirement)
        self.check_proposal(proposal, requirement)
        retirement, = transform.propose("scb-dynamic-buffer", 4, requirement)
        self.assertTrue(retirement["retire"])

    def test_native_stage(self):
        requirements = [transform._STATEFUL, transform._BUFFER, transform._RESUME, transform._NATIVE]
        proposals = transform.propose("scb-dynamic-buffer", 3, requirements)
        self.assertEqual(len(proposals), 5)
        self.assertEqual([case["witness"]["id"] for case in proposals[3:]],
                         ["l5-state-replay-cpp", "l5-state-replay-rust"])
        for proposal, tool in zip(proposals[3:], ("g++", "cargo")):
            with self.subTest(tool=tool):
                if shutil.which(tool):
                    self.check_proposal(proposal, requirements)

    def test_public_basis_and_origin(self):
        requirements = [transform._STATEFUL, transform._BUFFER, transform._RESUME, transform._NATIVE]
        self.assertEqual(transform.propose("scb-dynamic-buffer", 1, requirements), [])
        self.assertEqual(transform.propose("other", 3, requirements), [])
        self.assertEqual(transform.propose("scb-dynamic-buffer", 3, []), [])
        self.assertEqual([case["origin_stage"] for case in transform.propose("scb-dynamic-buffer", 4, requirements)],
                         [2, 2, 2, 3, 3])
        for case in transform.propose("scb-dynamic-buffer", 4, requirements):
            self.assertEqual(case["improvement"], "L5.transform")


if __name__ == "__main__":
    unittest.main()
