"""Pin both sides of the public repair regression set."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-I", "-B", str(ROOT / "bench/practice.py"), "--losses"]


class LossesTest(unittest.TestCase):
    def test_retry_uses_only_rejections_and_omits_rubrics(self):
        tasks = self.run_stage("blind")
        failed = sorted(tasks)[0]
        marks = {key: {"pass": key != failed, "reason": "review"} for key in tasks}
        judgments = self.replies.with_name("judgments.json")
        judgments.write_text(json.dumps(marks))
        self.replies.write_text(json.dumps({key: "solution" for key in tasks}))
        output = subprocess.check_output(
            [*COMMAND, "retry", "--file", self.replies, "--judgments", judgments]
        )
        self.assertEqual(
            json.loads(output),
            {
                failed: {
                    "input": tasks[failed],
                    "answer": "solution",
                    "feedback": "review",
                }
            },
        )

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.replies = Path(work.name) / "replies.json"

    def run_stage(self, action, replies=None, expected_status=0):
        command = [*COMMAND, action]
        if replies is not None:
            self.replies.write_text(json.dumps(replies), encoding="utf-8")
            command.extend(["--file", str(self.replies)])
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected_status, result.stderr)
        return json.loads(result.stdout)

    def test_blind_inputs_and_judge_criteria_match_the_frozen_set(self):
        tasks = self.run_stage("blind")
        self.assertEqual(len(tasks), 43)
        answers = {key: f"answer for {key}" for key in tasks}
        packet = self.run_stage("judge", answers)
        self.assertEqual(tasks.keys(), packet.keys())
        instructions = "\n".join(
            page.read_text(encoding="utf-8") for page in (ROOT / "skills").rglob("*.md")
        )
        for key, task in packet.items():
            with self.subTest(key=key):
                self.assertEqual(task.pop("answer"), answers[key])
                self.assertEqual(tasks[key], task["input"])
                self.assertNotIn(task["expect"], tasks[key])
                for field in ("input", "expect"):
                    if task[field] in instructions:
                        self.fail(f"{key}: {field} copied into skill")
        payload = json.dumps(packet, sort_keys=True, ensure_ascii=False).encode()
        self.assertEqual(
            sha256(payload).hexdigest(),
            "e08dbc68a56eb0f39d4c125a78875c7214a06f6660207ef3cdcf5b29b018c477",
        )

    def test_either_suite_or_the_extra_example_can_fail_the_run(self):
        tasks = self.run_stage("blind")
        verdicts = {key: {"pass": True, "reason": "ok"} for key in tasks}
        self.assertEqual(self.run_stage("score", verdicts)["passed"], 43)
        failed = ["004fc2dc4c", "00d1118a91", "a3e7c83b47"]
        for key in failed:
            verdicts[key] = {"pass": False, "reason": "contract changed"}
        result = self.run_stage("score", verdicts, expected_status=1)
        self.assertEqual(result["passed"], 40)
        self.assertCountEqual(result["failed"], failed)
