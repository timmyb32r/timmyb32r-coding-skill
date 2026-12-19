# Full diagnostic regression benchmark

The same 306 tasks and 466 stages as the diagnostic run are available. Exercism uses the pinned official test suites, with the fixed exclusion of the Go Paasio hardware-dependent runtime test `TestMultiThreaded` for both reference and candidate runs. SlopCodeBench uses all 36 sequential tasks. A stage receives its own arm's previous candidate, never the official answers, judge notes or earlier candidate's test log. Model sessions are separate and tool-free. The judge receives a masked packet with the requirement, before and after source and test results. Judge findings require verification against an actual contract before becoming regressions.

## Setup (macOS, Docker)

Use a directory outside the repository. Install Codex CLI, Go 1.26, Python 3.12+ with `tomllib`, `uv`, and Docker. Sign in to Codex CLI. The host adapters require macOS `sandbox-exec`; SlopCodeBench uses offline disposable containers. The runner assumes ordinary generated submissions, and is not an environment for executing deliberately hostile code.

```sh
export TIMMY_DIAGNOSTIC_SOURCES="$HOME/.cache/timmy-diagnostic"
mkdir -p "$TIMMY_DIAGNOSTIC_SOURCES/scb/upstream"
git clone https://github.com/exercism/python.git "$TIMMY_DIAGNOSTIC_SOURCES/external"
git -C "$TIMMY_DIAGNOSTIC_SOURCES/external" checkout d7173aa802eb07e9632c067df95422edd060bb3c
git clone https://github.com/exercism/go.git "$TIMMY_DIAGNOSTIC_SOURCES/extgo"
git -C "$TIMMY_DIAGNOSTIC_SOURCES/extgo" checkout 514d499c3d7ea7e9d03fc52fbe6774cbc6a5e0b3
curl -fL https://codeload.github.com/gabeorlanski/scb-problems/tar.gz/9cd9ca3a51c3d3e2a99d2488a25baf73a2204451 -o "$TIMMY_DIAGNOSTIC_SOURCES/scb/upstream.tgz"
(cd "$TIMMY_DIAGNOSTIC_SOURCES/scb" && echo '0dcdcc36e4381cc73a6a52b1c8fea6bb783e91941971c5dc043381fcf0273276  upstream.tgz' | shasum -a 256 -c - && tar xzf upstream.tgz --strip-components=1 -C upstream)
uv venv --python 3.12 "$TIMMY_DIAGNOSTIC_SOURCES/scb/.venv"
uv pip install --python "$TIMMY_DIAGNOSTIC_SOURCES/scb/.venv/bin/python" pyyaml==6.0.3
```

Run from this directory. Prepare Fx dependencies before sandbox execution (the dependencies are pinned by the original fixture).

```sh
python3 -B -c 'import exercises; fx, _, _ = exercises._graders(); fx.prepare(exercises.LOCAL_SOURCES / "data/cache/go")'
docker build -f Dockerfile --target full -t timmy-scb-diagnostic:20261217 .
docker build -f Dockerfile --target dynamic -t timmy-scb-dynamic:20261217 .
docker build -f Dockerfile --target translator -t timmy-scb-typescript:20261217 .
python3 -B -m unittest -q test_diagnostic test_slop
python3 -B diagnostic.py manifest
```

## Reproduce the four-profile comparison

Use one clean checkout of the committed updated repository to run every command and three separate checkouts for skill content. The original measurements used the V2 rules before the D47 example correction. Reverse that correction in both revised checkouts and rebuild their generated files, then apply the V3 profile patch to the V3 checkout. Keep these pending edits in the isolated checkouts for the duration of the experiment. The manifest records the commit and exact content digest.

From `benchmark/diagnostic` in the committed updated repository:

```sh
repo=$(git rev-parse --show-toplevel)
profiles=$(mktemp -d)
run_dir=$(mktemp -d)

baseline="$profiles/baseline"
current="$profiles/v2"
v3="$profiles/v3"
git clone --no-hardlinks "$repo" "$baseline"
git -C "$baseline" checkout --detach 29e04dcf0b8351154d07439e44bd5af3401d9623
for checkout in "$current" "$v3"; do
  git clone --no-hardlinks "$repo" "$checkout"
  git -C "$checkout" apply --reverse "$repo/benchmark/diagnostic/variant-v2-d47-correction.txt"
  make -C "$checkout" build
done
git -C "$v3" apply "$repo/benchmark/diagnostic/variant-v3.txt"
```

Keep the same toolchains and Docker image IDs. [The observed environment](environment.lock.json) records the measured image digests, architecture and pinned Python dependency lists used by the Dockerfile. Building on another platform or with different system packages can produce different image IDs; the benchmark rejects a comparison that mixes image IDs. Match Docker CPU and memory resources and the per-process grading limit across the four profiles. The full comparison used 8 CPUs, 16 GiB and one concurrent container grade per process. First run a pilot in a separate receipt directory:

```sh
python3 -B diagnostic.py pilot --arm current --skill-root "$current" \
  --output "$run_dir/pilot" --jobs 3 --container-jobs 1
```

Generate the eight full-scope receipt roots that the aggregate expects. `host` covers Exercism Go, Exercism Python and Uber Fx, while `slop` covers the 36 SlopCodeBench chains. V2 and V3 both use the `current` arm in their manifests, with distinct skill checkouts and output names.

```sh
run_profile() {
  arm=$1
  checkout=$2
  label=$3
  for scope in host slop; do
    python3 -B diagnostic.py all --arm "$arm" --skill-root "$checkout" \
      --group "$scope" --output "$run_dir/$label-$scope" \
      --jobs 12 --container-jobs 1 || return
  done
}
run_profile vanilla "$repo" vanilla
run_profile baseline "$baseline" baseline
run_profile current "$current" current
run_profile current "$v3" v3-full
```

### Run on DeepSeek via deepclaude

The author and judge calls go through one model client per run. Set `TIMMY_CLIENT=deepclaude` to generate and judge with Claude Code pointed at DeepSeek, as the `deepclaude` wrapper configures it: endpoint `https://api.deepseek.com/anthropic`, main model `deepseek-v4-pro`, subagents `deepseek-v4-flash` (the wrapper also forces effort max; the harness passes its own `--effort`). The client reads credentials the same way: `ANTHROPIC_AUTH_TOKEN` or `DEEPSEEK_API_KEY`, and honors explicit `ANTHROPIC_BASE_URL`. `TIMMY_MODEL` overrides the default main model. The run commands above apply; the manifest records the client, the resolved endpoint, the model and the `claude` version. All calls run tool-free (`--tools ""`). The pinned [corpus](corpus.json) and its comparisons expect `gpt-6.2-sol`; a deepclaude series needs its own receipt roots with the matching model and effort, or a corpus that fits. The scheduler never reads the Codex weekly quota for this client and prints `QUOTA manual` — watch spend yourself, e.g. run the pilot first and check the provider dashboard. A deepclaude run is a separate series: author receipts and manifests are not interchangeable with Codex runs; `--reuse-authors`, the preflight source and `retry_delta` all reject a client or endpoint mismatch.

```sh
export TIMMY_CLIENT=deepclaude
export DEEPSEEK_API_KEY=...
python3 -B diagnostic.py pilot --arm current --skill-root "$current" \
  --output "$run_dir/pilot-deepseek" --jobs 3 --container-jobs 1
```

Each process parallelizes independent task chains. The four `run_profile` calls can also run independently, subject to the available quota, memory and CPU budget. Each process resumes completed stages and stops on exhausted or unavailable weekly quota. For additional parallelism, split an arm and scope across disjoint task lists with repeated `--task` flags and distinct private shard outputs. Once the shard writers stop, [merge them](compare_full.md#merging-disjoint-task-shards) into the same full-scope root name as above. The merger checks identities, task scope and original receipt bytes. Keep all four profiles under comparable grading conditions.

Use `--group` or repeated `--task` flags to narrow the experiment. Keep these options and the output path unchanged on resume. To retry only selected task IDs in an existing run, add repeated `--resume-only TASK` flags to the original command. These flags affect scheduling only and do not alter the manifest. If the original run has a task filter, it is restored when no `--task` flags are supplied. All other run-defining options and the frozen driver must still match. An out-of-scope task is rejected, and an incomplete requested task yields a nonzero exit status. For example, replay all checkpoints of `scb-circuit-eval` with `--task scb-circuit-eval`. Run task chains from the start to preserve each arm's ancestry. Never use judge notes or hidden tests in the generation prompt. Keep all raw outputs private and outside the repo. `compare.py` reports only matched completed stages; differing manifests are rejected. Finding counts are diagnostic signals, not an objective architecture score. Explicitly adjudicate false positives and verify defects before making causal or design claims. The 306-task set was used to develop the improvements; use an additional held-out corpus to estimate generalization.

To replay the failed-stage subset with full preceding chains, see [regressions](regressions.md). See the [original corpus index](corpus.md) for all 466 stages and the distinction between official failures and unverified judge findings.

## Independent design and review assessments

`design_compare.py` selects all SlopCodeBench final checkpoints, the original Uber Fx task, and 12 tasks for each Exercism language by SHA-256 rank of the task ID. Selection is fixed without looking at outcomes. Judges receive all three anonymous solutions with prior snapshots and contract, with official test scores withheld. They score four architecture properties on the same 0–4 scale. The report also separates cases in which all three submissions passed their official checks. Like `review_eval.py`, this runner is frozen to the Codex client and rejects `TIMMY_CLIENT=deepclaude`.

`review_eval.py` runs the 36 [paired review cases](../../bench/diagnostic_review_cases.json) using the same three profiles. The judge cannot see their mapping to the profiles. To repeat the fixed review experiment:

```sh
run_dir=$(mktemp -d)
python3 -B review_eval.py "$run_dir/review" --baseline "$baseline" --current "$current"
```

In the completed run, the rubric initially counted 11 unsupported claims across all arms. Independent examination and executable counterexamples showed that all were real issues missing from the rubric. One intended correct example accepted a multibyte buffer and returned the wrong number of bytes. The [adjudication](review_adjudications.json) adds five defects consistently across all arms and identifies the original assessed claims by digest. `adjudicate_reviews.py` recomputes the amended score; these historical claim mappings cannot be reused for a different run.

| Profile | Detected / 23 | Unsupported claims | Repeat claims | Clean examples with an unsupported claim / 17 |
|---|---:|---:|---:|---:|
| Vanilla | 22 | 0 | 5 | 0 |
| Previous | 21 | 0 | 3 | 0 |
| Revised V2 | 22 | 0 | 3 | 0 |

This small regression set does not establish a lower real-world false-positive rate. It does show why a judge's zero/unsupported label needs adjudication before training against it.

Use the [consolidated comparison](compare_full.md) for all six run directories and the optional corrected DAG grades.

Use `--container-jobs` to cap simultaneous Docker grades per process according to the VM resources. The run manifest records Docker CPU count, memory, image digests and the per-process grading limit. Reusing saved authors is supported after a grader or VM change: start fresh output directories with the same profile and `--reuse-authors` for the old run, and regrade all candidates under the new conditions. A regrade requires matching author protocol and compatible saved candidates for every requested stage; missing or changed receipts are rejected. Legacy receipts without an author protocol identity can be regraded with their original frozen driver. The current runner rejects their reuse, while historical read-only reports remain available. Never combine old-resource and new-resource grades inside a comparison.

For long SlopCodeBench chains, use `authors` mode in a separate private receipt directory and `all --reuse-authors "$author_run" --wait-authors` in the grading directory. The author can generate later checkpoints as soon as the preceding candidate is available. The grading process verifies the exact input, skill identity and author protocol before reusing a candidate. It waits for the corresponding immutable author receipt, then runs the same official checks and blind review. Both directories retain their respective manifests and can resume independently. To continue generation from a partial compatible source, explicitly use `authors --reuse-authors "$previous_run" --allow-missing-authors`. This allows generation only for missing candidates, with incompatible existing inputs or candidates still rejected. Keep the same task selection and run options when restarting each process.

If a direct SlopCodeBench author repeatedly times out while returning a complete workspace, `retry_delta.py RUN TASK CHECKPOINT --skill-root CHECKOUT` permits a technical recovery with explicit edits. It requires two recorded full-snapshot timeouts at the same checkpoint, validates the public input and source binding, holds the run lock and records the changed author transport. Strict candidate reuse cannot generate a delta. Keep recovered transport visible when interpreting the comparison.

The [profile variants](variants.md) include a controlled preflight experiment that separates extra contract reasoning from actual loading of detailed rules.

The [independent preflight controls](../diagnostic_preflight/README.md) include a harder and a new holdout, plus the 12 known host tasks. The [witness repair experiment](WITNESS_REPAIR.md) separates feedback-assisted corrections from first-attempt scores and requires preservation of previously passing official test identities.

The [complete comparison](RESULTS.md) contains all four profiles and 1,864 first submissions. After completing the eight full-scope roots, run the two independent architecture comparisons and regenerate the sanitized [aggregate](results.json):

```sh
python3 -B design_compare.py "$run_dir/design-comparison" \
  --vanilla "$run_dir/vanilla-host" "$run_dir/vanilla-slop" \
  --baseline "$run_dir/baseline-host" "$run_dir/baseline-slop" \
  --current "$run_dir/current-host" "$run_dir/current-slop"
python3 -B design_compare.py "$run_dir/design-v3-comparison" \
  --vanilla "$run_dir/vanilla-host" "$run_dir/vanilla-slop" \
  --baseline "$run_dir/baseline-host" "$run_dir/baseline-slop" \
  --current "$run_dir/v3-full-host" "$run_dir/v3-full-slop"
python3 -B diagnostic_results.py "$run_dir" \
  --design-v2 "$run_dir/design-comparison" \
  --design-v3 "$run_dir/design-v3-comparison" > "$run_dir/results.json"
```
