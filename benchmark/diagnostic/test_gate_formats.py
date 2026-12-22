import tempfile
import unittest
from pathlib import Path

import gate_calibration
import gate_formats
import public_witness_driver


REQUIREMENTS = [gate_formats._ROWS, gate_formats._COMPRESSION]


def evaluate(files, context, witnesses, *, required_labels):
    witness, = witnesses
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for path, code in files.items():
            (workspace / path).write_text(code, encoding="utf-8")
        verdict = public_witness_driver.run_witness(workspace, witness["code"], required_labels=required_labels)
        return [{"id": witness["id"], **verdict}]


class GateFormatsTest(unittest.TestCase):
    def test_scoped_introduction_and_persistent_environment(self):
        self.assertEqual("not_applicable", gate_formats.propose(2, REQUIREMENTS)[0]["status"])
        self.assertEqual("not_applicable", gate_formats.propose(3, [])[0]["status"])
        initial = gate_formats.propose(3, REQUIREMENTS)
        carried = gate_formats.propose(5, REQUIREMENTS)
        self.assertEqual(initial, carried)
        no_compression = gate_formats.propose(3, [gate_formats._ROWS])
        self.assertIn("formats-compression", {row.get("check") for row in no_compression})
        active = [row for row in initial if "witness" in row]
        self.assertEqual(7, len(active))
        self.assertTrue(all(row["origin_stage"] == 3 for row in active))
        self.assertTrue(all(row["status"] == "hypothesis" for row in initial if "witness" not in row))
        for row in gate_formats.propose(6, REQUIREMENTS + [gate_formats._ENVIRONMENT]):
            if "witness" not in row:
                continue
            verdict, = evaluate(row["calibration"]["reference"], {}, [row["witness"]],
                                required_labels=row["required_labels"])
            self.assertEqual("ok", verdict["status"], verdict)

    def test_calibration_and_transfers_between_formats(self):
        for row in gate_formats.propose(3, REQUIREMENTS):
            if "witness" not in row:
                continue
            with self.subTest(witness=row["witness"]["id"]):
                receipt = gate_calibration.screen(row["witness"], row["required_labels"], REQUIREMENTS,
                                                  {}, case=row["calibration"], evaluate=evaluate)
                self.assertEqual("accepted", receipt["status"], receipt)
                transfer = row["calibration"]["transfer"]
                verdict, = evaluate(transfer["files"], {}, [transfer["witness"]],
                                    required_labels=transfer["required_labels"])
                self.assertEqual("ok", verdict["status"], verdict)

    def test_invalid_archive_never_completes_records_comparison(self):
        row = next(proposal for proposal in gate_formats.propose(3, REQUIREMENTS)
                   if proposal.get("witness", {}).get("id") == "formats-jsonl-gz-rows")
        files = {path: code.replace("return gzip.compress(data)", "return data")
                 for path, code in row["calibration"]["reference"].items()}
        verdict, = evaluate(files, {}, [row["witness"]], required_labels=row["required_labels"])
        self.assertEqual("inconclusive", verdict["status"], verdict)
        self.assertEqual(["records"], verdict["missing_labels"])
        self.assertIn("BadGzipFile", verdict["evidence"])


if __name__ == "__main__":
    unittest.main()
