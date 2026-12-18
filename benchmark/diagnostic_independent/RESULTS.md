# Independent repeated profile comparison

The prior 306-task diagnostic found V2 −0.65 percentage points and V3 −0.75 points versus the old skill on mean normalized correctness. Paired task-chain bootstrap intervals (5,000 resamples) were respectively [−2.25, +0.89] and [−2.41, +0.77] percentage points, which include zero. The compact profiles had nearly identical lengths and an identical Index; all 932 V2/V3 author submissions requested zero detailed rules. Consequently, the experiment could not identify the 18 detailed rule extensions as the cause. The largest SlopCodeBench losses included incomplete candidate snapshots, syntax errors, and public-contract/fixture inconsistencies. The host audit found two related missed public examples, several underspecified or conflicting contracts, and an environment mismatch. These observations informed general guidance to reconcile the public contract and choose a simple adequate design. No known test answer enters the new cue.

## Selection before confirmation

Two independent task authors supplied disjoint, previously unseen Python tasks and checked expected outcomes against independent reference implementations. They cross-audited the other set without seeing model candidates. All 124 new check statements passed the reference verification. The sets were frozen before generation. The [plan](PLAN.md) fixes the selection criterion and separation of the confirmation set. GPT-6.2 Sol Medium, two independent repetitions per task and identical text-only author and blind judge protocols. All candidates retained their own preceding workspace; external checks rerun cumulatively. Each task contributes equally.

| Profile | Green stages | Official checks | Architecture /25 | Readability /25 | Tests /25 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Previous | 20/20 | 98/98 | 24.875 | 24.917 | 23.958 |
| V2 | 20/20 | 98/98 | 24.958 | 24.792 | 23.917 |
| Contract | 20/20 | 98/98 | 24.958 | 24.875 | 24.292 |
| Checklist | 20/20 | 98/98 | 24.875 | 24.875 | 23.875 |

All four tied on functional correctness. Contract tied V2 on architecture and had higher readability, so it advanced by the predeclared criterion. The subsequent namespace-isolated self-test regrade confirmed all four had 20/20 passing author self-test suites. No author requested additional details.

## Independent confirmation

| Profile | Green stages | Official checks | Architecture /25 | Readability /25 | Tests /25 | Executed author test suites |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous | 22/22 | 262/262 | 24.792 | 24.667 | 24.292 | 22/22 |
| Contract | 22/22 | 262/262 | 24.958 | 24.875 | 24.333 | 20/22 |

Contract gained 0.167/25 architecture points and 0.208/25 readability points, with the same functional correctness. The paired task bootstrap descriptive intervals for Contract minus previous were [+0.042, +0.333] for architecture, [0, +0.417] for readability and [−0.333, +0.375] for tests. The sample contains only six independent tasks, despite two repetitions and 22 stages per profile. All implementation checks hit the ceiling. The small architectural result is promising, not proof of broad superiority or improvement on the 306-task corpus. Both author test failures were in one chain and came from erroneous expected results about ordered state transitions; the second stage inherited one erroneous test and introduced another with the same mechanism. The production implementations passed all external checks. The blind judge did not detect the erroneous test oracle. Executable verification remains important.

## Public self-test feedback

After freezing first-attempt results, the same separate repair policy screened all 44 confirmation snapshots. The 42 passing self-test suites needed no model call. Both failed Contract snapshots received one repair attempt using only the public requirements, candidate, author tests and their actual failure output. The repairs passed both author suites and preserved every previously passing official check (5/5 and 10/10). Previous remained at 22/22 and Contract reached 22/22 in this separate repair measurement. The two repairs are independent snapshots; this is not a replay of the entire chain. Four additional model receipts covered two repairs and two blind reviews. First-attempt scores and the original chain ancestry remain unchanged.

## Decision

Use the exact measured Contract wording in the main profile. It restores the prior compact core and adds a short cue to reconcile public examples, interface, boundaries, errors, effects and prior guarantees before choosing a sufficient design. All 18 approved detailed rule extensions and the full Index remain. Core growth versus V2 is 406 characters, with roughly 100 additional input tokens per matched first-stage author submission. The full model's ability to run tools and use the independent code-review workflow was not measured by this text-only experiment. The main skill already requires execution of tests and independent derivation of expected outcomes.

[Machine-readable results](results.json) retain exact profile, task, model and image identities, task-level outcomes, bootstrap intervals and regraded self-test counts. The 124 completed stages account for 248 successful author/judge receipts, 4,356,475 input tokens (2,242,560 cached) and 431,963 output tokens. Infrastructure failure produced no grade and all 48 original author samples were reused. The artifact includes no private candidate code or raw model output.
