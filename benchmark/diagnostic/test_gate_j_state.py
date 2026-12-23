import json
from pathlib import Path
import tempfile
import unittest

import gate_calibration
import gate_j_state as state
import public_witness_driver


_VAULT = [state._VAULT_CHANGE, state._VAULT_REPEAT, state._VAULT_REMOVAL,
          state._VAULT_RESTORE, state._VAULT_NULL, state._VAULT_SKIP]
_BACKUP = [state._BACKUP]
_FORMAT = [state._FORMAT_REMOTE, state._FORMAT_EXT, state._FORMAT_CANDIDATE, state._FORMAT_OVERRIDE]


def evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for name, contents in files.items():
            (workspace / name).write_text(contents, encoding="utf-8")
        return [{"id": witness["id"], **public_witness_driver.run_witness(
            workspace, witness["code"], required_labels=required_labels)}]


class StateGateTest(unittest.TestCase):
    def test_requirements_and_stage(self):
        self.assertEqual(state.propose("other", 3, _VAULT + _BACKUP), [])
        self.assertEqual(state.propose("scb-mvvault", 1, [state._VAULT_CHANGE]), [])
        self.assertEqual(state.propose("scb-mvvault", 0, _VAULT), [])
        self.assertEqual(state.propose("scb-mvvault", 3, _VAULT[:-1]), [])
        self.assertEqual(state.propose("scb-file-backup", 2, _BACKUP), [])
        self.assertEqual(state.propose("scb-file-backup", 3, []), [])
        for stage in (1, 2, 3, 5):
            proposal, = state.propose("scb-mvvault", stage, _VAULT)
            self.assertEqual(proposal["public_input"]["OPTIONS"], ["--skip-download"] if stage >= 3 else [])
            self.assertEqual(proposal["origin_stage"], 1)

    def test_calibration(self):
        for task_id, checkpoint, requirements in (("scb-mvvault", 3, _VAULT + _FORMAT), ("scb-file-backup", 3, _BACKUP)):
            proposals = state.propose(task_id, checkpoint, requirements)
            self.assertEqual(len(proposals), 2 if task_id == "scb-mvvault" else 1)
            for proposal in proposals:
                with self.subTest(task=task_id, witness=proposal["witness"]["id"]):
                    json.dumps(proposal)
                    result = gate_calibration.screen(proposal["witness"], proposal["required_labels"], requirements, {},
                                                     case=proposal["calibration"], evaluate=evaluate,
                                                     require_transfer=True)
                    self.assertEqual(result["status"], "accepted", result)


if __name__ == "__main__":
    unittest.main()
