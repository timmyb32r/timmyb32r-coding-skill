"""Contract tests for the disposable Codex tester, without a model or network."""
import ipaddress
import os
import socket
import subprocess
import tomllib
import unittest
import tempfile
from pathlib import Path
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
        author = tempfile.TemporaryDirectory()
        self.addCleanup(author.cleanup)
        env = {
            "TIMMY_TESTER_CODEX": "/usr/bin/true",
            "TIMMY_TESTER_BASE_URL": "http://localhost:8081/v1",
            "HOME": author.name, "CODEX_HOME": author.name, "INHERITED": "private",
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
            self.assertNotIn(os.environ["HOME"].encode(), input)
            self.assertEqual(decode(input.splitlines()[-1]), REQUEST)
            return subprocess.CompletedProcess(args, 0, trace({"type": "reasoning"}, self.message))

        with patch("subprocess.run", side_effect=run):
            for _ in range(2):
                self.assertEqual(isolated_tester.generate(REQUEST), PACKET)
        self.assertNotEqual(*homes)
        self.assertFalse(any(path.exists() for path in homes))

    def test_native_provider_uses_only_the_separate_authenticated_profile(self):
        with tempfile.TemporaryDirectory() as account:
            os.environ.pop("TIMMY_TESTER_BASE_URL")
            os.environ["TIMMY_TESTER_CODEX_HOME"] = account
            os.environ["CODEX_CA_CERTIFICATE"] = str(Path(account) / "public.pem")
            Path(os.environ["CODEX_CA_CERTIFICATE"]).write_text("public certificate fixture")

            def run(args, *, cwd, env, input, **options):
                self.assertEqual(env["CODEX_HOME"], str(Path(account).resolve()))
                self.assertEqual(env["HOME"], str(cwd))
                self.assertNotIn("INHERITED", env)
                self.assertNotIn("model_provider", " ".join(args))
                self.assertIn("--ignore-user-config", args)
                self.assertIn("features.shell_tool=false", args)
                self.assertIn("code_mode_host", args)
                self.assertIn("gpt-6.2-sol", args)
                self.assertEqual(decode(input.splitlines()[-1]), REQUEST)
                return subprocess.CompletedProcess(args, 0, trace(self.message))

            with patch("subprocess.run", side_effect=run):
                self.assertEqual(isolated_tester.generate(REQUEST), PACKET)

    def test_native_login_must_be_separate_and_private(self):
        with tempfile.TemporaryDirectory() as account, patch("subprocess.run") as run:
            os.environ.pop("TIMMY_TESTER_BASE_URL")
            os.environ["TIMMY_TESTER_CODEX_HOME"] = account
            os.environ["CODEX_HOME"] = account
            with self.assertRaisesRegex(ValueError, "separate"):
                isolated_tester.generate(REQUEST)
            os.environ["CODEX_HOME"] = os.environ["HOME"]
            Path(account).chmod(0o755)
            with self.assertRaisesRegex(ValueError, "private"):
                isolated_tester.generate(REQUEST)
            run.assert_not_called()

    def test_native_account_rejects_overlapping_directories(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run:
            account = Path(tmp).resolve()
            project = account / "project"
            author = account / "author"
            for directory in (project, author):
                directory.mkdir(mode=0o700)
            os.environ.pop("TIMMY_TESTER_BASE_URL")
            os.environ["CODEX_CA_CERTIFICATE"] = str(account / "public.pem")
            Path(os.environ["CODEX_CA_CERTIFICATE"]).write_text("public certificate fixture")
            for login, cwd, profile in (
                (account, project, os.environ["HOME"]),
                (project, account, os.environ["HOME"]),
                (account, Path.cwd(), author),
                (author, Path.cwd(), account),
            ):
                with self.subTest(login=login, project=cwd, profile=profile):
                    os.environ["TIMMY_TESTER_CODEX_HOME"] = str(login)
                    os.environ["CODEX_HOME"] = str(profile)
                    with patch("pathlib.Path.cwd", return_value=Path(cwd)):
                        with self.assertRaisesRegex(ValueError, "separate"):
                            isolated_tester.generate(REQUEST)
            run.assert_not_called()

    def test_native_rejects_case_aliases_and_missing_author_profile(self):
        with tempfile.TemporaryDirectory() as tmp, patch("subprocess.run") as run:
            account = Path(tmp).resolve() / "Tester"
            account.mkdir(mode=0o700)
            os.environ.pop("TIMMY_TESTER_BASE_URL")
            os.environ["TIMMY_TESTER_CODEX_HOME"] = str(account)
            os.environ["CODEX_CA_CERTIFICATE"] = str(account / "public.pem")
            Path(os.environ["CODEX_CA_CERTIFICATE"]).write_text("public certificate fixture")
            for profile in (None, "relative"):
                if profile is None:
                    os.environ.pop("CODEX_HOME")
                else:
                    os.environ["CODEX_HOME"] = profile
                with self.assertRaisesRegex(ValueError, "CODEX_HOME"):
                    isolated_tester.generate(REQUEST)
            alias = account.with_name("tester")
            if alias.exists():
                os.environ["CODEX_HOME"] = str(alias)
                with self.assertRaisesRegex(ValueError, "separate"):
                    isolated_tester.generate(REQUEST)
            run.assert_not_called()

    def test_native_preamble_only_accepts_the_disabled_host_warning(self):
        warning = {"type": "item.completed", "item": {"type": "error", "message": (
            "Code Mode is unavailable because code-mode host is disabled. Code mode will fail closed; "
            "enable `features.code_mode_host` and install `codex-code-mode-host`."
        )}}
        events = trace(self.message).splitlines()
        events.insert(1, canonical(warning))
        self.assertEqual(isolated_tester._packet(b"\n".join(events)), PACKET)
        warning["item"]["message"] = "TLS error"
        events[1] = canonical(warning)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            isolated_tester._packet(b"\n".join(events))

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
