"""Small fixed independent known-fault repair calibration for V5 workflow depth."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import BoundedSemaphore

import codegen_stress as stress
import v5_pilot as evolution

base, run, d, slop = stress.pilot, stress.run, stress.d, stress.slop
ARMS = evolution.ARMS
# Fixed cases test four distinct failures in two independent domains.
MUTANTS = (("freight", "legacy-shape"), ("freight", "unbounded-window"),
           ("sensors", "group-reset"), ("sensors", "memorize"))
CONTROLS = tuple((domain, None) for domain in base.DOMAINS)
CHANGES = {
    "legacy-shape": ('if version == 2 or mutation == "legacy-shape":', 'if True:',
                     'if (version === 2 || mutation === "legacy-shape")', 'if (true)'),
    "unbounded-window": ('sum(values if mutation == "unbounded-window" else values[-3:])', 'sum(values)',
                         '(mutation === "unbounded-window" ? values : values.slice(-3))', 'values'),
    "group-reset": ('if mutation == "group-reset" and not keep:', 'if not keep:',
                    'if (!keep && mutation === "group-reset")', 'if (!keep)'),
    "memorize": ('if mutation == "memorize":', 'if True:',
                 'if (mutation === "memorize")', 'if (true)'),
}


def source(domain, mutation):
    """Specialize the existing known-good generator with real code changes."""
    candidate = stress.source(domain, None)
    if mutation is None:
        return candidate
    old_python, new_python, old_js, new_js = CHANGES[mutation]
    files = candidate["files"]
    # Mutate runtime templates only, leaving training-program inference intact.
    for name, old, new in (("runtime.py.in", old_python, new_python),
                            ("runtime.js", old_js, new_js)):
        if files[name].count(old) != 1:
            raise ValueError(f"Mutation target drifted: {name}")
        files[name] = files[name].replace(old, new)
    return candidate


def public_bank(domain):
    """Carry the exact previous witnesses and add new-stage witnesses."""
    return [{**w, "id": f"stage-{stage}-{w['id']}"}
            for stage in (1, 2) for purpose in ("smoke", "generated")
            for w in base.bank(domain, stage, 0, purpose)]


def heldout_bank(domain):
    # Separate seed from the public smoke and generated checks.
    return stress.evaluator_bank(domain, 19)


def heldout_grade(folder, name, candidate, context, witnesses):
    path = folder / f"{name}-grade.json"
    if path.exists():
        return d.read(path)
    return d.record(path, base.check(candidate, context, witnesses))


def measure(grade):
    counts = Counter(row["status"] for row in grade)
    if not set(counts) <= {"ok", "caught"}:
        raise ValueError(f"Inconclusive calibration results: {dict(counts)}")
    return {"passed": counts["ok"], "total": len(grade)}


def evaluate(output, domain, mutation, guidance, context):
    folder = output / domain / (mutation or "clean")
    result_path = folder / "result.json"
    if result_path.exists():
        return d.read(result_path)
    draft = d.record(folder / "draft.json", source(domain, mutation))
    public = public_bank(domain)
    specs = base.requirements(domain, 2)
    observed = evolution.assessed(folder, draft, specs, context, public)
    outcomes = {}
    if mutation is not None:
        # A and B invoke the identical first repair prompt in the same folder;
        # immutable receipts ensure the shared paid call is not repeated.
        for arm in ARMS:
            final, tokens, attempts = evolution.repair(
                folder, draft, observed, specs, context, public, guidance[arm],
                2 if arm == "B" else 1)
            final = d.record(folder / f"{arm}-final.json", final)
            outcomes[arm] = {"candidate": final, "tokens": tokens, "revisions": attempts}
    else:
        if evolution.failures(observed):
            raise ValueError(f"False positive on clean {domain}")
        d.record(folder / "clean-final.json", draft)
    # No evaluator outcomes are opened until every candidate above is frozen.
    hidden = heldout_bank(domain)
    initial = measure(heldout_grade(folder, "initial", draft, context, hidden))
    if mutation is None and initial["passed"] != initial["total"]:
        raise ValueError(f"Independent clean control failed: {domain}")
    if mutation is not None and initial["passed"] == initial["total"]:
        raise ValueError(f"Equivalent mutant: {domain}/{mutation}")
    result = {}
    cache = {run.digest(draft): initial}
    for arm, outcome in outcomes.items():
        final = outcome["candidate"]
        key = run.digest(final)
        if key not in cache:
            cache[key] = measure(heldout_grade(folder, arm, final, context, hidden))
        result[arm] = {**cache[key], "tokens": outcome["tokens"], "revisions": outcome["revisions"]}
    row = d.record(result_path, {"domain": domain, "mutation": mutation,
                                 "initial": initial, "stages": [result]})
    print("STRESS REPAIR", domain, mutation, result, flush=True)
    return row


def summarize(rows):
    controls = [row for row in rows if row["mutation"] is None]
    mutations = [row for row in rows if row["mutation"] is not None]
    if {(r["domain"], r["mutation"]) for r in controls} != set(CONTROLS):
        raise ValueError("Incomplete clean controls")
    if {(r["domain"], r["mutation"]) for r in mutations} != set(MUTANTS):
        raise ValueError("Incomplete known-fault calibration")
    summary = evolution.summarize(mutations)
    summary.update(planned_chains=len(MUTANTS)*len(ARMS),
                   clean_controls=len(controls), mutants=len(mutations),
                   limitations="Known-fault repair on independent generators; cumulative public witnesses, "
                               "V2/V5 matched guidance; shared first repair A/B; actual held-out outcomes; "
                               "no unrestricted tool loop or LLM reviewer.")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--v2-profile", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=8)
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
        sources = (Path(__file__), Path(stress.__file__), Path(evolution.__file__),
                   Path(base.__file__), Path(run.__file__), Path(base.gate.__file__),
                   Path(base.public_witness.__file__), Path(base.public_witness_driver.__file__))
        cases = (*MUTANTS, *CONTROLS)
        d.record(output / "manifest.json", {
            "cases": [list(case) for case in cases], "guidance_sha": run.digest(guidance),
            "image": image, "model": d.model.MODEL, "effort": d.model.EFFORT,
            "sources": {p.name: run.digest(p.read_text()) for p in sources},
            "banks": {domain: {"public": run.digest(public_bank(domain)),
                               "heldout": run.digest(heldout_bank(domain))} for domain in base.DOMAINS},
            "candidates": {f"{domain}/{mutation}": run.digest(source(domain, mutation)) for domain, mutation in cases},
        })
        with ThreadPoolExecutor(max_workers=min(args.jobs, len(cases))) as pool:
            futures = [pool.submit(evaluate, output, domain, mutation, guidance, context)
                       for domain, mutation in cases]
            rows = [future.result() for future in futures]
        summary = d.record(output / "summary.json", summarize(rows))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
