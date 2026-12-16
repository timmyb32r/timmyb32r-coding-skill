# Python tasks in try01

A uses [code_search](https://github.com/gabeorlanski/scb-problems/tree/9cd9ca3a51c3d3e2a99d2488a25baf73a2204451/code_search) by Gabriel Orlanski. B uses [etl_pipeline](https://github.com/gabeorlanski/scb-problems/tree/9cd9ca3a51c3d3e2a99d2488a25baf73a2204451/etl_pipeline) by Devjeet Roy. Both come from the [Apache-2.0 release](https://github.com/gabeorlanski/scb-problems/blob/9cd9ca3a51c3d3e2a99d2488a25baf73a2204451/LICENSE) at commit `9cd9ca3a51c3d3e2a99d2488a25baf73a2204451`. The [try01 protocol](protocol.md) defines a local experiment using two checkpoints. Scores do not represent the full SlopCodeBench benchmark.

## Reproduce the harness checks

Use macOS with `sandbox-exec`, `curl`, Python 3.11+ and `uv`. From the repository root, run the following in a shell allowed to start sandboxed processes. These checks do not call a model.

```sh
cd benchmark/try01
export TRY01_TEST_SCB="$(mktemp -d)"
python3 -B -c 'import os, pathlib, scb; scb.prepare(pathlib.Path(os.environ["TRY01_TEST_SCB"]))'
python3 -B -m unittest -v test_scb
```

Preparation fetches four prompts, four test modules, three pytest helpers and six fixtures. It checks SHA-256 digests, repairs corrupted downloads on the next run and installs pinned pytest packages in the private cache. Keep this cache outside the checkout. The caller owns its cleanup. The Python interpreter is managed by `uv`. No reference solutions are fetched by the harness. A cached prompt or test with the wrong digest stops evaluation.

Each writer sees checkpoint 1. The maintainer receives the original requirements, the first answer and checkpoint 2. Only the entry point tokens in the original prompts change, to `main.py` and `python3 main.py`.

## Scoring and calibration

Each upstream pytest function has one vote, including functionality and error cases. For the original answer and for retention, use every checkpoint-1 function. For new behavior, run all checkpoint-2 functions and omit three that only test prior requirements.

| Task | Original | Retention | New | Omitted from new |
| --- | ---: | ---: | ---: | --- |
| A | 13 | 13 | 10 of 12 | Python regex, rejection of unsupported extensions |
| B | 41 | 41 | 31 of 32 | Normalization without `--execute` |

A's original exclusion case uses a text file. The new languages do not change its expected result. The omitted extension case checks a Python file and three extensions excluded under both specifications.

For calibration, each upstream `solutions/checkpoint_N` entry file was renamed to `main.py` in a temporary directory alongside its package. B also needed its JSON schema and `jsonschema==4.21.1` with dependencies in that directory. The four reference solutions passed every scored case under CPython 3.12.13, including both retention suites. A CLI exiting with status 1 and no output failed every case.

## Execution boundaries

Pytest runs the hash-verified suites in a separate temporary directory. Each answer runs under CPython 3.12.13 with an empty environment and a macOS sandbox. The CLI can read its submission, the inputs and runtime files. It cannot write files or use the network. The sandbox permits filesystem metadata reads. Upstream timeouts are 30 seconds per A invocation and 10 seconds per B invocation. A suite exceeding 180 seconds aborts grading. Startup failures and incomplete pytest reports also stop grading.

A separate 20-second check loads `test_main.py` using unittest. It permits temporary files in a private directory and Python subprocesses so tests can invoke the CLI. At least one test must pass and the suite must succeed. Missing, empty, entirely skipped and timed-out suites receive no testing credit. These checks limit access to host data but do not impose a hard memory or process quota. Use a disposable machine for hostile submissions.
