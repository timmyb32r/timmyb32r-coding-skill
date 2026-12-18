# Complete diagnostic comparison

All four profiles completed the 306 tasks and 466 checkpoints (1,864 submissions). The model was GPT-6.2 Sol, Medium. Each first submission was generated from the same public task and its own preceding candidate. The author could return files but could not execute the code or run its own tests in this protocol. Official tests and blind review ran after submission. This measures a constrained first attempt; it cannot measure the skill's full code-and-test/review workflow. The corpus informed the rule revisions, so the comparison is descriptive.

## Official correctness

| Profile | Green checkpoints / 466 | Mean pass fraction per task | Passed checks / 36,041 |
| --- | ---: | ---: | ---: |
| Vanilla | 267 | 92.09% | 25,171 |
| Previous skill | 267 | 93.22% | 25,357 |
| Revised V2 | 262 | 92.57% | 28,354 |
| Revised V3 | 259 | 92.47% | 25,019 |

A green checkpoint passes every check in the evaluated official suite without skips. Go Paasio has one fixed suite exclusion, the hardware-dependent runtime test `TestMultiThreaded`, applied to both reference and candidate runs. All four historical Paasio submissions were rejected before running the suite, so this exclusion did not affect the reported green checkpoints or check counts. The mean first weights each checkpoint by its fraction of passing checks and then each task equally. Invalid submissions contribute zero. Only compatible stages contribute to normalized scores (460/466). The raw check totals use 457 stages with equal, non-skipped denominators across all four profiles. Raw checks within a task are correlated: Test Translator alone accounts for much of the V2 gain. V2 has a higher aggregate check count and slightly higher task mean than vanilla, but the previous skill has the highest task mean. V2 loses more individual paired stages than it wins against both controls (56 wins, 67 losses, 338 ties, five incomparable against the previous skill; 45, 66, 350, five against vanilla).

| Source | Checkpoints | Vanilla green | Previous green | V2 green | V3 green |
| --- | ---: | ---: | ---: | ---: | ---: |
| Exercism Go | 139 | 115 | 119 | 115 | 117 |
| Exercism Python | 130 | 119 | 119 | 119 | 120 |
| Uber Fx | 1 | 1 | 0 | 1 | 1 |
| SlopCodeBench | 196 | 32 | 29 | 27 | 21 |

## Architecture and review

The fixed 61-task design sample was assessed twice in separate anonymous triples. Official grades were withheld. Each assessment scored boundaries, change locality, simplicity and contracts on a 0–4 scale. The mean of the four criteria in V2's triple was 3.008 for vanilla, 3.209 for the previous skill and 3.209 for V2. In the 20 cases where all three candidates passed the official checks, the means were 3.800, 3.788 and 3.888. V3's independent triple had respective means of 2.996, 3.225 and 3.184. Scores from different triples are descriptive; they are not a direct paired V2/V3 design judgment.

The amended 36-case review rubric contains 23 confirmed defects and 17 clean examples. V2 detected 22/23, previous 21/23 and vanilla 22/23. No unsupported findings remained after independent adjudication. This small sample does not establish a general false-positive rate. See [review adjudication](README.md#independent-design-and-review-assessments).

## Regressions and transfer

- All 207 original failed checkpoints were replayed. Vanilla passed 21, previous 16, V2 10 and V3 13. The original 85 judge-only stages remain separately indexed. The supplemental 16 stages previously passed but failed in at least one new variant, so the expanded suite has 223 official targets and 240 whole-chain stages. [Regressions](regressions.md)
- The original failure audit distinguishes 59 confirmed candidate defects, 85 mixed cases, 50 contract/fixture uncertainties, four environment issues, two rejected submissions and seven unresolved cases. All remain indexed. [Original corpus](corpus.md)
- The final SlopCodeBench V2 audit covers 84 unique comparable losses to either control: 20 confirmed, 59 mixed, four attributable to fixture expectations and one unresolved. The [V3 loss audit](v3_slop_loss/README.md) records 92 losing stages against V2 or the previous skill and the independent witnesses. Findings represent stage occurrences; repeated manifestations of one defect do not imply distinct causes.
- On the first independent holdout all profiles passed 30/30 checks. Blind scores were 98.67 vanilla, 99.67 previous, 99.33 V1 and 100 V2. On the harder holdout all three tested profiles passed 59/59 checks. Scores were 98.75 vanilla, 99.375 V2 and 99.25 V3. The near-ceiling scores and small samples do not establish a stable architectural advantage. [Holdout](../diagnostic_holdout/README.md), [hard holdout](../diagnostic_hard_holdout/README.md)
- No direct V2 or V3 author receipt requested a detailed Index rule (0/466 each). In a controlled preflight experiment the detail stage did load the selected rules. It did not consistently outperform the same planning call without detail retrieval on independent tasks, and it introduced a confirmed context-manager exit regression on one known task. Keep detail retrieval available on demand. [Preflight](../diagnostic_preflight/README.md)
- A separate repair experiment attempted independent public-witness fixes for six confirmed defects in saved V3 candidates. Five witnesses became green without losing any previously passing official test identity; 29 official checks were recovered. Another experiment on 31 previously failing host candidates recovered one completely green stage after an independent repair attempt and optional review. Neither experiment changes first-attempt scores. [Witness repair](WITNESS_REPAIR.md), [repair replay](repair_replay.md)

## Decision and reproducibility

At the end of this experiment we retained the V2 core and all 18 agreed rule extensions. The subsequent [independent repeated comparison](../diagnostic_independent/RESULTS.md) selected the Contract core with the same detailed rules. V2 is the stronger of the two measured revised profiles on green checkpoints, the task mean and aggregate passing checks; its overall design scores match the previous skill within this sample. Its improvements have not demonstrated consistent gains over the previous skill across the full corpus. The D47 example and measurement wording were corrected after scoring, with the original measured source recoverable using [the variant instructions](variants.md). No task-specific hidden answer is introduced into the skill.

The [machine-readable aggregate](results.json) contains the complete four-profile results, per-source breakdowns, exact manifest and profile hashes, regressions and two independent design triples. The aggregate counts 3,806 successful model receipts from completed stages (85,660,853 input tokens, including 36,392,845 cached input tokens, and 10,997,435 output tokens). It excludes failed transport calls, discarded preliminary trials, separate reviewers, repair and holdout calls. It is not a total monetary cost estimate. Raw candidates and detailed judge logs remain in the private run archive. To reproduce the sanitized aggregate, use `diagnostic_results.py` after completing and merging the four profiles as described in [the runner documentation](README.md).
