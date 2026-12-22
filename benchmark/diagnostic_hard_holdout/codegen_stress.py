"""Offline diagnostic stress calibration on independent code-generator contracts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import product
import json
from pathlib import Path
import random
from threading import BoundedSemaphore

import codegen_pilot as pilot

d, run, slop = pilot.d, pilot.run, pilot.slop
MUTATIONS = ("predicate", "memorize", "group-reset", "unbounded-window", "unexpanded-js", "legacy-shape")
STRESS_SEED = 260423

# This implementation is distinct from the test oracle in codegen_pilot.
CORE = '''def evaluate(domain, program, rows, version, mutation=None):
    kind, field, factor, offset = program
    last_group = None
    batch = 0
    values = []
    output = []
    first_value = None
    for pos, row in enumerate(rows):
        if kind == "insured" or kind == "enabled":
            keep = row[kind]
        elif kind == "heavy":
            keep = row["mass"] > (7 if mutation == "predicate" else 6)
        elif kind == "light":
            keep = row["mass"] < 3
        elif kind == "changed":
            keep = (pos > 0 and rows[pos-1]["raw"] != row["raw"]) or (mutation == "predicate" and pos == 0)
        else:
            keep = pos < len(rows)-1 and rows[pos+1]["raw"] != row["raw"]
        if mutation == "group-reset" and not keep:
            continue
        if row["group"] != last_group:
            last_group = row["group"]
            batch += 1
            values.clear()
        if not keep:
            continue
        value = row[field] * factor + offset
        if first_value is None:
            first_value = value
        if mutation == "memorize":
            value = first_value
        values.append(value)
        item = {"serial": row["serial"], "value": value}
        if version == 2 or mutation == "legacy-shape":
            item["batch"] = batch
            item["recent"] = sum(values if mutation == "unbounded-window" else values[-3:])
        output.append(item)
    return output
'''

JAVASCRIPT = '''const config = @CONFIG@;
const rows = JSON.parse(require("fs").readFileSync(0, "utf8"));
const {program, version, mutation} = config;
const [kind, field, factor, offset] = program;
let batch = 0, last = null, values = [], first = null;
const output = [];
for (let i=0; i<rows.length; ++i) {
    const row = rows[i];
    let keep;
    switch (kind) {
        case "insured":
        case "enabled": keep = row[kind]; break;
        case "heavy": keep = row.mass > (mutation === "predicate" ? 7 : 6); break;
        case "light": keep = row.mass < 3; break;
        case "changed": keep = i > 0 && rows[i-1].raw !== row.raw || mutation === "predicate" && i === 0; break;
        default: keep = i+1 < rows.length && rows[i+1].raw !== row.raw;
    }
    if (!keep && mutation === "group-reset") continue;
    if (row.group !== last) { last = row.group; ++batch; values = []; }
    if (!keep) continue;
    let value = row[field] * factor + offset;
    if (first === null) first = value;
    if (mutation === "memorize") value = first;
    values.push(value);
    const item = {serial: row.serial, value};
    if (version === 2 || mutation === "legacy-shape") {
        item.batch = batch;
        item.recent = (mutation === "unbounded-window" ? values : values.slice(-3)).reduce((a,b) => a+b,0);
    }
    output.push(item);
}
console.log(JSON.stringify(output));
'''
PYTHON_END = '''
import json, sys
domain, program, version, mutation = CONFIG
print(json.dumps(evaluate(domain, program, json.load(sys.stdin), version, mutation)))
'''
MAIN = '''import argparse
import json
from pathlib import Path
from core import evaluate

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples")
    parser.add_argument("--language", choices=("python", "javascript"))
    parser.add_argument("--output")
    args = parser.parse_args()
    material = json.loads(Path(args.samples).read_text())
    version = material["version"]
    matches = [p for p in PROGRAMS if all(evaluate(DOMAIN,p,e["rows"],version) == e["expected"]
                                          for e in material["examples"])]
    if not matches:
        raise SystemExit(2)
    program = min(matches)
    if args.language == "python":
        content = Path("runtime.py.in").read_text()
        text = content.replace("@CONFIG@", repr((DOMAIN, program, version, MUTATION)))
    else:
        content = Path("runtime.js").read_text()
        text = content.replace("@CONFIG@", json.dumps({"program":program,"version":version,"mutation":MUTATION}))
    Path(args.output).write_text(text)

if __name__ == "__main__":
    main()
'''


def source(domain, mutation):
    if domain not in pilot.DOMAINS or mutation not in (*MUTATIONS, None):
        raise ValueError("Invalid stress candidate")
    # Change generation independently of raw-template syntax: actual JS runtime must reveal the missing binding.
    js = JAVASCRIPT
    if mutation == "unexpanded-js":
        js = js.replace("@CONFIG@", "@MISSING@")
    main = f"DOMAIN = {domain!r}\nPROGRAMS = {list(pilot.PROGRAMS[domain])!r}\nMUTATION = {mutation!r}\n" + MAIN
    return {"files": {"main.py": main, "core.py": CORE, "runtime.py.in": "CONFIG = @CONFIG@\n" + CORE + PYTHON_END,
                      "runtime.js": js}, "invalid": None}


def evaluator_bank(domain, repeat):
    """Fixed independently chosen semantic coverage, before any mutant is evaluated."""
    rng = random.Random(STRESS_SEED + repeat)
    witnesses = []
    # Every predicate and backend in the finite public grammar is represented.
    for predicate, language in product(sorted({p[0] for p in pilot.PROGRAMS[domain]}), ("python", "javascript")):
        program = next(p for p in pilot.PROGRAMS[domain] if p[0] == predicate)
        for version in (1, 2):
            rows = pilot.scenario_rows(domain, program, rng, 18, f"stress-{predicate}", version)
            if domain == "freight" and predicate == "heavy":
                rows[0]["mass"] = 7
            if predicate in ("insured", "enabled"):
                # Missing the transition to a hidden middle group changes the ordinal of the next visible group.
                for i, row in enumerate(rows):
                    row.update(group="a" if i < 5 or i > 8 else "b")
                    row[predicate] = i < 5 or i > 8
            witnesses.append(pilot.case(domain, program, rows, version, language,
                                        rng.randrange(100_000, 900_000), f"eval-{predicate}-{language}-{version}"))
    return witnesses


def batches(witnesses, count=4):
    result = []
    for offset in range(0, len(witnesses), count):
        chunk = witnesses[offset:offset+count]
        result.append({"id": "batch-" + chunk[0]["id"], "description": "; ".join(w["id"] for w in chunk),
                       "code": "\n".join(w["code"] for w in chunk)})
    return result


def detected(rows):
    return any(row["status"] == "caught" for row in rows)


def verdict(candidate, context, witnesses):
    return pilot.check(candidate, context, batches(witnesses))


def assess(folder, domain, mutation, context):
    path = folder / "result.json"
    if path.exists():
        return d.read(path)
    candidate = source(domain, mutation)
    d.record(folder / "candidate.json", candidate)
    smoke = pilot.bank(domain, 2, 0, "smoke")
    generated = pilot.bank(domain, 2, 0, "generated")
    heldout = evaluator_bank(domain, 0)
    # Diagnostic checks are evaluated independently of, and first relative to, the withheld evaluator.
    gate = pilot.gate_check(folder, candidate, context, pilot.requirements(domain, 2))
    public_smoke = verdict(candidate, context, smoke)
    public_generated = verdict(candidate, context, generated)
    holdout = verdict(candidate, context, heldout)
    base = run.fi.base_signal(gate) or detected(public_smoke)
    extended = base or detected(public_generated)
    result = {"domain": domain, "mutation": mutation, "detected": {"A": base, "B": extended, "C": extended},
              "non_equivalent": detected(holdout), "holdout_complete": all(
                  w["status"] in ("caught", "ok") for w in holdout),
              "gate": gate, "smoke": public_smoke, "generated": public_generated, "evaluator": holdout}
    return d.record(path, result)


def summary(rows):
    clean = [r for r in rows if r["mutation"] is None]
    faults = [r for r in rows if r["mutation"] is not None and r["non_equivalent"]]
    if len(clean) != len(pilot.DOMAINS) or any(r["non_equivalent"] or not r["holdout_complete"] for r in clean):
        raise ValueError("Clean reference did not pass all evaluator checks")
    totals = {p: {"detected": sum(r["detected"][p] for r in faults), "total": len(faults),
                  "false_positive": sum(r["detected"][p] for r in clean), "clean_controls": len(clean)}
              for p in pilot.VARIANTS}
    winner = "B" if (totals["B"]["detected"] > totals["A"]["detected"]
                     and totals["B"]["false_positive"] <= totals["A"]["false_positive"]) else "A"
    return {"winner": winner, "totals": totals,
            "completed_mutants": sum(r["mutation"] is not None for r in rows),
            "planned_mutants": len(pilot.DOMAINS) * len(MUTATIONS), "confirmed_mutants": len(faults),
            "unconfirmed": [r["domain"] + "/" + r["mutation"] for r in rows
                            if r["mutation"] is not None and not r["non_equivalent"]],
            "limitations": "Offline known-fault calibration. A models gate plus smoke only, no LLM reviewer. "
                           "B adds generated diagnostics; C equals B because reference candidates do not supply authored tests. "
                           "No paid calls or repairs. Batch status reports sensitivity per mutant, not per assertion."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    output = d.private_output(args.output)
    run.docker_slots = BoundedSemaphore(args.jobs)
    with d.acquire_output_lock(output):
        image = slop.pin_images(True, families={"dynamic_buffer"})["dynamic_buffer"]
        context = {"image": image, "assets": {}, "asset_roots": [], "env": {}}
        manifest = {"image": image, "mutation_names": list(MUTATIONS), "seed": STRESS_SEED,
                    "sources": {p.name: run.digest(p.read_text()) for p in (Path(__file__),
                                Path(pilot.__file__), Path(run.__file__), Path(pilot.gate.__file__),
                                Path(pilot.public_witness.__file__), Path(pilot.public_witness_driver.__file__))},
                    "candidates": {}, "banks": {}}
        for domain in pilot.DOMAINS:
            for mutation in (None, *MUTATIONS):
                manifest["candidates"][f"{domain}/{mutation or 'clean'}"] = run.digest(source(domain, mutation))
            manifest["banks"][domain] = {kind: run.digest(pilot.bank(domain, 2, 0, kind)) for kind in ("smoke", "generated")}
            manifest["banks"][domain]["evaluator"] = run.digest(evaluator_bank(domain, 0))
        d.record(output / "manifest.json", manifest)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(assess, output / domain / (mutation or "clean"), domain, mutation, context)
                       for domain in pilot.DOMAINS for mutation in (None, *MUTATIONS)]
            rows = [future.result() for future in futures]
        report = d.record(output / "summary.json", summary(rows))
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
