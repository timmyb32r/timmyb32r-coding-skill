"""One frozen bank of public witness methods, shared across paired drafts."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import random
from threading import Semaphore

import diagnostic
import feedback_inputs
import feedback_run
import feedback_report
import pilot_manifest
from grade_result import is_green
import public_witness_bank
import slop
import witness_methods_bank as bank
import witness_methods_calibration as calibration
import witness_methods_execution as execution
import witness_methods_statistics as statistics
from diagnostic import model, read, record
from feedback_run import fingerprint, key, pair_directory
from witness_methods_execution import run_cell

ROOT = Path(__file__).resolve().parent
METHODS = tuple(bank.METHODS)


def source_inputs(source):
    plan = read(source / "feedback-plan.json")
    archived = source / "feedback"
    registration = read(archived / "registration.json")
    frozen = read(archived / "plan.json")
    if (fingerprint(registration) != frozen["registration_sha256"]
            or fingerprint(plan) != registration["plan_sha256"]):
        raise ValueError("Archived plan or registration changed")
    if fingerprint(read(Path(plan["witness_bank"]))) != registration["witness_bank_sha256"]:
        raise ValueError("Archived witness bank changed")
    if fingerprint(read(Path(plan["pilot_manifest"]))) != registration["pilot_sha256"]:
        raise ValueError("Archived pilot manifest changed")
    pairs = feedback_inputs.load_pairs(plan)
    entries = {fingerprint(entry["key"]): entry for entry in frozen["pairs"]}
    for pair in pairs:
        entry = entries.pop(fingerprint(key(pair)))
        folder = pair_directory(archived, key(pair))
        if (entry["input_sha256"] != fingerprint(pair["input"])
                or entry["prior_sha256"] != fingerprint(pair["prior_specs"])
                or entry["source"] != pair["origin"]
                or read(folder / "input.json") != pair["input"]):
            raise ValueError("Archived input changed")
        draft = read(folder / "D-candidate.json")
        if (draft["files"] != pair["input"]["draft_files"]
                or draft["invalid"] != pair["input"]["draft_invalid"]
                or draft["files_sha256"] != fingerprint(draft["files"])):
            raise ValueError("Archived draft changed")
    if entries or len(pairs) != 189:
        raise ValueError("Incomplete archived population")
    return plan, pairs, frozen


def register(source, output, jobs, container_jobs):
    if model.CLIENT != "codex" or model.MODEL != "gpt-6.2-sol" or model.EFFORT != "medium":
        raise ValueError("This experiment is fixed to Codex Sol Medium")
    pilot = pilot_manifest.emit()
    plan, pairs, old = source_inputs(source)
    calibration.verify()
    guidance = feedback_run.load_guidance(plan, pairs)
    provenance = public_witness_bank.provenance()
    sources = {}
    for path in sorted(ROOT.glob("witness_methods*.py")):
        sources[path.name] = model.digest(path.read_text())
    for name in ("witness_compare.py", "witness_methods_spec.md", "feedback_run.py",
                 "feedback_inputs.py", "feedback_report.py"):
        sources[name] = model.digest((ROOT / name).read_text())
    frozen = {
        "source": str(source), "source_sha256": fingerprint(plan),
        "archived_plan_sha256": fingerprint(old),
        "provenance": provenance, "files": sources, "pilot": pilot,
        "jobs": jobs, "container_jobs": container_jobs, "seed": plan["seed"],
        "guidance": {name: model.digest(value) for name, value in guidance.items()},
        "pairs": old["pairs"], "max_calls": 2 * len(pairs),
        "max_bank_calls": len(METHODS) * (sum(feedback_inputs.PILOT_TASKS.values()) + len(calibration.CASES)),
    }
    record(output / "plan.json", frozen)
    return frozen, plan, pairs, guidance


def parallel(items, jobs, function):
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(function, items))


def bank_folder(output, task_id, checkpoint, method):
    return output / "bank" / task_id / str(checkpoint) / method


def make_stages(plan):
    stages = []
    for task, checkpoint, requirements in public_witness_bank.public_stages(plan["prior_checkpoints"]):
        stages.append((task["id"], checkpoint, requirements,
                       plan["prior_checkpoints"][task["id"]][str(checkpoint)] + [checkpoint],
                       public_witness_bank.reference_files(task, checkpoint),
                       public_witness_bank.reference_context(task, checkpoint, requirements)))
    for case in calibration.CASES:
        stages.append(("calibration-" + case.name, 2, list(case.requirements), [1, 2],
                       case.files("reference"), {"image": slop.resolve_image()}))
    return stages


def build_bank(output, stages, frozen, slots):
    def generate(item, before_sample):
        stage, method = item
        task_id, checkpoint, requirements, numbers, _, _ = stage
        folder = bank_folder(output, task_id, checkpoint, method)
        return bank.generate_stage(folder, method, requirements, stages=numbers,
                                   before_sample=before_sample)

    items = [(stage, method) for stage in stages for method in METHODS]
    random.Random(frozen["seed"]).shuffle(items)
    for stage, method in items:
        folder = bank_folder(output, stage[0], stage[1], method)
        if (folder / "intent.json").exists() and not any(
            (folder / name).exists() for name in ("sample.json", "result.json")
        ):
            raise ValueError("Unconfirmed bank call; reconcile before resuming")
    results = public_witness_bank.generate_in_parallel(items, frozen["jobs"], generate)
    print(f"Bank generation complete: {len(results)}", flush=True)

    def verify(item):
        (stage, method), result = item
        task_id, checkpoint, _, _, files, context = stage
        folder = bank_folder(output, task_id, checkpoint, method)
        with slots:
            return execution.screen_reference(folder, result, files, context)

    checked = parallel(list(zip(items, results, strict=True)), frozen["container_jobs"], verify)
    return {(stage[0], stage[1], method): result
            for (stage, method), result in zip(items, checked, strict=True)}


def populate(output, pairs, stages, entries, frozen):
    contexts = {(stage[0], stage[1]): stage[-1] for stage in stages}

    def evaluate(item):
        pair, method = item
        identity = key(pair)
        path = pair_directory(output, identity) / "methods" / (method + ".json")
        if path.exists():
            return read(path)
        entry = entries[(pair["task_id"], pair["checkpoint"], method)]
        material = pair["input"]
        if feedback_inputs.has_program(material["draft_files"], material["draft_invalid"]):
            result = run_cell(material["draft_files"], contexts[(pair["task_id"], pair["checkpoint"])], entry)
        else:
            result = {"status": "invalid", "signals": [], "stable": False}
        return record(path, {**identity, "method": method, **result})

    items = [(pair, method) for pair in pairs for method in METHODS]
    random.Random(frozen["seed"]).shuffle(items)
    rows = parallel(items, frozen["container_jobs"], evaluate)

    def evaluate_calibration(item):
        case, variant, method = item
        task_id = "calibration-" + case.name
        path = output / "calibration" / task_id / variant / (method + ".json")
        if path.exists():
            return read(path)
        result = run_cell(case.files(variant), contexts[(task_id, 2)], entries[(task_id, 2, method)])
        return record(path, {"task_id": task_id, "checkpoint": 2, "method": method,
                             "case_id": task_id + "/" + variant,
                             "kind": "alternative" if variant == "alternative" else "mutant",
                             "detected": result["status"] == "semantic" and result["stable"],
                             **result})

    controls = parallel(calibration_cases(), frozen["container_jobs"], evaluate_calibration)
    print(f"Matrix complete: {len(rows)} draft cells, {len(controls)} calibration cells", flush=True)
    return rows, controls


def freeze_feedback(output, frozen, rows, selected):
    grouped = {}
    for row in rows:
        grouped.setdefault(fingerprint(key(row)), []).append(row)
    deliverable = 0
    for entry in frozen["pairs"]:
        identity = entry["key"]
        folder = pair_directory(output, identity)
        methods = selected[identity["task_id"]]["methods"]
        details = statistics.feedback_details(grouped[fingerprint(identity)], methods)
        record(folder / "feedback.json", details["text"])
        record(folder / "omissions.json", details["omissions"])
        deliverable += bool(details["text"])
    return deliverable


def revise(output, pairs, frozen, guidance, selected, entries, stages, slots):
    feedback_run.check_revision_intents(output)
    budget = feedback_run.Budget(output, frozen["max_calls"])
    contexts = {(stage[0], stage[1]): stage[-1] for stage in stages}
    by_key = {fingerprint(key(pair)): pair for pair in pairs}
    chains = {}
    for entry in frozen["pairs"]:
        identity = entry["key"]
        chain = (identity["task_id"], identity["profile"], identity["repeat"])
        chains.setdefault(chain, []).append(entry)

    def run_chain(chain):
        for entry in sorted(chain, key=lambda value: value["key"]["checkpoint"]):
            if budget.stopped.is_set():
                return False
            identity = entry["key"]
            pair = by_key[fingerprint(identity)]
            folder = pair_directory(output, identity)
            candidates = {"D": feedback_run.save_initial_draft(folder, pair["input"])}
            public = read(folder / "feedback.json")
            for branch in entry["order"]:
                prompt = feedback_run.refinement_prompt(guidance[pair["profile"]], pair["input"],
                                                        public if branch == "B" else None)
                try:
                    candidate = feedback_run.refine(folder, branch, prompt, budget, pair["asset_roots"])
                except Exception:
                    budget.stopped.set()
                    raise
                if candidate is None:
                    return False
                candidates[branch] = candidate
            with slots:
                for method in selected[identity["task_id"]]["methods"]:
                    bank_entry = entries[(identity["task_id"], identity["checkpoint"], method)]
                    for branch in ("A", "B"):
                        path = folder / "rechecks" / branch / (method + ".json")
                        if not path.exists():
                            candidate = candidates[branch]
                            if feedback_inputs.has_program(candidate["files"], candidate["invalid"]):
                                context = contexts[(identity["task_id"], identity["checkpoint"])]
                                result = run_cell(candidate["files"], context, bank_entry)
                            else:
                                result = {"status": "invalid"}
                            record(path, result)
            if not feedback_run.evaluate_pair(folder, identity, candidates, slots):
                return False
        return True
    return all(parallel(list(chains.values()), frozen["jobs"], run_chain))


def calibration_cases():
    for case in calibration.CASES:
        for variant in ("alternative", *(name for name, _ in case.mutations)):
            for method in METHODS:
                yield case, variant, method


def calibration_keys():
    for case, variant, method in calibration_cases():
        yield "calibration-" + case.name, variant, method


def check_calibration(keys):
    if sorted(keys) != sorted(calibration_keys()):
        raise ValueError("Missing or repeated calibration cells")


def matrix_report(output, frozen):
    rows = [read(path) for path in sorted(output.glob("pairs/*/methods/*.json"))]
    controls = [read(path) for path in sorted(output.glob("calibration/*/*/*.json"))]
    expected = [tuple(entry["key"][field] for field in ("task_id", "checkpoint", "profile", "repeat"))
                for entry in frozen["pairs"]]
    bank_rows = []
    for path in sorted(output.glob("bank/*/*/*/reference.json")):
        entry = read(path)
        usage = entry.get("usage")
        bank_rows.append({"task_id": path.parts[-4], "checkpoint": int(path.parts[-3]),
                          "method": path.parts[-2],
                          "tokens": sum(usage.get(field, 0) for field in ("input_tokens", "output_tokens")) if usage else None,
                          "seconds": (entry["seconds"] + sum(attempt["seconds"] for attempt in entry.get("references", []))
                                      if entry.get("seconds") is not None else None)})
    result = statistics.summarize(rows, controls, expected_keys=expected, bank=bank_rows)
    keys = [(*row["case_id"].split("/"), row["method"]) for row in controls]
    try:
        check_calibration(keys)
    except ValueError:
        result["calibration_complete"] = False
        result["selections"] = {}
    else:
        result["calibration_complete"] = True
    return result, rows


def archived_signals(frozen):
    archived = Path(frozen["source"]) / "feedback"
    if not (archived / "plan.json").is_file():
        return None
    if fingerprint(read(archived / "plan.json")) != frozen["archived_plan_sha256"]:
        raise ValueError("Archived plan changed")
    signals = set()
    for entry in frozen["pairs"]:
        identity = entry["key"]
        folder = pair_directory(archived, identity)
        if not (folder / "feedback.json").is_file():
            return None
        if fingerprint(read(folder / "input.json")) != entry["input_sha256"]:
            raise ValueError("Archived feedback input differs")
        if feedback_inputs.has_signal(read(folder / "feedback.json")):
            signals.add(statistics.pair_key(identity))
    return signals


def draft_grades(graded):
    green_by_key = {}
    for row in graded:
        receipt = row["D"]
        grade = receipt["grade"] if receipt else {}
        green_by_key[statistics.pair_key(row)] = (
            is_green(grade) if grade.get("status") == "tested" else
            (False if grade.get("status") in feedback_report.KNOWN_FAILURES else None))
    return green_by_key


def coverage_by_profile(existing, detected, green_by_key):
    counts = {}
    for identity, green in green_by_key.items():
        group = "unknown" if green is None else ("green" if green else "red")
        for profile in ("all", identity[2]):
            bucket = counts.setdefault(profile, {}).setdefault(group, {"before": 0, "after": 0, "total": 0})
            bucket["total"] += 1
            bucket["before"] += identity in existing
            bucket["after"] += identity in existing or identity in detected
    return counts


def _prompt_comparison(folder):
    hashes = []
    for branch in feedback_run.BRANCHES:
        intent = folder / f"{branch}-intent.json"
        receipt = folder / f"{branch}-sample.json"
        if not intent.is_file() or not receipt.is_file():
            return "missing"
        digest = read(receipt).get("prompt_sha256")
        if not digest or read(intent).get("prompt_sha256") != digest:
            return "inconsistent"
        hashes.append(digest)
    return "identical" if hashes[0] == hashes[1] else "different"


def _feedback_group(folder):
    path = folder / "feedback.json"
    if not path.is_file():
        return "missing"
    text = read(path)
    if not text:
        return "none"
    # Each public example is a single compact JSON value. Internal newlines are escaped.
    return "multiple" if "\n\n" in text else "one"


def revision_evidence(output, grades):
    """Relate frozen messages to actual prompts, official outcomes and public rechecks."""
    selection = output / "selection.json"
    selected = read(selection) if selection.is_file() else {}
    breakdown = {}
    for row in grades:
        folder = pair_directory(output, key(row))
        groups = breakdown.setdefault(row["profile"], {})
        group = groups.setdefault(_feedback_group(folder), {
            "prompts": Counter(), "outcomes": Counter(),
            "rechecks": {branch: Counter() for branch in feedback_run.BRANCHES},
        })
        group["prompts"][_prompt_comparison(folder)] += 1
        outcome = feedback_report.compare_pair(row["A"], row["B"])["outcome"]
        group["outcomes"][outcome] += 1
        for method in selected.get(row["task_id"], {}).get("methods", []):
            original = folder / "methods" / f"{method}.json"
            before = read(original)["status"] if original.is_file() else "missing"
            for branch, counts in group["rechecks"].items():
                repeat = folder / "rechecks" / branch / f"{method}.json"
                after = read(repeat)["status"] if repeat.is_file() else "missing"
                counts[f"{before} -> {after}"] += 1
    return breakdown


def report(output):
    frozen = read(output / "plan.json")
    summary, rows = matrix_report(output, frozen)
    summary["paired"] = feedback_run.report(output)
    grades = feedback_run.read_rows(output)
    green_by_key = draft_grades(grades)
    summary["revision_evidence"] = revision_evidence(output, grades)
    verdict_path = output / "blind-verdicts.json"
    correction_path = output / "blind-class-corrections.json"
    corrections = read(correction_path) if correction_path.exists() else {}
    summary["reviewed"] = statistics.reviewed_coverage(
        rows, green_by_key.keys(), green_by_key,
        read(verdict_path) if verdict_path.exists() else None,
        classes={identity: value["class"] for identity, value in corrections.items()},
    )
    summary["class_corrections"] = corrections
    if (verdict_path.exists() and summary["reviewed"]["union"]["review_complete"]
            and summary["calibration_complete"]
            and not any(item["missing"] for item in summary["methods"].values())):
        existing = archived_signals(frozen)
        if existing is not None:
            post_hoc = statistics.complements(rows, summary, existing)
            selected = post_hoc["smallest_sets"][0]
            detected = {statistics.pair_key(row) for row in rows
                        if row["method"] in selected and row["stable"]}
            archived = feedback_run.read_rows(Path(frozen["source"]) / "feedback")
            post_hoc["archived_coverage"] = coverage_by_profile(existing, detected, draft_grades(archived))
            summary["post_hoc"] = post_hoc
    path = output / "reports" / (fingerprint(summary) + ".json")
    record(path, summary)
    lines = ["# Witness method comparison", "",
             "| Method | Raw semantic | Confirmed semantic | Any signal | Mutants | False positives | Missing |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for method, result in summary["methods"].items():
        groups = summary["reviewed"][method]["groups"]
        confirmed = sum(group["confirmed_semantic"]["count"] for group in groups.values())
        lines.append(f"| {method} | {result['semantic']['count']} | {confirmed} | {result['any']['count']} | "
                     f"{len(result['mutants'])} | {len(result['false_positives'])} | {result['missing']} |")
    lines.extend(["", "Selected methods:", ""])
    for family, choice in summary["selections"].items():
        lines.append(f"- {family}: {', '.join(choice['methods']) or 'none'}")
    lines.extend(["", "## Feedback and observed revision outcomes", "",
                  "| Profile | Examples | Prompt hashes | B vs A | Public rechecks on A | Public rechecks on B |",
                  "| --- | --- | --- | --- | --- | --- |"])
    for profile, groups in summary["revision_evidence"].items():
        for label, group in groups.items():
            cells = (group["prompts"], group["outcomes"], group["rechecks"]["A"], group["rechecks"]["B"])
            values = [", ".join(f"{key} {count}" for key, count in sorted(cell.items())) or "—"
                      for cell in cells]
            lines.append(f"| {profile} | {label} | " + " | ".join(values) + " |")
    lines.append("")
    if post_hoc := summary.get("post_hoc"):
        lines.extend(["", "## Smallest supplements to the prior gate (post hoc)", "",
                      f"Existing hits {post_hoc['base']}, extra drafts {post_hoc['extra']}, "
                      f"mutants detected by the supplements {post_hoc['mutants']}."])
        lines.extend("- " + (", ".join(group) or "none") for group in post_hoc["smallest_sets"])
        for profile, groups in post_hoc["archived_coverage"].items():
            for status, counts in groups.items():
                lines.append(f"- {profile} {status}: {counts['before']} → {counts['after']} / {counts['total']}")
    markdown = "\n".join(lines) + "\n"
    record(path.with_suffix(".summary.json"), {"markdown": markdown})
    path.with_suffix(".md").write_text(markdown, encoding="utf-8")
    print(f"Report: {path}", flush=True)
    return summary


def official_signature(receipt):
    if receipt is None:
        return None
    grade = receipt["grade"]
    return ({field: grade.get(field) for field in ("status", "passed", "total", "skipped", "suite_ok")},
            receipt["cases"])


def confirmation_targets(rows, previous_rows):
    previous = {fingerprint(key(row)): row for row in previous_rows}
    targets = []
    for row in rows:
        identity = key(row)
        before = previous[fingerprint(identity)]
        if official_signature(row["D"]) != official_signature(before["D"]):
            targets.append((row, "D"))
        if official_signature(row["A"]) != official_signature(row["B"]):
            targets.extend((row, branch) for branch in ("A", "B"))
    return targets


def confirm(output):
    frozen = read(output / "plan.json")
    if "pilot" not in frozen:
        raise ValueError("No frozen grading manifest. Historical archives support offline reports only.")
    if problems := pilot_manifest.verify(frozen["pilot"]):
        raise ValueError("Confirmation pilot differs: " + ", ".join(problems))
    rows = feedback_run.read_rows(output)
    old = feedback_run.read_rows(Path(frozen["source"]) / "feedback")
    targets = confirmation_targets(rows, old)
    confirmations = output / "grade-confirmations"

    def repeat(item):
        row, branch = item
        identity = key(row)
        folder = pair_directory(output, identity)
        candidate = read(folder / f"{branch}-candidate.json")
        alias = read(folder / "aliases.json")[branch]
        path = confirmations / folder.name / f"{branch}.json"
        if path.exists():
            receipt = read(path)
        else:
            snapshot = {field: identity[field] for field in ("task_id", "checkpoint")}
            snapshot.update(snapshot_id=alias, files=candidate["files"], invalid=candidate["invalid"])
            if "status" in candidate:
                snapshot["status"] = candidate["status"]
            receipt = feedback_report.evaluate(snapshot)
            if receipt["grade"]["status"] == "infrastructure_error":
                raise RuntimeError("Repeat evaluation failed; resume the confirmation phase")
            record(path, receipt)
        if receipt["snapshot_id"] != alias:
            raise ValueError("Confirmation identity differs")
        return row, branch, receipt

    images = slop.pin_images(True, families={"default", "dynamic_buffer"})
    if images != frozen["provenance"]["image_ids"]:
        raise ValueError("Confirmation grading images changed")
    repeated = parallel(targets, frozen["container_jobs"], repeat)
    sensitivity = {fingerprint(key(row)): dict(row) for row in rows}
    disagreements = 0
    for row, branch, receipt in repeated:
        disagreements += official_signature(receipt) != official_signature(row[branch])
        sensitivity[fingerprint(key(row))][branch] = receipt
    result = {"total": len(repeated), "different": disagreements,
              "sensitivity": feedback_report.summarize(list(sensitivity.values()))}
    record(confirmations / (fingerprint(result) + ".sensitivity.json"), result)
    print(f"Confirmed {len(repeated)} snapshots; {disagreements} changed", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan")
    plan_parser.add_argument("--source", type=Path, required=True)
    plan_parser.add_argument("--jobs", type=int, default=36)
    plan_parser.add_argument("--container-jobs", type=int, default=4)
    run_parser = commands.add_parser("run")
    run_parser.add_argument("--max-bank-calls", type=int, required=True)
    run_parser.add_argument("--max-revisions", type=int, required=True)
    commands.add_parser("report")
    commands.add_parser("confirm")
    for command in commands.choices.values():
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = diagnostic.private_output(args.output)
    with diagnostic.acquire_output_lock(output):
        if args.command == "plan":
            if not 1 <= args.jobs <= 36 or not 1 <= args.container_jobs <= 4:
                parser.error("Worker limits exceeded")
            frozen, *_ = register(args.source.resolve(), output, args.jobs, args.container_jobs)
            print(f"Bank calls: {frozen['max_bank_calls']}; revisions: {frozen['max_calls']}")
            return 0
        if args.command == "confirm":
            return confirm(output)
        if args.command == "report":
            report(output)
            return 0
        saved = read(output / "plan.json")
        if (args.max_bank_calls != saved["max_bank_calls"] or args.max_revisions != saved["max_calls"]):
            parser.error("Budgets must match the registered experiment")
        feedback_run.check_revision_intents(output)
        frozen, plan, pairs, guidance = register(Path(saved["source"]), output, saved["jobs"], saved["container_jobs"])
        slots = Semaphore(frozen["container_jobs"])
        stages = make_stages(plan)
        entries = build_bank(output, stages, frozen, slots)
        rows, controls = populate(output, pairs, stages, entries, frozen)
        summary, _ = matrix_report(output, frozen)
        if not summary["calibration_complete"]:
            raise ValueError("Incomplete calibration matrix")
        selected = record(output / "selection.json", summary["selections"])
        packets = statistics.blind_packets(rows)
        record(output / "blind-packets.json", packets["packets"])
        record(output / "blind-links.json", packets["links"])
        if not freeze_feedback(output, frozen, rows, selected):
            print("No selected method produced public feedback; stopping before identical revisions.", flush=True)
            report(output)
            return 2
        complete = revise(output, pairs, frozen, guidance, selected, entries, stages, slots)
        report(output)
        return 0 if complete else 2


if __name__ == "__main__":
    raise SystemExit(main())
