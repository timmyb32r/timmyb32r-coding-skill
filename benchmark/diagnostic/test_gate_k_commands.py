import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_k_commands as commands
import public_witness_driver


BACKUP = """Paths relative to each source directory.
$ python3 main.py --now 2025-09-10T03:30:00Z --schedule schedule.yaml --duration 1 --mount files
"""
MIGRATE = """Replaces the value at a specific key path.
python3 main.py rules.json /path/to/configs
"""


def evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for name, source in files.items():
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source)
        verdict = public_witness_driver.run_witness(workspace, witness["code"], required_labels=required_labels)
        return [{"id": witness["id"], **verdict}]


class CommandPreparationTest(unittest.TestCase):
    def test_command_origin_uses_noncontiguous_active_public_history(self):
        prepared = commands.prepare("scb-migrate-configs", 4, ["Prior public text.", MIGRATE], stages=[1, 4])
        command, = prepared["commands"]
        self.assertEqual("current", command["origin"])
        self.assertEqual(4, command["origin_stage"])

    def test_command_origin_and_expectation_are_distinct(self):
        explicit = "$ python3 main.py rules.json /path/to/configs\n# exit 0"
        prepared = commands.prepare("scb-migrate-configs", 4, [MIGRATE, explicit], stages=[1, 4])
        command, = prepared["commands"]
        self.assertEqual("prior", command["origin"])
        self.assertEqual(1, command["origin_stage"])
        self.assertEqual(4, command["source_stage"])
        self.assertEqual(4, command["expectation_stage"])
        repeated = commands.prepare("scb-migrate-configs", 4, [MIGRATE + "\n" + explicit,
                                                              explicit], stages=[1, 4])
        command, = repeated["commands"]
        self.assertEqual(1, command["origin_stage"])
        self.assertEqual(1, command["source_stage"])
        self.assertEqual(4, command["expectation_stage"])

    def test_prepared_command_is_bound_to_exact_documented_argv(self):
        for task, spec, count in (("scb-file-backup", BACKUP, 4), ("scb-migrate-configs", MIGRATE, 5)):
            for checkpoint in range(1, count + 1):
                with self.subTest(task=task, checkpoint=checkpoint):
                    requirements = [spec] + ["Additional public requirement."] * (checkpoint - 1)
                    prepared = commands.prepare(task, checkpoint, requirements)
                    command, = prepared["commands"]
                    proposal, = prepared["proposals"]
                    self.assertEqual("prepared", command["status"])
                    self.assertEqual("K2.baseline", proposal["improvement"])
                    self.assertEqual(proposal["command_binding"], command)
                    self.assertEqual(proposal["witness"]["id"], command["witness_id"])
                    receipt = gate_calibration.screen(
                        proposal["witness"], proposal["required_labels"], requirements, {},
                        case=proposal["calibration"], evaluate=evaluate, require_transfer=True)
                    self.assertEqual("accepted", receipt["status"], receipt)

    def test_changed_command_and_expectation_are_not_silently_covered(self):
        specs = [MIGRATE, "$ python3 main.py rules.json /path/to/configs --required another.json\n# exit 0",
                 "$ python3 main.py rules.json /path/to/configs\n# exit 1",
                 "$ python3 main.py unrelated\n# exit 0"]
        prepared = commands.prepare("scb-migrate-configs", 4, specs)
        self.assertEqual([], prepared["proposals"])
        self.assertEqual(["unresolved"] * 3, [row["status"] for row in prepared["commands"]])
        self.assertTrue(all(row["reason"] for row in prepared["commands"]))
        self.assertEqual(1, prepared["commands"][0]["expect"])

    def test_unrelated_successful_command_does_not_close_gap(self):
        prepared = commands.prepare("scb-migrate-configs", 2, [MIGRATE, "$ python3 main.py unrelated\n# exit 0"])
        self.assertEqual(["prepared", "unresolved"], [row["status"] for row in prepared["commands"]])
        self.assertEqual(1, len(prepared["proposals"]))
        self.assertNotIn("witness_id", prepared["commands"][1])

    def test_execution_failure_repeats_with_stable_fixture_relative_paths(self):
        for task, spec, path_arg, suffix in (
            ("scb-file-backup", BACKUP, 4, "/schedule.yaml"),
            ("scb-migrate-configs", MIGRATE, 1, "/rules.json"),
        ):
            with self.subTest(task=task):
                proposal, = commands.propose(task, 1, [spec])
                failing = {"main.py": f"import sys\nprint('cannot read ' + sys.argv[{path_arg}] + "
                                      "' due to /other/input', file=sys.stderr)\nraise SystemExit(2)\n"}
                result = gate_calibration.compare_mutation(
                    proposal["calibration"]["reference"], failing, {}, proposal["witness"],
                    proposal["required_labels"], evaluate=evaluate)["mutation"]
                self.assertEqual("caught", result["status"], result)
                self.assertTrue(result["stable"])
                self.assertEqual(2, len(result["attempts"]))
                observed = result["fact"]["observed"]
                self.assertEqual("cannot read ${workdir}" + suffix + " due to /other/input\n",
                                 observed["stderr"])
                self.assertEqual(proposal["command_binding"]["replacement_argv"],
                                 observed["invocation"]["argv"])
