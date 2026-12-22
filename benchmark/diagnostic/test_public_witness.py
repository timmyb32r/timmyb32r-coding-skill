import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import public_witness
import public_witness_driver as driver


class WitnessDriverTest(unittest.TestCase):
    def run_script(self, candidate, script, timeout=5):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "main.py").write_text(candidate, encoding="utf-8")
            return driver.run_witness(workspace, script, timeout=timeout)

    def test_zero_exit_with_wrong_output_is_caught(self):
        verdict = self.run_script("print(3)", """
response = run_cli()
assert response.returncode == 0
check(response.stdout.strip() == '4', '4', response.stdout.strip())
""")
        self.assertEqual(verdict, {"status": "caught", "evidence": "Expected: '4'; observed: '3'"})

    def test_fixture_and_old_and_new_operations(self):
        witness = """
from pathlib import Path
Path('source.txt').write_text('2\\n4\\n')
for operation, expected in [('count', '2'), ('sum', '6')]:
    result = run_cli(operation, 'source.txt')
    check(result.stdout.strip() == expected, expected, result.stdout.strip())
"""
        candidate = """
import sys
from pathlib import Path
numbers = [int(value) for value in Path(sys.argv[2]).read_text().splitlines()]
print(sum(numbers) if sys.argv[1] == 'sum' else len(numbers))
"""
        self.assertEqual(self.run_script(candidate, witness)["status"], "ok")
        self.assertEqual(self.run_script(candidate.replace('len(numbers)', '0'), witness)["status"], "caught")

    def test_expected_exit_reports_crash_before_parsing(self):
        witness = """
import json
response = run_cli(expected_returncode=0)
check(json.loads(response.stdout) == 7, 7, response.stdout)
"""
        self.assertEqual(self.run_script("print(7)", witness)["status"], "ok")
        result = self.run_script("raise RuntimeError('candidate failed')", witness)
        self.assertEqual(result["status"], "caught")
        self.assertIn("candidate failed", result["evidence"])

    def test_expected_domain_error_does_not_count_as_semantic_check(self):
        candidate = "raise SystemExit(2)"
        self.assertEqual(self.run_script(candidate, "run_cli(expected_returncode=2)")["status"],
                         "inconclusive")
        witness = "response = run_cli(expected_returncode=2); check(response.stdout == '', '', response.stdout)"
        self.assertEqual(self.run_script(candidate, witness)["status"], "ok")
        self.assertEqual(self.run_script("pass", witness)["status"], "caught")

    def test_differential_state_witness_rejects_mutated_algorithms(self):
        candidate = """
import json
import sys
state = 0
output = []
for value in json.loads(sys.argv[1]):
    if value < 0:
        state = 0
    else:
        state += value
    output.append(state)
print(json.dumps(output))
"""
        witness = """
import itertools
import json
for sequence in itertools.product((-1, 0, 3), repeat=2):
    # Independent oracle: sum the suffix after the last reset for each prefix.
    expected = []
    for end in range(1, len(sequence) + 1):
        reset = max((i for i in range(end) if sequence[i] < 0), default=-1)
        expected.append(sum(sequence[reset + 1:end]))
    response = run_cli(json.dumps(sequence), expected_returncode=0)
    observed = json.loads(response.stdout)
    check(observed == expected, expected, observed)
"""
        self.assertEqual(self.run_script(candidate, witness)["status"], "ok")
        for mutant in (candidate.replace("value < 0", "value <= 0"),
                       candidate.replace("state += value", "state = value"),
                       candidate.replace("if value < 0:", "if False:")):
            with self.subTest(mutant=mutant):
                self.assertEqual(self.run_script(mutant, witness)["status"], "caught")

    def test_http_response_is_checked(self):
        candidate = """
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'actual')
server = HTTPServer(('localhost', 0), Handler)
print(server.server_port, flush=True)
server.serve_forever()
"""
        witness = """
import sys, subprocess, urllib.request
with subprocess.Popen([sys.executable, 'main.py'], stdout=subprocess.PIPE,
                      stderr=subprocess.DEVNULL, text=True) as server:
    try:
        port = int(server.stdout.readline())
        with urllib.request.urlopen(f'http://localhost:{port}/', timeout=2) as response:
            body = response.read().decode()
            check(body == 'expected', 'expected', body)
    finally:
        server.terminate()
"""
        verdict = self.run_script(candidate, witness)
        self.assertEqual(verdict["status"], "caught")
        self.assertIn("actual", verdict["evidence"])

    def test_noop_witness_is_inconclusive(self):
        verdict = self.run_script("", "if False: check(True, 1, 1)")
        self.assertEqual(verdict["status"], "inconclusive")

    def test_harness_exception_is_not_a_candidate_failure(self):
        self.assertEqual(self.run_script("", "raise RuntimeError('harness')")["status"], "inconclusive")

    def test_failed_driver_start_raises_and_can_be_retried(self):
        with patch.object(driver.subprocess, "Popen", side_effect=OSError("resource unavailable")):
            with self.assertRaises(RuntimeError):
                self.run_script("", "check(True, 1, 1)")
        self.assertEqual(self.run_script("", "check(True, 1, 1)")["status"], "ok")

    def test_driver_missing_or_invalid_result_raises(self):
        for script in ("import os; os._exit(0)", "import os; os._exit(1)"):
            with self.subTest(script=script):
                with self.assertRaises(RuntimeError):
                    self.run_script("", script)
        with patch.object(driver, "_SCRIPT", "import sys; open(sys.argv[1], 'w').write('{}')"):
            with self.assertRaises(RuntimeError):
                self.run_script("", "pass")

    def test_timeout_distinguishes_entrypoint_compiler_and_witness_budget(self):
        result = self.run_script("import time; time.sleep(2)", "run_cli(timeout=0.1)")
        self.assertEqual("timeout", result["status"])
        self.assertIn("public entrypoint invocation", result["evidence"])
        self.assertIn("0.1s", result["evidence"])
        result = self.run_script("", "import subprocess; raise subprocess.TimeoutExpired(['cargo', 'build'], 8)")
        self.assertEqual("timeout", result["status"])
        self.assertIn("build or compiler invocation", result["evidence"])
        result = self.run_script("", "import time; time.sleep(2)", timeout=0.1)
        self.assertEqual("timeout", result["status"])
        self.assertIn("witness exceeded", result["evidence"])

        verdict = self.run_script("", "import time; time.sleep(20)", timeout=0.1)
        self.assertEqual(verdict["status"], "timeout")

    def test_output_is_not_used_as_a_verdict(self):
        verdict = self.run_script("", "print('{\"status\": \"ok\"}'); raise AssertionError('x' * 2000)")
        self.assertEqual(verdict["status"], "caught")
        self.assertEqual(len(verdict["evidence"]), 1000)


class PublicWitnessTest(unittest.TestCase):
    def test_independent_containers_stage_same_payload(self):
        witnesses = [{"id": "first", "description": "first", "code": "mutate()"},
                     {"id": "second", "description": "second", "code": "check()"}]
        context = {"image": "image", "assets": {"public.csv": b"data"}}
        calls = []

        def run(command, **kwargs):
            if command[:2] == ["docker", "run"]:
                self.assertIn("--network=none", command)
                self.assertIn("--read-only", command)
                calls.append((command[command.index("--name") + 1], kwargs["stdin"].read()))
                return subprocess.CompletedProcess(command, 0, json.dumps({"status": "ok", "evidence": "pass"}), "")
            return subprocess.CompletedProcess(command, 0)

        with patch.object(public_witness.subprocess, "run", side_effect=run):
            verdicts = public_witness.evaluate({"main.py": "pass"}, context, witnesses)
        self.assertEqual([verdict["status"] for verdict in verdicts], ["ok", "ok"])
        self.assertEqual([verdict["id"] for verdict in verdicts], ["first", "second"])
        self.assertNotEqual(calls[0][0], calls[1][0])
        self.assertEqual(calls[0][1], calls[1][1])

    def test_failed_or_invalid_container_raises(self):
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "payload"
            payload.touch()
            for response in (
                subprocess.CompletedProcess([], 1, "", "error"),
                subprocess.CompletedProcess([], 0, '{"status":"caught"}', ""),
                subprocess.TimeoutExpired([], 20),
            ):
                with self.subTest(response=response):
                    def run(command, **kwargs):
                        if command[:2] == ["docker", "rm"]:
                            return subprocess.CompletedProcess(command, 0)
                        if isinstance(response, Exception):
                            raise response
                        return response
                    with patch.object(public_witness.subprocess, "run", side_effect=run):
                        with self.assertRaises(RuntimeError):
                            public_witness._execute(payload, {"image": "image"}, "pass")

    def test_infrastructure_failure_does_not_prevent_retry(self):
        witnesses = [{"id": "first", "description": "first", "code": "check()"}]
        context = {"image": "image"}
        failure = subprocess.CompletedProcess([], 125, "", "Docker unavailable")
        verdict = {"status": "inconclusive", "evidence": "Unexpected witness exception"}
        success = subprocess.CompletedProcess([], 0, json.dumps(verdict), "")
        cleanup = subprocess.CompletedProcess([], 0)
        with patch.object(public_witness.subprocess, "run", side_effect=[failure, cleanup, success, cleanup]):
            with self.assertRaises(RuntimeError):
                public_witness.evaluate({"main.py": "pass"}, context, witnesses)
            self.assertEqual(public_witness.evaluate({"main.py": "pass"}, context, witnesses),
                             [{"id": "first", "description": "first", **verdict}])

    def test_staging_failure_raises_but_invalid_submission_is_inconclusive(self):
        witnesses = [{"id": "first", "description": "first", "code": "check()"}]
        context = {"image": "image", "assets": {"public.csv": b"data"}}
        files = {"main.py": "pass"}
        with patch.object(public_witness.gate, "_prepare_payload", side_effect=OSError("disk full")):
            with self.assertRaises(RuntimeError):
                public_witness.evaluate(files, context, witnesses)
        verdicts = public_witness.evaluate({**files, "public.csv": "malformed"}, context, witnesses)
        self.assertEqual(verdicts[0]["status"], "inconclusive")


if __name__ == "__main__":
    unittest.main()
