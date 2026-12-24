import unittest

import gate_calibration
import gate_m_modes as modes
from test_gate_k_commands import evaluate


class EtlModeTransferTest(unittest.TestCase):
    def test_exact_contracts_and_calibration(self):
        for quote, identifier in ((modes._RENAME_ORDER, "m7-etl-rename-order"),
                                  (modes._BAD_RENAME, "m7-etl-rename-error")):
            with self.subTest(identifier=identifier):
                self.assertEqual([], modes.propose("other", 2, [quote]))
                self.assertEqual([], modes.propose("scb-etl-pipeline", 1, [quote]))
                self.assertEqual([], modes.propose("scb-etl-pipeline", 2, ["Other requirement."]))
                proposal, = modes.propose("scb-etl-pipeline", 2, [quote])
                self.assertEqual("M7.transfer", proposal["improvement"])
                self.assertEqual(identifier, proposal["witness"]["id"])
                self.assertEqual(proposal, modes.propose("scb-etl-pipeline", 5, [quote])[0])
                receipt = gate_calibration.screen(
                    proposal["witness"], proposal["required_labels"], [quote], {},
                    case=proposal["calibration"], evaluate=evaluate, require_transfer=True)
                self.assertEqual("accepted", receipt["status"], receipt)


if __name__ == "__main__":
    unittest.main()
