# V3 remaining-host loss audit

The final remaining-host subset contains 227 tasks, all completed. It is disjoint from the earlier 43 V3 selected/regression host tasks. Results are first-attempt author receipts only, with no witness feedback supplied during first generation.

| Official paired outcomes | Wins | Ties | Losses |
|---|---:|---:|---:|
| V3 vs baseline | 3 | 223 | 1 |
| V3 vs V2 | 2 | 224 | 1 |

The sole official loss is Book Store (1/20 versus 20/20). V3 returns dollars as displayed in the public requirement, whereas the official tests expect integer cents. The starter does not declare the return unit. This is a contract ambiguity, with no independently demonstrated mathematical defect.

Four official-green tasks nevertheless have V3 self-test defects. Go Allergies has invalid complement syntax. Go Sum of Multiples and Two Bucket use incorrect manual expected values, and Python Atbash has an incorrect ciphertext fixture. Independent witnesses establish those mistakes without changing actual candidate receipts.

One further genuine regression was established through an adverse serious judge finding. Python REST API returns residual monetary debt after three exactly cancelling decimal loans. All official tests are green, but the independent public-API witness passes V2 and fails baseline and V3. It ran against the exact saved candidates in the restricted Python 3.12.13 image, with its immutable image ID and candidate/witness hashes in witness_results.json. Go Paasio's adverse judge signal is tied in official result: all three arms are rejected at the submission boundary.

The minor_annotations.json file records all 24 adverse minor-only judge findings across 22 tasks. The candidate code and public contract were examined for every finding. Twenty have static evidence of a concrete issue or test gap, including one already established self-test failure. Four retain explicit domain, refactoring or performance uncertainty. These are independent static classifications, without an assertion of direct execution or comparative regression when no such replay exists.

The general refinements supported by the evidence are exact monetary state, explicit output units, compile and run the complete self-test, and derive test oracles from independent state/value models. The minor issues additionally reinforce boundary-specific test fixtures, arithmetic intermediate ranges, and avoiding needless quadratic graph materialization. These mechanisms already overlap the skill's broader principles and do not require task-specific rules.

## Reproduce

From benchmark/diagnostic/ using the pinned source checkouts and private run roots:

```sh
python3 -B -m v3_host_loss.audit \
  --baseline /private/baseline-host --v2 /private/v2-host \
  --v3 /private/v3-remaining-host

python3 -B -m v3_host_loss.replay_witnesses \
  --baseline /private/baseline-host --v2 /private/v2-host \
  --v3 /private/v3-remaining-host --python-image python:3.12.13 \
  --scratch /private/docker-shared-scratch

python3 -B -m unittest discover -s v3_host_loss -p 'test_*.py'
```

The audit checks task metadata, host runner provenance, model/effort, every completed candidate/input/grade receipt, and equal public inputs across arms. Manual decisions are bound to exact candidate and grade hashes. Missing or future unmatched evidence remains unconfirmed. The full audit publishes task IDs, scores, and hashes. Candidate source and original judge prose stay private.
