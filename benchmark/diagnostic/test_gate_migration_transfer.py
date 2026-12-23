import unittest

import gate_calibration
import gate_migration_transfer as migration
from test_gate_sql_third import evaluate


class MigrationTransferTest(unittest.TestCase):
    def test_registration_and_calibration(self):
        self.assertEqual([], migration.propose(1, ["unrelated requirement"]))
        requirements = [migration._REQUIREMENT]
        proposal, = migration.propose(1, requirements)
        self.assertEqual([proposal], migration.propose(5, requirements))
        receipt = gate_calibration.screen(proposal["witness"], proposal["required_labels"],
                                          requirements, {}, case=proposal["calibration"],
                                          evaluate=evaluate, require_transfer=True)
        self.assertEqual("accepted", receipt["status"], receipt)


if __name__ == "__main__":
    unittest.main()
