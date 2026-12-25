"""Contract tests for the disposable Codex tester, without a model or network."""
import ipaddress
import os
import socket
import subprocess
import tomllib
import unittest
from unittest.mock import patch

from gate import isolated_tester
from gate.contracts import canonical, decode


REQUEST = {
    "assignment": "case-1", "prompt": "Preserve the default JSON output.",
    "requirements": [], "public_interface": "report export", "allowed_args": [["export"]],
    "adapter": "report", "fixture": "ids",
}
PACKET = {"assignment": "case-1", "cases": [], "gaps": [], "questions": []}


def trace(*items):
    events = [{"type": "thread.started"}, {"type": "turn.started"}]
    events.extend({"type": "item.completed", "item": item} for item in items)
    events.append({"type": "turn.completed"})
    return b"\n".join(map(canonical, events))


class TesterTests(unittest.TestCase):
    def setUp(self):
        env = {
            "TIMMY_TESTER_CODEX": "/usr/bin/true",
            "TIMMY_TESTER_BASE_URL": "http://localhost:8081/v1",
            "HOME": "/author", "CODEX_HOME": "/author/.codex", "INHERITED": "private",
        }
        settings = patch.dict(os.environ, env, clear=True)
        settings.start()
        self.addCleanup(settings.stop)
        self.message = {"type": "agent_message", "text": canonical(PACKET).decode()}

    def test_only_public_input_inside_fresh_sandbox(self):
        homes = []

        def run(args, *, cwd, env, input, **options):
            homes.append(cwd)
            self.assertEqual(args[0], "/usr/bin/sandbox-exec")
            self.assertIn(f"home={cwd}", args)
            self.assertIn("server=localhost:8081", args)
            self.assertEqual(set(env), {"HOME", "CODEX_HOME", "TMPDIR", "PATH"})
            self.assertEqual(env["HOME"], str(cwd))
            self.assertEqual(env["CODEX_HOME"], str(cwd / ".codex"))
            config = tomllib.loads((cwd / ".codex/config.toml").read_text())
            self.assertFalse(config["features"]["shell_tool"])
            self.assertEqual(config["model_providers"]["local"]["base_url"],
                             f"http://{socket.gethostbyname('localhost')}:8081/v1")
            self.assertNotIn(b"/author", input)
            self.assertEqual(decode(input.splitlines()[-1]), REQUEST)
            return subprocess.CompletedProcess(args, 0, trace({"type": "reasoning"}, self.message))

        with patch("subprocess.run", side_effect=run):
            for _ in range(2):
                self.assertEqual(isolated_tester.generate(REQUEST), PACKET)
        self.assertNotEqual(*homes)
        self.assertFalse(any(path.exists() for path in homes))

    def test_tool_call_invalidates_even_a_valid_later_packet(self):
        output = trace({"type": "tool_call", "tool": "view_image"}, self.message)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output)):
            with self.assertRaisesRegex(ValueError, "used a tool"):
                isolated_tester.generate(REQUEST)

    def test_refuses_unconfirmed_output(self):
        incomplete = trace(self.message).rsplit(b"\n", 1)[0]
        for output in (b"", incomplete, trace(self.message, self.message),
                       trace({"type": "agent_message", "text": "[]"})):
            with self.subTest(output=output), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output)):
                with self.assertRaises(ValueError):
                    isolated_tester.generate(REQUEST)

    def test_non_loopback_resolution_is_refused_before_launch(self):
        with patch("socket.gethostbyname", return_value=str(ipaddress.IPv4Address(0))), patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "loopback"):
                isolated_tester.generate(REQUEST)
            run.assert_not_called()

    def test_no_retry_without_isolation_or_local_endpoint(self):
        with patch("subprocess.run", side_effect=OSError("sandbox unavailable")) as run:
            with self.assertRaisesRegex(ValueError, "tester unavailable"):
                isolated_tester.generate(REQUEST)
            run.assert_called_once()
            for url in ("https://example.org/v1", "http://localhost:0/v1", "http://localhost:70000/v1"):
                with self.subTest(url=url):
                    os.environ["TIMMY_TESTER_BASE_URL"] = url
                    with self.assertRaisesRegex(ValueError, "configuration"):
                        isolated_tester.generate(REQUEST)
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
