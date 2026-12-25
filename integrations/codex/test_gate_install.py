"""Exercise an installed hook and command with an isolated home and checkout."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent


class InstallationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name).resolve()
        self.home = base / "home with spaces"
        self.home.mkdir(mode=0o700)
        self.root = base / "report"
        shutil.copytree(HERE / "fixtures" / "report", self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.env = {**os.environ, "HOME": str(self.home), "CODEX_HOME": str(self.home / ".codex-test")}
        self.profile = base / "profile.json"
        self.profile.write_text(json.dumps({
            "root": str(self.root), "language": "go", "entry": ".", "image": "sha256:" + "a" * 64,
            "adapter": "report", "fixture": "ids", "allowed_args": [["export", "--id", "7"]],
            "required_tests": ["example.org/report:TestDefaultJSON", "example.org/report:TestYAML", "example.org/report:TestInvalidFormat"],
        }))
        self.command = self.home / ".local/bin/timmy-gate"
        self.hook = self.home / ".local/share/timmy-review/review_hook.py"
        self.state = self.home / ".cache/timmy-review"

    def invoke(self, *args, data=b"", check=True):
        return subprocess.run(args, cwd=self.root, env=self.env, input=data, capture_output=True, check=check)

    def install(self, python):
        self.invoke(python, "-I", "-B", HERE / "install_gate.py", "--profile", self.profile)

    def test_installed_isolated_hook_and_command(self):
        self.install(sys.executable)
        directory = Path(self.env["CODEX_HOME"])
        hooks = json.loads((directory / "hooks.json").read_bytes())["hooks"]
        for entries in hooks.values():
            for entry in entries:
                for handler in entry["hooks"]:
                    self.assertIn(sys.executable, handler["command"])
        self.assertEqual({p.stem for p in (directory / "agents").iterdir()},
                         {"timmy_reviewer", "timmy_architect", "timmy_tester"})
        tester = tomllib.loads((directory / "agents/timmy_tester.toml").read_text())
        self.assertIs(tester["features"]["shell_tool"], False)
        self.assertEqual((self.state / "profile.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.command.stat().st_mode & 0o777, 0o700)
        # A project module must never shadow the installed modules.
        (self.root / "gate.py").write_text("raise RuntimeError('wrong import')")
        event = {"session_id": "test", "turn_id": "parent", "cwd": str(self.root),
                 "hook_event_name": "UserPromptSubmit", "prompt": "Check the report."}
        output = self.invoke(sys.executable, "-I", "-B", self.hook, data=json.dumps(event).encode())
        message = json.loads(output.stdout)["hookSpecificOutput"]["additionalContext"]
        run = message.split("Quality Gate R=")[1].split(".")[0]
        self.assertEqual(len(run), 32)
        status = self.invoke(self.command, "status", "--run", run, check=False)
        self.assertEqual(json.loads(status.stdout), {"status": "BLOCKED", "next": "begin"})

    def test_installed_mcp_has_instructions_and_exclusive_write_access(self):
        profile = json.loads(self.profile.read_bytes())
        profile.update(transport="mcp", public_interface="report export --id 7")
        self.profile.write_text(json.dumps(profile))
        self.install(sys.executable)
        scripts = self.hook.parent
        self.assertEqual((scripts / "timmy_tester.toml").read_bytes(), (HERE / "timmy_tester.toml").read_bytes())
        hooks = json.loads((Path(self.env["CODEX_HOME"]) / "hooks.json").read_bytes())
        self.assertIn("mcp__timmy__gate", hooks["hooks"]["PreToolUse"][0]["matcher"])
        # The process launched by Codex may omit CODEX_HOME.
        del self.env["CODEX_HOME"]
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        server = self.invoke(sys.executable, "-I", "-B", scripts / "gate_mcp.py",
                             data=json.dumps(request).encode() + b"\n")
        self.assertEqual(json.loads(server.stdout)["result"]["tools"][0]["name"], "gate")
        direct = self.invoke(self.command, "begin", "--run", "a" * 32, data=b"{}", check=False)
        self.assertEqual(direct.returncode, 2)
        self.assertIn("MCP", json.loads(direct.stdout)["reason"])

    def test_documented_hook_update_without_a_pilot_profile(self):
        self.hook.parent.mkdir(parents=True)
        self.hook.write_text("# Old standalone hook\n")
        update = """src=$(pwd -P)
scripts="$HOME/.local/share/timmy-review"
mkdir -p "$scripts/gate"
cp "$src"/gate/*.py "$scripts/gate/"
cp "$src/review_hook.py" "$scripts/review_hook.py"
"""
        self.assertIn(update, (HERE / "README.md").read_text())
        subprocess.run(["sh", "-eu", "-c", update], cwd=HERE, env=self.env, check=True)
        self.assertFalse((self.state / "profile.json").exists())

        def event(name, **fields):
            data = dict(session_id="test", turn_id="parent", cwd=str(self.root), hook_event_name=name, **fields)
            result = self.invoke(sys.executable, "-I", "-B", self.hook, data=json.dumps(data).encode())
            return json.loads(result.stdout)

        event("UserPromptSubmit", prompt="Change a function.")
        event("PostToolUse", tool_name="apply_patch")
        self.assertEqual(event("Stop")["decision"], "block")
        for phase in ("[review]", "[final-review]"):
            for role in ("timmy_reviewer", "timmy_architect"):
                agent = phase + role
                args = dict(agent_type=role, message=phase, fork_turns="none",
                            task_name=phase.strip("[]").replace("-", "_") + "_" + role)
                self.assertEqual(event("PreToolUse", tool_name="spawn_agent", tool_input=args), {})
                child = dict(agent_id=agent, agent_type=role)
                event("SubagentStart", **child)
                event("SubagentStop", **child, last_assistant_message="PASS")
            if phase == "[review]":
                self.assertEqual(event("Stop")["decision"], "block")
        self.assertEqual(event("Stop"), {})

    def test_refuses_to_replace_settings(self):
        hooks = Path(self.env["CODEX_HOME"]) / "hooks.json"
        hooks.parent.mkdir()
        hooks.write_text("{}")
        result = self.invoke(sys.executable, "-I", "-B", HERE / "install_gate.py", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(hooks.read_text(), "{}")
        self.assertFalse(self.hook.exists())
        self.assertFalse(self.command.exists())

    def install_for_doctor(self, server_reply):
        try:
            import yaml
        except ImportError:
            self.skipTest("requires PyYAML")
        # Use the installed package in a disposable interpreter, without installing from a network.
        environment = self.home / "venv"
        venv.create(environment, symlinks=True, with_pip=False)
        python = environment / "bin/python"
        site = self.invoke(python, "-I", "-B", "-c",
                           "import sysconfig; print(sysconfig.get_path('purelib'))").stdout
        shutil.copytree(Path(yaml.__file__).parent, Path(site.decode().strip()) / "yaml",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.install(python)
        docker = self.command.with_name("docker")
        docker.write_text(
            "#!/bin/sh\n"
            'test "$#" = 3 && test "$1" = version && test "$2" = --format || exit 1\n'
            'test "$3" = "{{.Server.Version}}" || exit 1\n'
            f"{server_reply}\n"
        )
        docker.chmod(0o700)
        self.env["PATH"] = f"{docker.parent}{os.pathsep}{self.env['PATH']}"
        return yaml.__version__

    def test_doctor_blocks_without_a_reachable_docker_server(self):
        self.install_for_doctor("exit 1")
        result = self.invoke(self.command, "doctor", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"status": "BLOCKED", "reason": "Docker server unavailable"})

    def test_doctor_from_clean_profile(self):
        version = self.install_for_doctor("echo 28.0.0")
        result = json.loads(self.invoke(self.command, "doctor").stdout)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["yaml"], version)
        self.assertEqual(result["docker"], str(self.command.with_name("docker")))
        self.assertIn("events", result["unverified"])


if __name__ == "__main__":
    unittest.main()
