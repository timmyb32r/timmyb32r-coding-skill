import shutil
import tempfile
import unittest
from pathlib import Path

import gate_transform
import model_based as mb
from public_witness_driver import run_witness


class TransformTests(unittest.TestCase):
    def run_variant(self, witness, labels, files):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            for name, source in files.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source)
            return run_witness(workspace, witness["code"], required_labels=labels)

    def verify_scenario(self, proposal):
        witness, labels, case = (proposal[key] for key in ("witness", "required_labels", "calibration"))
        for variant in ("reference", "alternative"):
            verdict = self.run_variant(witness, labels, case[variant])
            self.assertEqual(verdict["status"], "ok", verdict)
        for mutation in case["mutations"]:
            verdict = self.run_variant(witness, labels, mutation["files"])
            self.assertEqual(verdict["status"], "caught", verdict)
            self.assertEqual(verdict["fact"], mutation["fact"])
        transfer = case["transfer"]
        verdict = self.run_variant(transfer["witness"], labels, transfer["files"])
        self.assertEqual(verdict["status"], "ok", verdict)

    def test_python_replay_buffer_and_continuation_independently(self):
        requirements = [gate_transform._DETERMINISM, gate_transform._REPLAY, gate_transform._BUFFER, gate_transform._RESUME]
        proposals = gate_transform.propose(4, requirements)
        for proposal in proposals:
            if "calibration" in proposal and proposal["public_input"]["language"] == "python":
                with self.subTest(witness=proposal["witness"]["id"]):
                    self.verify_scenario(proposal)

    def test_native_replay_consumers(self):
        proposals = gate_transform.propose(3, [gate_transform._REPLAY])
        for proposal in proposals:
            language = proposal.get("public_input", {}).get("language")
            tool = {"cpp": "g++", "rust": "cargo", "javascript": "node"}.get(language)
            if tool and shutil.which(tool):
                with self.subTest(language=language):
                    self.verify_scenario(proposal)

    def test_proposal_independence_and_hypotheses(self):
        requirements = [gate_transform._DETERMINISM, gate_transform._REPLAY, gate_transform._BUFFER, gate_transform._RESUME,
                        *(domain.requirement for domain in mb.domains())]
        first = gate_transform.propose(1, requirements)
        last = gate_transform.propose(4, requirements)
        self.assertEqual(first, gate_transform.propose(1, requirements))
        self.assertEqual(first[0], last[0])
        ids = [row["witness"]["id"] for row in last]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual({row["public_input"]["language"] for row in last if "calibration" in row},
                         {"python", "javascript", "cpp", "rust"})
        for row in last:
            self.assertEqual(len(row["required_labels"]), 1)
            if row.get("status") == "hypothesis":
                self.assertNotIn("calibration", row)
            else:
                self.assertNotEqual(row["witness"], row["calibration"]["transfer"]["witness"])


if __name__ == "__main__":
    unittest.main()
