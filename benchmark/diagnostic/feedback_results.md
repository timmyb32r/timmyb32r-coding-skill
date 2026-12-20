# Public-feedback experiment, first run

The Codex Sol Medium pilot completed 189 independent pairs on 21 checkpoints of four SlopCodeBench tasks. Three profiles and three independent repeats per profile produced 189 original drafts and 378 independent refinements. All 567 official assessments completed without skips or incompatible test identities. Both refinements received the same public history and draft. B additionally received the executable public gate output.

| Profile | First draft D | Self-review A | Public feedback B | B − A |
| --- | ---: | ---: | ---: | ---: |
| Vanilla | 87.788% | 89.275% | 89.267% | −0.009 pp |
| Previous skill | 88.226% | 90.597% | 90.571% | −0.025 pp |
| Contract | 93.391% | 94.517% | 94.484% | −0.033 pp |

Scores are mean pass fractions with equal task weight. For Contract, all three variants had 23/63 green stages and 1/12 fully green fixed-input chains. B gained 99 previously failing checks and lost 6 previously passing checks compared with D. A gained 103 and lost 9. Across profiles the losses fell from 28 to 12 with feedback, while the gains fell from 274 to 256.

The public gate detected a concrete violation in 3/120 red drafts, including 0/40 red Contract drafts. Both branches corrected all three detected cases. Of 612 command observations, 315 lacked runnable fixtures and two had a detected exit violation. In 56 unspecified-exit observations the process exited with status 1 and the gate returned ok; this status establishes no expected behavior.

Three one-check A/B differences in the Contract file-query task disappeared on a separate repeat of the same six saved solutions. The repeat is evidence of execution instability; the original scores remain unchanged. Two remaining semantic differences in a code-generation task offset each other. In one of these, both variants also introduced a regression in an earlier declared behavior. Do not select a favorable replay as the primary result.

The improvement over the initial draft is attributable to the extra attempt under this protocol. The additional diagnostic signal did not show a positive incremental effect, and the criterion for independent validation was not met. The four familiar task families and fixed inputs limit the result. Architecture and longer-term evolution were not measured.

The next version adds independent executable semantic witnesses derived solely from the public requirements. The witness generator cannot see candidate source, historical outcomes, hidden checks or reference implementation. A separate offline reference validation screens ungrounded or nonfunctional witnesses before the bank is frozen. The same validated set applies to all profiles and repeats. The experiment retains all original drafts and repeats both refinement arms with equal budgets.

Raw candidate code, validation fixtures, witness outputs and individual official test identities are kept in private run directories. The aggregate above is sufficient to interpret the experiment without exposing those artifacts.

## Repeat with independent executable witnesses

A separate Codex Sol Medium run generated three candidate witnesses per checkpoint. Fifty of 63 passed reference validation, covering every checkpoint. The same validated set was frozen before candidate testing. All 189 draft files and input records were byte-identical across the two runs. All 378 refinements and 567 official assessments completed. Four repeated draft assessments changed at least one test status despite identical inputs, so small changes between runs may include grading instability.

| Profile | D | A | B | B − A | B change from first run |
| --- | ---: | ---: | ---: | ---: | ---: |
| Vanilla | 87.888% | 89.292% | 89.207% | −0.085 pp | −0.060 pp |
| Previous skill | 88.267% | 90.644% | 90.582% | −0.062 pp | +0.011 pp |
| Contract | 93.391% | 94.481% | 94.359% | −0.123 pp | −0.125 pp |

The diagnostic gate identified five of 120 red drafts (4.17%, previously 2.50%). For Contract, coverage increased from zero to two of 40. One of 69 officially green drafts also produced a signal. Of 450 witness executions, 440 passed, five caught a failure, four timed out and one was inconclusive. The five catches correspond to four drafts; all occurred before the intended semantic output comparison, including syntax and runtime failures. None produced a direct wrong-output comparison. The signal-positive six pairs had identical A/B official test outcomes. Among the 183 other pairs, B won two and lost five; in all pairs it gained four and lost 18 individual checks versus A.

Contract retained one fully green chain out of 12 in all three branches, and 23/63 green stages. The bootstrap interval on the paired fully-green-chain difference is [0, 0]; every leave-one-family-out contrast is zero. Across profiles, A gained 253 and lost 10 checks relative to D; B gained 248 and lost 19. The largest observed Contract loss arose in a late code-generation task after a public witness timed out: the feedback branch changed inference and execution broadly and lost earlier guarantees. This supports investigating localized refinement and replay of previous public behavior, with timeouts separated from semantic mismatches. It does not show that the timeout caused the loss. Another one-check difference in a file-query task is potentially unstable given prior replays.

The 378 refinement calls used 14.47 million input tokens (including 3.56 million cached) and 4.12 million output tokens. Witness generation added 21 calls, 0.39 million input and 0.063 million output tokens. The repeat ran for about 76 minutes after registration, plus six minutes for the witness bank. The measured weekly usage increased from 19% to 27% during execution. Exact monetary cost is unavailable.

The preregistered criterion for independent validation remains unmet. Keep this gate as experimental infrastructure. Reference validation establishes that a witness accepts one correct implementation; it does not establish that it rejects plausible wrong implementations. A stronger independent public witness suite should evaluate mutation sensitivity, diversify fixtures and semantic properties, preserve prior contracts, and report the exact failing stage and observable result. These are general hypotheses for a separate experiment, not changes to this frozen comparison.
