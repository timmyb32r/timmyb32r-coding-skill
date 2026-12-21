# Independent contract-check pilot

The December 21 pilot compared the previous skill (`f05aa18`) with the updated skill and independent contract-test author. Three tasks, five cumulative stages per arm, one repeat, GPT-6.2 Sol Medium, five model calls per stage including the blind design judge. The tasks were defined before the four-family SlopCodeBench audit and contain no local benchmark clarifications. They were used in an earlier confirmation study, so this is not a fresh untouched holdout. No tuning was performed on their new results.

| Metric | Previous | Contract checks |
| --- | ---: | ---: |
| Fully green first submissions | 5/5 | 5/5 |
| Official checks, first submissions | 62/62 | 62/62 |
| Fully green final submissions | 5/5 | 5/5 |
| Official checks, final submissions | 62/62 | 62/62 |
| Blind architecture (0–25) | 24.8 | 24.6 |
| Blind readability (0–25) | 24.2 | 24.6 |
| Blind tests (0–25) | 24.4 | 24.4 |
| Input tokens (including cached) | 595,989 | 624,583 |
| Cached input tokens | 122,880 | 160,000 |
| Output tokens | 69,277 | 70,513 |

The independent author supplied 56 cumulative executable checks. All passed on both the first and final submissions of the updated arm. All ten author self-test suites passed on both versions. The pilot reached a correctness ceiling and cannot establish a causal improvement. The readability difference and architecture difference are small, with three independent tasks and no repeated model samples. The combined profile and workflow changed together. The old profile also had a plan, independent review and revision at an identical number of model calls.

The initial run stopped because the Docker VM did not share the temporary directory used for grading. Eleven completed author/planner receipts were retained and reused after moving to a private shared directory. Fifty accepted receipts were recorded, with 1,220,572 input tokens (282,880 cached) and 139,790 output tokens. Any interrupted receipts without usage data are excluded. The runner now performs an actual sandbox execution preflight before model calls; only this preflight and its regression checks were added after the pilot. The completed run froze runner SHA-256 `c2fccd216870b2be0521c4cea5be3bb3aef4238396d7d62bc4e7e0e55f1d5517`, fixture SHA-256 `65e0835d23dc4381fe5ba341cfd771f81bd0ae047e8e7f3b7a6053700a95a8e4`, combined guidance SHA-256 `0c60a449986c3e902c621dd196c9dfbfb76ed80d6089c0c4d733acd7da7c8ed6` and image `sha256:e33a2c6d30ebf9ed8ca70f754ca5670893ddaa813d4ed48df2bc76cef78f14b3`. Receipts and hidden evaluation details stay outside Git.

The gate replay and upstream contract amendments are separate results with their own denominators. See [the gate documentation](../diagnostic/README.md#static-and-compiler-checks) and [the clarification variant](../diagnostic/slop_clarifications.md). Further expensive experiments should use harder independent tasks where the control has room to improve, with repeated paired runs and a predeclared endpoint. This pilot does not justify a claim that the skill now repairs more SlopCodeBench failures.
