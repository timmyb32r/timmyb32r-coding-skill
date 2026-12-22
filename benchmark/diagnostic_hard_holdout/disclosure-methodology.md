# Active rule disclosure pilot

The eight mechanisms share the complete value and rule-title index and canonical rule catalog. Every route can supply up to three exact rules. Task requirements are accumulated across two checkpoints. The two independent task domains and two repetitions are frozen by the manifest before sampling; hidden tests never appear in prompts or repair feedback.

| Arm | How detailed rules are delivered |
|---|---|
| A | Index only |
| B | Optional author request after the first draft |
| C | Author plan with rule selection before implementation |
| D | Deterministic routing on generic contract terms |
| E | Rule selection from risks in a draft before final implementation |
| F | Independent reviewer selects rules after public tests, then verifies a repair |
| G | Independent expert selects rules from public requirements before implementation |
| H | Extra planning call without detailed rules, with the same two-call initial budget as C |

Use a frozen profile receipt containing the full Index. The Docker image must already exist locally.

```sh
export TIMMY_HARD_IMAGE=python:3.12.13
export TIMMY_MODEL=gpt-6.2-sol
export TIMMY_CLIENT=codex
python3 -B benchmark/diagnostic_hard_holdout/disclosure_pilot.py \
  --output "$HOME/disclosure-pilot" --profile "$PROFILE_RECEIPT" \
  --jobs 24 --container-jobs 4 --max-weekly-used 88
```

The output must live in a private directory outside the checkout and be accessible to Docker. The manifest freezes profile, rules, fixtures, model, image and per-route call ceiling. All arms get the same public-check repair opportunity; F reviews even when the public checks pass. A repair is promoted only if it resolves a public failure and preserves every previously passing public check. Held-out scores are collected after decisions. The pilot measures calls, tokens, detailed rule IDs delivered, first and final correctness, and green chains. H matches C in the initial number of calls; actual token usage is reported because the amount of returned text varies. This is a small comparison of mechanisms rather than a statistically conclusive model ranking. The text-only runner is separate from tests of native tool-capable workflows.

A separate confirmation selects the winner from the immutable completed pilot
and runs it against the index and voluntary-lookup controls on a fresh two-stage
contract. If the winner is already a control, the next ranked arm fills the third
slot. The pilot rank remains fixed regardless of the confirmation score.

```sh
python3 -B benchmark/diagnostic_hard_holdout/disclosure_confirm.py \
  --pilot-output "$HOME/disclosure-pilot" --output "$HOME/disclosure-confirmation" \
  --max-weekly-used 88
```

The confirmation command validates the exact pilot runner and source hashes before
recomputing the selection from every checkpoint. If a later revision changes any
of those files, reproduce the pilot and confirmation from the original source
snapshot. Historical results remain bound to the code recorded in their manifest.
