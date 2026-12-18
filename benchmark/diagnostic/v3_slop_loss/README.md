# V3 SlopCodeBench loss audit

`snapshot.py RUN_ROOT` produces a sanitized paired comparison from the saved official grading receipts. It lists only tested stages with equal denominators and a strictly lower passed count. Candidate and grade hashes identify private evidence. The snapshot can be refreshed during the experiment; missing stages are not counted as failures or successes. `causes.json` contains manually inspected task-level mechanisms and their confidence. It deliberately distinguishes ambiguity and incomplete adjudication from confirmed defects and does not infer a cause for every individual failed assertion.

The repeated loss of tests across checkpoints does not show multiple independent defects. For example, an import-time failure can prevent almost every prior functional test from executing, and a bad CSV width restriction can invalidate several unrelated-looking ingest checks. Conversely, an apparent regression may actually be an unspecified fixture expectation. The raw candidate, requirement and grading log are excluded.

The ten independent minimized examples in `test_witnesses.py` verify the intended behaviors and explain the mechanisms. They are illustrative executable examples, not replays of the original submitted programs; they do not prove that the profile will consistently avoid the errors. Run `python3 test_witnesses.py`.

## Generalizable conclusions

- Actual entrypoint execution catches missing CLI parameters and imported APIs that syntax checking cannot detect. A multi-stage change should reproduce a prior representative invocation, followed by the new invocation. This already appears in the strengthened D51 and D31 rules.
- Representation must preserve meaningful distinctions: one-column vs non-tabular data, absent fields vs explicit null fields, and whitespace between text boundaries. Check the narrowest valid shape as well as common multi-field examples. D02, D03, D53 and D30 already cover these ideas.
- Prefer named fields for records whose elements have different roles when positional construction and later consumption can diverge. D02 and existing modeling guidance already support this.
- Do not infer that a score difference was caused by the profile from a single generation. A fresh verification pass through the public entrypoint is the most direct remedy for high-blast-radius faults. Mandatory preflight may consume additional calls without improving behavior, so prefer the measured default and focus investment on executable validation rather than instruction accumulation.

Two additional high-impact regressions surfaced near the end. Expanding recursive discovery made arbitrary implementation files enter the test parser, destroying compatibility with directories that contain both tests and solutions. Introducing configuration-driven multi-source execution forced the new binding syntax even on an existing, unambiguous single-source operation. Both changes violate an existing behavior at the point where a new mechanism is selected. Verify old and new paths through that selection point, including their overlap.

The optimizer's absorption check also demonstrates why a postcondition must be evaluated on the representation where its meaning is defined. A gate referenced by name can hide an absorption pattern from a local expression simplifier. A graph-aware check is needed when the promised invariant applies to the whole graph. These are instances of the strengthened contract-preservation and end-to-end testing rules, rather than reasons to enlarge the default instructions again.

## Decision criterion

Use normalized per-task scores as one measure of overall generalization and the check-weighted counts as a separate detector of severe correlated failures. A new profile can improve a few whole tasks while losing much of an earlier task's supported behavior. The final V3-to-V2 matched comparison is effectively flat by per-task average, whereas the check-weighted deficit is substantial, principally due to the long Test Translator chain. The observed gains therefore cannot establish a broadly superior default. Keep the agreed engineering content and distinguish the measured candidate from deployment; select a default using independent holdout behavior, blind design quality, false-positive rates and verified execution gates together.

For the next experiment, use the same public compile/import and representative-entrypoint verification opportunity for all profile arms. Keep first-generation and repaired scores separately. The author adapter must provide the ability to execute the checks, since a text-only response cannot validate its own claims of execution. This addresses high-blast-radius faults directly without adding hidden-test-specific prescriptions.

## Final comparison

All three measured arms have 196 official grading receipts covering all 36 tasks, with matching model/effort, corpus and grader image provenance. One dynamic-config-service-api checkpoint is excluded from paired scoring because V3 had 15 skipped checks and an unequal denominator. The remaining 195 checkpoints have equal denominators in both paired comparisons.

| Pair | V3 stage wins / ties / losses | Mean task delta | Mean stage delta | Weighted passed checks (V3 / comparator) |
|---|---:|---:|---:|---:|
| V3 vs V2 | 56 / 71 / 68 | +0.10 pp | −0.51 pp | 21,439 / 24,789 of 32,355 |
| V3 vs baseline | 47 / 85 / 63 | −1.07 pp | −1.23 pp | 21,439 / 21,751 of 32,355 |

The 92 unique losing stages belong to 26 tasks. Their task-level evidence annotations classify 40 as confirmed defect mechanisms, 20 as mixed, 18 as prior losses and 14 as ambiguous contract/fixture expectations. These counts describe stage records, not independent defect counts. See `losses.json` for the precise stage references, evidence digests, task deltas and exclusions.
