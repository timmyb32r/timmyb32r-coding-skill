import unittest

import gate_calibration
import gate_l_commands as commands
from test_gate_k_commands import evaluate


class AdditionalCommandPreparationTest(unittest.TestCase):
    def test_exact_concrete_commands_are_prepared_and_calibrated(self):
        cases = (
            ("scb-file-query-tool", commands._SHARDED, commands._QUERY_ARGS),
            ("scb-dynamic-buffer", commands._GENERATE, commands._GENERATE_ARGS),
            ("scb-database-migration", commands._MIGRATE, ["migrate", "migration.json", "database.db"]),
            ("scb-database-migration", commands._MIGRATE, ["migrate", "migration.json", "app.db"]),
        )
        import shlex
        for task, quote, argv in cases:
            with self.subTest(task=task, argv=argv):
                requirements = ["prior conditions", quote + "\n$ python3 main.py " + shlex.join(argv)]
                registration = commands.prepare(task, 4, requirements, stages=[1, 4])
                binding, = registration["commands"]
                proposal, = registration["proposals"]
                self.assertEqual(binding, proposal["command_binding"])
                self.assertEqual(4, proposal["origin_stage"])
                self.assertEqual(argv, binding["argv"])
                self.assertEqual("L1.commands", proposal["improvement"])
                self.assertEqual("prepared", binding["status"])
                receipt = gate_calibration.screen(
                    proposal["witness"], proposal["required_labels"], requirements, {},
                    case=proposal["calibration"], evaluate=evaluate, require_transfer=True)
                self.assertEqual("accepted", receipt["status"], receipt)

    def test_unknown_or_explicit_negative_commands_are_unresolved(self):
        quote = commands._MIGRATE
        requirements = [quote + "\n$ python3 main.py migrate migration.json database.db\n# exit 1"]
        registration = commands.prepare("scb-database-migration", 1, requirements)
        self.assertEqual([], registration["proposals"])
        self.assertEqual("unresolved", registration["commands"][0]["status"])
        registration = commands.prepare("scb-database-migration", 1,
                                        [quote + "\n$ python3 main.py migrate <file> <database>"])
        self.assertEqual([], registration["proposals"])
        self.assertEqual("unresolved", registration["commands"][0]["status"])

    def test_preceding_preparations_do_not_repeat(self):
        requirements = ["Replaces the value at a specific key path.\n$ python3 main.py rules.json /path/to/configs"]
        self.assertEqual({"commands": [], "proposals": []}, commands.prepare("scb-migrate-configs", 1, requirements))
