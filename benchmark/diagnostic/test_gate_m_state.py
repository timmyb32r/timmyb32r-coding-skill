import unittest

import gate_calibration
import gate_m_state as state
from test_gate_k_commands import evaluate


class MigrationRecoveryTest(unittest.TestCase):
    def test_exact_contracts_and_calibration(self):
        for stage, quote, identifier in (
            (4, state._REVERSE_COPY, "m5-reverse-copy"),
            (4, state._REVERSE_EVENTS, "m5-reverse-events"),
            (4, state._ROLLBACK_ATOMIC, "m5-rollback-atomic"),
            (2, state._DEFAULT, "m5-copy-default"),
            (2, state._FORWARD_ATOMIC, "m5-migration-atomic"),
        ):
            with self.subTest(identifier=identifier):
                self.assertEqual([], state.propose("other", stage, [quote]))
                self.assertEqual([], state.propose("scb-database-migration", stage - 1, [quote]))
                self.assertEqual([], state.propose("scb-database-migration", stage, ["Different requirement."]))
                proposal, = state.propose("scb-database-migration", stage, [quote])
                self.assertEqual("M5.state", proposal["improvement"])
                self.assertEqual(identifier, proposal["witness"]["id"])
                self.assertEqual(proposal, state.propose("scb-database-migration", stage + 1, [quote])[0])
                receipt = gate_calibration.screen(
                    proposal["witness"], proposal["required_labels"], [quote], {},
                    case=proposal["calibration"], evaluate=evaluate, require_transfer=True)
                self.assertEqual("accepted", receipt["status"], receipt)

    def test_reverse_data_and_events_are_separate_observations(self):
        data, events = state.propose("scb-database-migration", 4, [state._REVERSE_COPY, state._REVERSE_EVENTS])
        for variant, passing, failing, label in (
            ("skip-reverse", events, data, "after-rollback"),
            ("event-direction", data, events, "rollback-events"),
        ):
            with self.subTest(variant=variant):
                success, = evaluate(state._fixture(variant), {}, [passing["witness"]],
                                    required_labels=passing["required_labels"])
                failure, = evaluate(state._fixture(variant), {}, [failing["witness"]],
                                    required_labels=failing["required_labels"])
                self.assertEqual("ok", success["status"], success)
                self.assertEqual("caught", failure["status"], failure)
                self.assertEqual(label, failure["fact"]["label"])


if __name__ == "__main__":
    unittest.main()
