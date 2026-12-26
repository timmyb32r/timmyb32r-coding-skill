"""Real Go and Docker, synthetic Codex events. Set TIMMY_GATE_GO_IMAGE to run."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from gate import runner, snapshot
from gate.contracts import canonical
from gate.store import Conflict
from gate.session import FINAL, INITIAL
from gate.messages import TASK_PREFIX
from review_hook import handle_event
from timmy_gate import execute

IMAGE = os.environ.get("TIMMY_GATE_GO_IMAGE")
FIXTURE = Path(__file__).with_name("fixtures") / "report"
ROLES = ("timmy_reviewer", "timmy_architect")
REQUIREMENTS = [
    dict(id="C1", source="request#1", kind="keep", when="format omitted",
         expect="JSON with the requested numeric id", regression="example.org/report:TestDefaultJSON"),
    dict(id="C2", source="request#2", kind="add", when="format yaml",
         expect="block mapping with the requested numeric id", regression="example.org/report:TestYAML"),
    dict(id="C3", source="request#3", kind="keep", when="format csv",
         expect="exit 2 and empty stdout", regression="example.org/report:TestInvalidFormat"),
]
CASES = [
    dict(case="default-9", source="request#1", args=["export", "--id", "9"],
         expect={"exit": 0, "stdout": {"op": "json", "value": {"id": 9}}},
         reason="The default must also work outside the project test for id 7."),
    dict(case="yaml-7", source="request#2", args=["export", "--id", "7", "--format", "yaml"],
         expect={"exit": 0, "stdout": {"op": "yaml", "value": {"id": 7}}},
         reason="Check the block form and the numeric type."),
    dict(case="invalid", source="request#3", args=["export", "--id", "9", "--format", "csv"],
         expect={"exit": 2, "stdout": {"op": "empty"}},
         reason="Reject unsupported output before writing a header."),
]


@unittest.skipUnless(IMAGE, "requires TIMMY_GATE_GO_IMAGE")
class EndToEnd(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.directory = Path(workspace.name).resolve() / "private"
        self.directory.mkdir(mode=0o700)
        self.root = self.directory.parent / "report"
        shutil.copytree(FIXTURE, self.root)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.source = self.root / "main.go"
        self.correct = self.source.read_text()
        # The starting project only exports JSON.
        self.source.write_text(re.sub(r'\tcase "yaml":\n.*\n', "", self.correct))
        self.assertNotIn('case "yaml"', self.source.read_text())
        self.tests = self.root / "main_test.go"
        original = self.tests.read_text()
        self.yaml_test = original.split("func TestDefaultJSON")[0] + re.search(
            r"func TestYAML\(.*?\n}\n", original, flags=re.S)[0]
        self.tests.write_text(re.sub(r"func TestYAML\(.*?\n}\n\n", "", original, flags=re.S))
        self.assertNotIn("func TestYAML", self.tests.read_text())
        self.profile = dict(
            root=str(self.root), entry=".", language="go", image=IMAGE,
            adapter="report", fixture="ids", allowed_args=[c["args"] for c in CASES],
            required_tests=[c["regression"] for c in REQUIREMENTS],
        )
        path = self.directory / "profile.json"
        path.write_bytes(canonical([self.profile]))
        path.chmod(0o600)
        self.sequence = 0

    def send(self, name, **fields):
        event = dict(session_id="test", turn_id="parent", cwd=str(self.root), hook_event_name=name)
        event.update(fields)
        return handle_event(event, self.directory)

    def cli(self, action, **data):
        return execute(self.directory, self.root, action, self.run_id, data)

    def start_write(self, tool):
        self.sequence += 1
        call = dict(tool_name=tool, tool_use_id=f"write-{self.sequence}")
        self.assertEqual(self.send("PreToolUse", **call), {})
        return call

    def spawn(self, role, name, message):
        args = dict(agent_type=role, task_name=name, message=message, fork_turns="none")
        return self.send("PreToolUse", tool_name="spawn_agent", tool_input=args, tool_use_id="spawn-" + name)

    def freeze(self):
        prompt = self.send("UserPromptSubmit", prompt="Add YAML and preserve JSON and errors.")
        context = prompt["hookSpecificOutput"]["additionalContext"]
        self.run_id = re.search(r"Quality Gate R=(\w+)", context)[1]
        requirements = [dict(c, stage="now", proof="process") for c in REQUIREMENTS]
        call = self.start_write("Bash")
        ticket = self.cli("begin", requirements=requirements)["ticket"]
        self.send("PostToolUse", **call, tool_response={"exit_code": 0})
        packet = dict(assignment=ticket, gaps=[], questions=[],
                      cases=[dict(c, adapter="report", fixture="ids") for c in CASES])
        self.assertEqual(self.spawn("timmy_tester", "tester_" + ticket, ticket), {})
        tester = dict(agent_type="timmy_tester", agent_id="tester")
        self.send("SubagentStart", **tester)
        self.send("SubagentStop", **tester, last_assistant_message=canonical(packet).decode())
        call = self.start_write("Bash")
        self.assertEqual(self.cli("freeze", packet=packet, requirements=requirements)["status"], "PASS")
        self.regressions = packet["cases"]
        self.send("PostToolUse", **call, tool_response={"exit_code": 0})

    def check(self, source):
        write = self.start_write("apply_patch")
        self.source.write_text(source)
        (self.root / "timmy_regressions.json").write_bytes(canonical(self.regressions))
        (self.root / "yaml_test.go").write_text(self.yaml_test)
        self.send("PostToolUse", **write)
        call = self.start_write("Bash")
        result = self.cli("check")
        self.send("PostToolUse", **call, tool_response={"exit_code": int(result["status"] != "PASS")})
        return result

    def review_pair(self, phase):
        pair = []
        for role in ROLES:
            name = TASK_PREFIX[phase] + role
            self.assertEqual(self.spawn(role, name, phase + "\nCheck the candidate."), {})
            agent = dict(agent_type=role, agent_id=name)
            self.send("SubagentStart", **agent)
            self.send("PostToolUse", tool_name="spawn_agent", tool_use_id="spawn-" + name,
                      tool_input={"agent_type": role}, tool_response={"agent_id": name})
            pair.append(agent)
        for agent in pair:
            self.send("SubagentStop", **agent, last_assistant_message="PASS")

    def test_default_regression_repair_and_stale_approval(self):
        self.freeze()
        broken = self.correct.replace("switch *format {", """
	if *id == 9 && flags.NFlag() == 1 {
		*format = "yaml"
	}
	switch *format {""")
        failed = self.check(broken)
        self.assertEqual(failed["status"], "FAIL", failed)
        observations = {item["id"]: item for item in failed["results"]}
        self.assertEqual({name: item["status"] for name, item in observations.items()},
                         {"build": "PASS", "tests": "PASS", "default-9": "FAIL",
                          "yaml-7": "PASS", "invalid": "PASS"})
        observed = observations["default-9"]["evidence"]["observed"]
        self.assertEqual(observed["exit"], 0)
        self.assertEqual(observed["stdout_sha256"], sha256(b"id: 9\n").hexdigest())
        refused = self.spawn(ROLES[0], "review_early", INITIAL)
        self.assertEqual(refused["hookSpecificOutput"]["permissionDecision"], "deny")

        fixed = self.check(self.correct)
        self.assertEqual(fixed["status"], "PASS", fixed)
        self.assertNotEqual(fixed["key"], failed["key"])
        self.assertGreater(fixed["attempt"], failed["attempt"])
        self.review_pair(INITIAL)
        self.assertEqual(self.send("Stop")["decision"], "block")
        self.review_pair(FINAL)
        self.assertEqual(self.send("Stop"), {})

        # Simulate an external replacement without any write event.
        self.source.write_text(broken)
        with self.assertRaises(Conflict):
            self.cli("status")
        self.assertEqual(self.send("Stop")["decision"], "block")

        # A later session has only the repository tests and the approved profile.
        self.send("SessionEnd")
        self.send("UserPromptSubmit", session_id="next", prompt="Check the CLI regression.")
        self.source.write_text(self.correct.replace("default:\n", 'default:\n\t\tfmt.Fprint(out, "header")\n'))
        tree = self.directory / "next"
        snapshot.capture(self.root, tree)
        from timmy_gate import permanent_cases
        saved = permanent_cases(tree, tree, [], self.profile)
        results = runner.run(tree, self.profile, saved)
        self.assertEqual(results[-1]["status"], "FAIL")
        results = results[:2]
        self.assertEqual([(item["id"], item["status"]) for item in results],
                         [("build", "PASS"), ("tests", "FAIL")], results)


if __name__ == "__main__":
    unittest.main()
