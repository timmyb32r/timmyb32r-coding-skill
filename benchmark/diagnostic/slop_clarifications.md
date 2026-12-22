# SlopCodeBench clarification variants

The default benchmark continues to use the original pinned specification and grader. The clarification variant is a separate benchmark. Its numbers must not be mixed with historical SlopCodeBench scores, official leaderboards, or independent untouched holdouts.

To compare all participants under the same clarified contract, set `TIMMY_SCB_CLARIFICATIONS=v4` for every run, including the no-skill baseline, and use distinct output directories. Leave it unset for original or held-out tasks. The task manifest records the variant, patch SHA-256 and upstream revision. The author task and public diagnostic use the same cumulative additions; no participant-specific prompt or test is involved. Resume and author-reuse validation compare the complete task manifest. The underlying pinned archive remains unchanged.

[`slop_clarifications_v1.json`](slop_clarifications_v1.json) records the affected stage, reason, exact source checksum, and public amendment. It covers the four previously studied families. These amendments clarify unexpressed grammar and serialization rules, spec/test differences, and ambiguous input/output examples. The distinguishing examples use new small data. They are public requirements for this variant, not evidence that the author inferred the original hidden intent. New variants should be evaluated on independent tasks without these hints as well.

## Contradictory assertion

Dynamic Buffer checkpoint 2 expects rising-edge toggling; checkpoint 3 expects every true event, on identical sample and runtime sequences. Both sets of tests are executed at checkpoint 3 and 4 in the original suite. The v1 public contract explicitly supersedes the rising-edge behavior at checkpoint 3. In all variants, the staged copy of the old duplicate function has its test name disabled from checkpoint 3 onward. All other tests remain unchanged, and the newer toggle test covers all supported target languages. The two superseded old parameterizations are no longer in any variant denominator. No candidate-sensitive selection is applied. The original source and archive remain untouched.

When upgrading the upstream revision, review these additions against new public contracts and private evaluation changes. Remove amendments made redundant by upstream fixes. The loader rejects an unexpected version, changed checkpoint text or changed superseded test source. A new revision needs a separately named and reviewed patch.


## Version 2

[`slop_clarifications_v2.json`](slop_clarifications_v2.json) retains the v1 additions and grading correction. It resolves scalar presentation in YAML, implicit table aliases and computed decimal presentation in SQL, the media identity rule and semantic HTML listing, and contradictory Dynamic Buffer illustrations and accumulation semantics. New examples illustrate general behavior with fresh values. The actual input-specific transformation inference is still the task of the generator.

The original v1 file remains unchanged and selectable with `TIMMY_SCB_CLARIFICATIONS=v1`. Both variants use the same test inventory and pinned archive; select v2 before creating a new manifest. Report their scores separately because their public requirements differ.


## Version 3

[`slop_clarifications_v3.json`](slop_clarifications_v3.json) retains the pinned source checksums and the same grading correction. It replaces the example-specific numerical threshold amendment with general inference guidance and distinguishes an explicit missing-neighbor comparison from a run-endpoint operation. It clarifies line-oriented STDIN, raw string file values and delimited null markers, including when a source column should remain numeric.

Version 3 does not resolve every finite-sample ambiguity. An inference procedure must use the supplied examples, documented operator semantics and a deterministic general selection policy. A passing example alone does not justify a fixed name-specific rule. The v1 and v2 patch files remain unchanged and independently selectable. For all comparisons, register the chosen public variant before generation and report scores with its identifier.


## Version 4

[`slop_clarifications_v4.json`](slop_clarifications_v4.json) retains the v3
upstream checksums, test inventory and earlier amendments. Two additional
public clarifications apply to Dynamic Buffer.

- The numeric filter examples now have labeled observations adjacent to each
  ambiguous boundary. These observations distinguish rules that fit the
  original sample equally well. The labels apply to those examples only.
  Generators still infer transformations from supplied data and documented
  operation semantics.
- Examples distinguish bounded trailing windows from prefixes on longer
  sequences and state that a grouped row number counts positions within a
  group independently of the input identifiers.

The additional labels are shared by every participant and versioned as
benchmark requirements. They are excluded from skill text and independent
holdout tasks. Scores for v3 and v4 can be compared on the exact same official
test identities, but the differences include both the clarified requirements
and the diagnostic/skill changes. Preserve the original v1–v3 patch files.


## Version 5

[`slop_clarifications_v5.json`](slop_clarifications_v5.json) retains the v4
public clarifications, source hashes and grading correction. It supplies
additional labeled training observations directly to the pinned Dynamic
Buffer fixtures for the previously clarified numeric boundaries, boolean
selection and short-window/segment ambiguities. The appended rows use
independently chosen IDs, labels and values. The evaluation inputs and expected
outputs are unchanged. The packer only stages the additional `input` and
`output` rows in the selected fixture modules; the original checkout remains
untouched. Each amended source is checked against its declared SHA-256.

This is an amended-training benchmark variant for every participant, not a
change to the original SlopCodeBench leaderboard. The V5 comparison includes
an offline replay of final candidates with V4 (unamended training), keeping
both results separately. The historical V2 and V4 data remain selectable.
