import socket
import tempfile
import unittest
from pathlib import Path

import gate_state
import public_witness_driver


# Small public contract excerpts, with no benchmark files or implementations.
REQUIREMENTS = [
    gate_state._CANDIDATES, gate_state._LIMIT, gate_state._SKIP,
    gate_state._FAILURE, gate_state._BAD_LIMIT, gate_state._PARTIAL,
]


def execute(files, witness, labels):
    with tempfile.TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        for path, code in files.items():
            (workspace / path).write_text(code)
        return public_witness_driver.run_witness(workspace, witness["code"], required_labels=labels)


class StateChecksTest(unittest.TestCase):
    def test_scopes_and_ambiguous_names(self):
        self.assertIsInstance(gate_state.propose(2, REQUIREMENTS), str)
        self.assertIsInstance(gate_state.propose(3, [gate_state._CANDIDATES]), str)
        proposals = gate_state.propose(3, REQUIREMENTS)
        ready = [record["witness"]["id"] for record in proposals if "witness" in record]
        self.assertEqual(ready, ["state-media-limit", "state-media-skip-metadata", "state-media-recovery",
                                 "state-invalid-limit", "state-interrupted-download"])
        hypotheses = [record for record in proposals if record.get("status") == "hypothesis"]
        self.assertEqual([record["check"] for record in hypotheses], ["state-stale-partial-name"])
        later = gate_state.propose(5, [*REQUIREMENTS, gate_state._DETAIL])
        self.assertEqual(later[-1]["status"], "hypothesis")
        self.assertTrue(all(any(record["witness"]["requirement"] in spec for spec in REQUIREMENTS)
                            for record in proposals if "witness" in record))

    def test_independent_mutation_facts(self):
        with socket.socket() as sock:
            try:
                sock.bind(("localhost", 0))
            except PermissionError:
                self.skipTest("Loopback sockets unavailable; run live fixtures in loopback-enabled environment")
        for proposal in gate_state.propose(5, [*REQUIREMENTS, gate_state._DETAIL]):
            if "witness" not in proposal:
                continue
            witness = proposal["witness"]
            labels = proposal["required_labels"]
            case = proposal["calibration"]
            for variant in ("reference", "alternative"):
                with self.subTest(witness=witness["id"], variant=variant):
                    result = execute(case[variant], witness, labels)
                    self.assertEqual(result["status"], "ok", result)
            transfer = case["transfer"]
            with self.subTest(witness=witness["id"], variant="transfer"):
                self.assertNotEqual(transfer["witness"]["code"], witness["code"])
                result = execute(transfer["files"], transfer["witness"], transfer["required_labels"])
                self.assertEqual(result["status"], "ok", result)
            for mutation in case["mutations"]:
                with self.subTest(witness=witness["id"], mutation=mutation["id"]):
                    observed = execute(mutation["files"], witness, labels)
                    self.assertEqual(observed["status"], "caught", observed)
                    self.assertEqual(observed["fact"], mutation["fact"])


    def test_transfer_document_cache_with_unfinished_record(self):
        witness = {"code": '''
from pathlib import Path
cache = Path("cache")
cache.mkdir()
(cache / "red.txt").write_text("red source")
(cache / "blue.part").write_text("unfinished")
run_cli("refresh", "cache", expected_returncode=0)
expected = ["blue"]
observed = Path("requests").read_text().splitlines()
check(expected == observed, expected, observed, label="requests")
expected = "blue source"
observed = (cache / "blue.txt").read_text()
check(expected == observed, expected, observed, label="bytes")
'''}
        # The public cache operation chooses one missing document. The already
        # complete red file contains exactly the same bytes as its source.
        program = '''
import sys
from pathlib import Path
cache = Path(sys.argv[2])
for name in ("red", "blue"):
    if READY:
        continue
    with Path("requests").open("a") as log:
        log.write(name + "\\n")
    (cache / (name + ".txt")).write_text(name + " source")
    break
Path("requests").touch(exist_ok=True)
'''
        for predicate, expected in (
            ('(cache / (name + ".txt")).exists()', "ok"),
            ('False', "caught"),
            ('any(cache.glob(name + ".*"))', "caught"),
        ):
            with self.subTest(predicate=predicate):
                result = execute({"main.py": program.replace("READY", predicate)}, witness, ["requests", "bytes"])
                self.assertEqual(result["status"], expected, result)
                if expected == "caught":
                    self.assertEqual(result["fact"]["label"], "requests")


if __name__ == "__main__":
    unittest.main()
