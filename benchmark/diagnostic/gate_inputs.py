"""Read registered replay inputs and grades through separate interfaces."""

from itertools import product
from pathlib import Path
import hashlib
import json
import re

import diagnostic
import feedback_inputs
import feedback_run
import gate_metrics
import public189
import slop
import witness_compare


def _read_pinned(descriptor):
    path = Path(descriptor["path"])
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != descriptor["sha256"]:
        raise ValueError(f"Registered input changed: {path.name}")
    return json.loads(content)


def _expected(descriptor):
    tasks = descriptor["tasks"]
    profiles = descriptor["profiles"]
    repeats = descriptor["repeats"]
    keys = [(task, checkpoint, profile, repeat)
            for task, profile, repeat in product(tasks, profiles, repeats)
            for checkpoint in range(1, tasks[task] + 1)]
    if not keys or len(keys) != len(set(keys)):
        raise ValueError("Invalid replay population")
    return set(keys)


def _key(row):
    return tuple(feedback_run.key(row).values())


def _public_pair(row, dataset):
    task = row["task"]
    material = row["input"]
    if task["id"] != row["task_id"] or not 1 <= row["checkpoint"] <= task["stages"]:
        raise ValueError("Task identity mismatch")
    requirements = material["requirements"]
    if len(requirements) != row["checkpoint"] or not all(isinstance(s, str) for s in requirements):
        raise ValueError("Invalid current public history")
    if not all(spec in requirements[:-1] for spec in row["prior_specs"]):
        raise ValueError("Nonpublic prior requirement")
    assets = row["asset_roots"]
    public = {field: row[field] for field in ("task_id", "checkpoint", "profile", "repeat", "prior_specs")}
    public.update(dataset=dataset, task={k: task[k] for k in ("id", "name", "stages")}, asset_roots=assets,
                  input={field: material[field] for field in ("requirements", "input_files", "draft_files", "draft_invalid")})
    for fields in ("input_files", "draft_files"):
        files = public["input"][fields]
        if not isinstance(files, dict) or not all(isinstance(v, str) for v in files.values()):
            raise ValueError("Invalid replay files")
        if feedback_inputs.checked_files(files, assets) != files:
            raise ValueError("Invalid public file path")
    return public


def load_new(descriptor):
    """New populations have explicitly pinned pairs, separate grades and bank."""
    data = _read_pinned(descriptor["pairs"])
    expected = _expected(descriptor)
    seen, origins, previous, result = set(), set(), {}, []
    for row in sorted(data, key=_key):
        identity = _key(row)
        if identity not in expected or identity in seen:
            raise ValueError("Duplicate or unknown registered draft")
        seen.add(identity)
        origin = row["origin"]
        provenance = (origin["run_id"], row["task_id"], row["checkpoint"])
        if provenance in origins:
            raise ValueError("Reused original draft")
        origins.add(provenance)
        pair = _public_pair(row, descriptor["id"])
        if pair["task"]["stages"] != descriptor["tasks"][row["task_id"]]:
            raise ValueError("Different registered checkpoint count")
        material = pair["input"]
        if feedback_run.fingerprint(material) != row["input_sha256"]:
            raise ValueError("Changed public input")
        chain = (row["task_id"], row["profile"], row["repeat"])
        if row["checkpoint"] > 1:
            before, carried, run_id = previous[chain]
            if (material["requirements"][:-1] != before["requirements"]
                    or material["input_files"] != carried
                    or run_id != origin["run_id"]):
                raise ValueError("Broken draft ancestry")
        if "carry_files" in row:
            carried = feedback_inputs.checked_files(row["carry_files"], pair["asset_roots"])
            if feedback_run.fingerprint(carried) != row["carry_sha256"]:
                raise ValueError("Registered carried tree changed")
        else:
            carried = material["input_files"] if material["draft_invalid"] else material["draft_files"]
        previous[chain] = (material, carried, origin["run_id"])
        result.append(pair)
    if seen != expected:
        raise ValueError("Incomplete registered population")
    return result


def load_historical(descriptor):
    path = Path(descriptor["source"])
    plan, pairs, registration = witness_compare.source_inputs(path)
    if feedback_run.fingerprint(registration) != descriptor["registration_sha256"]:
        raise ValueError("Historical registration changed")
    if feedback_run.fingerprint(plan) != descriptor["plan_sha256"]:
        raise ValueError("Historical plan changed")
    return [_public_pair(pair, descriptor["id"]) for pair in pairs]


def _is_public(descriptor):
    if "public_bundle" not in descriptor:
        return False
    if any(descriptor.get(k) != v for k, v in public189.descriptor().items()):
        raise ValueError("Public replay registration differs")
    if descriptor.get("clarifications"):
        raise ValueError("Public replay only supports the original conditions")
    return True


def load_pairs(descriptor):
    if _is_public(descriptor):
        pairs = [_public_pair(row, descriptor["id"]) for row in public189.load_pairs()]
        validate_public_contexts(pairs, public_history(descriptor))
        return pairs
    if descriptor["kind"] == "historical":
        if "archive_roots" in descriptor:
            import gate_archive
            pairs = gate_archive.load_pairs(descriptor)
        else:
            pairs = load_historical(descriptor)
        validate_public_contexts(pairs, public_history(descriptor))
        return pairs
    if descriptor["kind"] == "new":
        pairs = load_new(descriptor)
        validate_public_contexts(pairs, public_history(descriptor))
        return pairs
    raise ValueError("Unknown input kind")


def load_grades(descriptor, pairs):
    """Load evaluator-only rows once observations have been frozen."""
    public = _is_public(descriptor)
    if public:
        rows = public189.load_grades()
    elif descriptor["kind"] == "historical":
        if "archive_roots" in descriptor:
            import gate_archive
            return gate_archive.load_grades(descriptor, pairs)
        rows = _historical_grades(Path(descriptor["source"]) / "feedback", pairs)
    else:
        rows = _read_pinned(descriptor["grades"])
    by_key = {}
    expected = {_key(pair) for pair in pairs}
    for row in rows:
        key = _key(row)
        if key not in expected or key in by_key:
            raise ValueError("Duplicate or foreign grade")
        by_key[key] = row
    if public and (len(expected) != 189 or set(by_key) != expected):
        raise ValueError("Incomplete public grade population")
    result = []
    for pair in pairs:
        row = by_key.get(_key(pair))
        grade = row["grade"] if row else None
        if (public or descriptor["kind"] == "new") and row is not None:
            if row["input_sha256"] != feedback_run.fingerprint(pair["input"]):
                raise ValueError("Grade belongs to another draft")
        result.append({**{field: pair[field] for field in gate_metrics.D_FIELDS},
                       "grade": grade, "missing_reason": None if grade is not None else "missing grade receipt"})
    return result


def _historical_grades(output, pairs):
    """Validate archived D alias links; the historical IDs are opaque."""
    seen = set()
    result = []
    for pair in pairs:
        key = feedback_run.key(pair)
        folder = feedback_run.pair_directory(output, key)
        candidate = diagnostic.read(folder / "D-candidate.json")
        if (candidate["files"] != pair["input"]["draft_files"]
                or candidate["invalid"] != pair["input"]["draft_invalid"]
                or candidate["files_sha256"] != feedback_run.fingerprint(candidate["files"])):
            raise ValueError("Archived grade draft changed")
        alias_file = folder / "aliases.json"
        receipt = None
        if alias_file.is_file():
            aliases = diagnostic.read(alias_file)
            identities = list(aliases.values())
            if (set(aliases) != {"D", "A", "B"} or len(set(identities)) != len(identities)
                    or seen.intersection(identities)
                    or not all(isinstance(item, str) and re.fullmatch(r"[a-f0-9]{32}", item)
                               for item in identities)):
                raise ValueError("Invalid or reused historical grade alias")
            seen.update(identities)
            receipt = feedback_run.latest_evaluation(folder / "evaluations", aliases["D"])
            if receipt is not None and receipt["snapshot_id"] != aliases["D"]:
                raise ValueError("Mismatched historical grade receipt")
        result.append({**key, "grade": receipt["grade"] if receipt else None})
    return result


def load_bank(descriptor):
    """A pinned bank contains public scenarios, independent of grade receipts."""
    if _is_public(descriptor):
        return public189.load_bank()
    if descriptor["kind"] == "historical" and "archive_roots" in descriptor:
        import gate_archive
        return gate_archive.load_bank(descriptor)
    if descriptor["kind"] == "historical":
        source = Path(descriptor["source"])
        historical_plan = diagnostic.read(source / "feedback-plan.json")
        registration = diagnostic.read(source / "feedback" / "registration.json")
        frozen = diagnostic.read(source / "feedback" / "plan.json")
        if (feedback_run.fingerprint(frozen) != descriptor["registration_sha256"]
                or feedback_run.fingerprint(historical_plan) != descriptor["plan_sha256"]
                or feedback_run.fingerprint(registration) != frozen["registration_sha256"]
                or registration["plan_sha256"] != descriptor["plan_sha256"]):
            raise ValueError("Historical control registration changed")
        bank = _read_pinned(descriptor["bank"])
        if feedback_run.fingerprint(bank) != registration["witness_bank_sha256"]:
            raise ValueError("Control bank differs from original registered bank; register R3 explicitly")
        return bank
    return _read_pinned(descriptor["bank"])


def load_registered(descriptor):
    """Read an additional registered calibration or transition input."""
    return _read_pinned(descriptor)


def public_history(descriptor):
    """Active past checkpoints, registered before reading any draft."""
    if _is_public(descriptor):
        return feedback_inputs.default_prior_checkpoints()
    if descriptor["kind"] == "historical":
        plan = diagnostic.read(Path(descriptor["source"]) / "feedback-plan.json")
        if feedback_run.fingerprint(plan) != descriptor["plan_sha256"]:
            raise ValueError("Historical public history changed")
        return feedback_inputs._prior_checkpoints(plan)
    tasks = descriptor["tasks"]
    history = descriptor.get("prior_checkpoints", {
        task: {str(stage): list(range(1, stage)) for stage in range(1, total + 1)}
        for task, total in tasks.items()
    })
    if set(history) != set(tasks):
        raise ValueError("Public history task set differs")
    for task, total in tasks.items():
        stages = history[task]
        if set(stages) != {str(number) for number in range(1, total + 1)}:
            raise ValueError("Public history checkpoint set differs")
        for checkpoint, prior in stages.items():
            if prior != sorted(set(prior)) or not all(type(n) is int and 1 <= n < int(checkpoint) for n in prior):
                raise ValueError("Invalid public prior checkpoints")
    return history


def validate_public_contexts(pairs, history):
    """Tie both the runner and bank to one actual public task catalog."""
    tasks = {task["id"]: task for task in slop.load_tasks()}
    for pair in pairs:
        task_id, checkpoint = pair["task_id"], pair["checkpoint"]
        task = tasks[task_id]
        if any(pair["task"][field] != task[field] for field in ("id", "name", "stages")):
            raise ValueError("Public task differs from registered catalog")
        requirements = [slop.stage(task, i)["requirement"] for i in range(1, checkpoint + 1)]
        if pair["input"]["requirements"] != requirements:
            raise ValueError("Public requirements differ from registered catalog")
        prior = [requirements[n - 1] for n in history[task_id][str(checkpoint)]]
        if pair["prior_specs"] != prior or pair["asset_roots"] != slop._assets(task["name"]):
            raise ValueError("Public prior context differs from registered catalog")


def contract_material(task_id, checkpoint, requirements, clarifications):
    """Public conditions, including active history and amendments, before D is read."""
    import gate_portfolio
    return gate_portfolio.contract(task_id, checkpoint, requirements, clarifications)
