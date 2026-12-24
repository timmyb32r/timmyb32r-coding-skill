# Full diagnostic regression benchmark

For new comparisons on the four audited SlopCodeBench families, the [clarification variant v4](slop_clarifications.md) makes the ambiguous contracts explicit for every participant. Run it as a separate benchmark with `TIMMY_SCB_CLARIFICATIONS=v4`. Keep original historical runs and independent holdouts on their original contracts.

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

### Run on DeepSeek via DeepSeek Harness

Set `TIMMY_CLIENT=dsh` to use the official [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (tested with `@deepseek-ai/dsh` version `0.3.0-rc.4`; install with compatible Node.js and ensure `dsh --version` works). Provide `DEEPSEEK_API_KEY`. The default model is `deepseek-v4-pro`; override it with `TIMMY_MODEL`. The default endpoint is `https://api.deepseek.com/anthropic` (the DSH provider's native Messages route); `DEEPSEEK_BASE_URL` can override it with a compatible endpoint. The diagnostic medium reasoning profile maps to DeepSeek high. Each sample has an isolated DSH home and workspace, a fixed model, disabled tool providers and telemetry; the driver rejects unexpected tool events, incomplete turns, malformed answers, or missing usage before writing receipts. Usage totals include cache reads and writes. The manifest records the client, endpoint, model, effort and DSH version. No Codex quota is read. Start with a pilot and track provider spend. Old DeepClaude/native API receipts remain historical records and cannot be resumed with DSH.

```sh
export TIMMY_CLIENT=dsh
export DEEPSEEK_API_KEY=...
python3 -B diagnostic.py pilot --arm current --skill-root "$current" \
  --output "$run_dir/pilot-dsh" --jobs 3 --container-jobs 1
```

Each process parallelizes independent task chains. The four `run_profile` calls can also run independently, subject to the available quota, memory and CPU budget. Each process resumes completed stages and stops on exhausted or unavailable weekly quota. For additional parallelism, split an arm and scope across disjoint task lists with repeated `--task` flags and distinct private shard outputs. Once the shard writers stop, [merge them](compare_full.md#merging-disjoint-task-shards) into the same full-scope root name as above. The merger checks identities, task scope and original receipt bytes. Keep all four profiles under comparable grading conditions.

Use `--group` or repeated `--task` flags to narrow the experiment. Keep these options and the output path unchanged on resume. To retry only selected task IDs in an existing run, add repeated `--resume-only TASK` flags to the original command. These flags affect scheduling only and do not alter the manifest. If the original run has a task filter, it is restored when no `--task` flags are supplied. All other run-defining options and the frozen driver must still match. An out-of-scope task is rejected, and an incomplete requested task yields a nonzero exit status. For example, replay all checkpoints of `scb-circuit-eval` with `--task scb-circuit-eval`. Run task chains from the start to preserve each arm's ancestry. Never use judge notes or hidden tests in the generation prompt. Keep all raw outputs private and outside the repo. `compare.py` reports only matched completed stages; differing manifests are rejected. Finding counts are diagnostic signals, not an objective architecture score. Explicitly adjudicate false positives and verify defects before making causal or design claims. The 306-task set was used to develop the improvements; use an additional held-out corpus to estimate generalization.

To replay the failed-stage subset with full preceding chains, see [regressions](regressions.md). See the [original corpus index](corpus.md) for all 466 stages and the distinction between official failures and unverified judge findings.

## Independent design and review assessments

`design_compare.py` selects all SlopCodeBench final checkpoints, the original Uber Fx task, and 12 tasks for each Exercism language by SHA-256 rank of the task ID. Selection is fixed without looking at outcomes. Judges receive all three anonymous solutions with prior snapshots and contract, with official test scores withheld. They score four architecture properties on the same 0–4 scale. The report also separates cases in which all three submissions passed their official checks. Like `review_eval.py`, this runner is frozen to the Codex client and rejects `TIMMY_CLIENT=dsh`.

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

## Public-feedback pilot

[Experiment specification](feedback_spec.md) defines a paired refinement of the same draft at each checkpoint. The control receives all public requirements and the draft. The treatment additionally receives the public gate verdict. Both receive one independent call in the same model configuration. Four chains, three profiles and three independent repeats yield 189 pairs, 378 refinement calls and 567 evaluated snapshots including drafts. Subsequent checkpoints keep the original draft ancestry.

### Static and compiler checks

The public gate compiles Python files in the pinned grading image and imports
the entry point. Install Ruff on the host for an additional check of undefined
names and unbound locals (F821 and F823), including code reached only inside a
function or a sibling module. Ruff receives source on stdin with isolated
configuration and caching disabled; candidate code is never executed on the
host. Its version is part of the pilot manifest. Explicit dynamic bindings and
source templates read and rewritten by a generator produce inconclusive
static findings when the name cannot be resolved without execution. The same
rule applies to compiler failures on confirmed, unexpanded source templates.
Compile the emitted artifact through the public generator interface; direct
runtime sources retain their normal checks.

The same gate invokes supported compilers inside the offline container:
Node syntax checks, shell syntax checks, standalone C/C++, Go, Rust and Java
compilation, and TypeScript checks with a standalone or root tsconfig contract.
Compiler commands are independent within a bounded sequence. Missing tools,
external dependencies and sources requiring project-specific flags are reported
as inconclusive. The gate preserves the original public invocation sequence
and reports binding/import crashes in documented examples. A clean static
check does not establish runtime correctness: compile and exercise generated
artifacts through their public interfaces and run the project's own build and
tests when those commands are known.

Standalone Go builds compile the package for the current target, respecting
platform suffixes and build constraints. Other platforms and optional tags
require their own build configuration.

Run the portable regression fixtures with `python3 -B -m unittest -v test_gate`
from this directory. They exercise real locally available compilers on trusted
positive and negative inputs and verify that an environment limitation is
distinguished from a defect. The same isolated Docker path can be checked with:

```sh
TIMMY_DIAGNOSTIC_SOURCES=/path/to/prepared-sources python3 -B - <<'PYTHON'
import gate
files = {
    "main.py": "pass",
    "worker.py": "def encode(value):\n    return json.dumps(value)\n",
    "worker.js": "const = ;",
    "worker.cpp": "int f() { return missing; }",
    "worker.rs": "pub fn f() -> i32 { missing }",
}
result = gate.gate(files, "", image="timmy-scb-dynamic:20261217")
print(gate.feedback(result))
PYTHON
```

This fixture passes Python syntax and entry import while the static check
reports the missing binding in `worker.py`. JavaScript, C++ and Rust errors
are detected if their respective tools are available. The previously pinned
TypeScript image can be checked the same way using
`image="timmy-scb-typescript:20261217"` and
`"worker.ts": "export function f(): number { return missing; }"`.

A read-only Ruff replay over the 189 archived drafts identified two confirmed missing imports in the generator implementation. One was already flagged by the preceding public gate; the other is additional evidence. No officially green draft was flagged as a definite static failure after distinguishing explicit generated bindings from unresolved names. Twenty-one red drafts and one green draft had at least one inconclusive static finding. Combining the observed static flags with the archived three-method gate gives 7 of 120 red drafts with a signal (previously 6). This is a retrospective union; it does not measure repair gains or the additional compiler checks on this entire corpus.

### Offline verification

From this directory, run:

```sh
python3 -B -m unittest -v test_feedback_inputs test_feedback_report test_feedback_run
````

The original historical candidates have also been replayed in the pinned offline Docker grader. The results match their recorded official scores:

| Original profile | Task | Checkpoint | Passed | Public evidence |
| --- | --- | ---: | ---: | --- |
| V2 | file-query-tool | 2 | 0/50 | Missing entry file, import fails |
| V3 | dynamic-buffer | 1 | 0/30 | Syntax check and import fail |
| V3 | circuit-eval | 3 | 1/205 | Import fails |
| V3 | mvvault | 2 | 34/67 | Previous `init <name> <url>` command fails |

The detailed grader reproduces all four scores, with 352 distinct checkpoint-scoped test identities in total. It uses the xunit1 JUnit format to retain module paths even when pytest emits an empty classname and repeated names across modules. The reconstructed stand check also passes, including the 37/37 healthy reference. Raw candidates and logs are private. Regrade the original comparison under the final grader before starting a new model series as required by the specification.

### Public replay of the original 189 first submissions

From a clean clone, run this from the repository root with Python 3.12+ (venv and pip),
curl, tar and Docker. Use a disposable machine. The setup downloads dependencies and
the pinned upstream revision. The candidate containers run offline. No model account,
private archive or API key is required.

```sh
sh benchmark/diagnostic/public189.sh
```

By default the public and historical registrations run the full G–M gate.
Use `--legacy` to reproduce the original gate with Q4/Q5. The explicit
`--coverage-seventh` registration remains equivalent to the default. Older
coverage flags still select their respective experiments. Changing the mode
requires a new plan and output directory.

Pass `--contributions` to the script for a per-component report. To inspect an
existing capture without rerunning anything, add it to the summary command:

```sh
python3 -B public189.py --summarize "$work/results" --contributions
```

The report counts distinct drafts with signals for each component. For an
addition, `standalone` is the change from the base gate when adding it alone.
`marginal` is the difference between the full gate and the same gate without
that addition. Counts can overlap. A zero for an inadmissible check is not
evidence of effectiveness. The assessment command in `gate_replay.py` also
accepts `--contributions` for the same signal breakdown.

The script prints the private temporary directory, runs the selected gate and writes
observations and blind packets under `results/`. It separately reruns all 189 official
grades. The gate uses the frozen grades to keep the comparison population fixed. On an interruption, keep the same checkout, tool versions, images
and directory. Activate the environment and repeat the capture and summary:

```sh
cd benchmark/diagnostic
export TIMMY_SCB_SOURCE="$work/scb"
. "$TIMMY_SCB_SOURCE/.venv/bin/activate"
python3 -B gate_replay.py --plan "$work/plan.json" --output "$work/results" --capture-only
python3 -B public189.py --summarize "$work/results"
```

Set `work` to the printed directory first. If interrupted before registration, use the
registration command below first. For a different gate version use a new directory.
The original official counts are 15,254/16,569 with 69 green and 120 red drafts.
The script checks that each draft keeps its red/green group, total and skipped counts
and prints both scores for every difference. For exact score equality run
`python3 -B public189.py --jobs 4` in the same environment. That command exits nonzero
on any difference. File Query Tool has [known variability](feedback_results.md).
Repeated tests on unchanged submissions have changed individual ordering and Parquet
outcomes. Keep the original grades for the historical comparison.
The gate capture is a new measurement. Its summary reports the number of drafts
with at least one signal, separately for red and green, for the base and full gate. It needs independent review of its own packets
before claiming confirmed detections. Use the same `--verdicts` and `--attribution`
steps as for the historical archives. A blocked calibration is visible in the output.

[public189](public189/) contains the first file trees from four SlopCodeBench families
(21 checkpoints × three profiles × three repeats), the screened public bank of 50
witnesses and 35 method checks and the official counts. The manifest binds the file
trees and full inputs. The loader reconstructs the latter from the pinned public
specifications and preceding submissions. The original R1/R2/R3 reader validated
the input chains, bank and grade identities before export. The sorted public pairs
have canonical SHA-256 `702c6e0f165a1ef04ad5c97487d10e5b9937fc262894b3a04c3570b407136af0`.
The original [SlopCodeBench repository](https://github.com/gabeorlanski/scb-problems)
provides the task texts, tests, reference implementations and license separately.

For a new experiment with the same historical population, use a fresh plan and output
outside the checkout. The registration supports the same coverage switches as the
archive reader. Both registrations default to G–M. The published population is
historical development data. It cannot replace the independent families, later
pilots or private judgments in the combined report.

```sh
python3 -B gate_replay.py --register-public --plan "$work/plan.json" --jobs 4
python3 -B gate_replay.py --plan "$work/plan.json" --output "$work/results" --capture-only
```

### Replay the Quality Gate once

The [implementation plan](quality_gate_plan.md) separates local verification, the
registered diagnostic replay, and any later paid repair experiment. The replay
uses the saved first submissions and a frozen public bank. It stores one receipt
per check, then calculates standalone and marginal coverage from those receipts.
It counts the officially green drafts as well as the red drafts.
Full historical registrations mark the data as `development`. This lets the
replay record available signals and calibration gaps even when the portfolio
is incomplete. These results are descriptive. For the original Q4/Q5
experiment, register with `--legacy`.

The [coverage analysis](quality_gate_coverage_plan.md) explains the results
through round M. The [G0–G9 tasks](quality_gate_coverage_tasks.md) describe
the earlier protocol. The [N0–N9 specification](quality_gate_coverage_spec.md)
defines a proposed experiment. It requires evidence of additional detections
on separate calibration families before a single paired evaluation on new
families. The registration flags below cover implemented modes through M.
Readiness receipts identify unfinished obligations.

Without an archive or Docker, run `python3 -B gate_replay.py --local-calibration`
from this directory. This measures the new JSON-count and resume checks on the
bundled independent implementations, valid alternatives and explicit mutations.
It reports detection and clean-run counts without claiming coverage of the
historical population.

With the original R1 author archive, R2 archive and R3 method archive extracted
to private directories, use a new registered plan:

```sh
python3 -B gate_replay.py --register-historical "$R2" --r1 "$R1" --r3 "$R3" --plan "$plan"
python3 -B gate_replay.py --plan "$plan" --output "$run_dir"
```

The registration pins the original plans and the supplied public bank, and
resolves old archive paths against the supplied archive roots without editing
the original receipts. The replay
requires the original archived sources, the pinned SCB release and local images.
It screens the public bank before running the candidates. A completed replay
saves `observations.json`, `blind-packets.json` and versioned reports under
`reports/`. For a blinded assessment, record verdicts by packet ID with
`verdict` (confirmed, false_positive or inconclusive) and reviewed `phase`
(semantic, execution or unknown). Load those verdicts using
`--verdicts "$verdicts"` with the same plan and output. Completed observations
are reused. Keep every input, receipt and verdict file outside Git.

### Register the G0–G9 coverage mode

Use the same archive registration with `--coverage`; this selects the versioned
public scenario portfolio, contract-bound evidence and the cumulative registry.
It preserves the original control bank and Q4/Q5 adapters. For example, from a
private working directory with the source checkout configured:

```sh
python3 -B gate_replay.py --register-historical "$R2" --r1 "$R1" --r3 "$R3" --plan "$plan" --coverage --jobs 4
python3 -B gate_replay.py --plan "$plan" --output "$run_dir"
```

The run first registers the public witness sequence and compatibility decisions,
screens each new mandatory scenario against clean and alternative synthetic
implementations, two distinct mutations, a transfer example, and the official
reference. The G1 comparison policy uses the same original reference attempts
as the strict control. Hypotheses remain separately recorded. Calibration
and draft chains execute with the registered job limit. Duplicate work can
share a raw execution only within the same draft and public contract.

The contract fingerprint binds the public requirement history and amendments to
each planned row, observation and blind packet. New registered structured inputs
provide compact reproducible facts. Older scenarios without verified structured
inputs retain their public script for blind review, are marked unminimized,
and may exceed the feedback budget. After capture, a blind reviewer
records the contract fingerprint with each verdict. An independent evaluator
records per-draft cause links in a private JSON list with `dataset`, `task_id`,
`checkpoint`, `profile`, `repeat`, `id` and `relation` (`matched`,
`different_cause`, `insufficient_data`). The evaluator should retain references
to the official first divergence when establishing the link. Then recompute
from frozen receipts using the same plan and output with `--verdicts` and
`--attribution`. This operation executes no drafts. The principal metric is
`attributed` among red drafts. Coverage reports include individual and marginal
contributions, carry and admission comparisons, the pre-registered failure
strata, and cost. Incomplete evidence or missing cause links blocks a definitive
comparison. Historical coverage is descriptive; independent fresh families and
versioned clarified drafts need their own registered populations.

For the follow-up experiment, use `--coverage-next` in place of
`--coverage` when registering a new plan. The same replay records the
preceding complete G0–G9 portfolio and additions H1–H12. The
`next_comparison` entry in each dataset reports the preceding portfolio as
the baseline, the full delta, each addition alone on top of that baseline,
and its marginal contribution to the full portfolio. The existing
`components` report continues to include G0–G9. Historical ambiguities
remain hypotheses until the registered public requirements resolve them.

| Addition | Public behavior compared |
|---|---|
| H1 | Ordinary SQL ordering, including rows with absent values |
| H2 | Membership and chained joins |
| H3 | Markdown and exported table results |
| H4 | CSV hierarchy roots, Parquet, and decimal presentation |
| H5 | Media identity, selection and viewer agreement |
| H6 | Clarified state and error behavior |
| H7 | Sparse records and YAML decoding/presentation |
| H8 | Row count with independent IDs |
| H9 | Inference on shorter and longer CSV/JSONL examples |
| H10 | Clarified generated-module client interface |
| H11 | Additional explicitly reviewed unchanged public clients |
| H12 | Structured comparison of a second legacy migration trace |

Hypotheses do not enter blocking coverage. Review the separate hypothesis
observations and keep their contract ambiguity visible. The historical
experiment does not establish performance on revised contracts or independent
families.

The third-round registration flag is `--coverage-third`. It keeps both the
G0–G9 and H1–H12 compositions and registers these separately switchable
additions:

| Addition | Public behavior compared |
|---|---|
| I1 | Numeric/text SQL ordering and independent stdout/file comparisons; stable CSV sorting |
| I2 | Media selection, independent viewer identity, and skipped migration persistence |
| I3 | Sparse record preservation under the explicit key-preservation contract; public format guarantees in transfer families |
| I4 | Independent count training dimensions, buffer and resume consistency; explicit ETL transformations |
| I5 | SQL membership/join results and generated JavaScript interface and rows |
| I6 | Additional reviewed compatibility of a prior public client |

The third-round report compares all additions together with G and H in
`next_comparison`, including standalone and marginal gains. The
`earlier_comparison` compares the preceding and complete portfolios against G.
It also lists effective unadmitted obligations grouped by task, checkpoint,
component and reason, unresolved evidence and missing property comparisons.
An execution-only diagnostic remains outside the semantic coverage numerator.
The H10 dual-interface witness now classifies missing or failing invocation
forms as execution failures. Its semantic calibration compares wrong returned
rows through available interfaces. This correction preserves the historical
exclusion of the original-contract dual-form hypotheses and prevents an
interface failure from entering the clarified semantic numerator.
The H5 viewer comparisons use the same public navigation and media URL
semantics as I2. The former raw HTML distinction is a diagnostic hypothesis
because styling and client-side rendering can change visible status.
H5's scenario identities are retained; their execution fingerprints change.
The third-round H control therefore includes these correctness corrections.

For new independent populations the third-round descriptor supports
`independent_families` as a mapping from family identifiers to disjoint lists
of registered task IDs. A registered `power_registration` records the design,
including whether it has adequate power. An adequate-power registration
requires the calculation and minimum counts of red drafts and red-bearing
independent families. The report uses 10,000 paired
whole-family bootstrap draws (fixed seed 82431), reports leave-one-family-out
estimates and distinguishes exploratory results from a complete,
adequately powered target assessment. All populations in a third-round plan
use the same portfolio flags. Clarified populations are evaluated on their
own public contracts and scored independently of the unclarified populations.

The fourth-round registration flag is `--coverage-fourth`. It retains the
G, H and I compositions and uses I with the common J0 preparation as the
control for the independently switchable J2–J6 scenarios. The effect of the
preparation alone is reported in `preparation_comparison`. The G and H controls remain available through
`earlier_comparison` and `intermediate_comparison`.

| Addition | Public behavior compared |
|---|---|
| J0 | Prepared public successful-path clients on new task families |
| J2 | Reuse a successfully persisted result and compare the observable effect of repeating an operation |
| J3 | Preservation of typed values across schema inference, grouping and data transformations |
| J4 | Structured error results, including the location of invalid input when the contract specifies it |
| J5 | Persisted state before failure, rollback and successful recovery |
| J6 | Replay of inferred transformations and consistency under compatible input or buffering changes |

The fourth-round report includes a public stage inventory with paragraphs
from the current requirements and their recorded scenario links, stages without a
new admitted check, control command gaps, calibration and component costs.
Each newly admitted scenario also records a calibration contrast with earlier
admitted witnesses quoting the same public clause, where available. A fixture
that does not support a control witness cannot demonstrate a missed mutant.
The report explicitly lists controls whose behavior on the fixture was
unassessed. A dataset marked `evaluation_role: development`
has been used for scenario development and is excluded from independent
family target assessment. Fresh exploratory populations still require the
registered power design before the target can be accepted.

The fifth-round flag `--coverage-fifth` registers G–J and four separately
switchable additions for boundary/multiplicity, value preservation, operation
modes, and state transitions. The `fifth_comparison` compares the prepared
J portfolio against the full K portfolio and includes each addition's standalone
and marginal contribution. It also reports a preparation delta for the
documented command replacements and reviewed carry adaptations. The preceding
comparisons are calculated using the same frozen observations with the fifth
round disabled. Common runner corrections are part of the current registered
version. Historical reports retain their original code fingerprints.

An optional pinned `fifth_bank` on a dataset provides a mapping from every
registered task ID and stage to a list of public proposals. Proposals are
screened under the active contract, including independent implementation,
alternative, mutation, transfer and official reference checks. The bank
cannot override the admission decision or replace the control. A prepared
command resolves its specific previously unrunnable or inconclusive invocation
after the replacement has been admitted and all its comparisons have measured
an outcome, including a stable semantic violation.
The original command receipts remain in the observations.

The report keeps the status of registered comparisons distinct from the
independent-family target. A development-only replay is descriptive even
when its confirmed coverage increases. The fifth-round report includes
selected public properties, calibration and comparative mutation receipts,
and per-component execution cost. A missing compatible control on a synthetic
fixture leaves the corresponding comparative claim unassessed.

The sixth-round flag `--coverage-sixth` retains G–K and registers four
independently switchable groups for recurrent schedules, learned transforms,
observable rollback state, and values across input formats. The
`sixth_comparison` compares prepared K with the full sixth-round portfolio,
separates the command preparation delta, and reports standalone and marginal
contributions on the same saved observations. Earlier comparisons exclude the
sixth-round groups. Optional pinned `sixth_bank` and `sixth_holdouts` descriptors
register public scenario proposals and independently authored synthetic
calibration cases by family and checkpoint.

`--prepare-only` screens the registered sixth-round bank without loading draft
pairs or official grades. The readiness receipt records its fingerprint,
admission gaps and comparative calibration. Incomplete readiness blocks a
non-development sixth-round replay. A registered development replay may
continue with the recorded gaps and a descriptive result. The ordinary and
specialized controls retain unresolved checks. The stand receipt also binds
the actual Ruff binary, version and clean/defective static probes; a changed
tool cannot silently resume an unfinished replay. Sixth-round target
assessment additionally requires independently calibrated gains and the
registered minimum compared green drafts per component.

The default registration (also `--coverage-seventh`) registers G–L together with
M4 state transitions, M5 migration data and events, M6 schema modes and
M7 join, schedule multiplicity and ETL mode checks. `seventh_comparison` compares the prepared L control,
optional M1 additions, and full M portfolio on a single receipt matrix.
The ordinary J-stage controls registered during M0/M1 enter their original
layer. The common M0 command replacements likewise enter the base of every
composition. Their acceptance and expense appear in the readiness receipt.

Optional pinned `seventh_bank` proposals, `seventh_controls` shared J-stage
proposals and `seventh_holdouts` calibration cases use task/checkpoint mappings. A pinned
`seventh_clause_reviews` mapping supplies reviewed dispositions for the
public inventory's clause IDs. Confirmatory readiness requires the dispositions
and admission of every claimed covering check.
The same `seventh_controls` file can propose a prepared `M0.commands` client.
Its `command_binding` identifies the public obligation by `argv`, `origin`,
`expect` and `origin_stage`. It also records `replacement_argv`,
`expected_returncode` and the reason for `equivalence`. The client needs the
same public calibration as other prepared commands, which checks the actual
arguments and exit code observed through `run_cli`.
A holdout records its fixture files, distinct mutation, alternative and
preregistered exact prediction. In `mechanism_reviews`, the entry keyed by
witness ID binds `reviewer`, `own_mutation`, `own_mutant_sha256`, `own_mechanism`,
`holdout_mechanism`, and the `reason` the mechanisms differ. Pin this review
before revealing the holdout observation. Both detections must reach the same
target label under the same guarantee. Comparative calibration requires the
prediction, the review and complete controls. On the clean and alternative
fixtures, all applicable checks in the candidate addition must pass.
Transfer evidence binds a mechanism to different public inputs and clients
in independent families. An independent experiment
also requires a pinned `seventh_design` with source provenance, prospective
family calibration and property-level green minimums. A plan supports one
confirmatory comparison. Development populations may share the same plan.
A development replay can record the open obligations. Its `seventh_round` reports separate property
funnels and `seventh_opportunity` reports diagnostic family concentration. A replay with
`--capture-only` freezes the observation matrix and blind packets without
materializing a provisional aggregate report. After independent assessment,
use the same plan and output directory with the verdict and attribution files.

New populations use a dataset descriptor with `kind: new`, a unique `id`,
`tasks` (task ID to checkpoint count), `profiles`, `repeats`, optional
`clarifications`, and pinned `pairs`, `bank` and `grades` descriptors
(each with `path` and SHA-256). Pair rows follow the public
`feedback_inputs.load_pairs` shape and add `input_sha256` for their material.
For chains that inherit an accepted repair or a restored tree, include
`carry_files` and `carry_sha256` in the previous pair row. Without this
field, a valid draft carries forward its own files and an invalid draft
carries its input tree.
Each grade row has the corresponding task/checkpoint/profile/repeat key,
`input_sha256` and official `grade`. The bank is an `inputs` mapping from
task IDs to checkpoint entries with the saved public witnesses. The optional
`transitions` and `test_pairs` pinned inputs supply recorded Q8 transitions
and Q11 test-tree pairs for the separate comparisons. A pinned `autonomous`
object maps Q1–Q12 to previously measured autonomous results and their scopes.
Use separate datasets
for differing public contracts.

### Freeze a run

Complete the prerequisites in the specification and [pilot plan](pilot12.md). Prepare the pinned corpus and images as above. Use the same client, model, effort and tool versions for all drafts and refinements. Run Codex and DeepSeek as separate experiments. For DeepSeek, set `TIMMY_CLIENT=dsh` and configure the provider as described above before emitting the manifest. The default effort is medium (mapped to high by the DeepSeek adapter).

Create two detached, clean skill checkouts at `29e04dcf0b8351154d07439e44bd5af3401d9623` (baseline) and `7e98329b3fe941a8bd469e717034b1fd763b1cd3` (Contract). Set shell variables `baseline` and `contract` to those paths. Prepare the private plan and source directories **before generating drafts**:

```sh
run_dir=$(mktemp -d)
python3 -B pilot_manifest.py emit "$run_dir/pilot-manifest.json"
python3 -B - "$run_dir" "$baseline" "$contract" <<'PY'
import json
from pathlib import Path
import sys
import uuid
from feedback_inputs import default_prior_checkpoints

root, baseline, contract = map(lambda value: Path(value).resolve(), sys.argv[1:])
runs = []
for profile, skill_root in (("vanilla", None), ("baseline", baseline), ("current", contract)):
    for repeat in range(1, 4):
        directory = root / f"{profile}-{repeat}"
        directory.mkdir(mode=0o700)
        run_id = uuid.uuid4().hex
        (directory / "run_id.json").write_text(json.dumps({"run_id": run_id}))
        runs.append({"profile": profile, "repeat": repeat, "run_id": run_id,
                     "directory": str(directory), "skill_root": str(skill_root) if skill_root else None})
plan = {"runs": runs, "prior_checkpoints": default_prior_checkpoints(), "seed": 20261220,
        "pilot_manifest": str(root / "pilot-manifest.json"), "max_calls": 378}
with (root / "feedback-plan.json").open("x") as stream:
    json.dump(plan, stream, indent=2)
PY
```

Review the public history mapping before generation. For the four pilot tasks, all earlier concrete CLI invocations remain valid through subsequent public changes. The mvvault migration changes output semantics, and dynamic-buffer expands languages, while earlier invocation forms remain supported.

Register the plan before any model calls, including the first drafts:

```sh
python3 -B feedback_run.py register --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" --jobs 6 --container-jobs 1
```

Registration binds the plan, public history, seed, budget, provider and code fingerprints. Use the same effort, worker counts and container limit for registration, planning and execution. A change requires a new registered experiment.

After an operator authorizes generation, run the first-comparison author mode for each original source described by the plan. For example, for the first Contract repeat:

```sh
python3 -B diagnostic.py authors --arm current --skill-root "$contract" --group slop \
  --task scb-file-query-tool --task scb-dynamic-buffer --task scb-mvvault \
  --task scb-execution-server --output "$run_dir/current-1" --jobs 4
```

Repeat with each distinct profile/repeat directory. For vanilla, omit the skill checkout argument. For baseline, set `--arm baseline --skill-root "$baseline"`. Preserve each original run identity and all receipts. Historical imports require their original run registry and provenance. Before registration, add an entry for each imported origin to the plan's optional `original_runs` list with `directory`, `run_id`, `profile`, `repeat` and `manifest_sha256` (the SHA-256 of its manifest bytes). Each chain must belong to one original run. Repeating a directory under another label is rejected.

Once the nine sources are complete, verify the registered conditions and freeze the input snapshots. The plan mode makes no model calls. The run mode requires the explicit approved call budget to match the plan. Choose container concurrency according to the VM resources.

```sh
python3 -B feedback_run.py plan --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" --jobs 6 --container-jobs 1
python3 -B feedback_run.py run --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" \
  --max-calls 378 --jobs 6 --container-jobs 1
python3 -B feedback_run.py report --output "$run_dir/feedback"
```

Reuse the same arguments after interruption. Accepted samples are immutable, and an unconfirmed paid attempt requires reconciliation before the run can continue. The private output contains the anonymous evaluation receipts and mapping. Only publish sanitized aggregates. The report records time and tokens per attempt, including median and 95th percentile. Monetary cost is unknown without provider billing data. Treat positive results as hypotheses for independent validation, using the decision criteria in the specification. The historical leaderboard stays separate.

### Repeat with independent semantic feedback

The [comparison of 16 methods](witness_methods_results.md) identified three checks that complement the original gate. **M08** transforms an input while preserving a result, **M09** changes one input by an amount with a predictable effect, and **M12** compares equivalent public paths.

The original checks run once. Each of the three additions must pass twice on the reference with the same observations and demonstrate the intended relationship. If one of these additions fails on a draft, it must reproduce the failure in a fresh container. Only concrete evidence goes to the author. A and B get identical prompts for drafts without deliverable feedback.

A missing entry point counts once as an input error. It gives no method credit. To count a successful recheck, the scenario must reach the comparisons it reached on the reference, tracked by operation number, label and count. A missing comparison leaves the result inconclusive. These checks catch skipped steps and obvious placeholders. Blind review still determines whether an observed failure really violates the contract.

Use the previous private plan and its nine completed source directories. Preserve their run IDs, receipts, skill checkouts and public checkpoint mapping. The witness author sees only public requirements. Reference implementations and official grades stay separate. Generate the bank once before opening the draft receipts. A fresh combined bank costs at most 84 model calls (21 stages × 4). For the historical baseline, pass `--base-only --max-calls 21` instead. For a cached bank use `--max-calls 0`. Keep the original data and use a new directory when a fingerprint changes.

```sh
previous=/path/to/previous/private/run
run_dir=$(mktemp -d)
python3 -B pilot_manifest.py emit "$run_dir/pilot-manifest.json"
python3 -B public_witness_bank.py --history "$previous/feedback-plan.json" \
  --output "$run_dir/witness-bank" --jobs 4 --max-calls 84
python3 -B - "$previous" "$run_dir" <<'PY2'
import json
from pathlib import Path
import sys

previous, root = map(lambda value: Path(value).resolve(), sys.argv[1:])
plan = json.loads((previous / "feedback-plan.json").read_text())
plan["pilot_manifest"] = str(root / "pilot-manifest.json")
plan["witness_bank"] = str(root / "witness-bank" / "bank.json")
(root / "feedback-plan.json").write_text(json.dumps(plan, indent=2))
PY2
python3 -B feedback_run.py register --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" --jobs 36 --container-jobs 4
python3 -B feedback_run.py plan --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" --jobs 36 --container-jobs 4
python3 -B feedback_run.py diagnose --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" --jobs 36 --container-jobs 4
```

`diagnose` runs the public gate and saves evidence for reuse. It makes **zero** model calls. The counters refer to distinct drafts.

- `signals` counts drafts flagged by the original gate or by a reproduced failure from the three additions. This includes drafts where the feedback is too long to send.
- `method_signals` counts drafts caught by the three extra methods. `additional` excludes those already caught by the previous gate.
- `deliverable` counts drafts with feedback that fits the author prompt. Omitted checks stay in the private `method-observations.json` with the reason `length_limit`.

Check the incremental coverage before deciding whether to pay for 378 paired refinements. When the combined gate has no deliverable feedback, `run` stops before the first revision. In the metrics, `red_with_signal` includes omitted examples. The `A_to_B` groups use only feedback that fits the prompt. If a bank worker loses a model response, the queue stops admitting calls. Let in-flight calls finish and reconcile the missing receipt before resuming.

To run the separate experiment after approval, use the same plan and worker limits.

```sh
python3 -B feedback_run.py run --plan "$run_dir/feedback-plan.json" --output "$run_dir/feedback" \
  --max-calls 378 --jobs 36 --container-jobs 4
python3 -B feedback_run.py report --output "$run_dir/feedback"
python3 -B public_feedback_metrics.py "$run_dir/feedback"
```

Each witness runs with its own disposable workspace and bounded execution. The metrics include the fraction of officially red drafts with concrete public evidence, signals on officially green drafts, and A/B changes among drafts with and without a signal. Investigate disagreements independently. Do not select or rewrite witnesses using hidden results. Keep the results of the [full study](witness_methods_spec.md) separate from the new diagnostic profile.

## Independent model-based checks

See [model-based witnesses](model_based.md). The evaluator distinguishes unconditional public-contract checks from bounded-grammar hypotheses. `oracle_evidence.py` records reference disagreements independently of candidate results. `self_test_feedback.py` executes submitted Python tests in the public offline sandbox.

The v4 comparison uses an independent multi-stage code-generation pilot
([codegen_pilot.py](../diagnostic_hard_holdout/codegen_pilot.py)) to choose a
diagnostic policy before any official candidate generation. Its own public
fixtures exercise emitted programs, distinguishing observations and behavior
retained from earlier stages. Earlier v3 experiments used the
[single-stage pilot](../diagnostic_hard_holdout/model_based_pilot.py) and
[known-fault stress pilot](../diagnostic_hard_holdout/model_based_stress.py).
Keep those results separate from the new multi-stage pilot.

From this directory, set the prepared source directory as above. Create a
private output directory outside the repository. The optional prior bank
must be the root of a compatible earlier diagnostic run; its public witnesses
are re-screened against the v4 contract.

```sh
export TIMMY_SCB_CLARIFICATIONS=v4
private_dir=$(mktemp -d)
chmod 700 "$private_dir"
python3 -B ../diagnostic_hard_holdout/codegen_pilot.py \
  --output "$private_dir/pilot-v4" --jobs 12 --container-jobs 4 --max-weekly-used 88
python3 -B clarified_bank.py --output "$private_dir" \
  --prior-bank /path/to/previous-v2-run
python3 -B ../diagnostic_hard_holdout/codegen_stress.py \
  --output "$private_dir/codegen-stress" --jobs 4
python3 -B clarified_run.py --output "$private_dir" \
  --jobs 24 --container-jobs 4 --max-weekly-used 88
```

Bank preparation requires no new model calls by default. The runner reads the
completed pilot summary before registering the selected policy and uses that
same policy for vanilla, baseline and current throughout the 189-stage matched
comparison. It freezes the public requirements, witness bank and execution
configuration; an interrupted run resumes from the immutable receipts. Official
grades enter after candidate fixation and never enter author-visible feedback.
The original grader inventory is preserved across v2–v4. Report raw passed /
total checks, equal-family macro scores, completed green stages and independent
pilot results, keeping any official-grade comparison separate from evidence
about public diagnostic correctness.

When the v4 clean multi-stage pilot ties on held-out checks, run the independent
known-fault sensitivity calibration before selecting a policy. It requires no
model calls, and compares the gate plus smoke checks against the additional
model witnesses on 12 non-equivalent mutations and two clean controls.


The full runner uses the calibrated winner only on a tied clean pilot. A larger
diagnostic sensitivity does not establish a larger repair gain; the full run
measures that separately. The calibration omits LLM review and author self-tests.


## V5 Dynamic Buffer comparison

V5 measures only Dynamic Buffer (three profiles, three repetitions, four
checkpoints). The baseline profile is the frozen V2 guidance, so V2 and
current receive identical V5 public task inputs and diagnostic policies. The
third profile has no skill. Earlier accepted public witnesses are cumulative,
except for explicit supersession; the verified reviewer witnesses also follow
the chain. A correction cannot be retained when it breaks a confirmed passing
check. Unresolved earlier failures are reported before the next stage.

From the repository root, using private directories and the pinned SCB cache:

```sh
export TIMMY_SCB_CLARIFICATIONS=v5
private_dir=$(mktemp -d)
python3 -B benchmark/diagnostic_hard_holdout/v5_pilot.py \
  --output "$private_dir/pilot-v5" --v2-profile /path/to/v2/profiles/current.json \
  --jobs 12 --container-jobs 4 --max-weekly-used 88
# If the clean pilot ties, compare actual repairs of independent known faults.
python3 -B benchmark/diagnostic_hard_holdout/v5_stress_repair.py \
  --output "$private_dir/pilot-v5-stress" --v2-profile /path/to/v2/profiles/current.json \
  --jobs 8 --container-jobs 4 --max-weekly-used 88
python3 -B benchmark/diagnostic/clarified_bank.py --output "$private_dir" \
  --prior-bank /path/to/v4-run --jobs 4
python3 -B benchmark/diagnostic/dynamic_v5.py --output "$private_dir" \
  --v2-profile /path/to/v2/profiles/current.json --jobs 24 --container-jobs 4 --max-weekly-used 88
TIMMY_SCB_CLARIFICATIONS=v4 python3 -B benchmark/diagnostic/dynamic_v5_report.py \
  --output "$private_dir" --v2 /path/to/v2-run --v3 /path/to/v3-run --v4 /path/to/v4-run \
  --original-training --jobs 4
```

The pilot selects one or two repair attempts on independent evolving grammars
using held-out behavior. On a clean-pilot tie, the independent stress-repair
pilot compares actual repairs of four known faults; its held-out score and then
token cost select one or two attempts. The main cohort freezes that choice before sampling. The separate offline replay grades final frozen
candidates using original training observations, without feeding any result
back to the author or propagating the replay to subsequent checkpoints. It
reports both versions of the training contract to avoid conflating the effect
of the amended training sample with the effect of engineering guidance.

## V6 profile ablation and Dynamic confirmation

Eight profiles keep the complete value and rule index available but vary the
instructions delivered upfront. A/B reproduce the frozen V2/V5 controls.
A separate pilot ranks all eight profiles on independent evolving tasks with
two repetitions. Each author receives at most one continuation with up to
three explicitly requested canonical rules. The held-out grades stay on the
evaluator side. The selected profile is frozen before the Dynamic confirmation.

```sh
export TIMMY_SCB_CLARIFICATIONS=v5
export TIMMY_MODEL=gpt-6.2-sol
export TIMMY_HARD_IMAGE=python:3.12.13 # use the pinned local image
pilot_dir=$(mktemp -d "$HOME/timmy-pilot.XXXXXX")
confirm_dir=$(mktemp -d "$HOME/timmy-confirm.XXXXXX")
python3 -B benchmark/diagnostic_hard_holdout/profile_ablation_run.py \
  --output "$pilot_dir" --v2-profile /path/to/v5/profiles/baseline.json \
  --v5-profile /path/to/v5/profiles/current.json --jobs 24 --container-jobs 4
python3 -B benchmark/diagnostic/dynamic_ablation.py \
  --output "$confirm_dir" --pilot-output "$pilot_dir" --v5-output /path/to/v5 \
  --jobs 24 --container-jobs 4
```

When all leading profiles attain the same functional result, use an additional
blind architecture assessment of the already frozen independent-pilot candidates.
This supplemental experiment was introduced after observing the V6 pilot ceiling;
it does not resample candidates or change their functional scores. Architecture
may break a tie in final behavior, and the selection is verified independently
from its durable judge receipts before Dynamic starts.

```sh
python3 -B benchmark/diagnostic_hard_holdout/profile_design.py \
  --output "$pilot_dir" --jobs 16 --max-weekly-used 92
# In place of the previous confirmation command (before any Dynamic author call):
python3 -B benchmark/diagnostic/dynamic_ablation.py \
  --output "$confirm_dir" --pilot-output "$pilot_dir" --design-output "$pilot_dir" \
  --v5-output /path/to/v5 --jobs 24 --container-jobs 4
```

Confirmation keeps three repetitions, the amended V5 requirements, frozen
public bank, model, and repair policy A from the V5 manifest. Its three arms
are vanilla, frozen V2 and the independent winner (even when it is A).
Skill arms may request details, so this measures the delivery protocol as well
as the guidance. `comparison.json` and `comparison.md` compare first and final
scores and checkpoint results against the completed V5 cohort. No grading
results are used when selecting the profile. All receipts, exact profiles,
case digests and the catalog are kept in private output directories.

## Strict repair acceptance

New runs of `clarified_run.py`, `dynamic_v5.py` and `dynamic_ablation.py`
require at least one confirmed public failure to become passing and preserve
all previously passing applicable checks on the same bank. Missing, timed-out
and inconclusive checks trigger a paired recheck of both snapshots; a repair
with an unverified guarantee remains unaccepted. The repair prompt localizes
changes by root cause and affected contracts. The `--legacy-repair` switch
selects the historical promotion policy for comparisons with older runs.
Source manifests still require a matching source snapshot for resume.

The offline audit of 38 accepted V5/V6 repairs found 31 immediately eligible,
five requiring rechecks, and two without a confirmed target fix. This audit
measures the promotion decision on recorded public evidence; it does not
establish hidden correctness. Independent checks and explicit hypothesis
coverage remain necessary.

See the [eight-mechanism disclosure pilot](../diagnostic_hard_holdout/disclosure-methodology.md)
for the common Index, active rule routing, equal-call planning control and
bounded comparison on independent tasks. The production skill keeps its full
values and rule index available.
