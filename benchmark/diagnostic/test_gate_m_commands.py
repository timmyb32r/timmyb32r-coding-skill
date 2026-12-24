import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gate_calibration
import gate_m_commands as commands
import gate_m_portfolio
import gate_replay
from gate_j_baseline import _case
from test_gate_k_commands import evaluate


REQUIREMENT = "Print the configured mode."
DOCUMENTED = REQUIREMENT + "\n$ python3 main.py --mode sample\n# exit 0"


def pinned_client():
    client = _case(
        "mode-command", REQUIREMENT, "Read the mode printed by the documented command.",
        'result = run_cli(*REQUEST["argv"], expected_returncode=0)\n'
        'observed = result.stdout.strip()\ncheck(observed == EXPECTED, EXPECTED, observed, label=LABEL)',
        'import sys\nmode = sys.argv[2]\nprint(mode if not DEFECT else DEFECT)\n',
        lambda transfer: ({"argv": ["--mode", "transfer" if transfer else "sample"]},
                          "transfer" if transfer else "sample"),
        lambda _request, _expected: [
            ("omit", "omit", "Discard the configured mode."),
            ("default", "default", "Print a fixed default."),
        ],
    )
    del client["origin_stage"]
    return {**client, "improvement": "M0.commands", "command_binding": {
        "argv": ["--mode", "sample"], "origin": "current", "expect": 0, "origin_stage": 1,
        "replacement_argv": ["--mode", "sample"], "expected_returncode": 0,
        "equivalence": "Invoke the documented argument list and compare the emitted mode.",
    }}


class RegisteredCommandPreparationTest(unittest.TestCase):
    def test_exact_pinned_client_uses_the_common_control_and_preserves_a_later_gap(self):
        registration = commands.prepare("fresh-example", 1, [DOCUMENTED], registered=[pinned_client()])
        binding, = registration["commands"]
        rows = commands.proposal_rows(registration, [DOCUMENTED])
        proposal, = rows
        self.assertEqual(binding, proposal["command_binding"])
        self.assertEqual("proposed", proposal["status"])
        self.assertEqual("prepared", binding["status"])

        keep = [DOCUMENTED, "Keep the preceding command."]
        retained = commands.prepare("fresh-example", 2, keep, carried=registration["proposals"])
        retained_binding, = retained["commands"]
        self.assertEqual(("prior", 1, 0), (retained_binding["origin"], retained_binding["origin_stage"],
                                          retained_binding["expect"]))
        self.assertEqual("prepared", retained_binding["status"])
        retained_rows = commands.proposal_rows(retained, keep)
        retained_proposal, = retained_rows
        self.assertEqual(proposal["fingerprint"], retained_proposal["fingerprint"])

        later = commands.prepare("fresh-example", 4, [
            DOCUMENTED, "Reject this documented mode.\n$ python3 main.py --mode sample\n# exit 2",
        ], stages=[1, 4], carried=registration["proposals"])
        bank = {"archive": {"fresh-example": {
            "1": {"extras": {"M0.commands": rows}, "seventh_commands": registration["commands"]},
            "2": {"extras": {"M0.commands": retained_rows}, "seventh_commands": retained["commands"]},
            "4": {"extras": {}, "seventh_commands": later["commands"]},
        }}}
        before = gate_m_portfolio.bank_readiness(bank)
        self.assertEqual(["1", "2", "4"], [row[1] for row in before["datasets"]["archive"]["unresolved_commands"]])
        with tempfile.TemporaryDirectory() as output, patch.object(gate_calibration.public_witness, "evaluate", evaluate):
            screened = gate_replay._screen_portfolio(
                {"M0.commands": rows}, Path(output), [DOCUMENTED], {}, proposal["calibration"]["reference"],
                {"synthetic": True},
            )
            (later_folder := Path(output) / "stage2").mkdir()
            screened_retained = gate_replay._screen_portfolio(
                {"M0.commands": retained_rows}, later_folder, keep, {}, proposal["calibration"]["reference"],
                {"synthetic": True},
            )
        accepted, = screened["M0.commands"]
        self.assertEqual("accepted", accepted["status"], accepted)
        bank["archive"]["fresh-example"]["1"]["extras"] = screened
        bank["archive"]["fresh-example"]["2"]["extras"] = screened_retained
        after = gate_m_portfolio.bank_readiness(bank)
        (_, stage, gap), = after["datasets"]["archive"]["unresolved_commands"]
        self.assertEqual(("4", 2), (stage, gap["expect"]))
        self.assertFalse(after["admissions_ready"])

    def test_pinned_clients_cannot_replace_another_command_or_duplicate_a_binding(self):
        for field, value in (("argv", ["--mode", "other"]), ("origin", "prior"),
                             ("expect", 2), ("origin_stage", 4)):
            with self.subTest(field=field):
                client = pinned_client()
                client["command_binding"][field] = value
                if field == "expect":
                    client["command_binding"]["expected_returncode"] = value
                with self.assertRaisesRegex(ValueError, "registered obligation"):
                    commands.prepare("fresh-example", 1, [DOCUMENTED], registered=[client])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            commands.prepare("fresh-example", 1, [DOCUMENTED], registered=[pinned_client(), pinned_client()])

    def test_pinned_client_must_execute_its_declared_replacement(self):
        client = pinned_client()
        different_argv = ["--mode", "unexecuted"]
        client["command_binding"]["replacement_argv"] = different_argv
        client["public_input"]["argv"] = different_argv
        preparation = commands.prepare("fresh-example", 1, [DOCUMENTED], registered=[client])
        rows = commands.proposal_rows(preparation, [DOCUMENTED])
        with tempfile.TemporaryDirectory() as output, patch.object(gate_calibration.public_witness, "evaluate", evaluate):
            screened = gate_replay._screen_portfolio(
                {"M0.commands": rows}, Path(output), [DOCUMENTED], {}, client["calibration"]["reference"],
                {"synthetic": True},
            )
        refused, = screened["M0.commands"]
        self.assertNotEqual("accepted", refused["status"])
        fact = refused["screening"]["official"]["fact"]
        self.assertEqual(["--mode", "unexecuted"], fact["expected"]["argv"])
        self.assertEqual([{"argv": ["--mode", "sample"], "returncode": 0}], fact["observed"])


class MergerCommandPreparationTest(unittest.TestCase):
    def test_exact_concrete_commands_are_prepared_and_calibrated(self):
        for quote, argv in ((commands._INFER, commands._INFER_ARGS), (commands._SCHEMA, commands._SCHEMA_ARGS),
                            (commands._GZIP, commands._GZIP_ARGS), (commands._PARTITION, commands._PARTITION_ARGS),
                            (commands._PARTITION, commands._PARTITION_GZIP_ARGS), (commands._JSON, commands._JSON_ARGS)):
            with self.subTest(argv=argv):
                requirements = ["previous", quote + "\n$ python3 main.py " + shlex.join(argv)]
                registration = commands.prepare("scb-file-merger", 4, requirements, stages=[1, 4])
                binding, = registration["commands"]
                proposal, = registration["proposals"]
                self.assertEqual(binding, proposal["command_binding"])
                self.assertEqual(argv, binding["argv"])
                self.assertEqual(4, proposal["origin_stage"])
                self.assertEqual("M0.commands", proposal["improvement"])
                self.assertEqual("prepared", binding["status"])
                receipt = gate_calibration.screen(proposal["witness"], proposal["required_labels"], requirements, {},
                                                  case=proposal["calibration"], evaluate=evaluate, require_transfer=True)
                self.assertEqual("accepted", receipt["status"], receipt)

    def test_unrelated_or_negative_commands_stay_unresolved(self):
        command = "$ python3 main.py " + shlex.join(commands._INFER_ARGS)
        for task, requirements in (("other", [commands._INFER + "\n" + command]),
                                   ("scb-file-merger", [commands._INFER + "\n" + command + "\n# exit 2"]),
                                   ("scb-file-merger", [commands._INFER + "\n" + command + " --desc"])):
            registration = commands.prepare(task, 1, requirements)
            self.assertEqual(registration["proposals"], [])
            self.assertEqual(registration["commands"][0]["status"], "unresolved")


if __name__ == "__main__":
    unittest.main()
