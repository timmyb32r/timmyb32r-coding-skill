"""Paired first-stage pilot: one draft, independent public diagnostics, three policies."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import random
import sys

import reference as oracle
import inference_pilot
import run as holdout

model = holdout.model
integrity = holdout.integrity
VARIANTS = ("A", "B", "C")
REPEATS = (0, 1)
TASKS = [*holdout.TASKS, *inference_pilot.TASKS]
SEEDS = {"smoke": 521, "generated": 914, "holdout": 2863}
AUTHOR = model.shape(code="string", self_tests="string")
REVIEWER = model.shape(check="string", rationale="string")


def assertion(expression, expected):
    return (
        f"actual = {expression}\nassert actual == {expected!r}, (actual, {expected!r})"
    )


def state_case(kind, rng):
    """Describe calls, calculate expected observations without candidate code."""
    lines = []

    def observe(call, operation):
        try:
            expected = operation()
        except ValueError:
            lines.append(f"expect_error(lambda: {call})")
        else:
            lines.append(assertion(call, expected))

    if kind == "seat-reservations":
        rows = {"orchid": rng.randrange(2, 8), "hazel": rng.randrange(1, 7)}
        ref = oracle.Theater(rows)
        lines.append(f"subject = Theater({rows!r})")
        for _ in range(12):
            key = f"guest{rng.randrange(5)}"
            if rng.randrange(3):
                count = rng.randrange(1, 5)
                observe(f"subject.reserve({key!r}, {count})", lambda: ref.reserve(key, count))
            else:
                observe(f"subject.cancel({key!r})", lambda: ref.cancel(key))
            for key in ("guest0", "guest2", "guest4"):
                observe(f"subject.get({key!r})", lambda: ref.get(key))
    elif kind == "transfer-ledger":
        initial = {key: rng.randrange(2, 15) for key in ("east", "west", "south")}
        ref = oracle.Ledger(initial)
        lines.append(f"subject = Ledger({initial!r})")
        for _ in range(10):
            key = f"txn{rng.randrange(5)}"
            transfers = [(rng.choice(tuple(initial)), rng.choice(tuple(initial)),
                          rng.randrange(1, 8)) for _ in range(rng.randrange(1, 4))]
            observe(f"subject.apply({key!r}, {transfers!r})", lambda: ref.apply(key, transfers))
            if rng.randrange(2):
                observe(f"subject.apply({key!r}, {transfers!r})", lambda: ref.apply(key, transfers))
            for account in initial:
                observe(f"subject.balance({account!r})", lambda: ref.balance(account))
    else:
        ref = oracle.Router()
        lines.append("subject = Router()")
        paths = [("book", "red"), ("book", "blue"), ("pen", "red")]
        patterns = [("book", None), (None, "red"), (None, None), ("pen", "red")]
        for step in range(12):
            method = rng.choice(("GET", "POST", "*"))
            pattern = rng.choice(patterns)
            handler = f"action{step}"
            if rng.randrange(3):
                observe(f"subject.register({method!r}, {pattern!r}, {handler!r})",
                        lambda: ref.register(method, pattern, handler))
            else:
                observe(f"subject.unregister({method!r}, {pattern!r})",
                        lambda: ref.unregister(method, pattern))
            for path in paths:
                observe(f"subject.match('GET', {path!r})", lambda: ref.match("GET", path))
    return "\n".join(lines)


def value_case(kind, rng):
    if kind == "fair-capacity":
        capacity = rng.randrange(30)
        demands = {f"pool{x}": (rng.randrange(13), rng.randrange(1, 6))
                   for x in range(rng.randrange(1, 6))}
        return assertion(f"allocate({capacity!r}, {demands!r})",
                         oracle.reference_fair(capacity, demands))
    if kind == "retention-plan":
        keys = [f"backup{x}" for x in range(8)]
        graph = {key: tuple(parent for parent in keys[:index] if rng.randrange(3) == 0)
                 for index, key in enumerate(keys)}
        keep = rng.sample(keys, rng.randrange(4))
        return assertion(f"deletion_plan({graph!r}, {keep!r})",
                         oracle.deletion_plan(graph, keep))
    events = []
    for revision in range(1, 12):
        start = rng.randrange(-8, 18)
        resource = rng.choice(("dock", "yard", "track"))
        events.append((resource, start, start + rng.randrange(1, 10), revision,
                       rng.choice(("busy", "free", "offline"))))
    events.append(events[0])
    rng.shuffle(events)
    return assertion(f"reconcile({events!r})", oracle.reconcile(events))


def checks(kind, purpose, repeat, count):
    rng = random.Random(SEEDS[purpose] + repeat * 7919)
    if kind in inference_pilot.GENERATORS:
        return [inference_pilot.GENERATORS[kind](rng) for _ in range(count)]
    generate = state_case if kind in {"seat-reservations", "transfer-ledger", "policy-routing"} else value_case
    return [generate(kind, rng) for _ in range(count)]


def ask(folder, prompt, schema):
    path = folder / (model.digest(prompt) + ".json")
    intent = path.with_suffix(".intent.json")
    if not path.exists():
        if intent.exists():
            raise RuntimeError("Unconfirmed pilot model call; do not bill again automatically")
        model.write_json_exclusive(intent, {"prompt_sha256": model.digest(prompt)})
    return model.sample(path, prompt, schema, timeout=600, allow_invalid=True)


def failed(checks_to_run, grade):
    return [{"check": check, "error": result.get("error", "")}
            for check, result in zip(checks_to_run, grade["checks"], strict=True)
            if not result["pass"]]


def self_feedback(draft, image):
    if not draft.get("self_tests"):
        return []
    import self_test_feedback
    result = self_test_feedback.evaluate(
        {"solution.py": draft["code"], "test_solution.py": draft["self_tests"]},
        {"image": image, "assets": {}, "asset_roots": [], "env": {}},
    )
    # Only reproducible test failures become repair feedback.
    if isinstance(result, dict):
        result = [result]
    return [row for row in result if row.get("status") in ("caught", "failed")]


def review_has_assertion(witness):
    try:
        tree = ast.parse(witness)
    except SyntaxError:
        return False
    return any(isinstance(node, ast.Assert) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "expect_error") for node in ast.walk(tree))


def evaluate_pair(task, repeat, output, image, guidance):
    folder = output / "receipts" / task["id"] / str(repeat)
    result_path = folder / "result.json"
    if result_path.exists():
        return json.loads(result_path.read_text())
    stage = task["stages"][0]
    requirement = stage["requirement"]
    identity = {"task": task["id"], "repeat": repeat}
    author_prompt = ("Implement solution.py and optional Python unittest self_tests in separate strings. "
                     "No tools. Do not claim tests ran.\n" + guidance + "\n" + requirement)
    draft_receipt = ask(folder, author_prompt, AUTHOR)
    draft = draft_receipt["answer"] or {"code": "", "self_tests": ""}
    review_prompt = ("Find one concrete functional defect against the public requirement. "
                     "Return a small Python check relying only on public solution API and expect_error "
                     "(or empty check when none is justified); include a reason. No tools.\n"
                     + requirement + "\n" + draft["code"])
    review_receipt = ask(folder, review_prompt, REVIEWER)
    review = review_receipt["answer"] or {}
    smoke = checks(task["id"], "smoke", repeat, 1)
    witness = review.get("check", "")
    if witness and review_has_assertion(witness):
        reference_module = inference_pilot if task["id"] in inference_pilot.GENERATORS else oracle
        reference_source = Path(reference_module.__file__).read_text()
        if all(holdout.grade([witness], reference_source, image)["passed"] == 1 for _ in range(2)):
            smoke.append(witness)
    generated = checks(task["id"], "generated", repeat, 12)
    public = failed(smoke, holdout.grade(smoke, draft["code"], image))
    extra = failed(generated, holdout.grade(generated, draft["code"], image))
    author_test_failures = self_feedback(draft, image)
    outcomes = {}
    for variant, feedback in zip(VARIANTS, (public, public + extra,
                                           public + extra + author_test_failures), strict=True):
        candidate = draft
        usage = 0
        if feedback:
            repair_prompt = ("Correct reproducible contract defects identified below. "
                             "Derive semantics from public contract; keep generality. "
                             "Return complete solution.py and self_tests; no tools.\n"
                             + guidance + "\n" + requirement + "\n" + json.dumps(draft)
                             + "\nVerified public feedback:\n" + json.dumps(feedback))
            receipt = ask(folder, repair_prompt, AUTHOR)
            candidate = receipt["answer"] or draft
            counts = receipt.get("usage") or {}
            usage = counts.get("input_tokens", 0) + counts.get("output_tokens", 0)
        # Freeze variants before any evaluator-only grading.
        candidate_path = folder / f"{variant}-candidate.json"
        if candidate_path.exists():
            if json.loads(candidate_path.read_text()) != candidate:
                raise ValueError("Frozen candidate changed")
        else:
            model.write_json_exclusive(candidate_path, candidate)
        outcomes[variant] = {"revision": bool(feedback), "revision_tokens": usage}
    for variant in VARIANTS:
        candidate = json.loads((folder / f"{variant}-candidate.json").read_text())
        outcomes[variant]["official"] = holdout.grade(stage["checks"], candidate["code"], image)
        supplemental = checks(task["id"], "holdout", repeat, 12)
        outcomes[variant]["supplemental"] = holdout.grade(supplemental, candidate["code"], image)
    result = {**identity, "outcomes": outcomes}
    model.write_json_exclusive(result_path, result)
    print(task["id"], repeat, {k: v["official"]["passed"] for k, v in outcomes.items()}, flush=True)
    return result


def summarize(rows):
    totals = {variant: {key: 0 for key in ("official", "supplemental", "revision_tokens", "revisions")}
              for variant in VARIANTS}
    for row in rows:
        for variant, outcome in row["outcomes"].items():
            total = totals[variant]
            for metric in ("official", "supplemental"):
                total[metric] += outcome[metric]["passed"]
            total["revision_tokens"] += outcome["revision_tokens"]
            total["revisions"] += int(outcome["revision"])
    winner = max(VARIANTS, key=lambda variant: (
        totals[variant]["official"], totals[variant]["supplemental"],
        -totals[variant]["revision_tokens"], -totals[variant]["revisions"]))
    return {"winner": winner, "totals": totals, "pairs": len(rows),
            "limitations": "Shared first drafts; first-stage only; one repair per variant; "
                           "C is execution-backed self-test feedback, not unrestricted tool access."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=6)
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
    guidance = (holdout.SOURCE.parents[1] / "skills/timmy-code-style/SKILL.md").read_text()
    guidance += "\n" + (holdout.SOURCE.parents[1] / "skills/timmy-code-style/references/quality.md").read_text()
    import self_test_feedback
    integrity.freeze(output, fixtures=holdout.SOURCE / "tasks.json", runner=__file__,
                     adapter=model.__file__, model=model.MODEL, effort=model.EFFORT,
                     profiles={"guidance": integrity.value_digest(guidance),
                               "seeds": SEEDS, "reference": integrity.file_digest(oracle.__file__),
                               "inference": integrity.file_digest(inference_pilot.__file__),
                               "holdout_runner": integrity.file_digest(holdout.__file__),
                               "self_test_feedback": integrity.file_digest(self_test_feedback.__file__)},
                     image=image)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(evaluate_pair, task, repeat, output, image, guidance)
                   for task in TASKS for repeat in REPEATS]
        rows = [future.result() for future in futures]
    summary = summarize(rows)
    path = output / "summary.json"
    if path.exists():
        if json.loads(path.read_text()) != summary:
            raise ValueError("Completed summary differs")
    else:
        model.write_json_exclusive(path, summary)
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
