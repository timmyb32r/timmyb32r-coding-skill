# Feedback-assisted independent witness repairs

The first-attempt benchmark stays immutable. This separate experiment replays all 16 original host witnesses against a single frozen arm using the pinned source metadata and existing restricted execution adapters. Only failing witnesses grounded in a public contract enter the repair queue. An ambiguous expected behavior is still reported as a mechanical failure, but it does not guide the repair.

For each eligible task, the author sees the existing candidate, public task requirement, independent minimized witness and its rationale. The public witness is an original test written independently of the hidden official test suite. The author receives no hidden test source, output, failure identities, or official score. A maximum of two attempts is permitted.

Each repaired candidate is tested using both the independent witness and the original official grader. A successful repair requires a previously red witness to turn green, with no loss of any previously passing official test identity. Official counts alone are insufficient to establish this. Python garden capitalization is evaluated separately from the semantic plural-name requirement.

Example command from the repo root, after preparing the pinned source checkouts and Docker image as described in the diagnostic README:

```sh
python3 -B benchmark/diagnostic/witness_repair.py \
  --run /private/first-attempt-host \
  --run /private/regression-host \
  --skill-root /path/to/frozen-skill-checkout \
  --output /private/witness-repair-receipts \
  --scratch /private/docker-shared-scratch \
  --python-image python:3.12.13 --jobs 3 --attempts 2
```

The runner validates source and skill hashes, locks a separate private receipt directory, and supports restarting with the same arguments. It checks the weekly usage quota before each model call. The runner is frozen to the Codex client: `TIMMY_CLIENT=deepclaude` is rejected with a clear error, so its receipts stay comparable. The printed JSON summary contains only status, hashes, contract classifications and quantitative results, while source and raw test evidence remain in local private receipts.

The resulting metric is explicitly feedback-assisted. It is not a first-attempt win and does not change the original leaderboard.
