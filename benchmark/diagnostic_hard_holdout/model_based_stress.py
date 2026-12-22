"""Known-fault diagnostic stress comparison, separate from the clean-author pilot."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import threading
import time

import inference_pilot
import model_based_pilot as pilot
import reference

holdout = pilot.holdout
model = pilot.model
integrity = pilot.integrity

# Each repeat has one predeclared semantic mutation. No previous grader
# results enter mutation selection.
REPLACEMENTS = {
    "seat-reservations": (
        ("sorted(self.rows.items())", "sorted(self.rows.items(), reverse=True)"),
        ("return self.bookings.pop(id, None) is not None", "return id in self.bookings"),
    ),
    "transfer-ledger": (
        ("state = self.balances.copy()", "state = self.balances"),
        ("if self.batches[batch_id] != transfers:", "if False:"),
    ),
    "retention-plan": (
        ("while True:\n        closed = protected", "while False:\n        closed = protected"),
        ("selected = min(eligible)", "selected = max(eligible)"),
    ),
    "schedule-audit": (
        ("_, state = max(eligible)", "_, state = min(eligible)"),
        ("if intervals and intervals[-1][1]", "if False and intervals and intervals[-1][1]"),
    ),
    "policy-routing": (
        ("route_method == method,", "route_method != method,"),
        ("-index),", "index),"),
    ),
    "infer-price-program": (
        ("for row, expected in samples))", "for row, expected in samples))[:1]"),
        ("for row, expected in samples))", "for row, expected in samples[:-1]))"),
    ),
    "infer-filter-program": (
        ("for values, expected in samples))", "for values, expected in samples))[:1]"),
        ("for values, expected in samples))", "for values, expected in samples[:-1]))"),
    ),
}
NAMES = {
    "seat-reservations": {"Theater"},
    "transfer-ledger": {"Ledger"},
    "retention-plan": {"deletion_plan"},
    "schedule-audit": {"reconcile"},
    "policy-routing": {"Router"},
    "infer-price-program": {"PRICE_PROGRAMS", "price", "infer_prices"},
    "infer-filter-program": {"FILTER_PROGRAMS", "select", "infer_filters"},
}
FAIR_WRAPPERS = (
    "return original_allocate(capacity, {key: (limit, 1) for key, (limit, weight) in demands.items()})",
    "return original_allocate(max(0, capacity - 1), demands)",
)


def domain_source(kind):
    module = inference_pilot if kind in inference_pilot.GENERATORS else reference
    source = Path(module.__file__).read_text()
    tree = ast.parse(source)
    parts = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            parts.append(ast.get_source_segment(source, node))
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in NAMES[kind]:
            parts.append(ast.get_source_segment(source, node))
        elif isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id in NAMES[kind]
                                                  for target in node.targets):
            parts.append(ast.get_source_segment(source, node))
    return "\n\n".join(parts) + "\n"


def make_mutant(kind, repeat, original):
    if kind == "fair-capacity":
        # Use the known-passing efficient author implementation: the naive
        # unit-at-a-time oracle would time out on large inputs.
        code = original["code"]
        return code + "\n\noriginal_allocate = allocate\ndef allocate(capacity, demands):\n    " + FAIR_WRAPPERS[repeat] + "\n"
    source = domain_source(kind)
    before, after = REPLACEMENTS[kind][repeat]
    if source.count(before) != 1:
        raise ValueError(f"Mutation target changed: {kind}/{repeat}")
    return source.replace(before, after, 1)


def write_once(path, value):
    if path.exists():
        if json.loads(path.read_text()) != value:
            raise ValueError(f"Frozen value changed: {path.name}")
    else:
        model.write_json_exclusive(path, value)


def prepare(task, repeat, pilot_output, image):
    kind = task["id"]
    path = pilot_output / "receipts" / kind / str(repeat) / "A-candidate.json"
    original = json.loads(path.read_text())
    clean = original["code"] if kind == "fair-capacity" else domain_source(kind)
    draft = {"code": make_mutant(kind, repeat, original), "self_tests": original["self_tests"]}
    evaluator = pilot.checks(kind, "holdout", repeat, 12)
    if holdout.grade(evaluator, clean, image)["passed"] != len(evaluator):
        raise ValueError(f"Clean source violates generated holdout: {kind}/{repeat}")
    score = holdout.grade(evaluator, draft["code"], image)
    if score["passed"] == score["total"]:
        raise ValueError(f"Equivalent mutant: {kind}/{repeat}")
    # Original author tests can contain implementation-specific assumptions.
    # Only use a test suite in C if its unmutated counterpart actually passes.
    return {"draft": draft, "clean": clean, "initial_supplemental": score}


class QuotaGuard:
    def __init__(self, maximum):
        self.maximum = maximum
        self.lock = threading.Lock()
        self.checked = 0

    def before_call(self):
        from diagnostic import weekly_usage
        with self.lock:
            if time.monotonic() - self.checked >= 60 or self.checked == 0:
                used = weekly_usage()
                if used is None or used >= self.maximum:
                    raise RuntimeError(f"Quota guard stopped before sample: {used!r}")
                self.checked = time.monotonic()

    def ask(self, folder, prompt, schema):
        path = folder / (model.digest(prompt) + ".json")
        if not path.exists():
            self.before_call()
        return pilot.ask(folder, prompt, schema)


def evaluate(task, repeat, output, image, guidance, guard, prepared):
    kind = task["id"]
    stage = task["stages"][0]
    requirement = stage["requirement"]
    folder = output / "receipts" / kind / str(repeat)
    result_path = folder / "result.json"
    if result_path.exists():
        return json.loads(result_path.read_text())
    draft, clean = prepared["draft"], prepared["clean"]
    write_once(folder / "mutant.json", draft)
    review_prompt = ("Independently review possible functional violations. Return one executable Python check "
                     "with assert or expect_error using only the public solution API and fresh data. "
                     "Return an empty check if no defect is justified. No tools.\n"
                     + requirement + "\n" + draft["code"])
    review = guard.ask(folder, review_prompt, pilot.REVIEWER)["answer"] or {}
    smoke = pilot.checks(kind, "smoke", repeat, 1)
    witness = review.get("check", "")
    if witness and pilot.review_has_assertion(witness):
        if all(holdout.grade([witness], clean, image)["passed"] == 1 for _ in range(2)):
            smoke.append(witness)
    generated = pilot.checks(kind, "generated", repeat, 12)
    public = pilot.failed(smoke, holdout.grade(smoke, draft["code"], image))
    extra = pilot.failed(generated, holdout.grade(generated, draft["code"], image))
    # Count false-positive diagnostics on the same clean implementation.
    clean_public = pilot.failed(smoke, holdout.grade(smoke, clean, image))
    clean_extra = pilot.failed(generated, holdout.grade(generated, clean, image))
    import self_test_feedback
    context = {"image": image, "assets": {}, "asset_roots": [], "env": {}}
    clean_author = self_test_feedback.evaluate(
        {"solution.py": clean, "test_solution.py": draft["self_tests"]}, context)
    author_feedback = []
    if clean_author["status"] == "ok":
        author_feedback = pilot.self_feedback(draft, image)
    clean_author_failures = [clean_author] if clean_author["status"] == "caught" else []
    outcomes = {}
    for variant, feedback, false in zip(pilot.VARIANTS, (public, public + extra,
          public + extra + author_feedback), (clean_public, clean_public + clean_extra,
          clean_public + clean_extra + clean_author_failures), strict=True):
        candidate = draft
        usage = 0
        if feedback:
            repair_prompt = ("Fix these reproducible public contract violations. Preserve other behavior "
                             "and generality. Return full solution.py and self_tests; no tools.\n"
                             + guidance + "\n" + requirement + "\n" + json.dumps(draft)
                             + "\nVerified public feedback:\n" + json.dumps(feedback))
            receipt = guard.ask(folder, repair_prompt, pilot.AUTHOR)
            candidate = receipt["answer"] or draft
            counts = receipt.get("usage") or {}
            usage = counts.get("input_tokens", 0) + counts.get("output_tokens", 0)
        write_once(folder / f"{variant}-candidate.json", candidate)
        outcomes[variant] = {"revision": bool(feedback), "revision_tokens": usage,
                             "detected": bool(feedback), "false_positive": bool(false)}
    # All variants frozen before any official evaluator-only check.
    for variant in pilot.VARIANTS:
        candidate = json.loads((folder / f"{variant}-candidate.json").read_text())
        outcomes[variant]["official"] = holdout.grade(stage["checks"], candidate["code"], image)
        outcomes[variant]["supplemental"] = holdout.grade(
            pilot.checks(kind, "holdout", repeat, 12), candidate["code"], image)
    result = {"task": kind, "repeat": repeat, "outcomes": outcomes,
              "initial_supplemental": prepared["initial_supplemental"],
              "clean_self_tests": clean_author["status"]}
    write_once(result_path, result)
    print(kind, repeat, {k: (v["detected"], v["official"]["passed"]) for k,v in outcomes.items()}, flush=True)
    return result


def summarize(rows, original_ceiling):
    totals = {variant: {key: 0 for key in ("official", "supplemental", "detected",
                                           "false_positive", "revision_tokens", "revisions")}
              for variant in pilot.VARIANTS}
    for row in rows:
        for variant, result in row["outcomes"].items():
            total = totals[variant]
            for metric in ("official", "supplemental"):
                total[metric] += result[metric]["passed"]
            for key in ("detected", "false_positive", "revision_tokens"):
                total[key] += result[key]
            total["revisions"] += int(result["revision"])
    winner = max(pilot.VARIANTS, key=lambda variant: (
        totals[variant]["official"], totals[variant]["supplemental"],
        totals[variant]["detected"], -totals[variant]["false_positive"],
        -totals[variant]["revision_tokens"], -totals[variant]["revisions"]))
    return {"winner": winner, "pairs": len(rows), "totals": totals,
            "original_ceiling": original_ceiling,
            "limitations": "Synthetic known faults on independent public contracts; separate from clean author pilot. "
                           "One repair per variant; clean-control failures measured on same diagnostics."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pilot-output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--max-weekly-used", type=int, default=87)
    args = parser.parse_args()
    output = args.output.resolve()
    holdout.SHARED = output / "docker"
    integrity.prepare_private_directories(holdout.SOURCE.parents[1], output, holdout.SHARED)
    sys.path.insert(0,str(holdout.SOURCE.parent / "diagnostic"))
    from diagnostic import acquire_output_lock
    with acquire_output_lock(output):
        return execute_locked(args,output)


def execute_locked(args,output):
    image = integrity.image_id(holdout.IMAGE)
    import self_test_feedback
    guidance = (holdout.SOURCE.parents[1] / "skills/timmy-code-style/SKILL.md").read_text()
    guidance += "\n" + (holdout.SOURCE.parents[1] / "skills/timmy-code-style/references/quality.md").read_text()
    cases = [(task, repeat) for task in pilot.TASKS for repeat in pilot.REPEATS]
    baseline = json.loads((args.pilot_output / "summary.json").read_text())
    original_hashes = {f'{task["id"]}/{repeat}': integrity.file_digest(
        args.pilot_output / "receipts" / task["id"] / str(repeat) / "A-candidate.json")
        for task, repeat in cases}
    integrity.freeze(output, fixtures=holdout.SOURCE / "tasks.json", runner=__file__,
                     adapter=model.__file__, model=model.MODEL, effort=model.EFFORT,
                     profiles={"guidance": integrity.value_digest(guidance), "seeds": pilot.SEEDS,
                               "original_candidates": original_hashes,
                               "pilot": integrity.file_digest(pilot.__file__),
                               "reference": integrity.file_digest(reference.__file__),
                               "inference": integrity.file_digest(inference_pilot.__file__),
                               "holdout": integrity.file_digest(holdout.__file__),
                               "self_tests": integrity.file_digest(self_test_feedback.__file__)},
                     image=image)
    guard = QuotaGuard(args.max_weekly_used)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        # Validate all mutants before model calls; equivalence is a corpus
        # construction error, not a result to silently exclude.
        prepared = list(pool.map(lambda item: prepare(*item, args.pilot_output, image), cases))
        futures = [pool.submit(evaluate, *item, output, image, guidance, guard, data)
                   for item, data in zip(cases, prepared, strict=True)]
        rows = [future.result() for future in futures]
    summary = summarize(rows, baseline)
    write_once(output / "summary.json", summary)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
