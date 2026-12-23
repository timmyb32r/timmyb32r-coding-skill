import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_merger_transfer as merger
import public_witness_bank
import public_witness_driver


_BASE = [merger._STABLE, merger._SCHEMA]
_REQUIREMENTS = [*_BASE, merger._MIXED]


def evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for name, content in files.items():
            (workspace / name).write_text(content, encoding="utf-8")
        return [{"id": witness["id"], **public_witness_driver.run_witness(
            workspace, witness["code"], required_labels=required_labels)}]


def verdict(proposal, files):
    result, = evaluate(files, {}, [proposal["witness"]], required_labels=proposal["required_labels"])
    return result


class MergerTransferTest(unittest.TestCase):
    def test_requirements_gate_and_channels(self):
        self.assertEqual(merger.propose(1, ["no applicable public requirement"]), [])
        self.assertEqual(merger.propose(0, _REQUIREMENTS), [])
        stage1 = merger.propose(1, _BASE)
        self.assertEqual({entry["origin_stage"] for entry in stage1}, {1})
        self.assertEqual(len(stage1), 3)
        stage2 = merger.propose(2, _REQUIREMENTS)
        self.assertEqual(len(stage2), 4)
        self.assertEqual(merger.propose(4, _REQUIREMENTS), stage2)
        for component in ("I1.sql-order", "I3.formats"):
            entries = [item for item in stage2 if item["improvement"] == component]
            self.assertEqual({item["public_input"]["channel"] for item in entries}, {"file", "stdout"})
            self.assertTrue(all(len(item["required_labels"]) == 1 for item in entries))

    def test_output_channels_detect_independent_failures(self):
        file_probe, stdout_probe = merger.propose(1, [merger._STABLE])
        no_stdout = merger._fixture()
        no_stdout["main.py"] = no_stdout["main.py"].replace("write(sys.stdout)", "pass")
        self.assertEqual(verdict(file_probe, no_stdout)["status"], "ok")
        result = verdict(stdout_probe, no_stdout)
        self.assertEqual(result["fact"]["label"], "typed-stable-stdout")
        self.assertEqual(result["fact"]["phase"], "semantic")
        no_file = merger._fixture()
        no_file["main.py"] = no_file["main.py"].replace('with Path(args.output).open("w", encoding="utf-8", newline="") as stream:\n        write(stream)', "pass")
        self.assertEqual(verdict(stdout_probe, no_file)["status"], "ok")
        result = verdict(file_probe, no_file)
        self.assertEqual(result["fact"]["label"], "typed-stable-file")
        self.assertEqual(result["fact"]["phase"], "semantic")

    def test_format_comparison_does_not_require_sort_order(self):
        for proposal in (merger._format(mixed=False), merger._format(mixed=True)):
            with self.subTest(witness=proposal["witness"]["id"]):
                reversed_records = merger._fixture()
                reversed_records["main.py"] = reversed_records["main.py"].replace("def write(stream):", "rows.reverse()\n\ndef write(stream):")
                self.assertEqual(verdict(proposal, reversed_records)["status"], "ok")

    def test_calibration_and_transfer(self):
        for proposal in merger.propose(2, _REQUIREMENTS):
            with self.subTest(witness=proposal["witness"]["id"]):
                public_witness_bank.validate_witness(proposal["witness"], _REQUIREMENTS)
                result = gate_calibration.screen(proposal["witness"], proposal["required_labels"], _REQUIREMENTS, {},
                                                 case=proposal["calibration"], evaluate=evaluate,
                                                 require_transfer=True)
                self.assertEqual(result["status"], "accepted", result)


if __name__ == "__main__":
    unittest.main()
