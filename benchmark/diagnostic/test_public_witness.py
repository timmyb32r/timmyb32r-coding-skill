import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import public_witness
import public_witness_bank
import public_witness_driver as driver


class WitnessDriverTest(unittest.TestCase):
    def run_script(self, candidate, script, timeout=5, **kwargs):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "main.py").write_text(candidate, encoding="utf-8")
            return driver.run_witness(workspace, script, timeout=timeout, **kwargs)

    def test_required_labels_detect_skipped_result_check(self):
        witness = """
response = run_cli()
check(response.returncode == 0, 0, response.returncode, label='exit', phase='execution')
check(response.returncode == 0, 0, response.returncode, label='exit', phase='execution')
for line in response.stdout.splitlines():
    check(int(line) == 9, 9, int(line), label='total')
"""
        requirement = "Print one line with total 9."
        public_witness_bank.validate_witness({
            "id": "total", "requirement": requirement,
            "description": "Check the total", "code": witness,
        }, [requirement])
        for candidate, assertion_status, status, missing in (
            ("print(9)", "ok", "ok", []),
            ("print(8)", "caught", "caught", []),
            ("pass", "ok", "inconclusive", ["total"]),
        ):
            with self.subTest(candidate=candidate):
                result = self.run_script(candidate, witness, required_labels={"exit", "total"})
                self.assertEqual((result["assertion_status"], result["status"], result["missing_labels"]),
                                 (assertion_status, status, missing))

    def test_collection_check_detects_missing_output(self):
        witness = """
response = run_cli()
observed = [int(line) for line in response.stdout.splitlines()]
check(observed == [9], [9], observed, label='total')
"""
        result = self.run_script("pass", witness, required_labels={"total"})
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["missing_labels"], [])
        self.assertEqual(result["fact"], {
            "phase": "semantic", "label": "total", "expected": [9], "observed": [],
            "complete": True,
        })

    def test_empty_labels_preserve_counter_and_report_unlabelled_fact(self):
        result = self.run_script("", "check(False, 9, 8)", required_labels=set())
        self.assertEqual(result["assertion_status"], "caught")
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["fact"], {
            "phase": "semantic", "label": None, "expected": 9, "observed": 8,
            "complete": True,
        })
        for script, status in (("pass", "inconclusive"), ("check(True, 9, 9)", "ok")):
            with self.subTest(script=script):
                result = self.run_script("", script, required_labels=set())
                self.assertEqual(result["status"], status)
                self.assertEqual(result["assertion_status"], status)
                self.assertEqual(result["missing_labels"], [])
                self.assertIsNone(result["fact"])

    def test_detailed_failure_phases_and_timeout(self):
        result = self.run_script("raise SystemExit(2)", "run_cli(expected_returncode=0)",
                                 required_labels={"total"})
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["missing_labels"], ["total"])
        self.assertEqual(result["fact"], {
            "phase": "execution", "label": None, "expected": {"returncode": 0},
            "observed": {"returncode": 2, "stderr": ""}, "complete": True,
        })
        result = self.run_script("", "assert False", required_labels=set())
        self.assertEqual(result["status"], "caught")
        self.assertEqual(result["fact"]["phase"], "unknown")
        self.assertFalse(result["fact"]["complete"])
        for script, status, timeout in (
            ("raise ValueError('bad witness')", "inconclusive", 5),
            ("run_cli(timeout=0.1)", "timeout", 5),
            ("import time; time.sleep(2)", "timeout", 0.1),
        ):
            with self.subTest(script=script):
                result = self.run_script("import time; time.sleep(2)", script, timeout=timeout,
                                         required_labels={"total"})
                self.assertEqual(result["status"], status)
                self.assertEqual(result["assertion_status"], status)
                self.assertEqual(result["missing_labels"], ["total"])
                self.assertIsNone(result["fact"])

    def test_execution_fact_can_identify_failed_public_invocation(self):
        candidate = """
import sys
if sys.argv[1] == 'second':
    print('failure', file=sys.stderr)
    raise SystemExit(2)
"""
        witness = """
run_cli('first', expected_returncode=0, report_invocation=True)
run_cli('second', input='public data', expected_returncode=0, report_invocation=True)
check(True, 0, 0, label='result')
"""
        result = self.run_script(candidate, witness, required_labels={'result'})
        invocation = {"number": 2, "argv": ["second"], "input": "public data"}
        self.assertEqual(result["fact"], {
            "phase": "execution", "label": None,
            "expected": {"returncode": 0, "invocation": invocation},
            "observed": {"returncode": 2, "stderr": "failure\n", "invocation": invocation},
            "complete": True,
        })
        self.assertEqual(result["missing_labels"], ["result"])
        self.assertEqual(self.run_script(candidate, witness), self.run_script(
            candidate, witness.replace(", report_invocation=True", "")))

    def test_execution_fact_normalizes_only_declared_fixture_path(self):
        candidate = """
import sys
print(sys.argv[1] + ': missing; ' + sys.argv[2] + ': present', file=sys.stderr)
raise SystemExit(2)
"""
        witness = """
from pathlib import Path
root = Path('fixtures').absolute()
root.mkdir()
run_cli(str(root / 'missing.txt'), str(root) + '-other/present.txt',
        expected_returncode=0, report_invocation=True, fixture_root=root)
"""
        result = self.run_script(candidate, witness, required_labels=set())
        observed = result["fact"]["observed"]
        path, sibling = observed["invocation"]["argv"]
        self.assertEqual("${workdir}/missing.txt", path)
        self.assertTrue(sibling.endswith("/fixtures-other/present.txt"))
        self.assertNotIn("${workdir}", sibling)
        self.assertEqual(f"{path}: missing; {sibling}: present\n", observed["stderr"])

    def test_oversize_or_lossy_fact_is_incomplete(self):
        for script in ("check(False, 9, 'a' * 3000)", "check(False, [1], {1})",
                       "check(False, 9, float('nan'))"):
            with self.subTest(script=script):
                result = self.run_script("", script, required_labels=set())
                self.assertEqual(result["status"], "caught")
                self.assertFalse(result["fact"]["complete"])

    def test_fact_preserves_model_contract_tuple_and_json_type_distinctions(self):
        witness = "check(False, ('training', 4, 2, {'ticket': 9}), ('training', 3, 2, None))"
        result = self.run_script("", witness, required_labels=set())
        self.assertTrue(result["fact"]["complete"])
        self.assertEqual(result["fact"]["expected"],
                         {"$python_tuple": ["training", 4, 2, {"ticket": 9}]})
        scripts = ("check(False, 0, (1,))", "check(False, 0, [1])",
                   "check(False, 0, {'$python_tuple': [1]})")
        observed = [self.run_script("", script, required_labels=set())["fact"]["observed"]
                    for script in scripts]
        self.assertEqual(len({json.dumps(value) for value in observed}), 3)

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
    def test_evaluate_preserves_distinct_long_facts_through_container_boundary(self):
        witness = {"id": "total", "description": "one result", "requirement": "exact text",
                   "code": """
response = run_cli(expected_returncode=0)
expected = 'x' * 1200 + '!'
check(response.stdout.strip() == expected, expected, response.stdout.strip(), label='total')
"""}
        run_local = subprocess.run
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)

            def run(command, **kwargs):
                if command[:2] == ["docker", "rm"]:
                    return subprocess.CompletedProcess(command, 0)
                self.assertEqual(command[:2], ["docker", "run"])
                driver_source, container_workspace, code, labels = command[-4:]
                self.assertEqual(json.loads(labels), ["total"])
                self.assertEqual(code, witness["code"])
                return run_local([sys.executable, "-I", "-B", "-c", driver_source,
                                  str(workspace), code, labels],
                                 capture_output=True, text=True, timeout=10)

            with patch.object(public_witness.subprocess, "run", side_effect=run):
                results = []
                for suffix in ("a", "b"):
                    candidate = f"print('x' * 1200 + {suffix!r})"
                    (workspace / "main.py").write_text(candidate, encoding="utf-8")
                    result, = public_witness.evaluate({"main.py": candidate}, {"image": "image"},
                                                     [witness], required_labels={"total"})
                    results.append(result)
        first, second = results
        self.assertEqual(first["evidence"], second["evidence"])
        self.assertEqual(first["id"], "total")
        for result, suffix in zip(results, ("a", "b")):
            self.assertEqual(result["status"], "caught")
            self.assertEqual(result["assertion_status"], "caught")
            self.assertEqual(result["missing_labels"], [])
            self.assertEqual(result["fact"], {
                "phase": "semantic", "label": "total", "expected": "x" * 1200 + "!",
                "observed": "x" * 1200 + suffix, "complete": True,
            })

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
