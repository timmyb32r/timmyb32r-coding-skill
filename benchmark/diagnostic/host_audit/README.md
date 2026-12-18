# Review of failed Exercism host stages

The 39 records preserve the official stage outcomes and distinguish established failures from missing or inconsistent task contracts and infrastructure issues. `annotations.json` includes canonical SHA-256 digests of the archived input, grade and findings (UTF-8 JSON with sorted keys and compact separators). Reasons are independently checked against the provided contract and official logs. The candidate code was also read where the diagnosis required it.

| Status | Stages |
|---|---:|
| `implementation_defect` | 6 |
| `mixed` | 6 |
| `underspecified_contract` | 19 |
| `contradictory_contract` | 5 |
| `submission_boundary` | 2 |
| `runner_environment` | 1 |

An underspecified contract does not erase the original official failure. It limits conclusions about whether the original author could have inferred the expected behavior. In particular, the micro-blog exercise requires Python 3.15.2 but the historical runner used 3.12.13. The Pascal candidate really is recursive: the judge's hidden demand for a stack overflow rejects a logarithmic-depth recursive algorithm. Neither warrants teaching the skill to reproduce those failure conditions.

`witnesses.json` contains 12 original minimized executable checks, independently written from the task contract or a documented review concern. Each `test` is a Python script that imports the candidate module or a Go test file in the corresponding package. To run it, retrieve the candidate from its original public-corpus task (the original model output is local evidence only), place the witness in a temporary workspace beside the candidate and execute it in an isolated runtime. For Go, apply it as `witness_test.go` and run `go test -run '^TestWitness$'`. For Python, run the script with the candidate directory importable. Use a time and memory cap, particularly for the ledger progress witness. The ledger witness independently passed against the supplied starter before its refactor.

`witness_results.json` records the reproduced red results on the actual archived candidates. Go used the local toolchain 1.26.4 with dependency resolution disabled. Python used an isolated 3.12.13 Docker image, read-only candidate mount, no network and limited memory. The ledger candidate exhausted the memory limit, consistent with the original timeout and its missing loop-progress update. No corrected implementation is claimed yet; these witnesses are executable regression inputs for future regenerated candidates.

## Replay with generated diagnostic receipts

Use the pinned source checkouts and sandbox prerequisites in the [diagnostic README](../README.md). Provide a local Python 3.12 Docker image (`docker pull python:3.12.13` when preparing the environment) and choose a Docker-shared temporary directory on Colima. The runner will never pull images during candidate execution.

```sh
python3 -B benchmark/diagnostic/host_audit/replay.py \
  --run /path/to/diagnostic-current-host \
  --scratch /path/to/private-docker-shared-directory
```

Multiple `--run` arguments select disjoint scopes of the same arm. The runner checks the frozen witness digests, pinned task metadata and nonoverlapping manifests before reading candidates. It loads only the implementation declared by official source metadata and trusted editor files. Go reuses the diagnostic's restricted build and execution wrappers. Python uses a private, disposable Docker bind mount and limits memory, processes, CPU, and runtime. No candidate code executes in an unsandboxed host process. The JSON report includes statuses and candidate hashes without candidate code or raw logs. Exit status 1 means at least one contract-supported witness failed, was not available, or could not be evaluated. Infrastructure issues remain separate from skill failures. The original mechanical counts include all 16 historical checks. Contract counts exclude ambiguous expectations from the required pass set.

Offline validation:

```sh
python3 -B -m unittest discover -s benchmark/diagnostic/host_audit -p 'test_*.py'
```

`known_losses.json` adds four witnesses from the interim V2 comparison: two independently reproduced failures of a unique-completion search and one independent arithmetic oracle for a self-test, and a visible-example formatting check. The paired receipts in `known_losses_results.json` preserve the baseline, vanilla and V2 outcomes. The replay helper executes all 16 witnesses when candidates are available.


## Contract classification

`contracts.json` binds each independent contract decision to the original witness SHA-256. Three original checks have ambiguous expectations and remain visible in mechanical results without becoming required passes: duplicate undirected edges (the contract allows a possible multigraph), letter-only counts (prose conflicts with the starter's rune-count comments), and a guessing-game check that assumes an unnamed enum member and state property. Twelve witnesses have confirmed contracts. Python garden plural forms are also supported by the public examples, but exact capitalization is ambiguous, so a separate case-insensitive witness checks that semantic requirement. Its digest is recorded independently. Historical witness descriptions, tests and result hashes remain unchanged.

Every new replay records the original `status`, the contract decision, and the effective `contract_result`. For the Python garden it also records the semantic check's separate receipt. The independent feedback-assisted repair experiment described in [WITNESS_REPAIR.md](../WITNESS_REPAIR.md) uses the same contract catalog.
