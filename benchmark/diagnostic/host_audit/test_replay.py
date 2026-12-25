import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import replay


class SelectedRootsTests(unittest.TestCase):
    def test_selected_roots_require_codex(self):
        import json
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for manifest in ({}, {"client": "dsh"}):
                (root / "manifest.json").write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError, f"Codex series: {root}"):
                    replay.selected_roots([root], {})


class WitnessTests(unittest.TestCase):
    def test_pinned_witnesses(self):
        self.assertEqual(len(replay.load_witnesses()), 12)
        self.assertEqual(len(replay.load_loss_witnesses()), 4)

    def test_changed_witness_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for filename in (
                "witnesses.json",
                "witness_results.json",
                "annotations.json",
            ):
                (folder / filename).write_bytes((replay.ROOT / filename).read_bytes())
            witnesses = replay.read_json(folder / "witnesses.json")
            witnesses[0]["test"] += "\n# changed"
            (folder / "witnesses.json").write_text(json.dumps(witnesses))
            with self.assertRaisesRegex(ValueError, "provenance"):
                replay.load_witnesses(folder)

    def test_contract_catalog_preserves_all_original_hashes(self):
        witnesses = replay.load_witnesses() + replay.load_loss_witnesses()
        contracts = replay.load_contracts(witnesses)
        self.assertEqual(len(contracts), 16)
        self.assertEqual(sum(row["status"] == "ambiguous" for row in contracts.values()), 3)
        self.assertEqual(sum(row["status"] == "confirmed_semantic" for row in contracts.values()), 1)
        for witness in witnesses:
            self.assertEqual(contracts[witness["id"]]["test_sha256"], replay.digest(witness["test"]))

    def test_reject_changed_semantic_variant(self):
        witnesses = replay.load_witnesses() + replay.load_loss_witnesses()
        rows = replay.read_json(replay.ROOT / "contracts.json")
        garden = next(row for row in rows if row["id"] == "garden-plural")
        garden["semantic_witness"]["test"] += "# modified"
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "contracts.json").write_text(json.dumps(rows))
            with self.assertRaisesRegex(ValueError, "Semantic witness provenance"):
                replay.load_contracts(witnesses, folder)

    def test_ambiguous_failed_witness_is_reported_but_not_required(self):
        witnesses = replay.load_witnesses() + replay.load_loss_witnesses()
        contracts = replay.load_contracts(witnesses)
        witness = next(w for w in witnesses if w["id"] == "undirected-edge")
        with patch.object(replay, "replay_one", return_value={"status": "failed"}) as runner:
            result = replay.contract_result(witness, contracts[witness["id"]], None, {}, None, "image", None)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["contract_result"], "not_required")
        self.assertEqual(runner.call_count, 1)

    def test_semantic_pass_does_not_rewrite_original_failure(self):
        witnesses = replay.load_witnesses() + replay.load_loss_witnesses()
        contracts = replay.load_contracts(witnesses)
        witness = next(w for w in witnesses if w["id"] == "garden-plural")
        with patch.object(replay, "replay_one", side_effect=[{"status": "failed"}, {"status": "passed"}]) as runner:
            result = replay.contract_result(witness, contracts[witness["id"]], None, {}, None, "image", None)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["contract_result"], "passed")
        self.assertEqual(result["semantic_result"]["status"], "passed")
        self.assertIn("casefold", runner.call_args_list[1].args[0]["test"])
        self.assertNotEqual(witness["test"], runner.call_args_list[1].args[0]["test"])

    def test_python_outcomes(self):
        compiled = replay.COMPILED_MARKER
        passed = replay.PASSED_MARKER
        self.assertEqual(replay.python_status(125, "")[0], "infrastructure")
        self.assertEqual(replay.python_status(1, "")[0], "compile_error")
        self.assertEqual(replay.python_status(1, compiled)[0], "failed")
        self.assertEqual(replay.python_status(137, compiled)[0], "failed")
        self.assertEqual(replay.python_status(0, compiled)[0], "failed")
        self.assertEqual(replay.python_status(0, f"{compiled}\n{passed}")[0], "passed")

    def test_scope_and_mismatch(self):
        task = {
            "id": "ex-go-test",
            "group": "ex-go",
            "lang": "go",
            "slug": "test",
            "stages": 1,
            "revision": "rev",
        }
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            manifest = {
                "tasks": [task],
                "scope": "host",
                "client": "codex",
                "model": "model",
                "effort": "medium",
            }
            (root / "manifest.json").write_text(json.dumps(manifest))
            _, locations = replay.selected_roots([root], {task["id"]: task})
            self.assertEqual(locations[task["id"]], root / "tasks/ex-go-test/1")
            with self.assertRaisesRegex(ValueError, "Overlapping"):
                replay.selected_roots([root, root], {task["id"]: task})
            manifest["tasks"] = [{**task, "revision": "wrong"}]
            (root / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "metadata"):
                replay.selected_roots([root], {task["id"]: task})

    def test_missing_does_not_execute(self):
        witness = replay.load_witnesses()[0]
        with patch.object(replay, "replay_python") as runner:
            result = replay.replay_one(witness, None, {}, None, "image", None)
            runner.assert_not_called()
        self.assertEqual(result["status"], "missing")

    def test_go_requires_expected_test(self):
        class Runner:
            def _go_run(self, *args):
                return True, True, {"TestUnrelated"}, []

        self.assertEqual(
            replay.replay_go(Runner(), None, {}, "source", "test")[0], "failed"
        )


if __name__ == "__main__":
    unittest.main()
