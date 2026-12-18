# Final matched Host loss audit

The three 270-stage Host arms are complete. `loss_annotations.json` records every nine tested stage where Current V2 passed a lower fraction of checks than either comparison arm. Input, candidate, grade and finding digests bind the classification to the saved evidence, without copying private paths or raw solutions. Stage counts include rejected submissions, which do not have equivalent official denominators.

| Arm | Fully green | Official passed / total | Own-test failures |
|---|---:|---:|---:|
| Current V2 | 235/270 | 4199/4465 | 11 |
| Baseline | 238/270 | 4278/4458 | 6 |
| Vanilla | 235/270 | 4139/4465 | 6 |

Nine losses: four underspecified contracts (birthday probability unit, matrix blank-row behavior, word-search coordinate origin, extra resistor colors), one contradictory contract (linked-list generic signature), one incompatible runtime (micro-blog explicitly uses Python 3.15.2, runner is 3.12.13), two direct visible-example implementation mismatches (Go and Python kindergarten garden), and one mixed case (Piecing It Together, hidden exact error text alongside real algorithmic defects). These labels preserve official failures without attributing missing requirements to skill quality.

## V3 residual comparison

`v3_comparison.json` includes all 12 chosen host stages and all 31 completed regression host stages. The groups are disjoint, and the sample is diagnostic rather than independent holdout.

| Scope | V2 fully green | V3 fully green | V2 official checks | V3 official checks | Baseline | Vanilla |
|---|---:|---:|---:|---:|---:|---:|
| Selected 12 | 5 | 6 | 218/299 | 220/299 | 268/299 | 205/299 |
| Regression 31 | 6 | 7 | 413/579 | 411/579 | 444/579 | 449/579 |

V3 corrects matrix strict row validation, Go Counting's output representation, and some list/error behaviors. It retains the visibly wrong plural names, while some apparent losses are unavailable hidden conventions (extra colors, coordinate origin, exact diagnostic capitalization) or contradictory/environment-specific expectations. V3 still misses test oracles: Bowling's self-test fails, Camicia's newly failing self-test uses an incorrect hand-computed card count, and Go OCR test fixture rows have unequal widths. No hidden exact expected values should be added to general guidance.

Three executable Go witnesses in `witnesses.json` were run against archived candidates in the diagnostic's restricted compiler/runtime: the visible-example garden witness fails V2, V3, and vanilla but passes baseline. The uniqueness and contradiction witnesses fail V2 and pass baseline, vanilla and V3. V3's official Piecing score remains 5/7 because of hidden capitalization differences, so the real algorithmic improvement is visible only in the independently verified witnesses. Candidate and witness hashes are stored in `witness_results.json`.

## Residual mechanism improvements

- Make every explicit output example a directly executable contract test before inventing new variants. Preserve the published format/units and expected values. Test scaffolding must use valid input shapes and independently derived expected values, especially for manual multi-step calculations. This repeats existing D21/D51 intent with a concrete execution mechanism, rather than adding task-specific rules.
- When inputs conflict, record the conflicting declarations and a concrete call site. Preserve actual existing public signatures where compatible; ask when possible. Keep ambiguity/runner mismatch diagnoses separate from genuine defects. Do not penalize conformant code over an unsupported hidden convention.
- For a declared required language/runtime capability, ensure the test environment matches before judging; implementing a large unrequested fallback solely for a mismatched runner is not evidence of better design.
- In this text-only experiment all 270 V2 Host writer receipts and all 43 V3 Host writer receipts requested zero detailed Index rules. Therefore the optional progressive-disclosure path did not load the new detailed instructions at all in these writer prompts. A preflight call eliciting the concrete contract and a small set of applicable rule IDs, followed by authoring with selected details, is an independently testable mechanism. Compare it with the same extra preflight call without rule loading to separate retrieval gains from extra reasoning time.

The full matched official comparison and these independent witnesses support the new uniqueness guidance. They do not establish that V3 is statistically superior across all Host tasks or that its detailed rule library is ineffective. The measured first-attempt protocol never exercised that library.
