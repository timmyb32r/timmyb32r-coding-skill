"""Offline checks for the Host preflight audit and its independent witnesses."""

import io
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

from host_analysis import replay


class ForwardingContext:
    def __init__(self, dependency):
        self.dependency = dependency

    def __enter__(self):
        return self

    def __exit__(self, error_type, error, traceback):
        return self.dependency.__exit__(error_type, error, traceback)


class ClosingContext(ForwardingContext):
    def __exit__(self, error_type, error, traceback):
        self.dependency.close()


class MeteredBuffer(io.BufferedRandom):
    """Independent minimal reference for the buffer witness."""

    def __init__(self, raw):
        super().__init__(raw)
        self.read_bytes = self.read_ops = self.write_bytes = self.write_ops = 0

    def read(self, size=-1):
        data = super().read(size)
        self.read_bytes += len(data)
        self.read_ops += 1
        return data

    def write(self, data):
        count = super().write(data)
        self.write_bytes += count
        self.write_ops += 1
        return count


class HostAnalysisTests(unittest.TestCase):
    def test_witness_receipts(self):
        self.assertEqual(len(replay.load_witnesses()), 2)
        rows = replay.replay.read_json(replay.ROOT / "witness_results.json")
        outcomes = {(r["id"], r["arm"]): r["status"] for r in rows}
        self.assertEqual(outcomes[("socket-exit-suppression", "details")], "failed")
        self.assertTrue(
            all(
                outcomes[("real-buffered-file", arm)] == "passed" for arm in replay.ARMS
            )
        )

    def test_tampered_witness_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            temp = Path(name)
            for filename in ("witnesses.json", "witness_results.json"):
                (temp / filename).write_bytes((replay.ROOT / filename).read_bytes())
            data = replay.replay.read_json(temp / "witnesses.json")
            data[0]["test"] += "\n# changed"
            (temp / "witnesses.json").write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "provenance"):
                replay.load_witnesses(temp)

    def test_exit_witness_distinguishes_forwarded_exit_from_close(self):
        witness = next(
            w for w in replay.load_witnesses() if w["id"] == "socket-exit-suppression"
        )
        module = ModuleType("paasio")
        with patch.dict(sys.modules, {"paasio": module}):
            module.MeteredSocket = ForwardingContext
            exec(witness["test"], {})
            module.MeteredSocket = ClosingContext
            with self.assertRaises(AttributeError):
                exec(witness["test"], {})

    def test_real_buffer_witness_on_independent_model(self):
        witness = next(
            w for w in replay.load_witnesses() if w["id"] == "real-buffered-file"
        )
        module = ModuleType("paasio")
        module.MeteredFile = MeteredBuffer
        with patch.dict(sys.modules, {"paasio": module}):
            exec(witness["test"], {})

    def test_loss_annotations_are_strict_lower_scores(self):
        rows = replay.replay.read_json(replay.ROOT / "loss_annotations.json")
        self.assertEqual(len(rows), 4)
        for row in rows:
            with self.subTest(task=row["task"], arm=row["arm"]):
                direct = row["evidence"]["direct"]
                other = row["evidence"][row["arm"]]
                self.assertEqual(direct["total"], other["total"])
                self.assertLess(other["passed"], direct["passed"])


if __name__ == "__main__":
    unittest.main()
