"""Independent grammar evolution pilot: matched guidance and bounded repair depth."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
from pathlib import Path
import random
from threading import BoundedSemaphore

import codegen_pilot as base

run, d, fr, slop = base.run, base.d, base.fr, base.slop
DOMAINS = {"catalog": ("title", "units", "rate"), "dispatch": ("destination", "distance", "fee")}
REPEATS = (0, 1)
ARMS = ("V2", "A", "B")
SEEDS = {"public": 38171, "holdout": 71143}
COMMON = """Implement main.py, standalone Python standard-library generator.
CLI: python main.py --samples samples.json --language python --output generated.py.
Samples JSON is {"version":1,"examples":[{"rows":[...],"expected":[...]}]}.
Infer a tuple (text operation, number field, scale, offset, predicate) from the examples.
Allowed text operations: upper, lower, trim, prefix ("ref:" + input text), suffix
(input text + "!"). Number field is either numeric input column, scale 1 or 3,
offset 0 or 7. Predicate: all rows, enabled rows, or rows whose first numeric
column is strictly greater than 4. Select the lexicographically smallest matching
tuple; exit 2 if none matches. Generate standalone Python code which reads one
JSON array from stdin and writes one JSON array to stdout. Output for selected rows
in input order: {"serial": row.serial, "text": transformed text, "amount": scale *
row[number field] + offset}. Empty arrays return []. No hardcoded example rows.
Input serial/group are strings, enabled is a Boolean, text is ASCII, numbers integers.
"""
EXTENSION = """Preserve every version 1 operation, selection, and output unchanged.
Support version 2 samples and standalone JavaScript (node generated.js) for both
versions. Version 2 extends the text grammar with cycle (labels NEW, CHECK, DONE
in that order repeated by zero-based position within contiguous input group) and
ordinal (one-based position within contiguous input group, as a string).
It adds two output fields: batch (one-based contiguous group number) and rolling
(sum of amounts of up to three most recent selected rows within the current
group, including the current row). All rows advance group and position, including
unselected rows; group change or re-entry resets position and rolling.
Version 2 samples include batch and rolling fields. Never change v1 semantics.
"""


def requirements(domain, stage):
    text, first, second = DOMAINS[domain]
    return [f"Rows have serial, group, enabled, {text} (text), {first} (first number), "
            f"{second} (second number).\n" + COMMON] + ([EXTENSION] if stage == 2 else [])


def programs(domain, version):
    ops = ("upper", "lower", "trim", "prefix", "suffix")
    if version == 2:
        ops += ("cycle", "ordinal")
    return tuple(product(ops, DOMAINS[domain][1:], (1, 3), (0, 7), ("all", "enabled", "large")))


def oracle(domain, program, rows, version):
    text_key, first_key, _ = DOMAINS[domain]
    op, number, scale, offset, predicate = program
    result, recent, batch, position = [], [], 0, 0
    for i, row in enumerate(rows):
        if i == 0 or row["group"] != rows[i-1]["group"]:
            batch += 1
            position = 0
            recent = []
        text = row[text_key]
        value = {"upper": text.upper(), "lower": text.lower(), "trim": text.strip(),
                 "prefix": "ref:"+text, "suffix": text+"!",
                 "cycle": ("NEW", "CHECK", "DONE")[position % 3],
                 "ordinal": str(position+1)}[op]
        keep = predicate == "all" or (predicate == "enabled" and row["enabled"]) or (
            predicate == "large" and row[first_key] > 4)
        if keep:
            amount = scale * row[number] + offset
            item = {"serial": row["serial"], "text": value, "amount": amount}
            if version == 2:
                recent.append(amount)
                item.update(batch=batch, rolling=sum(recent[-3:]))
            result.append(item)
        position += 1
    return result


def rows_for(domain, rng, n, prefix):
    text, first, second = DOMAINS[domain]
    rows = []
    for i in range(n):
        rows.append({"serial": f"{prefix}-{rng.randrange(100000)}-{i}",
                     "group": "a" if i < 7 or i >= 11 else "b",
                     "enabled": i % 7 != 6,
                     text: " " + rng.choice(("mIx", "Zebra", "wAX", "Air")) + str(rng.randrange(99)) + " ",
                     first: rng.randrange(5, 15) if i % 7 != 6 else rng.randrange(-8, 3),
                     second: rng.randrange(-10, 25)})
    # enabled and large are intentionally correlated initially; extra independent
    # projections break the correlation and distinguish the allowed predicates.
    if n > 4:
        rows[1]["enabled"] = False
        rows[2][first] = 4
        rows[3]["enabled"] = True
        rows[3][first] = -1
    return rows


def matching(domain, examples, version):
    return [p for p in programs(domain, version) if all(
        oracle(domain, p, e["rows"], version) == e["expected"] for e in examples)]


def training(domain, program, version, seed):
    rng = random.Random(seed)
    examples = []
    for index in range(8):
        rows = rows_for(domain, rng, 9 + index, f"train-{index}")
        examples.append({"rows": rows, "expected": oracle(domain, program, rows, version)})
        if matching(domain, examples, version) == [program]:
            return {"version": version, "examples": examples}
    raise ValueError(f"Unidentifiable program: {domain}, {program}")


def case(domain, program, version, language, seed, name):
    sample = training(domain, program, version, seed)
    rows = rows_for(domain, random.Random(seed + 2917), 23, "fresh")
    expected = oracle(domain, program, rows, version)
    target = "generated.py" if language == "python" else "generated.js"
    command = ["python3" if language == "python" else "node", target]
    code = f'''import json
from pathlib import Path
import subprocess
Path("samples.json").write_text({json.dumps(sample)!r})
run_cli("--samples", "samples.json", "--language", {language!r}, "--output", {target!r}, expected_returncode=0)
check(Path({target!r}).is_file(), "generated artifact", {target!r})
process = subprocess.run({command!r}, input={json.dumps(rows)!r}, text=True, capture_output=True, timeout=10)
check(process.returncode == 0, "successful generated program", process.stderr[-500:])
try:
    actual = json.loads(process.stdout)
except ValueError:
    check(False, "JSON output", process.stdout[-500:])
check(actual == {expected!r}, {expected!r}, actual)
'''
    return {"id": name, "description": f"{domain}, version {version}, {language}, fresh sequence", "code": code}


def bank(domain, stage, repeat, purpose):
    """Same exact preceding witness records are carried to every later checkpoint."""
    seed = SEEDS[purpose] + repeat * 7919 + list(DOMAINS).index(domain) * 991
    rng = random.Random(seed)
    result = []
    for version, language, ops in (
        (1, "python", ("upper", "trim")),
        (1, "javascript", ("lower", "suffix")),
        (2, "python", ("prefix", "cycle")),
        (2, "javascript", ("upper", "ordinal")),
    ):
        if stage == 1 and (version != 1 or language != "python"):
            continue
        # Derive a separate seed by mode so prior cases cannot change on extension.
        for op in ops:
            choices = [p for p in programs(domain, version) if p[0] == op]
            local_seed = seed + sum(map(ord, f"{version}/{language}/{op}")) * 17
            local_rng = random.Random(local_seed)
            result.append(case(domain, local_rng.choice(choices), version, language,
                               local_seed, f"{purpose}-{version}-{language}-{op}"))
    return result


def candidate(receipt):
    return fr.candidate_from_sample(receipt) if not receipt.get("invalid") else {
        "files": {}, "invalid": receipt["invalid"]}


def assessed(folder, item, specs, context, witnesses):
    """Cache only exact code and witness digests, including failed checks."""
    key = run.digest({"candidate": item, "specs": specs, "witnesses": witnesses})
    path = folder / f"public-{key}.json"
    if path.exists():
        return d.read(path)
    gate = base.gate_check(folder, item, context, specs)
    checks = base.check(item, context, witnesses)
    return d.record(path, {"gate": gate, "checks": checks})


def failures(observation):
    result = base.feedback(observation["checks"])
    if run.fi.base_signal(observation["gate"]):
        result.insert(0, {"quality_gate": observation["gate"]})
    return result


def repair(folder, draft, observed, specs, context, witnesses, guidance, depth):
    item, checks, tokens, attempts = draft, observed, 0, 0
    for _ in range(depth):
        evidence = failures(checks)
        if not evidence:
            break
        prompt = ("Repair concrete public contract failures; preserve previous passing checks. "
                  "Return complete workspace JSON; no tools.\n"+guidance+"\n"+
                  json.dumps({"requirements": specs, "files": item["files"], "feedback": evidence}))
        receipt = base.ask(folder, prompt, d.WRITER)
        tokens += base.tokens(receipt)
        attempts += 1
        proposal = candidate(receipt)
        if not base.has_entry(proposal):
            break
        proposed = assessed(folder, proposal, specs, context, witnesses)
        if (run.public_regressions(checks["gate"], proposed["gate"])
                or base.public_regressed(checks["checks"], proposed["checks"])):
            break
        if len(failures(proposed)) >= len(evidence):
            break
        item, checks = proposal, proposed
    return item, tokens, attempts


def evaluate_pair(output, domain, repeat, guidance, context):
    folder = output / domain / str(repeat)
    if (folder/"result.json").exists():
        return d.read(folder/"result.json")
    prior = {arm: {} for arm in ARMS}
    stages = []
    for stage in (1, 2):
        specs = requirements(domain, stage)
        witnesses = bank(domain, stage, repeat, "public")
        groups = defaultdict(list)
        for arm in ARMS:
            groups[run.digest([prior[arm], guidance[arm]])].append(arm)
        outcomes = {}
        for key, arms in groups.items():
            group = folder / str(stage) / key
            guide = guidance[arms[0]]
            prompt = ("Implement requirements, preserving prior workspace behavior. "
                      "Return complete workspace JSON, requested_rules empty; no tools.\n" + guide +
                      "\n" + json.dumps({"requirements": specs, "prior_files": prior[arms[0]]}))
            receipt = base.ask(group, prompt, d.WRITER)
            draft = candidate(receipt)
            observation = assessed(group, draft, specs, context, witnesses)
            for arm in arms:
                final, extra_tokens, attempts = repair(group, draft, observation, specs, context,
                                                       witnesses, guide, 2 if arm == "B" else 1)
                d.record(group/f"{arm}-final.json", final)
                outcomes[arm] = {"candidate": final, "tokens": base.tokens(receipt)+extra_tokens,
                                 "revisions": attempts}
        # Freeze the entire stage before opening evaluator-only results.
        hidden = bank(domain, stage, repeat, "holdout")
        result = {}
        for arm, outcome in outcomes.items():
            final = outcome["candidate"]
            grade = base.check(final, context, hidden)
            d.record(folder/str(stage)/f"{arm}-grade.json", grade)
            result[arm] = {"passed": sum(row["status"] == "ok" for row in grade),
                           "total": len(grade), "tokens": outcome["tokens"],
                           "revisions": outcome["revisions"]}
            prior[arm] = final["files"]
        stages.append(result)
    row = d.record(folder/"result.json", {"domain": domain, "repeat": repeat, "stages": stages})
    print("PILOT", domain, repeat, stages, flush=True)
    return row


def summarize(rows):
    totals = {arm: Counter() for arm in ARMS}
    for row in rows:
        for stage in row["stages"]:
            for arm in ARMS:
                totals[arm].update(stage[arm])
    winner = max(("A", "B"), key=lambda arm: (totals[arm]["passed"], -totals[arm]["tokens"]))
    return {"winner": winner, "totals": {arm: dict(v) for arm, v in totals.items()},
            "completed_chains": len(rows)*len(ARMS),
            "planned_chains": len(DOMAINS)*len(REPEATS)*len(ARMS),
            "limitations": "Two independent grammar evolution tasks; matched V2 vs V5 guidance at one repair, "
                           "V5 A vs B at one/two repairs; public banks cumulative, held-out separate; "
                           "no unrestricted tool loop or LLM reviewer in this pilot."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--v2-profile", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=12)
    parser.add_argument("--container-jobs", type=int, default=4)
    parser.add_argument("--max-weekly-used", type=int, default=88)
    args = parser.parse_args()
    if args.jobs < 1 or args.container_jobs < 1:
        parser.error("job limits must be positive")
    output = d.private_output(args.output)
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    with d.acquire_output_lock(output):
        image = slop.pin_images(True, families={"dynamic_buffer"})["dynamic_buffer"]
        context = {"image": image, "assets": {}, "asset_roots": [], "env": {}}
        current = run.frozen_profile("workspace-snapshot")
        guidance = {"V2": json.loads(args.v2_profile.read_text())["guidance"], "A": current, "B": current}
        banks = {f"{domain}/{repeat}/{stage}/{purpose}": run.digest(bank(domain, stage, repeat, purpose))
                 for domain in DOMAINS for repeat in REPEATS for stage in (1, 2) for purpose in SEEDS}
        dependencies = (Path(__file__), Path(base.__file__), Path(run.__file__), Path(fr.__file__),
                        Path(base.public_witness.__file__), Path(base.public_witness_driver.__file__),
                        Path(base.gate.__file__), Path(slop.__file__))
        d.record(output/"manifest.json", {"tasks": {domain: requirements(domain, 2) for domain in DOMAINS},
                 "banks": banks, "guidance_sha": run.digest(guidance), "image": image,
                 "model": d.model.MODEL, "effort": d.model.EFFORT,
                 "sources": {p.name: run.digest(p.read_text()) for p in dependencies}})
        with ThreadPoolExecutor(max_workers=min(args.jobs, 4)) as pool:
            futures = [pool.submit(evaluate_pair, output, domain, repeat, guidance, context)
                       for domain in DOMAINS for repeat in REPEATS]
            rows = [future.result() for future in futures]
        summary = d.record(output/"summary.json", summarize(rows))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
