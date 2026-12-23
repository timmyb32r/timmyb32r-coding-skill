import unittest

import gate_calibration
import gate_l_state as state
from test_gate_k_commands import evaluate


class RestoreMigrationTest(unittest.TestCase):
    def test_exact_contract_and_calibration(self):
        for quote in (state._INDEX, state._CONSTRAINT, state._EXPLICIT):
            with self.subTest(quote=quote):
                self.assertEqual([], state.propose("other", 4, [quote]))
                self.assertEqual([], state.propose("scb-database-migration", 3, [quote]))
                self.assertEqual([], state.propose("scb-database-migration", 4, ["different guarantee"]))
                proposal, = state.propose("scb-database-migration", 4, [quote])
                self.assertEqual("L6.state", proposal["improvement"])
                self.assertEqual(proposal, state.propose("scb-database-migration", 5, [quote])[0])
                receipt = gate_calibration.screen(
                    proposal["witness"], proposal["required_labels"], [quote], {},
                    case=proposal["calibration"], evaluate=evaluate, require_transfer=True)
                self.assertEqual("accepted", receipt["status"], receipt)
