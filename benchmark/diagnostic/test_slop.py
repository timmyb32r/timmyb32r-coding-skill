"""Regression checks for the local SlopCodeBench adapter."""

import hashlib
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from unittest.mock import patch
import xml.etree.ElementTree as ET

import slop


def suite_with_errors(*messages: str) -> bytes:
    report = ET.Element("testsuite")
    for number, message in enumerate(messages):
        case = ET.SubElement(report, "testcase", name=f"case-{number}")
        ET.SubElement(case, "error", message=message)
    return ET.tostring(report)


class SlopReportTest(unittest.TestCase):
    def test_candidate_service_that_exits_fails_its_checks(self) -> None:
        report = suite_with_errors('failed on setup with "RuntimeError: Server exited before readiness"')
        result = slop._read_report("trajectory_api", report, "")
        self.assertEqual((0, 1, 1), (result["passed"], result["total"], result["startup_errors"]))

    def test_collection_error_stops_grading(self) -> None:
        report = suite_with_errors("collection failure")
        with self.assertRaisesRegex(RuntimeError, "test infrastructure error"):
            slop._read_report("trajectory_api", report, "")

    def test_textdrop_startup_errors_match_the_upstream_fixture(self) -> None:
        report = suite_with_errors(
            'failed on setup with "RuntimeError: textdrop exited before readiness\nexit=0"',
            'failed on setup with "RuntimeError: textdrop did not open localhost:8080 within timeout"',
        )
        result = slop._read_report("textdrop", report, "")
        self.assertEqual((0, 2, 2), (result["passed"], result["total"], result["startup_errors"]))

    def test_unrelated_setup_failure_stops_grading(self) -> None:
        report = suite_with_errors('failed on setup with "FileNotFoundError: cargo"')
        with self.assertRaisesRegex(RuntimeError, "test infrastructure error"):
            slop._read_report("dynamic_buffer", report, "")

    def test_skipped_test_is_accounted_for_separately(self) -> None:
        report = b'<testsuite><testcase name="a"/><testcase name="b"><skipped/></testcase></testsuite>'
        result = slop._read_report("database_migration", report, "")
        self.assertEqual((1, 1, 1), (result["passed"], result["total"], result["skipped"]))


class NativePilotTest(unittest.TestCase):
    def test_native_pilot_reaches_pytest_with_bounded_timeout(self):
        def run(command, **options):
            self.assertEqual(options["timeout"], 600)
            self.assertIn("pytest", command)
            report = Path(command[command.index("--junitxml") + 1])
            report.write_bytes(b'<testsuite><testcase name="example"/></testsuite>')
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with tempfile.TemporaryDirectory() as runtime:
            with patch.object(slop, "_test_modules", return_value=["test_checkpoint_1.py"]), \
                    patch.object(slop.subprocess, "run", side_effect=run):
                result = slop._grade_native_pilot("checkpoint_1", {"main.py": "pass"}, Path(runtime))
        self.assertEqual((1, 1), (result["passed"], result["total"]))


COMMAND_METADATA = {
    "cfgpipe": {"checkpoints": {"checkpoint_1": {"order": 1}, "checkpoint_6": {"order": 6}}},
    "dynamic_buffer": {"checkpoints": {"checkpoint_1": {"order": 1}}},
    "dag_execution": {"checkpoints": {"checkpoint_1": {"order": 1}}},
}


class SlopInputTest(unittest.TestCase):
    def test_pinned_fixture_tree_rejects_unarchived_files(self) -> None:
        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            upstream = root / "upstream"
            tests = upstream / "example" / "tests"
            tests.mkdir(parents=True)
            (tests / "test_checkpoint_1.py").write_text("assert True")
            archive = root / "upstream.tgz"
            with tarfile.open(archive, "w:gz") as stream:
                stream.add(upstream, "source")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            with patch.multiple(slop, SOURCE=root, UPSTREAM=upstream, ARCHIVE_SHA256=digest):
                self.assertEqual(digest, slop.verify_source())
                (tests / "pytest.ini").write_text("[pytest]\naddopts = -k skip")
                with self.assertRaisesRegex(RuntimeError, r"Unexpected file.*pytest\.ini"):
                    slop.verify_source()

    def test_replay_submission_paths_do_not_escape_or_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(slop.InvalidSubmission):
                slop._write_files(root, {"../outside": "bad"})
            slop._write_files(root, {"file": "original"})
            with self.assertRaises(slop.InvalidSubmission):
                slop._write_files(root, {"file": "overwrite"})
            with self.assertRaises(slop.InvalidSubmission):
                slop._write_files(root, {"file/child": "bad"})
            self.assertEqual("original", (root / "file").read_text())

    def test_future_checkpoint_modules_are_not_packaged(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            payload = slop._prepare_input("code_search", "checkpoint_2", Path(folder), {"main.py": "pass"})
            with tarfile.open(payload) as archive:
                test_names = [name for name in archive.getnames() if name.startswith("tests/test_checkpoint_")]
        self.assertEqual(["tests/test_checkpoint_1.py", "tests/test_checkpoint_2.py"], test_names)

    def test_static_assets_have_separate_candidate_and_grader_paths(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            payload = slop._prepare_input("eve_industry", "checkpoint_1", Path(folder), {"main.py": "pass"})
            with tarfile.open(payload) as archive:
                candidate = archive.getmember("submission/sde/invTypes.csv.bz2")
                official = archive.getmember("tests/assets/sde_dir/invTypes.csv.bz2")
        self.assertTrue(candidate.isfile())
        self.assertTrue(official.isfile())
        self.assertEqual(candidate.size, official.size)

    def test_replacing_a_pinned_asset_is_an_invalid_submission(self) -> None:
        result = slop.grade({"name": "file_backup"}, 1, {"files/run.yaml": "overrides asset"})
        self.assertEqual("invalid_submission", result["status"])
        self.assertIn("pinned upstream asset", result["log"])

    @patch.object(slop, "_metadata", return_value=COMMAND_METADATA)
    def test_only_the_separate_uid_grader_can_signal_candidate_children(self, _metadata) -> None:
        separate_grader = slop._test_command("cfgpipe", "checkpoint_6", "cfg-test", "example")
        shared_grader = slop._test_command("dynamic_buffer", "checkpoint_1", "buf-test", "example")
        self.assertIn("--cap-add=KILL", separate_grader)
        self.assertNotIn("--cap-add=KILL", shared_grader)


    @patch.object(slop, "_metadata", return_value=COMMAND_METADATA)
    def test_dag_fixture_temp_root_is_shared_without_disabling_uid_isolation(self, _metadata):
        command = slop._test_command("dag_execution", "checkpoint_1", "dag-test", "example")
        fixture = str(Path("/tmp") / "dag-fixtures")
        self.assertIn(f"--env=TMPDIR={fixture}", command)
        self.assertIn("--user=0:0", command)
        self.assertIn("--network=none", command)
        self.assertIn('scratch / "dag-fixtures"', slop._CANDIDATE_LAUNCHER)
        self.assertIn('mkdir -m 700 -p "$TMPDIR"', slop._RUN_TESTS)
        self.assertIn('"$scratch/dag-fixtures"', slop._RUN_TESTS)
        self.assertIn('CARGO_HOME', slop._RUN_TESTS)
        self.assertNotIn(f"--env=TMPDIR={fixture}", slop._test_command("cfgpipe", "checkpoint_1", "control", "example"))


class SlopWriteFilesTest(unittest.TestCase):
    def test_native_grade_turns_invalid_submission_into_a_verdict(self):
        with patch.dict("os.environ", {"TIMMY_SCB_PILOT_NATIVE": "/usr/bin/python3"}):
            with patch("slop._grade_native_pilot",
                       side_effect=slop.InvalidSubmission("bad path")):
                result = slop.grade({"name": "code_search", "lang": "python",
                                     "group": "slop", "stages": 1,
                                     "source_revision": ""}, 1,
                                    {"main.py": "x = 1"})
        self.assertEqual("invalid_submission", result["status"])

    def test_uid_and_scratch_literals_match_in_every_embedded_script(self):
        # Every occurrence, not just the first: a stale second chown or a
        # launcher path must fail this test.
        uid = str(slop.CANDIDATE_UID)
        self.assertEqual(slop._RUN_TESTS.count(f"chown -R {uid}:{uid}"), 2)
        self.assertEqual(slop._CANDIDATE_LAUNCHER.count(f"uid = {uid}"), 1)
        self.assertEqual(slop._CANDIDATE_LAUNCHER.count(f'Path("{slop.SCRATCH}")'), 1)


    def test_candidate_uid_is_a_single_source(self):
        self.assertIn(f"--user={slop.CANDIDATE_UID}:{slop.CANDIDATE_UID}",
                      slop.sandbox_flags("c"))
        self.assertIn(f"uid = {slop.CANDIDATE_UID}", slop._CANDIDATE_LAUNCHER)
        self.assertIn(f"chown -R {slop.CANDIDATE_UID}:{slop.CANDIDATE_UID}",
                      slop._RUN_TESTS)

    def test_prepare_and_run_tests_share_the_scratch_constants(self):
        # A future SCRATCH change must keep the grading shell and the gate
        # preparation in sync; this locks the invariant cheaply.
        self.assertIn(f"scratch={slop.SCRATCH}", slop._RUN_TESTS)
        self.assertIn(f"tar --no-same-owner -xf - -C {slop.SCRATCH}", slop._RUN_TESTS)
        self.assertIn(slop.SUBMISSION_DIR, slop._RUN_TESTS)
        self.assertIn("$scratch/dag-fixtures", slop._ENV_SETUP)
        self.assertIn("$scratch/cargo-home", slop._ENV_SETUP)
        self.assertIn(f"-C {slop.SCRATCH}", slop.container_prepare())


    def test_unencodable_content_is_an_invalid_submission(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(slop.InvalidSubmission, "Unencodable"):
                slop._write_files(Path(directory) / "submission",
                                  {"bad.py": "x\ud800y"})

    def test_too_long_candidate_path_is_an_invalid_submission(self):
        import errno
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(slop.InvalidSubmission, "too long"):
                with mock.patch("pathlib.Path.open",
                                         side_effect=OSError(errno.ENAMETOOLONG, "long")):
                    slop._write_files(Path(directory) / "submission",
                                      {"a" * 300 + ".py": "x"})


if __name__ == "__main__":
    unittest.main()
