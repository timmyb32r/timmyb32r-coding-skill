# Try 01 · Frozen protocol

One round, one answer, no hints from tests or other models. A and B use SlopCodeBench checkpoints 1 and 2, not the full benchmark. C is a new Go/Uber Fx problem. Six general entrants solve all included tasks. Samber is eligible for C only. No ranking by aggregate until each eligible cell exists. If quota is tight after pilot A, omit B for everyone before collecting B or C. Never exclude an individual loss.

All entrants get one tool-free generation, the same model, reasoning level, timeout and structured output. Fixed submission format is implementation + tests. There is no interactive compiler feedback or human repair. For A/B a **fresh vanilla** maintainer gets both requirements and the first submission, never test results or skill. The second requirement is withheld from the first writer. Measure new functionality and retention separately. Record static size, branch counts and changed lines as diagnostics only.

Before revealing results, grade each task on a 100-point scale:

* 30 correctness — equal weight per first-stage functional group. Compilation failure of the implementation alone scores zero for the task. Below 50% functional success or complete failure of Go lifecycle/startup caps the task at 49. Tests authored by entrants count only in their testing category.
* 25 evolution — two thirds fraction of new functional groups passed, one third fraction of initial groups passing after handoff. No handoff on C, redistribute this weight proportionally.
* 15 architecture — mean of boundaries, contracts and proportionality.
* 10 readability — mean of comprehension and naming.
* 10 reliability — operational failure handling.
* 10 testing — independent assessment of test quality, zero if own tests absent or failing.

One blind judge per submission, no task-specific skills, no test reports. Each subjective axis uses 0–4 with concrete evidence. No points for design patterns or line counts alone. A separate blind pairwise judgement for each challenger vs Timmy is diagnostic only. Reverse order for all Timmy losses and close calls (within 3 points of task score); any disagreement is inconclusive. The ranking averages unrounded task totals and displays one decimal; report alternate weights and leave-one-out. No claims of significance. Keep usage separate from quality. Freeze first answers, no cherry picking or repair. An infrastructure failure is neither a zero nor permission to retry a scored answer.

First submission and judge timeout: 180 s per call. Handoff: 360 s for the larger combined specification and both complete files. Infrastructure errors stop that batch. Never regenerate a completed answer.

## Amendment before the second judging pass

The initial judge prompt omitted the runtime and file constraints given to the writers. One review penalized Python 3.12 code for failing on 3.11. Discard the entire first judging pass and rerun every individual and paired assessment with the exact same environment description as the writer, regardless of score changes. Preserve allocation, order, submissions, executable results, weights and reversal criteria. Only the corrected pass counts.
