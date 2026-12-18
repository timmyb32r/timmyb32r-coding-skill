# Consolidated comparison

Use this report after running each arm in separate host and SlopCodeBench scopes. The directory given to the report must contain six output folders named `vanilla-host`, `vanilla-slop`, `baseline-host`, `baseline-slop`, `current-host`, and `current-slop`.

Set `run_dir` to the external directory with the six results.

```sh
python3 -B compare_full.py "$run_dir" --format json > "$run_dir/comparison.json"
python3 -B compare_full.py "$run_dir" --format markdown > "$run_dir/comparison.md"
```

The report verifies task pins, model, effort, skill identity and runner provenance. It checks every included blind receipt and candidate ancestry. Outcomes compare the three-way completed subset, with missing stages displayed for every arm. Counts of passed official checks are computed only where all three arms report an equal denominator; invalid submissions and denominator mismatches are visible separately. The original 207 failed-stage subset is also reported explicitly. The JSON includes every stage and a separate list of current-arm losses.

Paired official outcomes compare green status then number of passed checks. A rejected submission has no passing checks. Different denominators are incomparable. Reviewer findings are presented separately, ordered by severity without including test scores in that descriptive comparison. Because reviewers receive test evidence, the result is identity-blind and not a grade-blind design experiment; unverified findings should never be treated as confirmed bugs.

## Merging disjoint task shards

If an arm was run in several stopped task shards, first combine them into a private destination with the same scope:

```sh
python3 -B merge_shards.py --initialize "$run_dir/current-host" \
  /private/current-host-shard-1 /private/current-host-shard-2
```

Initialization derives the full-scope manifest from the first shard by removing only the task selectors. It accepts a new private directory, an empty private directory, or an already initialized destination with an identical manifest. An existing nonempty directory without a manifest is rejected. Every subsequent shard must have the same remaining manifest and a valid task subset. The merger locks the run directories, preserves source receipt bytes, and never replaces an accepted destination receipt. It may create a synchronization lock file in older source directories. Stop writers before merging; incomplete shards remain incomplete. Repeat an identical merge safely, or omit `--initialize` if the destination manifest already exists.

### Appending recovered checkpoints

When a stopped recovery shard contains the original task receipts and additional checkpoints, merge it explicitly in append-only mode:

```sh
python3 -B merge_shards.py --append-recovery "$run_dir/current-slop" \
  /private/current-slop-recovery
```

Every existing file of an overlapping selected task must be present in the recovery shard with identical bytes. Existing completed stages must also retain identical blind receipts. Changed or omitted evidence rejects the merge before publication. New supporting files and blind receipts are published before new completed-stage markers, using atomic exclusive writes. Repeating an identical recovery merge is safe, and later recovery snapshots can append further unchanged-prefix checkpoints. Stop both source and destination writers first.

## Correcting DAG fixture isolation

A historical separate-UID grading error denied access to DAG Execution's test-created temporary inputs. A corrected grader can re-evaluate the exact prior candidates without regenerating them. Run the corrected `slop.py` with the original driver and the same pinned environment. For each of the three arms, use `--group slop --task scb-dag-execution --reuse-authors /path/to/old-arm-slop` and fresh output directories named `vanilla`, `baseline`, and `current` under a common private root. Preserve the same skill checkout/content. The blind judges run anew against corrected official test results.

```sh
python3 -B compare_full.py "$run_dir" --dag-overlay-root "$dag_dir" --format json
```

An overlay is accepted only when present for every arm, selecting exactly the three DAG stages. The loader compares original and corrected inputs and candidates, checks the same skill and environment, checks that only the Slop grader changed in runner provenance, and requires a fresh blind receipt. It renders both original and corrected summary scores and the original grade for each corrected stage. Model receipt accounting counts original completed author/judge receipts and the corrected judges, without double-counting reused author receipts. It does not claim to measure unfinished or superseded model calls.

The consolidated statistics are descriptive on this corpus, which informed skill edits. They do not establish causal improvement on a held-out task set.

```sh
python3 -B -m unittest -q test_compare_full
```
