"""Public gate contracts, including the actual structured child-process driver."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import gate
import gate_runner
import feedback_inputs

class SplitCommandTest(unittest.TestCase):
    def test_multiword_placeholder_is_one_token(self):
        argv = gate._split_command(
            "python3 main.py --data <path> --sql <string or path to SQL like file>"
        )
        self.assertEqual(["--data", "<path>", "--sql",
                          "<string or path to SQL like file>"], argv[2:])

    def test_placeholder_glued_to_punctuation_is_restored(self):
        argv = gate._split_command(
            "python3 main.py [--out <path to output file>]"
        )
        self.assertEqual("[--out", argv[2])
        self.assertEqual("<path to output file>]", argv[3])


class FenceBlocksTest(unittest.TestCase):
    def test_text_fence_followed_by_plain_block_keeps_the_examples(self):
        spec = (
            "```text\nhello\n```\n"
            "\n"
            "```\n"
            "$ python3 main.py eval a.circ\n"
            "# exit 0\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(["eval", "a.circ"], found[0]["argv"])

    def test_nested_fence_lines_do_not_hide_a_prompt(self):
        spec = "```\ninvoke:\n```sh\n$ python3 main.py dyna --python\n```\n```\n"
        found = gate.extract_invocations(spec)
        self.assertEqual(["dyna", "--python"], found[0]["argv"])

    def test_prompt_echoing_the_command_is_not_an_example(self):
        spec = "```bash\n$ echo \"python3 main.py run\"\n```\n"
        self.assertEqual([], gate.extract_invocations(spec))

    def test_exit_code_paragraph_after_the_block_belongs_to_the_example(self):
        spec = (
            "```bash\n"
            "$ python3 main.py @all site list\n"
            "```\n"
            "Exit code: 1. Output to STDERR.\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(1, found[0]["expect"])


class IndentedMarkupTest(unittest.TestCase):
    def test_indented_fence_with_dollar_example_is_parsed(self):
        spec = (
            "* Usage:\n"
            "\n"
            "  ```bash\n"
            "  $ python3 main.py eval a.circ\n"
            "  # exit 0\n"
            "  ```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(["eval", "a.circ"], found[0]["argv"])

    def test_indented_usage_line_is_parsed(self):
        spec = "* Run:\n  python3 main.py query --data <path>\n"
        found = gate.extract_invocations(spec)
        self.assertEqual(["query", "--data", "<path>"], found[0]["argv"])

    def test_indented_table_row_is_parsed(self):
        spec = "  | Syntax | `python3 main.py sync <name>` |\n"
        found = gate.extract_invocations(spec)
        self.assertEqual(["sync", "<name>"], found[0]["argv"])


class ExtractInvocationsTest(unittest.TestCase):
    def test_dollar_example_and_documented_exit(self):
        spec = (
            "```bash\n"
            "$ python3 main.py eval mux.circ --set a=0b1\n"
            "y=0b1\n"
            "# exit 0\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(["eval", "mux.circ", "--set", "a=0b1"], found[0]["argv"])
        self.assertEqual(0, found[0]["expect"])

    def test_exit_comment_after_output_still_matches(self):
        spec = (
            "```bash\n"
            "$ python3 main.py run\n"
            "# exit 3 (InputWidthMismatchError)\n"
            "```\n"
        )
        self.assertEqual(3, gate.extract_invocations(spec)[0]["expect"])

    def test_sh_fence_with_line_continuation_is_parsed(self):
        spec = (
            "```sh\n"
            "$ python3 main.py dyna --output <output_dir> \\\n"
            "    --sample <sample_dir> --python\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(["dyna", "--output", "<output_dir>", "--sample",
                          "<sample_dir>", "--python"], found[0]["argv"])

    def test_unlabeled_fence_bare_command_is_a_usage_entry(self):
        spec = (
            "```\n"
            "python3 main.py --data <path> --sql <string or path to SQL like file>\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(["--data", "<path>", "--sql",
                          "<string or path to SQL like file>"], found[0]["argv"])
        self.assertEqual("usage", found[0]["source"])

    def test_bare_command_nested_inside_a_list_fence_is_found(self):
        spec = (
            "* What happened:\n"
            "\n"
            "```sh\n"
            "python3 main.py dyna \\\n"
            "  --output gen \\\n"
            "  --sample sample1 \\\n"
            "  --python\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(["dyna", "--output", "gen", "--sample", "sample1",
                          "--python"], found[0]["argv"])

    def test_html_escaped_placeholders_are_unescaped(self):
        spec = "| Syntax | `python3 main.py init &lt;name&gt; &lt;url&gt;` |\n"
        found = gate.extract_invocations(spec)
        self.assertEqual(["init", "<name>", "<url>"], found[0]["argv"])

    def test_syntax_table_row_documents_the_shape(self):
        spec = "| Syntax | `python3 main.py sync <name>` |\n"
        found = gate.extract_invocations(spec)
        self.assertEqual(["sync", "<name>"], found[0]["argv"])
        self.assertIsNone(found[0]["expect"])

    def test_table_row_documents_the_expected_exit(self):
        spec = "| `python3 main.py --help` | stdout | `0` | Usage text |\n"
        found = gate.extract_invocations(spec)
        self.assertEqual(["--help"], found[0]["argv"])
        self.assertEqual(0, found[0]["expect"])

    def test_table_row_documents_a_nonzero_expectation(self):
        spec = "| `python3 main.py` | stderr | non-zero | Usage text |\n"
        found = gate.extract_invocations(spec)
        self.assertEqual([], found[0]["argv"])
        self.assertEqual("nonzero", found[0]["expect"])

    def test_prose_mentions_are_ignored(self):
        spec = (
            "Errors on unknown flags: `python3 main.py --json` exits 1 "
            "with CliUsageError.\n"
        )
        self.assertEqual([], gate.extract_invocations(spec))

    def test_unparseable_table_row_is_skipped(self):
        spec = '| Syntax | `python3 main.py run --name "Alice` |\n'
        self.assertEqual([], gate.extract_invocations(spec))
        self.assertIsNone(gate._split_command('python3 main.py "bad'))

    def test_duplicate_rows_are_deduplicated(self):
        spec = (
            "| Syntax | `python3 main.py init <name> <url>` |\n"
            "| Syntax | `python3 main.py init <name> <url>` |\n"
        )
        self.assertEqual(1, len(gate.extract_invocations(spec)))

    def test_documented_expectation_survives_a_shape_row(self):
        spec = (
            "| Syntax | `python3 main.py --help` |\n"
            "```bash\n"
            "$ python3 main.py --help\n"
            "# exit 0\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(1, len(found))
        self.assertEqual(0, found[0]["expect"])

    def test_prose_exit_codes_after_an_example_are_read(self):
        spec = (
            "```bash\n"
            "$ python3 main.py @all site list\n"
            "Exit code: 1. Output to STDERR.\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(1, found[0]["expect"])

    def test_exit_inside_a_comment_is_read(self):
        spec = (
            "```bash\n"
            "$ python3 main.py eval mux4.circ\n"
            "# RadixNotAllowedIn3ValError, exit 1\n"
            "```\n"
        )
        found = gate.extract_invocations(spec)
        self.assertEqual(1, found[0]["expect"])


class ResolvableTest(unittest.TestCase):
    def test_simple_placeholders_resolve(self):
        argv = [gate._substitute(token) for token in ["init", "<name>", "<url>"]]
        self.assertTrue(gate._resolvable(argv, {}))

    def test_output_dir_placeholder_resolves(self):
        argv = [gate._substitute(token) for token in ["dyna", "--output", "<output_dir>"]]
        self.assertTrue(gate._resolvable(argv, {}))

    def test_sample_input_dir_is_not_runnable_without_the_fixture(self):
        argv = ["dyna", "--output", "gate-gen", "--sample", "sample1"]
        self.assertFalse(gate._resolvable(argv, {}))

    def test_data_flag_value_is_not_runnable_without_the_fixture(self):
        argv = ["query", "--data", "data"]
        self.assertFalse(gate._resolvable(argv, {}))

    def test_globbed_path_is_not_runnable(self):
        argv = ["--sharded", "users=data/shards/shard-*.csv"]
        self.assertFalse(gate._resolvable(argv, {}))

    def test_bracketed_optional_groups_are_not_runnable(self):
        self.assertFalse(gate._resolvable(["--out", "[--out", "<path>", "]"], {}))

    def test_unknown_placeholder_is_not_runnable(self):
        self.assertFalse(gate._resolvable(["run", "<fixture>", "x"], {}))

    def test_literal_fixture_not_in_the_candidate_is_not_runnable(self):
        self.assertFalse(gate._resolvable(["eval", "mux4.circ"], {}))

    def test_literal_fixture_present_in_the_candidate_is_runnable(self):
        self.assertTrue(gate._resolvable(["eval", "mux4.circ"], {"mux4.circ": "x"}))

    def test_substituted_url_stays_runnable(self):
        self.assertTrue(gate._resolvable(
            ["init", "gatevault", "http://localhost:1/"], {},
        ))

    def test_output_path_is_not_an_input_fixture(self):
        self.assertTrue(gate._resolvable(
            ["eval", "mux4.circ", "-o", "clean.circ"], {"mux4.circ": "x"},
        ))

    def test_substituted_input_path_without_fixture_is_not_runnable(self):
        self.assertFalse(gate._resolvable(["mesh", "create", "-f", "gate-fixture.tmp"], {}))

    def test_asset_directory_root_counts_as_available(self):
        self.assertTrue(gate._resolvable(
            ["--sde", "./sde/"], {}, {"sde/a.yaml": b"x"},
        ))
        self.assertTrue(gate._resolvable(
            ["--sde", "sde"], {}, {"sde/a.yaml": b"x"},
        ))


class CommandPlanTest(unittest.TestCase):
    def test_literal_example_runs_only_with_its_fixture(self):
        spec = "```sh\npython3 main.py dyna --output gen --sample sample1 --python\n```"
        results, runnable = gate._plan_commands(spec, [], {}, {})
        self.assertEqual("unrunnable", results[0]["status"])
        self.assertEqual([], runnable)
        results, runnable = gate._plan_commands(spec, [], {"sample1/input.csv": "data"}, {})
        self.assertEqual([(results[0], ["dyna", "--output", "gen", "--sample", "sample1", "--python"])], runnable)

    def test_standalone_usage_template_is_not_an_example(self):
        spec = "python3 main.py init <name> <url>"
        results, runnable = gate._plan_commands(spec, [], {}, {})
        self.assertEqual("unrunnable", results[0]["status"])
        self.assertEqual([], runnable)

    def test_explicit_example_promotes_prior_usage_template(self):
        prior = "python3 main.py init <name> <url>"
        current = "| `python3 main.py init <name> <url>` | stdout | `0` |"
        results, runnable = gate._plan_commands(current, [prior], {}, {})
        self.assertEqual(0, results[0]["expect"])
        self.assertEqual(1, len(runnable))

    def test_table_shape_promotes_usage_template_in_same_spec(self):
        spec = "python3 main.py init <name> <url>\n| Syntax | `python3 main.py init <name> <url>` |"
        results, runnable = gate._plan_commands(spec, [], {}, {})
        self.assertEqual(1, len(results))
        self.assertEqual(1, len(runnable))



class PayloadTest(unittest.TestCase):
    def test_empty_candidate_still_produces_a_payload(self):
        payload, directory = gate._prepare_payload({})
        try:
            with tarfile.open(payload) as archive:
                self.assertIn("submission", archive.getnames())
        finally:
            directory.cleanup()

    def test_assets_are_staged_into_the_payload(self):
        payload, directory = gate._prepare_payload(
            {"main.py": "x = 1"}, {"sde/file.txt": b"data"}, ["sde"],
        )
        try:
            with tarfile.open(payload) as archive:
                self.assertIn("submission/sde/file.txt", archive.getnames())
        finally:
            directory.cleanup()

class CommandVerdictTest(unittest.TestCase):
    def test_documented_exits_and_signals(self):
        for code, expect, status in (
            (0, 0, "ok"), (2, 2, "ok"), (3, 2, "caught"),
            (255, "nonzero", "ok"), (125, 125, "ok"), (143, 143, "ok"),
            (0, "nonzero", "caught"), (-15, "nonzero", "caught"),
        ):
            with self.subTest(code=code, expect=expect):
                actual = gate.command_verdict(
                    {"status": "ok", "exit": code}, ["run"], expect
                )
                self.assertEqual(status, actual["status"])

    def test_unknown_exit_uses_only_crash_or_usage_evidence(self):
        for run, expected in (
            ({"exit": 1, "usage": True}, "caught"),
            ({"exit": 1, "traceback": True}, "caught"),
            ({"exit": 1}, "ok"),
            ({"exit": 2}, "ok"),
            ({"exit": 0, "usage": True}, "ok"),
        ):
            with self.subTest(run=run):
                self.assertEqual(expected, gate.command_verdict(
                    {"status": "ok", **run}, ["run"], None
                )["status"])

    def test_timeout_and_inconclusive_are_distinct(self):
        for status in ("timeout", "inconclusive"):
            self.assertEqual(status, gate.command_verdict(
                {"status": status}, ["run"], 0
            )["status"])


class RunnerTest(unittest.TestCase):
    def test_sequence_preserves_state_and_candidate_output_is_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state"
            payload = '[{"exit":99}]'
            commands = [
                [sys.executable, "-c", f"open({str(path)!r}, 'w').write('ready'); print({payload!r})"],
                [sys.executable, "-c", f"assert open({str(path)!r}).read() == 'ready'"],
            ]
            runs = gate_runner.run_commands(commands)
            self.assertEqual([0, 0], [run["exit"] for run in runs])
            self.assertIn('"exit":99', runs[0]["evidence"])

    def test_timeout_stops_sequence_and_keeps_completed_results(self):
        with patch.object(gate_runner, "_COMMAND_SECONDS", 0.1):
            runs = gate_runner.run_commands([
                [sys.executable, "-c", "pass"],
                [sys.executable, "-c", "import time; time.sleep(10)"],
                [sys.executable, "-c", "raise RuntimeError('must not run')"],
            ])
        self.assertEqual(["ok", "timeout", "inconclusive"], [run["status"] for run in runs])

    def test_sequence_budget_is_not_a_command_timeout(self):
        with patch.object(gate_runner.time, "monotonic", side_effect=[0, 89]), \
                patch.object(gate_runner, "run_command", return_value={"status": "timeout"}) as run:
            results = gate_runner.run_commands([["command"]])
        run.assert_called_once_with(["command"], 1)
        self.assertEqual("inconclusive", results[0]["status"])

    def test_real_signal_is_negative_and_domain_exit_is_preserved(self):
        runs = gate_runner.run_commands([
            [sys.executable, "-c", "raise SystemExit(137)"],
            [sys.executable, "-c", "import os,signal; os.kill(os.getpid(),signal.SIGTERM)"],
        ])
        self.assertEqual([137, -15], [run["exit"] for run in runs])

    def test_large_output_preserves_crash_feature(self):
        run = gate_runner.run_commands([
            [sys.executable, "-c", "print('Traceback (most recent call last)'); print('x'*10000); raise SystemExit(1)"]
        ])[0]
        self.assertTrue(run["traceback"])
        self.assertLessEqual(len(run["evidence"]), 2000)

    def test_failed_driver_is_inconclusive(self):
        payload, directory = gate._prepare_payload({})
        with directory, patch("gate.subprocess.run", return_value=subprocess.CompletedProcess([], 125, "", "")):
            results = gate._execute(payload, "image", {}, [["python3"]])
        self.assertEqual("inconclusive", results[0]["status"])

    def test_completed_result_without_exit_is_inconclusive(self):
        payload, directory = gate._prepare_payload({})
        data = json.dumps([{"status": "ok"}])
        with directory, patch("gate.subprocess.run", return_value=subprocess.CompletedProcess([], 0, data, "")):
            results = gate._execute(payload, "image", {}, [["python3"]])
        self.assertEqual("inconclusive", results[0]["status"])

    def test_malformed_driver_result_is_inconclusive(self):
        payload, directory = gate._prepare_payload({})
        with directory, patch("gate.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "not json", "")):
            results = gate._execute(payload, "image", {}, [["python3"]])
        self.assertEqual("inconclusive", results[0]["status"])


class GateTest(unittest.TestCase):
    def test_validity_is_checked_before_docker(self):
        cases = [
            ({"../evil.py": "x"}, {}, []),
            ({"a": "x", "a/b.py": "y"}, {}, []),
            ({"asset": "x"}, {"asset/file.txt": b"a"}, ["asset"]),
            ({"asset/extra.py": "x"}, {"asset/file.txt": b"a"}, ["asset"]),
            ({"main.py": "\ud800"}, {}, []),
        ]
        for files, assets, roots in cases:
            with self.subTest(files=list(files)):
                with patch("gate._execute") as execute:
                    verdict = gate.gate(files, "", assets=assets, asset_roots=roots)
                self.assertFalse(verdict["submission"]["valid"])
                execute.assert_not_called()

    def test_staging_failure_is_inconclusive(self):
        with patch("gate.tempfile.TemporaryDirectory", side_effect=OSError("no space")):
            verdict = gate.gate({"main.py": "pass"}, "")
        self.assertTrue(verdict["submission"]["valid"])
        self.assertEqual("inconclusive", verdict["syntax"]["status"])

    def test_prior_commands_run_before_current_and_expectation_is_updated(self):
        prior = "| `python3 main.py init <name> <url>` | stdout | `0` |\n"
        current = "| `python3 main.py sync <name>` | stdout | `0` |\n"
        clean = {"status": "ok", "exit": 0, "evidence": ""}
        with patch("gate._execute", side_effect=[[clean, clean], [clean, clean]]) as execute:
            verdict = gate.gate({"main.py": "pass"}, current, [prior], image="img")
        self.assertEqual(["prior", "current"], [row["origin"] for row in verdict["commands"]])
        self.assertEqual(["ok", "ok"], [row["status"] for row in verdict["commands"]])
        commands = execute.call_args.args[3]
        self.assertEqual(["init", "gatevault", "http://localhost:1/"], commands[0][3:])
        self.assertEqual(["sync", "gatevault"], commands[1][3:])

    def test_feedback_has_statuses_and_no_raw_command_output(self):
        clean = {"status": "ok", "exit": 0, "evidence": ""}
        with patch("gate._execute", side_effect=[[clean, clean], [{"status": "timeout", "evidence": "detail"}]]):
            verdict = gate.gate({"main.py": "pass"}, "| Syntax | `python3 main.py run` |")
        public = gate.feedback(verdict)
        self.assertEqual("timeout", public["commands"][0]["status"])
        self.assertNotIn("evidence", public["commands"][0])
        self.assertIn("timeout=1", public["summary"])

class StaticGateTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ruff"), "Ruff is unavailable")
    def test_dormant_names_in_sibling_module(self):
        clean = {"status": "ok", "exit": 0, "evidence": ""}
        files = {
            "main.py": "import json\nfrom worker import encode\n",
            "worker.py": "def encode(value):\n    return json.dumps(value)\n",
        }
        with patch("gate._execute", side_effect=[[clean, clean], []]):
            verdict = gate.gate(files, "", image="test")
        self.assertEqual("ok", verdict["syntax"]["status"])
        self.assertEqual("ok", verdict["import"]["status"])
        public = gate.feedback(verdict)
        self.assertTrue(feedback_inputs.base_signal(public))
        self.assertEqual("worker.py", public["static"][1]["file"])
        self.assertIn("Undefined name", public["static"][1]["evidence"])

        files["worker.py"] = "import json\n" + files["worker.py"]
        with patch("gate._execute", side_effect=[[clean, clean], []]):
            public = gate.feedback(gate.gate(files, "", image="test"))
        self.assertFalse(feedback_inputs.base_signal(public))

    @unittest.skipUnless(shutil.which("ruff"), "Ruff is unavailable")
    def test_explicit_dynamic_namespace_is_not_rejected(self):
        cases = [
            "globals()['value'] = 3\ndef read():\n    return value\n",
            "exec('value = 3')\ndef read():\n    return value\n",
            "from math import *\ndef read():\n    return sqrt(4)\n",
        ]
        for source in cases:
            with self.subTest(source=source):
                result = gate.static_checks({"worker.py": source})[0]
                self.assertIn(result["status"], ("ok", "inconclusive"))

    @unittest.skipUnless(shutil.which("ruff"), "Ruff is unavailable")
    def test_generator_template_is_not_mistaken_for_runtime_module(self):
        files = {
            "main.py": "from pathlib import Path\ntext = Path('template.py').read_text()\n"
                       "Path('out.py').write_text('value = 1\\n' + text)\n",
            "template.py": "def get():\n    return value\n",
            "runtime.py": "def serialize():\n    return json.dumps(1)\n",
        }
        checks = {item["file"]: item for item in gate.static_checks(files)}
        self.assertEqual("inconclusive", checks["template.py"]["status"])
        self.assertEqual("caught", checks["runtime.py"]["status"])

        files["main.py"] += "import template\n"
        checks = {item["file"]: item for item in gate.static_checks(files)}
        self.assertEqual("inconclusive", checks["template.py"]["status"])
        files["template.py"] += "def other():\n    return json.dumps(1)\n"
        checks = {item["file"]: item for item in gate.static_checks(files)}
        self.assertEqual("caught", checks["template.py"]["status"])

    @unittest.skipUnless(shutil.which("ruff"), "Ruff is unavailable")
    def test_unbound_local_in_dormant_branch(self):
        source = "x = 1\ndef f():\n    print(x)\n    x = 2\n"
        self.assertEqual("caught", gate.static_checks({"main.py": source})[0]["status"])

    def test_missing_linter_is_inconclusive(self):
        with patch("gate.subprocess.run", side_effect=FileNotFoundError):
            result = gate.static_checks({"worker.py": "pass"})[0]
        self.assertEqual("inconclusive", result["status"])

    def test_runtime_name_error_is_not_an_expected_domain_failure(self):
        run = {"status": "ok", "exit": 1, "traceback": True,
               "evidence": "NameError: name 'config' is not defined"}
        self.assertEqual("caught", gate.command_verdict(run, ["run"], "nonzero")["status"])


class BuildGateTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("go"), "Go is unavailable")
    def test_go_build_respects_target_and_build_constraints(self):
        files = {
            "worker_linux.go": "package worker\nfunc Worker() int { return 1 }\n",
            "worker_windows.go": "package worker\nfunc Worker() int { return 2 }\n",
            "optional.go": "//go:build optional_feature\n\npackage worker\nfunc Other() int { return absent }\n",
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = {**os.environ, "GOOS": "linux", "GOFLAGS": "",
                   "GOCACHE": str(root / "go-cache"), "GOPATH": str(root / "go-path")}
            for name, source in files.items():
                (root / name).write_text(source)
            argv = gate._build_commands(files)[0][1]
            argv = [str(root / Path(arg).name) if Path(arg).parent == Path("/tmp") else arg for arg in argv]
            for expected, source in (("ok", files["worker_linux.go"]),
                                     ("caught", "package worker\nfunc Worker() int { return absent }\n")):
                (root / "worker_linux.go").write_text(source)
                run = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True, timeout=60)
                result = gate._build_verdict("worker package", argv,
                                             {"status": "ok", "exit": run.returncode, "evidence": run.stderr})
                self.assertEqual(expected, result["status"], result["evidence"])

    def test_go_missing_target_is_inconclusive(self):
        result = gate._build_verdict("worker package", ["go", "build", "."], {
            "status": "ok", "exit": 1, "evidence": "build constraints exclude all Go files",
        })
        self.assertEqual("inconclusive", result["status"])

    def test_typescript_uses_project_or_standalone_compiler_contract(self):
        standalone = gate._build_commands({"worker.ts": "export const value = 1;"})
        self.assertEqual("tsc", standalone[0][1][0])
        self.assertIn("--noEmit", standalone[0][1])
        self.assertIn("./worker.ts", standalone[0][1])
        project = gate._build_commands({"worker.ts": "export const value = 1;", "tsconfig.json": "{}"})
        self.assertEqual(["tsc", "--project", "./tsconfig.json", "--noEmit", "--pretty", "false"], project[0][1])
        observation = {"status": "ok", "exit": 2, "evidence": "error TS2304: Cannot find name 'value'."}
        self.assertEqual("caught", gate._build_verdict("worker.ts", standalone[0][1], observation)["status"])

    def test_checks_missing_tools_independently(self):
        commands = [["command-not-installed"], [sys.executable, "-c", "pass"]]
        result = gate_runner.run_commands(commands, independent=True)
        self.assertEqual(["inconclusive", "ok"], [entry["status"] for entry in result])

    def test_generator_template_build_failure_is_inconclusive(self):
        files = {
            "main.py": "from pathlib import Path\ntext = Path('runtime.js').read_text()\n"
                       "Path('generated.js').write_text(text.replace('@VALUE@', '1'))\n",
            "runtime.js": "const value = @VALUE@;",
            "worker.js": "const value = ;",
        }
        clean = {"status": "ok", "exit": 0, "evidence": ""}
        failure = {"status": "ok", "exit": 1, "evidence": "SyntaxError: Invalid or unexpected token"}
        with patch("gate._execute", side_effect=[[clean, clean], [failure, failure], []]):
            verdict = gate.gate(files, "", image="test")
        builds = {item["file"]: item for item in verdict["build"]}
        self.assertEqual("inconclusive", builds["runtime.js"]["status"])
        self.assertEqual("caught", builds["worker.js"]["status"])
        self.assertIn("emitted", builds["runtime.js"]["evidence"])

    def test_python_templates_do_not_hide_runtime_syntax_errors(self):
        files = {
            "main.py": "from pathlib import Path\ntext = Path('template.py').read_text()\n"
                       "Path('generated.py').write_text(text.replace('@VALUE@', '1'))\n",
            "template.py": "value = @VALUE@\n",
            "worker.py": "value = 1\n",
        }
        clean = {"status": "ok", "exit": 0, "evidence": ""}

        def execute(payload, image, env, commands, **kwargs):
            results = []
            for argv in commands:
                if 'compile(pathlib.Path(f)' not in argv[4]:
                    results.append(clean)
                    continue
                try:
                    for name in argv[5:]:
                        compile(files[name], name, "exec")
                except SyntaxError as error:
                    results.append({"status": "ok", "exit": 1, "evidence": str(error)})
                else:
                    results.append(clean)
            return results

        with patch("gate._execute", side_effect=execute):
            verdict = gate.gate(files, "", image="test")
            self.assertEqual("ok", verdict["syntax"]["status"])
            builds = {item["file"]: item for item in verdict["build"]}
            self.assertEqual("inconclusive", builds["template.py"]["status"])
            self.assertFalse(feedback_inputs.base_signal(gate.feedback(verdict)))
            files["worker.py"] = "value = ;\n"
            self.assertEqual("caught", gate.gate(files, "", image="test")["syntax"]["status"])
            files["worker.py"] = "import template\n"
            self.assertEqual("caught", gate.gate(files, "", image="test")["syntax"]["status"])

            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                generator = files["main.py"]
                (root / "template.py").write_text(files["template.py"])
                for replacement, expected in (("1", "ok"), ("@VALUE@", "caught")):
                    (root / "main.py").write_text(generator.replace("'1'", repr(replacement)))
                    subprocess.run([sys.executable, "main.py"], cwd=root, check=True, timeout=5)
                    files = {"main.py": "pass", "generated.py": (root / "generated.py").read_text()}
                    self.assertEqual(expected, gate.gate(files, "", image="test")["syntax"]["status"])

    def test_native_generators_keep_unexpanded_builds_inconclusive(self):
        for name, source in (("runtime.cpp", "namespace @NAME@ { int f() { return 1; } }"),
                             ("runtime.rs", "pub fn f() -> u32 { @NAME@ }")):
            with self.subTest(name=name):
                files = {
                    "main.py": f"from pathlib import Path\ntext = Path({name!r}).read_text()\n"
                               "Path('generated').write_text(text.replace('@NAME@', '1'))\n",
                    name: source,
                }
                clean = {"status": "ok", "exit": 0, "evidence": ""}
                failure = {"status": "ok", "exit": 1, "evidence": "error: unexpected token"}
                with patch("gate._execute", side_effect=[[clean, clean], [failure], []]):
                    verdict = gate.gate(files, "", image="test")
                self.assertEqual("inconclusive", verdict["build"][0]["status"])
                self.assertFalse(feedback_inputs.base_signal(gate.feedback(verdict)))

    def test_dual_use_template_is_checked_as_runtime_source(self):
        files = {
            "main.py": "from pathlib import Path\nimport subprocess\n"
                       "text = Path('runtime.js').read_text()\n"
                       "Path('generated.js').write_text(text.replace('@VALUE@', '1'))\n"
                       "subprocess.run(['node', 'runtime.js'])\n",
            "runtime.js": "const value = @VALUE@;",
        }
        self.assertEqual(set(), gate._unexpanded_templates(files))
        files["main.py"] = files["main.py"].replace("'node', 'runtime.js'", "'node', 'generated.js'")
        self.assertEqual({"runtime.js"}, gate._unexpanded_templates(files))
        files["client.js"] = "import './runtime.js';"
        self.assertEqual(set(), gate._unexpanded_templates(files))

    def test_keyword_invocation_is_evidence_of_runtime_use(self):
        for name, invocation in (("runtime.js", "subprocess.run(args=['node', 'runtime.js'])"),
                                 ("runtime.py", "subprocess.run(args=[sys.executable, 'runtime.py'])")):
            with self.subTest(name=name):
                files = {"main.py": f"from pathlib import Path\nimport subprocess, sys\n"
                                    f"text = Path({name!r}).read_text()\n"
                                    "Path('generated').write_text(text.replace('@VALUE@', '1'))\n"
                                    + invocation + "\n",
                         name: "value = @VALUE@"}
                self.assertEqual(set(), gate._unexpanded_templates(files))

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_emitted_template_is_checked_without_raw_marker_exemption(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "template.js").write_text("const value = @VALUE@;")
            generator = "from pathlib import Path\n" + (
                "text = Path('template.js').read_text()\n"
                "Path('emitted.js').write_text(text.replace('@VALUE@', '1'))\n"
            )
            for replacement, expected in (("1", "ok"), ("@VALUE@", "caught")):
                with self.subTest(replacement=replacement):
                    (root / "main.py").write_text(generator.replace("'1'", repr(replacement)))
                    subprocess.run([sys.executable, "main.py"], cwd=root, check=True, timeout=5)
                    emitted = {"emitted.js": (root / "emitted.js").read_text()}
                    self.assertEqual(set(), gate._unexpanded_templates(emitted))
                    _, argv = gate._build_commands(emitted)[0]
                    result = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=5)
                    verdict = gate._build_verdict("emitted.js", argv, {
                        "status": "ok", "exit": result.returncode, "evidence": result.stderr})
                    self.assertEqual(expected, verdict["status"])

    def test_build_report_reaches_refinement(self):
        clean = {"status": "ok", "exit": 0, "evidence": ""}
        broken = {"status": "ok", "exit": 1, "evidence": "SyntaxError: unexpected token"}
        with patch("gate._execute", side_effect=[[clean, clean], [broken], []]):
            verdict = gate.gate({"main.py": "pass", "worker.js": "const = ;"}, "", image="test")
        feedback = gate.feedback(verdict)
        self.assertTrue(feedback_inputs.base_signal(feedback))
        self.assertEqual("caught", feedback["build"][0]["status"])

    def test_project_specific_build_is_not_silently_credited(self):
        clean = {"status": "ok", "exit": 0, "evidence": ""}
        with patch("gate._execute", side_effect=[[clean, clean], []]):
            verdict = gate.gate({"main.py": "pass", "go.mod": "module example",
                                 "worker.go": "package worker"}, "", image="test")
        self.assertEqual("inconclusive", verdict["build"][0]["status"])
        self.assertFalse(feedback_inputs.base_signal(gate.feedback(verdict)))

    def test_missing_dependency_is_not_proof_of_compile_defect(self):
        result = gate._build_verdict("example.cpp", ["c++"], {
            "status": "ok", "exit": 1, "evidence": "fatal error: project.h: No such file or directory",
        })
        self.assertEqual("inconclusive", result["status"])

    def test_standalone_source_fixtures_with_available_compilers(self):
        # Trusted, autonomous fixtures only. Submitted programs compile inside
        # the offline container in gate(); these exercise the same compiler argv.
        fixtures = (
            ("node", "example.js", "const value = 1;", "const = 1;"),
            ("node", "example.mjs", "export const value = 1;", "export const = 1;"),
            ("sh", "script.sh", "printf ok", "if true; then"),
            ("bash", "script.bash", "values=(1 2)", "values=("),
            ("cc", "example.c", "int f(void) { return 1; }", "int f(void) { return missing; }"),
            ("c++", "example.cpp", "#include <vector>\nint f() { std::vector<int> v; return v.size(); }",
             "int f() { std::vector<int> v; return v.size(); }"),
            ("rustc", "example.rs", "pub fn f() -> u32 { 1 }", "pub fn f() -> u32 { missing }"),
            ("javac", "Example.java", "class Example { int f() { return 1; } }",
             "class Example { int f() { return missing; } }"),
            ("go", "example.go", "package example\nfunc f() int { return 1 }",
             "package example\nfunc f() int { return missing }"),
        )
        for tool, name, valid, invalid in fixtures:
            with self.subTest(language=tool, file=name):
                if not shutil.which(tool):
                    self.skipTest(f"{tool} is unavailable")
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    for source, expected in ((valid, "ok"), (invalid, "caught")):
                        (root / name).write_text(source)
                        _, argv = gate._build_commands({name: source})[0]
                        # Keep trusted test artifacts and caches in the temp directory.
                        argv = [str(root / Path(arg).name) if Path(arg).parent == Path("/tmp") else
                                str(root) if arg == "/tmp" else arg for arg in argv]
                        env = {**os.environ, "GOCACHE": str(root / "go-cache"),
                               "GOPATH": str(root / "go-path")}
                        run = subprocess.run(argv, cwd=root, env=env, capture_output=True,
                                             text=True, timeout=60)
                        result = gate._build_verdict(name, argv, {"status": "ok", "exit": run.returncode,
                                                                 "evidence": run.stderr})
                        self.assertEqual(expected, result["status"], result["evidence"])
