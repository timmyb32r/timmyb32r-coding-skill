# Controlled contract-preflight and rule retrieval experiment

This experiment tests a mechanism rather than a new wording of the coding rules. Optional progressive disclosure in the earlier Host author protocol requested no detailed rules in 270 V2 and 43 V3 author receipts. Here a separate preflight call extracts observable public contracts, ambiguities, and independent test scenarios, then requests 2–4 valid distinct detailed rule IDs from the existing V3 Index.

## Arms

- **Direct V3** uses the existing code-writing protocol and optional detail requests.
- **Preflight only** supplies the contract and test summary to the author; detailed rule instructions are omitted.
- **Preflight + details** supplies that same summary and the selected A instructions from V3.

All calls use GPT-6.2 Sol Medium. The two preflight arms use the same author prompt except for the list of retrieved instructions. The preflight receipt is cached by the exact stage requirements and prior candidate code/test content, so an identical first-stage input shares a single preflight between arms. Later stages use their own actual candidate ancestry. Rules must be valid, distinct and actually present in the frozen profile; invalid preflight packets are rejected. The judge never receives a profile, preflight summary, rule IDs, or arm name.

Two suites were frozen before author generation:

- **Hard:** the existing eight-stage, six-task holdout, reused without alteration. The direct V3 results are historical; the two preflight arms are fresh. The hard task SHA-256 is `045d66be587e527c467322a854f1e8eba6fb501c0b1f598ba23bc6c208775115`.
- **New:** four previously untested tasks covering nested redaction, weighted maintenance scheduling, as-of invoice aging and immutable snapshot pagination. All three arms are fresh. The task SHA-256 is `1f56a0c06fc8e3b0dbd9bbce16ed39efb7792909cbe8bbcc10665bcce6d9ad31`. Independent reference code verifies each expected outcome without model calls.

The original author and evaluator protocols are reused. The hidden executable checks run in a non-root, network-disabled, resource/time-limited Docker container. The independent judge grades correctness, architecture, readability and test quality out of 25 each. Own tests are reviewed by the judge and are not independently run. The same hidden checks apply to every arm. This small experiment is exploratory; it cannot establish a statistically reliable general superiority claim.

## Reproduce

From repository root, with Python 3.11+, signed-in Codex CLI, and locally prepared Python 3.12 Docker image:

```sh
python3 benchmark/diagnostic_preflight/run.py --suite hard --jobs 6
python3 benchmark/diagnostic_preflight/run.py --suite new --jobs 6
```

Runs are stored by default outside the checkout in `$HOME/.cache/timmy-diagnostic-preflight`, separated by suite. Override `TIMMY_PREFLIGHT_OUTPUT`, `TIMMY_PREFLIGHT_DOCKER_DIR` (a Docker-shared directory for Colima) and `TIMMY_PREFLIGHT_IMAGE` as needed. The runner resolves the immutable image ID, freezes all relevant inputs in a manifest and validates preflight/result identity and ancestry on resume. It will not reuse receipts after changes to the task, runner, model, profile or image. Use a fresh directory after changing inputs. Both suites use the same frozen profile from `benchmark/diagnostic_hard_holdout/profiles.json`.

```sh
python3 -B -m unittest discover -s benchmark/diagnostic_preflight -p 'test_*.py'
```

Offline checks validate fixture expectations, valid distinct rule IDs, identical preflight reuse under concurrent requests, author prompt isolation, and the independent Host regression witnesses. Raw candidates and model logs remain in the private run directories.

## Observed results

| Suite | Arm | Official checks | Mean score /100 | Correctness /25 | Architecture /25 | Readability /25 | Tests /25 | Activated details |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Hard | Direct V3 (earlier run) | 59/59 | 99.25 | 25 | 25 | 25 | 24.25 | 0 |
| Hard | Preflight only | 59/59 | 99.25 | 25 | 25 | 24.875 | 24.375 | 0 |
| Hard | Preflight + details | 59/59 | 99.50 | 25 | 25 | 24.75 | 24.75 | 32 |
| New | Direct V3 | 28/28 | 99.00 | 25 | 25 | 24.75 | 24.25 | 0 |
| New | Preflight only | 28/28 | 99.25 | 25 | 25 | 25 | 24.25 | 0 |
| New | Preflight + details | 28/28 | 99.25 | 25 | 25 | 25 | 24.25 | 16 |

All executable checks passed. The retrieval mechanism completed **48 valid rule activations** across 12 detail-arm stages; none were requested by the direct arms. Preflight-only and preflight-plus-details were identical in official correctness and design scores. On the hard suite retrieval modestly improved judge-assessed test quality compared with preflight only, with a small readability tradeoff. On the new suite both preflight arms achieved exactly the same group scores. Thus forced retrieval establishes that the rules enter the author context, but does not yet demonstrate a reliable quality gain beyond an extra contract-first preflight on an independent suite. The tested tasks remain near the scoring ceiling.

The hard suite used 10 distinct preflight calls, six shared between arms; the new suite used four distinct preflight calls, all shared. In total the new experiments recorded 70 successful model receipts (42 hard, 28 new), including the preflight calls; usage counts exclude transport calls without saved receipts. Model receipts, candidate hashes, stage ancestry, actual requested/activated IDs and executed-result schemas were independently verified. `results.json` contains aggregate and per-stage scores plus manifest fingerprints. Historical run manifests use the original experiment drivers; the published runner additionally verifies the preflight packet digest on resume and uses the same logic without retaining raw candidates in the repository.


## Targeted Host control

A separate control compared Direct V3, preflight-only and preflight-plus-details on 12 previously diagnosed Host tasks. This is a targeted regression sample, not the independent holdout above.

| Arm | Official checks | Fully green tasks | Own-test failures |
|---|---:|---:|---:|
| Direct V3 | 220/299 | 6/12 | 2 |
| Preflight only | 212/299 | 5/12 | 3 |
| Preflight + details | 243/299 | 6/12 | 2 |

The apparent retrieval gain is dominated by resolving the conflicting linked-list generic signature (+35 checks). Details also loses two matrix checks involving an unspecified blank-row convention and ten socket checks because the implementation discards the wrapped context-manager exit protocol. Independent witnesses pass a real buffered-file scenario in all three arms, distinguishing fixture assumptions from the verified socket regression. All three own Paasio test suites pass in an isolated runtime with a bounded writable temporary directory. The original host sandbox did not permit that resource.

The detailed [Host audit](host_analysis/analysis.md) classifies every observed loss, records the input/grade/candidate/finding digests, and includes the independently reproduced I/O witnesses. To replay those witnesses against one diagnostic run, prepare the pinned sources and sandbox prerequisites in [the diagnostic README](../diagnostic/README.md), then run:

```sh
python3 benchmark/diagnostic_preflight/host_analysis/replay.py \
  --run /path/to/diagnostic-host-run \
  --scratch /path/to/private-docker-shared-directory
```

The command returns structured statuses and hashes. The shared restricted runtime handles candidate code; the runner exits nonzero when a witness fails or is unavailable. The independent holdouts and targeted control support retaining V3's normal on-demand workflow, while leaving source-anchored preflight as an experimental mechanism for substantial contract-heavy tasks. They do not establish that requiring a separate preflight on every task improves code quality.
