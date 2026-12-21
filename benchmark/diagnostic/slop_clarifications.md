# SlopCodeBench clarification variants

The default benchmark continues to use the original pinned specification and grader. The clarification variant is a separate benchmark. Its numbers must not be mixed with historical SlopCodeBench scores, official leaderboards, or independent untouched holdouts.

To compare all participants under the same clarified contract, set `TIMMY_SCB_CLARIFICATIONS=v2` for every run, including the no-skill baseline, and use distinct output directories. Leave it unset for original or held-out tasks. The task manifest records the variant, patch SHA-256 and upstream revision. The author task and public diagnostic use the same cumulative additions; no participant-specific prompt or test is involved. Resume and author-reuse validation compare the complete task manifest. The underlying pinned archive remains unchanged.

[`slop_clarifications_v1.json`](slop_clarifications_v1.json) records the affected stage, reason, exact source checksum, and public amendment. It covers the four previously studied families. These amendments clarify unexpressed grammar and serialization rules, spec/test differences, and ambiguous input/output examples. The distinguishing examples use new small data. They are public requirements for this variant, not evidence that the author inferred the original hidden intent. New variants should be evaluated on independent tasks without these hints as well.

## Contradictory assertion

Dynamic Buffer checkpoint 2 expects rising-edge toggling; checkpoint 3 expects every true event, on identical sample and runtime sequences. Both sets of tests are executed at checkpoint 3 and 4 in the original suite. The v1 public contract explicitly supersedes the rising-edge behavior at checkpoint 3. In both variants, the staged copy of the old duplicate function has its test name disabled from checkpoint 3 onward. All other tests remain unchanged, and the newer toggle test covers all supported target languages. The two superseded old parameterizations are no longer in either variant denominator. No candidate-sensitive selection is applied. The original source and archive remain untouched.

When upgrading the upstream revision, review these additions against new public contracts and private evaluation changes. Remove amendments made redundant by upstream fixes. The loader rejects an unexpected version, changed checkpoint text or changed superseded test source. A new revision needs a separately named and reviewed patch.


## Version 2

[`slop_clarifications_v2.json`](slop_clarifications_v2.json) retains the v1 additions and grading correction. It resolves scalar presentation in YAML, implicit table aliases and computed decimal presentation in SQL, the media identity rule and semantic HTML listing, and contradictory Dynamic Buffer illustrations and accumulation semantics. New examples illustrate general behavior with fresh values. The actual input-specific transformation inference is still the task of the generator.

The original v1 file remains unchanged and selectable with `TIMMY_SCB_CLARIFICATIONS=v1`. Both variants use the same test inventory and pinned archive; select v2 before creating a new manifest. Report their scores separately because their public requirements differ.
