import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import holdout_integrity as integrity


class PrivateDirectoryTests(unittest.TestCase):
    def test_receipt_directory_must_be_private_and_owned(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            repo = root / "checkout"
            repo.mkdir()
            output = root / "receipts"
            integrity.prepare_private_directories(repo, output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o700)
            with patch.object(integrity.os, "getuid", return_value=os.getuid() + 1):
                with self.assertRaisesRegex(ValueError, "owned"):
                    integrity.prepare_private_directories(repo, output)
            output.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "private"):
                integrity.prepare_private_directories(repo, output)
            with self.assertRaisesRegex(ValueError, "outside the checkout"):
                integrity.prepare_private_directories(repo, repo / "receipts")
            self.assertFalse((repo / "receipts").exists())


class ManifestTests(unittest.TestCase):
    def test_resume_freezes_all_inputs(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            fixtures = root / "tasks.json"
            runner = root / "run.py"
            adapter = root / "model.py"
            for path in (fixtures, runner, adapter):
                path.write_text("original")
            args = dict(
                fixtures=fixtures,
                runner=runner,
                adapter=adapter,
                model="sol",
                effort="medium",
                profiles={"v2": "digest"},
                image="sha256:" + "a" * 64,
            )
            digest = integrity.freeze(root, **args)
            self.assertEqual(integrity.freeze(root, **args), digest)
            for field, value in (
                ("model", "other"),
                ("effort", "high"),
                ("profiles", {"v2": "changed"}),
                ("image", "sha256:" + "b" * 64),
            ):
                with (
                    self.subTest(field=field),
                    self.assertRaisesRegex(ValueError, "manifest mismatch"),
                ):
                    integrity.freeze(root, **{**args, field: value})
            for path in (fixtures, runner, adapter):
                path.write_text("changed")
                with (
                    self.subTest(path=path.name),
                    self.assertRaisesRegex(ValueError, "manifest mismatch"),
                ):
                    integrity.freeze(root, **args)
                path.write_text("original")

    def test_receipts_without_manifest_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "receipts").mkdir()
            (root / "receipts" / "existing.json").write_text("{}")
            path = root / "runner"
            path.write_text("code")
            with self.assertRaisesRegex(ValueError, "lack a holdout manifest"):
                integrity.freeze(
                    root,
                    fixtures=path,
                    runner=path,
                    adapter=path,
                    model="model",
                    effort="medium",
                    profiles={},
                    image="id",
                )

    def test_preflight_receipts_without_manifest_rejected(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "preflights").mkdir()
            (root / "preflights" / "existing.json").write_text("{}")
            path = root / "runner"
            path.write_text("code")
            with self.assertRaisesRegex(ValueError, "lack a holdout manifest"):
                integrity.freeze(
                    root,
                    fixtures=path,
                    runner=path,
                    adapter=path,
                    model="model",
                    effort="medium",
                    profiles={},
                    image="id",
                )

    def test_image_id_is_immutable(self):
        expected = "sha256:" + "c" * 64
        with patch.object(
            integrity.subprocess, "check_output", return_value=expected + "\n"
        ) as inspect:
            self.assertEqual(integrity.image_id("python:3.12.13"), expected)
            self.assertEqual(
                inspect.call_args.args[0][:3], ["docker", "image", "inspect"]
            )
        with patch.object(
            integrity.subprocess, "check_output", return_value="python:latest"
        ):
            with self.assertRaises(ValueError):
                integrity.image_id("python:latest")


class ReceiptTests(unittest.TestCase):
    def test_complete_result_list(self):
        rows = [{"pass": True}, {"pass": False, "error": "assert"}]
        self.assertEqual(integrity.result_list("RESULT=" + json.dumps(rows), 2), rows)
        for malformed in (
            [],
            [{"pass": True}],
            [{"pass": "true"}, {"pass": False}],
            [{"pass": 1}, {"pass": False}],
            [{"pass": True}] * 3,
        ):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                integrity.result_list("RESULT=" + json.dumps(malformed), 2)
        with self.assertRaises(ValueError):
            integrity.result_list("RESULT=[]\nRESULT=[]", 2)

    def test_stream_requires_complete_success(self):
        self.assertEqual(
            integrity.streamed_results('CHECK={"pass":true}', 2, allow_partial=True),
            [{"pass": True}],
        )
        with self.assertRaises(ValueError):
            integrity.streamed_results('CHECK={"pass":true}', 2)
        with self.assertRaises(ValueError):
            integrity.streamed_results(
                'CHECK={"pass":true}\nCHECK={"pass":true}', 1, allow_partial=True
            )

    def test_result_binds_manifest_identity_and_counts(self):
        identity = {"task": "task", "arm": "v3", "checkpoint": 1}
        grade = {"checks": [{"pass": True}], "passed": 1, "total": 1}
        judge = {
            "correctness": 25,
            "architecture": 25,
            "readability": 24,
            "tests": 24,
            "finding": "none",
        }
        record = {
            **identity,
            "grade": grade,
            "judge": judge,
            "manifest_sha256": "digest",
        }
        args = dict(identity=identity, expected=1, manifest_digest="digest")
        self.assertIs(integrity.validate_result(record, **args), record)
        for malformed in (
            {**record, "manifest_sha256": "old"},
            {**record, "checkpoint": 2},
            {**record, "grade": {**grade, "passed": 0}},
            {**record, "judge": {**judge, "tests": True}},
        ):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                integrity.validate_result(malformed, **args)

    def test_candidate_digest(self):
        candidate = {"code": "result=1", "self_tests": "", "requested_rules": []}
        self.assertNotEqual(
            integrity.candidate_digest(candidate),
            integrity.candidate_digest({**candidate, "code": "result=2"}),
        )
        with self.assertRaises(ValueError):
            integrity.candidate_digest({**candidate, "requested_rules": [7]})


if __name__ == "__main__":
    unittest.main()
