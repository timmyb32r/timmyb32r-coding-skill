# Independent staged diagnostic

## Independent contract checks pilot

`contract_process.py` compares the skill before the December 21 contract changes with the current skill on three previously defined tasks from the separate confirmation corpus (`seat_inventory`, `timeline_labels`, `resource_routes`; five stages per arm). These tasks are outside the four SlopCodeBench families used to develop the changes. The pilot uses one repetition, hence it measures feasibility and provides directional evidence. It does not establish a general effect size.

Both arms make five model calls per stage: planning, authoring, review, revision, and blind design assessment. The updated arm's planning agent writes executable checks before seeing the new implementation. The author sees proposed tests, the reviewer sees only public diagnostics and candidate code, and earlier proposed checks carry forward. The reviewer can identify an unsupported or superseded expectation. The control receives planning notes and its own test results. Neither arm receives the official check results before the final candidate for that stage is saved. The grade counts cumulative official checks; self-tests and proposed checks are diagnostic only. Both author profiles include the main, POSD, language and quality guidance. This is a fixed-budget comparison of the combined new guidance and process, not a separation of those effects or the production multi-round review hook.

Run with a local Python 3.12 Docker image, using an absolute private output directory outside the checkout. The runner freezes task, profile, harness and image digests, and reuses model receipts with matching prompt hashes. Model receipts stay local. The current profile is the working checkout, so finish the skill build first.

```sh
python3 -B benchmark/diagnostic_independent/contract_process.py \
  --output "$(mktemp -d "$HOME/contract-process.XXXXXX")" --image python:3.12.13 --jobs 6
```

[Pilot results](contract_process_results.md) preserve the comparison, resource use and limitations.

Two disjoint Python fixture sets exercise implementation and subsequent requirement changes. Selection has six tasks, ten stages, and 36 new check statements. Confirmation has six different tasks, eleven stages, and 88 new check statements. Every stage runs its preceding checks again. Each arm uses the same tasks, author and judge instructions, model (GPT-6.2 Sol Medium), and independent repetitions.

Four frozen guidance arms are available: previous skill, V2, previous skill with an explicit contract cue and current rule details, and V2 with an implementation checklist cue. The profile builder reconstructs the historical base from its exact git revision and applies the retained V2 core and 16 changed rule instructions. The cue strings and exact file fingerprints are retained. The generated profile contains only guidance and usable rule instructions.

An author submission is evaluated on the first attempt. If the author explicitly requests up to two rule details, it may submit a revised candidate, separately evaluated and carried into the next stage. Fresh author sessions receive only the requirements, profile and preceding workspace. Judges see masked code, self-tests, preceding workspace and requirements, with no hidden-check scores or arm identity. Official correctness is the normalized fraction of cumulative checks passing, with equally weighted tasks. Architecture, readability and test quality each receive independent 0–25 scores. The summary includes fully green stages and paired task differences with a task-resampling bootstrap interval. These small-sample intervals are descriptive. A separate contained execution records the author self-tests when supplied.

## Offline verification

From this directory:

```sh
python3 -B -m unittest -v test_run
python3 -B selection/verify.py
python3 -B confirmation/reference.py
```

The two trusted references independently validate expected fixture outcomes. `selection/build_tasks.py` and `confirmation/build.py` generate their respective frozen task files. The profile test checks byte-for-byte reconstruction against the frozen SHA-256, including guidance and rule details. It also checks both task-file fingerprints.

## Run

Requires a signed-in Codex CLI, Python 3.11 or later, and a local Docker image (default `python:3.12.13`). Image identity, task and profile input hashes, model, effort, runner and helper code, and repeat count are frozen before the first sample. Choose a private output directory outside the checkout; resumptions require the same inputs and reuse complete receipts. If Docker cannot mount the default output path, supply a separate private, Docker-shared directory.

```sh
lab=$(mktemp -d)
python3 -B build_profiles.py --output "$lab/profiles.json"
python3 -B run.py --tasks selection/tasks.json \
  --profiles "$lab/profiles.json" \
  --output "$lab/selection-run" --repeat 2 --jobs 12
```

The selection run has 80 primary stage results across 48 independent chains with two repetitions. The confirmation task file can be run with the selected profile subset using the same runner. The raw candidate, author and judge receipts remain private; `summary.json` reports task-level aggregate results. The self-tests and hidden checks run as an unprivileged user in read-only, resource-limited network-disabled containers. Docker execution is bounded to two concurrent calls.

## Results

See [observed results](RESULTS.md) and [machine-readable aggregate](results.json).

To repeat only author self-test execution against completed private receipts, without new model calls, use:

```sh
python3 -B regrade_self_tests.py --source "$lab/selection-run" \
  --docker-dir /path/to/private/docker/shared/dir \
  --output "$lab/self-test-counts.json"
```

This command writes sanitized counts and preserves existing receipts. Self-tests execute in a separate Python module so their globals cannot overwrite grader variables.

For a separate public self-test repair experiment, use the same frozen tasks/profile subset and a private output root after completing confirmation. The command screens all snapshots, applies one attempt to each failed author test suite and only then reruns the hidden checks. It does not replace first-attempt results.

```sh
python3 -B repair_self_tests.py --source "$lab/confirmation-run" \
  --tasks confirmation/tasks.json --profiles "$lab/confirmation-profiles.json" \
  --output "$lab/confirmation-repair" --docker-dir "$lab/docker" --judge
```
