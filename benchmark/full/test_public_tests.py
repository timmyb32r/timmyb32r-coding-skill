"""Protocol and sandbox coverage for public tests outside the strict gate."""

import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from integrations.codex.gate import client
from . import catalog_checks as checks, public_tests


class ProjectTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.project = Path(work.name) / "project"
        self.project.mkdir()
        self.request = dict(tool="run_project_tests", arguments={})

    def test_only_the_public_project_and_the_fixed_runtime_reach_the_container(self):
        (self.project / "test_api.py").write_text("import unittest")
        (self.project.parent / "hidden.py").write_text("secret")
        tests = public_tests.ProjectTests(self.project, dict(language="python", image="pinned"))
        with patch.object(checks, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"bad value")
            response = tests(self.request)
            self.assertFalse(response["success"])
            self.assertIn("bad value", response["contentItems"][0]["text"])
            run.assert_called_once_with("pinned", {"test_api.py": b"import unittest"},
                                        ["python3", "-B", "-m", "unittest", "discover", "-v"],
                                        env={}, timeout=300)
            response = tests(dict(self.request, arguments={"command": "custom"}))
            self.assertFalse(response["success"])
            self.assertEqual(run.call_count, 1)

    def test_interrupted_public_check_retries_without_losing_the_author_session(self):
        tests = public_tests.ProjectTests(self.project, dict(language="go", entry=".", image="pinned"))
        with patch.object(checks, "run", side_effect=[checks.Blocked("Docker stopped"),
                                                      subprocess.CompletedProcess([], 0, b"PASS", b"")]) as run:
            response = tests(self.request)
            self.assertTrue(response["success"])
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args_list[0], run.call_args_list[1])
        with patch.object(checks, "run", side_effect=checks.Blocked("Docker stopped")) as run:
            self.assertFalse(tests(self.request)["success"])
            self.assertEqual(run.call_count, 2)

    def test_only_an_explicitly_configured_session_can_answer_a_dynamic_tool_call(self):
        (self.project / "public_test.go").write_text("package api")
        tests = public_tests.ProjectTests(self.project, dict(language="go", entry=".", image="pinned"))
        call = dict(method="item/tool/call", id=17, params=self.request)
        event = dict(method="turn/completed", params={})
        stream = io.BytesIO(b"".join(json.dumps(message).encode() + b"\n" for message in (call, event)))
        process = SimpleNamespace(stdin=io.BytesIO(), stdout=stream)
        connection = client.Client(process)
        with self.assertRaises(ValueError):
            connection._read()
        stream.seek(0)
        connection.tool = tests
        with patch.object(checks, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"PASS", b"")
            self.assertEqual(connection._read(), event)
            self.assertEqual(run.call_args.args[2][-1], ".")
            self.assertNotIn("-short", run.call_args.args[2])
            self.assertEqual(run.call_args.kwargs["env"]["GOPROXY"], "off")
        message = json.loads(process.stdin.getvalue())
        self.assertEqual(message["id"], 17)
        self.assertTrue(message["result"]["success"])
