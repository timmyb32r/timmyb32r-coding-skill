# Independent Python holdout

Six tasks and 30 executable checks were written and frozen before generation. They are separate from the diagnostic failure corpus. The task file SHA-256 is `ec1327dcb0596a8f6fb2c3e7eb4550e85eca2513ab6f1d42ff4c1f3074e448d4`. `reference.py` independently validates expected results; it is not included in author prompts.

The three arms use the same GPT-6.2 Sol Medium model and instructions: vanilla, previous skill at `29e04dcf0b8351154d07439e44bd5af3401d9623`, and a snapshot of the current checkout. Skill arms can request up to two detailed rules. Authors return a Python solution plus self-tests. Independent judges receive only the requirements, anonymized candidate, self-tests and official check outcomes. They score correctness, architecture, readability and tests on 0–25 scales. Each arm has one attempt per task, excluding retries necessitated by technical runner errors. This is a small holdout, so its score difference is exploratory.

Run from the repository root with Python 3.11+, a signed-in Codex CLI, and Docker:

```sh
python3 -B benchmark/diagnostic_holdout/run.py --pilot --jobs 3
python3 -B benchmark/diagnostic_holdout/run.py --jobs 6
```

The runner stores private candidate/usage/judge receipts and pinned snapshots in an external cache directory (`$HOME/.cache/timmy-diagnostic-holdout`). Set `TIMMY_HOLDOUT_OUTPUT` to choose another private external directory. Use a fresh directory to compare modified profiles. `TIMMY_HOLDOUT_IMAGE` selects the local Python 3.12 Docker image (default `python:3.12.13`). The local experiment used `timmy-scb-diagnostic:20261217`, Python 3.12.13. On Colima, set `TIMMY_HOLDOUT_DOCKER_DIR` to a host directory shared with Docker; keep it private. Candidate execution uses a non-root identity, read-only filesystem, no network and limited resources.

The runner validates fixture and profile snapshots, model settings, runner and adapter hashes, the immutable Docker image and all result counts on resume. The model may produce a different solution on repetition. Saved summaries describe the observed run, not a guarantee of future performance.

## Observed comparison

| Profile | Official checks | Mean blind score /100 | Architecture /25 | Readability /25 | Tests /25 |
|---|---:|---:|---:|---:|---:|
| Vanilla | 30/30 | 98.67 | 25.00 | 24.83 | 23.83 |
| Previous | 30/30 | 99.67 | 25.00 | 24.83 | 24.83 |
| Revised V1 | 30/30 | 99.33 | 25.00 | 24.83 | 24.50 |
| Revised V2 | 30/30 | 100.00 | 25.00 | 25.00 | 25.00 |

All profiles achieved 25/25 correctness. V2 restores concise cues that V1 inadvertently removed, plus explicit entry-point and old/new behavior composition checks. It was generated as a separate arm after that revision. `results.json` contains individual anonymized judge findings and profile fingerprints. The comparison shows a small improvement in test quality and readability, with a pronounced ceiling effect. It does not establish an architecture gain or statistically reliable overall gain.

The first three pilot candidates were reused unchanged after fixing an unsupported Docker bind-mount location. Only their judges were repeated against corrected check results. The final V2 shift roster author succeeded after technical retries caused by tool use rejected by the model adapter. Failed technical calls are excluded from the available usage counts. Self-tests were reviewed by the independent judge; the 30 frozen tests were executed in Docker for each arm.
