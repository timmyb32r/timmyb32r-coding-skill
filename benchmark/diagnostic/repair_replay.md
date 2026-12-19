# Independent repair of saved failed stages

This experiment measures whether an agent with a frozen engineering profile can discover and repair an existing implementation's problems. It starts from a chosen arm's saved first-attempt submissions and keeps those receipts immutable. The default corpus targets the 207 historically failed stages. A target already green in the chosen source arm is counted separately and needs no repair. Missing, invalid or empty candidates that cannot be repaired are reported explicitly. Add `--all-failed` to consider every stage in the corpus, or `--task ID` to narrow either selection.

This is **independent per-stage repair**, not a new SlopCodeBench chain replay. Each stage retains the original source arm's complete input/candidate ancestry and grade digest. A repaired checkpoint does not replace the input of any later checkpoint. To measure architecture evolution across changed checkpoints, use the existing full chain runner and [regressions](regressions.md).

Use the source/toolchain setup from [README](README.md), a source arm's completed or partially completed run directories, and a private output directory outside those runs and the repository. Source directories must belong to one arm with identical corpus metadata and disjoint task scopes; apply any grader corrections to a separate canonical source run before selecting it. No paid calls occur during planning or reporting.

```sh
python3 -B repair_replay.py plan --source "$baseline_host" --source "$baseline_slop"
repair_dir=$(mktemp -d)
python3 -B repair_replay.py run --source "$baseline_host" --source "$baseline_slop" \
  --repair-arm current --skill-root "$updated_skill_checkout" \
  --output "$repair_dir" --jobs 12 --review-rounds 1
python3 -B repair_replay.py report --output "$repair_dir"
```

A single source run containing all tasks also works. The repair profile can be `current`, `baseline` (use a pinned historical checkout for `--skill-root`) or `vanilla` for a matched baseline. The manifest freezes the repair profile and model configuration, source manifest hashes, selected checkpoints, source ancestry, source grade hashes, and grader images. It verifies source task requirements against the pinned adapters before generating changes. A different official check count or image cannot count as a successful comparable repair. The source run and grader environment must remain available when resuming. Starting against a partial source freezes its currently available stages; checkpoints that appear later require a new repair output so denominators cannot drift.

## Execution protocol

1. Select the historical target stages whose official results still fail in the chosen source arm. Retain all other selection outcomes in the manifest.
2. Start a fresh tool-free author session with the existing candidate and only public requirements. Multi-stage tasks receive the public requirements up to the selected checkpoint, with later changes taking precedence. The author independently detects and repairs defects; no hidden test source, prior failure log, expected hidden output or prior judge feedback is included.
3. Run the existing official adapter in its normal isolated environment. Save candidate, grade and anonymous blind reviewer receipts separately for each round.
4. If `--review-rounds` is positive, an additional independent reviewer sees the requirement and code only. Even official pass/fail counts are withheld. Only critical or major findings with a concrete scenario and consequence are forwarded to the next independent author. The reviewer can make mistakes; the author is instructed to verify each claim against the actual contract. The official-test-aware audit never supplies repair feedback.
5. Stop after the chosen maximum number of rounds, or when the independent reviewer has no qualifying issue. Keep first-repair and post-review outcomes separate, including green-to-failing regressions. Do not select the best intermediate outcome retrospectively.

Source runs must match the pinned corpus model and effort and the current client and endpoint; legacy manifests count as Codex. Each phase is resumable. Keep source scopes, skill checkout, task selection, output path and review-round count unchanged. `--max-weekly-used N` (default 100) bounds the weekly usage gauge; the driver stops scheduling at the threshold or if quota cannot be read. For `TIMMY_CLIENT=deepclaude` the gauge is never read (`QUOTA manual`). In-flight model calls may finish. The output directory has a process lock, and the original source receipts are never overwritten. Test counts may differ when a previously invalid submission has no measured source grade; such cases use the pinned corpus count when available.

The report distinguishes `first_repair` from `final_after_optional_review`, and reports their transition counts and each stage's status. The measured outcome is a repair experiment on the already observed corpus, not evidence of generalization to new tasks. Use a held-out task set for that claim.

Offline verification exercises selection, source tamper detection, public-only author material, independent-review isolation, quota stop and resume, comparable grade checks and immutable source receipts. It substitutes fake author/reviewer/adapter calls and uses no model quota:

```sh
python3 -B -m unittest -q test_repair_replay
```
