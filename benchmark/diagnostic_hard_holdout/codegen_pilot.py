"""Paired independent code-generation pilot with frozen, carried two-stage chains."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
from pathlib import Path
import random
import subprocess
import sys
from threading import BoundedSemaphore

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "diagnostic"))
import clarified_run as run
import self_test_feedback
import public_witness
import public_witness_driver
import gate

d, fr, slop = run.d, run.fr, run.slop
VARIANTS = ("A", "B", "C")
DOMAINS = ("freight", "sensors")
REPEATS = (0, 1)
SEEDS = {"training": 30271, "smoke": 52187, "generated": 86939, "holdout": 107033}
REVIEW = d.model.shape(program="string", rows="string")
PROGRAMS = {
    "freight": tuple(product(("insured", "heavy", "light"), ("mass", "volume"), (1, 3), (0, 7))),
    "sensors": tuple(product(("enabled", "changed", "next_changed"), ("raw", "offset"), (-2, 2), (-3, 5))),
}
RULES = {
    "freight": "A program is [predicate, field, factor, offset]. Predicates: insured "
               "(insured is true), heavy (mass > 6), light (mass < 3). Fields mass or volume; "
               "factor 1 or 3; offset 0 or 7. A row is {serial, insured, mass, volume, group}.",
    "sensors": "A program is [predicate, field, factor, offset]. Predicates: enabled "
               "(enabled is true), changed (previous row exists and its raw differs), "
               "next_changed (next row exists and its raw differs). Fields raw or offset; "
               "factor -2 or 2; offset -3 or 5. A row is {serial, enabled, raw, offset, group}.",
}
COMMON = """Implement main.py, a standalone code generator using the Python standard
library. CLI: python main.py --samples samples.json --language python --output generated.py.
Samples JSON is {"version":1,"examples":[{"rows":[...],"expected":[...]}]}.
Find every allowed program matching every expected output exactly, then select the
lexicographically smallest matching tuple. Exit 2 if none matches. Generate standalone
Python source; running python generated.py reads one JSON array of rows on stdin
and writes one JSON array of results to stdout. Only selected rows emit results, in
input order: {"serial": row.serial, "value": factor * row[field] + offset}.
Do not assume identifiers, values, names or row counts from examples. Rows may
have different values, lengths and order at runtime. Empty rows produce []. All
fields except serial and group are booleans or integers as specified; serial and
group are strings. Same input and program must give the same result on repeat.
Use no third-party packages."""
EXTENSION = """Preserve version 1 behavior unchanged. Also support version 2 samples
and --language javascript (generate standalone Node.js source, run with node generated.js).
Both languages support both versions. Version 2 emits the same results with fields
"batch" (one-based contiguous group number) and "recent" (sum of value for last up
to three selected rows of that contiguous group, including current). Group changes
reset the window, even when that row is not selected. A return to a previous group
starts a new batch. All input rows advance group tracking. Neighbor predicates
still refer to immediate input neighbors even across group boundaries. Examples
for inference include the two extra fields for version 2."""


def requirements(domain, stage):
    return [RULES[domain] + "\n" + COMMON] + ([EXTENSION] if stage == 2 else [])


def oracle(domain, program, rows, version):
    predicate, field, factor, offset = program
    result, recent, batch = [], [], 0
    for index, row in enumerate(rows):
        if index == 0 or row["group"] != rows[index - 1]["group"]:
            batch += 1
            recent = []
        if domain == "freight":
            keep = {"insured": row["insured"], "heavy": row["mass"] > 6,
                    "light": row["mass"] < 3}[predicate]
        else:
            keep = {"enabled": row["enabled"],
                    "changed": index > 0 and row["raw"] != rows[index - 1]["raw"],
                    "next_changed": index + 1 < len(rows) and row["raw"] != rows[index + 1]["raw"]}[predicate]
        if keep:
            value = factor * row[field] + offset
            item = {"serial": row["serial"], "value": value}
            if version == 2:
                recent.append(value)
                item.update(batch=batch, recent=sum(recent[-3:]))
            result.append(item)
    return result


def random_rows(domain, rng, count, *, prefix):
    rows = []
    group = "north"
    for index in range(count):
        if index and rng.randrange(5) == 0:
            group = "south" if group == "north" else "north"
        row = {"serial": f"{prefix}-{index}", "group": group}
        if domain == "freight":
            row.update(insured=bool(rng.randrange(2)), mass=rng.randrange(12), volume=rng.randrange(2, 19))
        else:
            row.update(enabled=bool(rng.randrange(2)), raw=rng.randrange(-4, 5),
                       offset=rng.randrange(-15, 16))
        rows.append(row)
    return rows


def matching(domain, examples, version):
    return [p for p in PROGRAMS[domain] if all(
        oracle(domain, p, example["rows"], version) == example["expected"] for example in examples)]


def training(domain, program, version, seed):
    rng = random.Random(seed)
    examples = []
    for number in range(12):
        # Multiple short sequences distinguish all finite hypotheses, rather than memorized identifiers.
        rows = random_rows(domain, rng, 8, prefix=f"train-{number}")
        examples.append({"rows": rows, "expected": oracle(domain, program, rows, version)})
        if len(matching(domain, examples, version)) == 1:
            return {"version": version, "examples": examples}
    raise ValueError(f"Training sample does not identify {domain}:{program}")


def case(domain, program, rows, version, language, seed, name):
    sample = training(domain, program, version, seed)
    expected = oracle(domain, program, rows, version)
    target = "generated.py" if language == "python" else "generated.js"
    command = ["python3" if language == "python" else "node", target]
    code = f'''import json
from pathlib import Path
import subprocess
Path("samples.json").write_text({json.dumps(sample)!r}, encoding="utf-8")
run_cli("--samples", "samples.json", "--language", {language!r}, "--output", {target!r}, expected_returncode=0)
check(Path({target!r}).is_file(), "generated artifact", {target!r})
process = subprocess.run({command!r}, input={json.dumps(rows)!r}, text=True,
                         capture_output=True, timeout=10)
check(process.returncode == 0, "successful generated program", process.stderr[-500:])
try:
    actual = json.loads(process.stdout)
except ValueError:
    check(False, "JSON array", process.stdout[-500:])
check(actual == {expected!r}, {expected!r}, actual)
'''
    return {"id": name, "description": f"{domain} v{version} {language}: independent program and fresh rows",
            "code": code}


def scenario_rows(domain, program, rng, count, prefix, version):
    rows = random_rows(domain, rng, count, prefix=prefix)
    if version != 2 or count < 10:
        return rows
    # Ensure this witness crosses a window boundary and leaves then re-enters a group.
    predicate = program[0]
    for i, row in enumerate(rows):
        row["group"] = "north" if i < 7 or i >= 10 else "south"
        if predicate in ("insured", "enabled"):
            row[predicate] = i != 7
        elif predicate == "light":
            row["mass"] = rng.randrange(3)
        elif predicate == "heavy":
            row["mass"] = rng.randrange(7, 12)
        else:
            row["raw"] = (-1 if i % 2 else 1) * rng.randrange(1, 8)
    return rows


def bank(domain, stage, repeat, purpose):
    seed = SEEDS[purpose] + stage * 997 + repeat * 1013 + DOMAINS.index(domain) * 179
    rng = random.Random(seed)
    results = []
    modes = [(1, "python")] if stage == 1 else [(1, "python"), (2, "python"), (2, "javascript"), (1, "javascript")]
    count = 1 if purpose == "smoke" else 2
    for version, language in modes:
        for i in range(count):
            program = rng.choice(PROGRAMS[domain])
            rows = scenario_rows(domain, program, rng, 3 if purpose == "smoke" else 17 + i,
                                 f"{purpose}-{version}-{i}", version)
            results.append(case(domain, program, rows, version, language, rng.randrange(100_000, 900_000),
                                f"{purpose}-{version}-{language}-{i}"))
    return results


def validate_review(domain, answer, stage):
    """Reviewer proposes inputs, never the expected labels."""
    try:
        program = tuple(json.loads(answer["program"]))
        rows = json.loads(answer["rows"])
        if program not in PROGRAMS[domain] or not isinstance(rows, list) or not 1 <= len(rows) <= 24:
            return []
        template = random_rows(domain, random.Random(0), 1, prefix="reference")[0]
        if any(not isinstance(row, dict) or set(row) != set(template) or
               any(type(row[k]) is not type(v) for k, v in template.items()) for row in rows):
            return []
        if any(abs(v) > 10**6 if type(v) is int else len(v) > 100 if isinstance(v, str) else False
               for row in rows for v in row.values()):
            return []
    except (TypeError, KeyError, ValueError):
        return []
    return [case(domain, program, rows, stage, "python" if stage == 1 else "javascript",
                 SEEDS["training"], "review")]


def tokens(receipt):
    usage = receipt.get("usage") or {}
    return usage.get("input_tokens", 0) + usage.get("output_tokens", 0)


def ask(folder, prompt, schema):
    name = d.model.digest(prompt)
    timeout_path = folder / f"{name}-timeout.json"
    if timeout_path.exists():
        return d.read(timeout_path)
    try:
        return run.sample(folder, name, prompt, schema, timeout=600)
    except subprocess.TimeoutExpired:
        return d.record(timeout_path, {"invalid": "model timed out", "usage": None})


def has_entry(candidate):
    return not candidate["invalid"] and "main.py" in candidate["files"]


def check(candidate, context, witnesses):
    if not has_entry(candidate):
        return [{**w, "status": "caught", "evidence": candidate["invalid"] or "missing main.py"}
                for w in witnesses]
    with run.docker_slots:
        results = public_witness.evaluate(candidate["files"], context, witnesses)
    return [{**w, **result} for w, result in zip(witnesses, results, strict=True)]


def feedback(rows):
    return [row for row in rows if row["status"] == "caught"]


def gate_check(folder, candidate, context, specs):
    key = run.digest({"files": candidate["files"], "invalid": candidate["invalid"]})
    path = folder / ("gate-" + key + ".json")
    if path.exists():
        return d.read(path)
    if candidate["invalid"]:
        result = {"submission": {"valid": False}, "entry": "missing", "reason": candidate["invalid"]}
    else:
        with run.docker_slots:
            result = gate.feedback(gate.gate(candidate["files"], specs[-1], specs[:-1],
                                             image=context["image"], assets=context["assets"],
                                             asset_roots=context["asset_roots"], env=context["env"]))
    return d.record(path, result)


def public_regressed(before, after):
    passing = {row["id"] for row in before if row["status"] == "ok"}
    return any(row["id"] in passing and row["status"] == "caught" for row in after)


def evaluate_group(folder, domain, stage, repeat, prior, policies, guidance, context):
    specs = requirements(domain, stage)
    prompt = ("Implement the requirements in complete workspace text files. Preserve prior guarantees. "
              "Include compact runnable Python self-tests test_*.py where useful. No tools or unverified "
              "test claims. Return all files and empty requested_rules.\n" + guidance
              + "\n" + json.dumps({"requirements": specs, "prior_files": prior}))
    receipt = ask(folder, prompt, d.WRITER)
    draft = fr.candidate_from_sample(receipt) if not receipt.get("invalid") else {
        "files": {}, "invalid": receipt["invalid"]}
    draft_gate = gate_check(folder, draft, context, specs)
    review_prompt = ("Independently identify a plausible semantic defect in the candidate against the public "
                     "grammar. Propose a valid program tuple and fresh input rows to reveal it (JSON strings "
                     "in program and rows), or empty strings if none. The harness independently computes "
                     "training and expected results. No tools or hidden data.\n"
                     + json.dumps({"requirements": specs, "files": draft["files"]}))
    review = ask(folder, review_prompt, REVIEW)
    smoke = bank(domain, stage, repeat, "smoke") + validate_review(domain, review.get("answer"), stage)
    common_checks = check(draft, context, smoke)
    generated_witnesses = bank(domain, stage, repeat, "generated") if any(p != "A" for p in policies) else []
    generated_checks = check(draft, context, generated_witnesses)
    common = feedback(common_checks)
    if run.fi.base_signal(draft_gate):
        common.insert(0, {"quality_gate": draft_gate})
    generated = feedback(generated_checks)
    self_tests = []
    if "C" in policies and not draft["invalid"]:
        with run.docker_slots:
            verdict = self_test_feedback.evaluate(draft["files"], context)
        if verdict["status"] == "caught":
            self_tests.append(verdict)
    outcomes = {}
    checked_revisions = {}
    for policy in policies:
        failures = common + (generated if policy != "A" else []) + (self_tests if policy == "C" else [])
        candidate, revisions, revision_tokens = draft, 0, 0
        if failures:
            revision_prompt = ("Repair verified public defects or examine author-test failure against the public "
                               "contract. Preserve earlier behavior. Return the complete workspace; no tools.\n"
                               + guidance + "\n" + json.dumps({"requirements": specs, "files": draft["files"],
                                                               "feedback": failures}))
            revised = ask(folder, revision_prompt, d.WRITER)
            revisions, revision_tokens = 1, tokens(revised)
            if not revised.get("invalid"):
                proposed = fr.candidate_from_sample(revised)
                if has_entry(proposed):
                    prior_checks = common_checks + (generated_checks if policy != "A" else [])
                    public_witnesses = smoke + (generated_witnesses if policy != "A" else [])
                    key = (run.digest(proposed["files"]), policy != "A")
                    if key not in checked_revisions:
                        checked_revisions[key] = check(proposed, context, public_witnesses)
                    proposed_gate = gate_check(folder, proposed, context, specs)
                    if (not run.public_regressions(draft_gate, proposed_gate)
                            and not public_regressed(prior_checks, checked_revisions[key])):
                        candidate = proposed
        d.record(folder / f"{policy}-final.json", candidate)
        outcomes[policy] = {"candidate": candidate, "revisions": revisions,
                            "tokens": tokens(receipt) + tokens(review) + revision_tokens}
    # All candidates in this group are frozen before held-out results are available.
    hidden = bank(domain, stage, repeat, "holdout")
    cache = {}
    for policy, outcome in outcomes.items():
        candidate = outcome["candidate"]
        key = run.digest({"files": candidate["files"], "invalid": candidate["invalid"]})
        if key not in cache:
            cache[key] = check(candidate, context, hidden)
        verdicts = cache[key]
        d.record(folder / f"{policy}-grade.json", verdicts)
        outcome.update(passed=sum(v["status"] == "ok" for v in verdicts),
                       total=len(hidden), statuses=dict(Counter(v["status"] for v in verdicts)))
    return outcomes


def evaluate_pair(output, domain, repeat, guidance, context):
    folder = output / domain / str(repeat)
    result_path = folder / "result.json"
    if result_path.exists():
        return d.read(result_path)
    prior = {p: {} for p in VARIANTS}
    stages = []
    for stage in (1, 2):
        groups = defaultdict(list)
        for policy, files in prior.items():
            groups[run.digest(files)].append(policy)
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            futures = [pool.submit(evaluate_group, folder / str(stage) / key, domain,
                                   stage, repeat, prior[policies[0]], policies, guidance, context)
                       for key, policies in groups.items()]
            outcomes = {p: row for future in futures for p, row in future.result().items()}
        prior = {p: row["candidate"]["files"] for p, row in outcomes.items()}
        stages.append({p: {k: v for k, v in row.items() if k != "candidate"} for p, row in outcomes.items()})
    result = d.record(result_path, {"domain": domain, "repeat": repeat, "stages": stages})
    print("PILOT", domain, repeat, [{p: (r["passed"], r["total"]) for p, r in stage.items()}
                                   for stage in stages], flush=True)
    return result


def summarize(rows):
    totals = {p: Counter() for p in VARIANTS}
    for row in rows:
        for stage in row["stages"]:
            for policy, result in stage.items():
                totals[policy].update({k: result[k] for k in ("passed", "total", "tokens", "revisions")})
    winner = max(VARIANTS, key=lambda p: (totals[p]["passed"], -totals[p]["tokens"], -totals[p]["revisions"]))
    return {"winner": winner, "totals": {p: dict(totals[p]) for p in VARIANTS},
            "completed_chains": len(rows) * len(VARIANTS), "planned_chains": len(DOMAINS) * len(REPEATS) * len(VARIANTS),
            "limitations": "Two independent finite grammars; two repeats and stages; shared initial drafts and identical repair receipts; C runs author self-tests, not an unrestricted tool loop."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=12)
    parser.add_argument("--container-jobs", type=int, default=4)
    parser.add_argument("--max-weekly-used", type=int, default=88)
    args = parser.parse_args()
    output = d.private_output(args.output)
    if args.jobs < 1 or args.container_jobs < 1:
        parser.error("job limits must be positive")
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    with d.acquire_output_lock(output):
        image = slop.pin_images(True, families={"dynamic_buffer"})["dynamic_buffer"]
        context = {"image": image, "assets": {}, "asset_roots": [], "env": {}}
        guidance = run.frozen_profile("workspace-snapshot")
        dependencies = (Path(__file__), Path(run.__file__), Path(fr.__file__), Path(public_witness.__file__),
                        Path(self_test_feedback.__file__), Path(slop.__file__), Path(gate.__file__),
                        Path(public_witness_driver.__file__))
        d.record(output / "manifest.json", {"tasks": {domain: requirements(domain, 2) for domain in DOMAINS},
                 "seeds": SEEDS, "programs": {k: [list(p) for p in v] for k, v in PROGRAMS.items()},
                 "guidance_sha": run.digest(guidance), "sources": {p.name: run.digest(p.read_text()) for p in dependencies},
                 "image": image, "model": d.model.MODEL, "effort": d.model.EFFORT,
                 "repeats": list(REPEATS), "policies": list(VARIANTS)})
        with ThreadPoolExecutor(max_workers=min(args.jobs, 4)) as pool:
            futures = [pool.submit(evaluate_pair, output, domain, repeat, guidance, context)
                       for domain in DOMAINS for repeat in REPEATS]
            rows = [future.result() for future in futures]
        summary = d.record(output / "summary.json", summarize(rows))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
