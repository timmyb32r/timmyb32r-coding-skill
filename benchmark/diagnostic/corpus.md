# Diagnostic regression index

`corpus.json` is the index of the completed first-attempt diagnostic run. It freezes the original skill revision, model, effort, source revisions, task identifiers and checkpoint sequences. The index includes all 466 stages across 306 tasks, even when a green stage is only a predecessor of a later regression.

The 207 failed submissions comprise 205 stages with failed official checks and two invalid submissions. Another 85 stages passed their official checks but received judge findings. Treat the 847 primary and 65 second-review findings as hypotheses until independently reproduced. The suggested topic numbers refer to the 18 agreed improvement directions. 627 findings route from category labels, 264 from lexical signals in the reported scenario and consequence, and 21 from manual witness triage keyed by digest. All are routing suggestions, not conclusions about root cause.

The archive contains the full finding text, generated candidate and test logs. They are intentionally kept outside the public repository. Each finding has a one-based ordinal within its original review and a SHA-256 digest of the complete finding. Each stage also records SHA-256 digests of the five authoritative JSON artifacts selected by the original evidence index. A digest covers canonical JSON (UTF-8, sorted keys, compact separators, Unicode preserved). The `scope` retains which evaluation result was selected after grader corrections. `caveats` flags known limitations and corrected grades. Each of the 207 failures has a `disposition`: 180 require ordinary replay, 11 have possible exact-error-message mismatch, eight have a possible fixture assumption mixed with candidate defects, four have a possible source-contract conflict, two were rejected before tests, one ran under a Python version older than the assignment requires, and one checks recursion through a specific stack-limit assumption. These classifications preserve every failed stage and do not adjudicate every fixture issue.

Run the offline checks from the repository root:

```sh
python3 -B benchmark/diagnostic/corpus.py --check
python3 -B -m unittest discover -s benchmark/diagnostic -p test_corpus.py
```

With the local diagnostic archive available, verify the entire tracked index against its receipts:

```sh
python3 -B benchmark/diagnostic/corpus.py --check-archive "$archive"
```

The original archive can be moved because artifact locations are resolved within its original directory structure. For a fresh index print `--from-archive "$archive"` to standard output. The importer validates counts from the completed experiment and does not execute submitted code, call a model or read external network resources.

Official checkpoint replay is a separate, executable check. Use the source pin and checkpoint number when reconstructing tasks, retain predecessor order for multi-stage tasks, and record new official check results separately from historical results. Each judge-only finding requires an independent counterexample or other justified confirmation before being counted as an executable defect regression. The index check measures corpus integrity; it does not establish that an improved skill passes the corpus.

A later independent regrade established a test-isolation issue on all three DAG Execution stages. The upstream tests create private temporary directories outside pytest’s fixture root. A dedicated fixture root fixes candidate access while keeping test modules and reports private. Unchanged original candidates improved from 6/33, 6/41 and 6/51 to 28/33, 34/41 and 40/51. The pinned reference passed 33/33, 41/41 and 51/51. The original targets remain in the regression set; corrected experimental scores must be tracked separately.

## Independent audit of the original run

The [joined index](audit_index.py) checks that the original stage and finding digests match all audit files, with no gaps or duplicate decisions. All 207 official failed stages have dispositions: 59 confirmed candidate defects, 85 mixed cases, 50 contract or fixture uncertainties, four environment issues, two rejected submissions, and seven official mismatches without independently reproduced root cause. The first audit left 75 unresolved stages; an independent second pass refined all 75 while preserving the original dispositions. Seven still remain open regression targets. All 139 judge-only findings across 85 green stages were inspected: 69 confirmed by static candidate tracing and an executable minimized witness, 56 ambiguous, four false positives, and ten unreproduced. These are evidence scopes, not a claim that the updated skill already fixes them.

[Host audit and candidate replay](host_audit/README.md) includes 12 minimized checks proven red on actual archived candidates. The `test_diagnostic_*` witness suites cover additional general causes with original, small executable examples.
