# Harder independent holdout

This second holdout was frozen before any model calls and is separate from the exercises that motivated the skill changes. Six realistic Python tasks generate eight stages. The theater and transfer ledger each receive an incremental change request only after the first candidate is produced. Later stages rerun earlier hidden checks in addition to the new checks.

The 59 checks per arm include order and precedence, transactional failures and retry, independent finite references, long chains, and large workloads. The fair allocation workload includes a billion-unit case and exact comparisons of weighted ratios. `tasks.json` has SHA-256 `045d66be587e527c467322a854f1e8eba6fb501c0b1f598ba23bc6c208775115`. The offline reference test validates all 59 expected outcomes. `profiles.json` freezes only the four guidance texts and usable rule instructions from V2 and V3, without historical comments or source data. The profile hashes in `results.json` identify the observed run.

## Run

With Python 3.11+, signed-in Codex CLI, and a prepared Docker image:

```sh
python3 -B benchmark/diagnostic_hard_holdout/run.py --jobs 6
```

All arms use GPT-6.2 Sol Medium, identical requirements and independent neutral judges scoring correctness, architecture, readability, and tests from 0 to 25. One accepted author sample per stage, except technical transport retries; rule details can be requested up to two at a time. The judge receives prior candidate code and tests on stage 2, without profile identifiers or requested-rule metadata. Own tests are analyzed by the judge; the hidden checks run in a non-root, memory/time/CPU-limited Docker container with no network. Output lives in the external cache `$HOME/.cache/timmy-diagnostic-hard-holdout`. Set `TIMMY_HARD_OUTPUT`, `TIMMY_HARD_IMAGE` and `TIMMY_HARD_DOCKER_DIR` as needed. The default local image is `python:3.12.13`; the observed run used Python 3.12.13 in `timmy-scb-diagnostic:20261217`. The strict runner resolves the actual local image ID and never pulls during grading. It validates fixture, model, profile, runner and image hashes on resume, stage lineage and exact executed-result counts; choose a fresh directory after changes.

## Observed comparison

| Profile | Stages | Official checks | Mean blind score /100 | Architecture /25 | Readability /25 | Tests /25 |
|---|---:|---:|---:|---:|---:|---:|
| Vanilla | 8 | 59/59 | 98.75 | 25.000 | 24.875 | 23.875 |
| V2 | 8 | 59/59 | 99.375 | 24.875 | 25.000 | 24.500 |
| V3 | 8 | 59/59 | 99.25 | 25.000 | 25.000 | 24.250 |

All three scored 25/25 correctness and passed every executable check, including the incremental tasks. V3 received a slightly higher architecture score than V2 because the V2 ledger reversal tracks related state in two synchronized collections. V2 received slightly higher test coverage scores. Both differences are within a pronounced ceiling effect and cannot establish a reliable superiority claim on this small sample. The benchmark was deliberately more complex than the initial six tasks but remained tractable for this model.

`results.json` contains the per-stage scores, sanitized findings, usage and profile fingerprints. The observed comparison completed before the stricter resume manifest was implemented. The archived results were then independently validated for exact check counts, boolean result fields, valid score ranges, and stage-to-stage prior hashes. No request IDs were present in prior-stage judge packets of the actual sequential run. Candidate code and all raw model receipts remain local. The current runner includes strengthened isolation and receipt validation for future runs.

```sh
python3 -B -m unittest discover -s benchmark/diagnostic_hard_holdout -p 'test_*.py'
python3 -B -m unittest discover -s benchmark -p 'test_holdout_integrity.py'
```
