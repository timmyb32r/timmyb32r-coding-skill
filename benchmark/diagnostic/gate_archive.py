"""Read relocated R2/R3 archives without modifying or executing their contents."""

import hashlib
from itertools import product
import json
from pathlib import Path
import re

import feedback_inputs
import feedback_run
import gate_inputs
import gate_metrics
import public_witness_bank
import witness_methods_bank
import witness_methods_execution
from compare_full import validate_author_receipt
from grade_result import is_green


fingerprint = feedback_run.fingerprint
METHODS = witness_methods_bank.DEFAULT_METHODS


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _contained(root, relative):
    root = Path(root).resolve(strict=True)
    path = (root / relative).resolve(strict=True)
    _require(path.is_relative_to(root), "Archived path escaped its root")
    return path


def _read(root, relative):
    return json.loads(_contained(root, relative).read_bytes())


def _relocate(value, roots):
    original = Path(value)
    _require(original.is_absolute() and ".." not in original.parts, "Invalid original archive path")
    matches = [(Path(old), local) for old, local in roots.items()
               if Path(old).is_absolute() and original.is_relative_to(old)]
    _require(len(matches) == 1, "Original archive path requires one explicit mapping")
    old, local = matches[0]
    return _contained(local, original.relative_to(old))


def _key(row):
    return tuple(feedback_run.key(row).values())


def _population():
    return {(task, checkpoint, profile, repeat)
            for task, profile, repeat in product(feedback_inputs.PILOT_TASKS, feedback_inputs.PROFILES,
                                                 feedback_inputs.REPEATS)
            for checkpoint in range(1, feedback_inputs.PILOT_TASKS[task] + 1)}


def _bank_digest(r3):
    files = {}
    for task, count in feedback_inputs.PILOT_TASKS.items():
        for checkpoint, method in product(range(1, count + 1), METHODS):
            folder = Path("bank") / task / str(checkpoint) / method
            for name in ("intent.json", "sample.json", "result.json", "reference.json"):
                relative = folder / name
                files[relative.as_posix()] = hashlib.sha256(_contained(r3, relative).read_bytes()).hexdigest()
    return fingerprint(files)


def descriptor(r1, r2, r3, *, dataset_id="historical"):
    """Register a user-supplied set of extracted archive roots by original path."""
    r1, r2, r3 = (Path(path).resolve(strict=True) for path in (r1, r2, r3))
    plan = _read(r2, "feedback-plan.json")
    frozen = _read(r2, "feedback/plan.json")
    later = _read(r3, "plan.json")
    old_r1, = {Path(entry["directory"]).parent for entry in plan["runs"]}
    old_r2 = Path(later["source"])
    _require(old_r1.is_absolute() and old_r2.is_absolute()
             and old_r1.name == r1.name and old_r2.name == r2.name,
             "Extracted roots do not match the historical archive names")
    result = {"id": dataset_id, "kind": "historical", "source": str(r2), "r3": str(r3),
              "archive_roots": {str(old_r1): str(r1), str(old_r2): str(r2)},
              "registration_sha256": fingerprint(frozen), "plan_sha256": fingerprint(plan),
              "r3_plan_sha256": fingerprint(later), "r3_bank_sha256": _bank_digest(r3)}
    _archive_metadata(result)
    return result


def _archive_metadata(descriptor):
    r2, r3 = Path(descriptor["source"]), Path(descriptor["r3"])
    roots = descriptor["archive_roots"]
    plan = _read(r2, "feedback-plan.json")
    registration = _read(r2, "feedback/registration.json")
    frozen = _read(r2, "feedback/plan.json")
    later = _read(r3, "plan.json")
    _require(fingerprint(plan) == registration["plan_sha256"] == descriptor["plan_sha256"],
             "Archived experiment plan changed")
    _require(fingerprint(registration) == frozen["registration_sha256"]
             and fingerprint(frozen) == descriptor["registration_sha256"], "Archived registration changed")
    _require(fingerprint(later) == descriptor["r3_plan_sha256"]
             and later["source_sha256"] == fingerprint(plan)
             and later["archived_plan_sha256"] == fingerprint(frozen)
             and later["pairs"] == frozen["pairs"] and later["seed"] == plan["seed"]
             and _relocate(later["source"], roots) == r2.resolve(strict=True), "R3 source differs from R2")
    pilot = json.loads(_relocate(plan["pilot_manifest"], roots).read_bytes())
    bank = json.loads(_relocate(plan["witness_bank"], roots).read_bytes())
    _require(fingerprint(pilot) == registration["pilot_sha256"]
             and fingerprint(bank) == registration["witness_bank_sha256"], "Archived pilot or bank changed")
    _require(bank["provenance"] == later["provenance"], "R3 bank provenance differs from R2")
    feedback_inputs._prior_checkpoints(plan)
    entries = {_key(entry["key"]): entry for entry in frozen["pairs"]}
    _require(len(entries) == len(frozen["pairs"]) and set(entries) == _population(),
             "Duplicate, missing or foreign archived pair")
    return plan, registration, entries, bank


def _registered_runs(plan, registration, roots):
    result = {}
    registered = {}
    identities = set()
    for archived, entries in ((False, plan["runs"]), (True, plan.get("original_runs", []))):
        for entry in entries:
            owner = entry["profile"], entry["repeat"]
            original = entry["directory"]
            directory = _relocate(original, roots)
            run_id = _read(directory, "run_id.json")["run_id"]
            digest = hashlib.sha256(_contained(directory, "manifest.json").read_bytes()).hexdigest()
            _require(owner in set(product(feedback_inputs.PROFILES, feedback_inputs.REPEATS))
                     and type(owner[1]) is int and run_id == entry["run_id"] and run_id not in identities
                     and original not in registered and bool(run_id), "Invalid source run registration")
            if archived:
                _require(digest == entry["manifest_sha256"], "Archived original manifest changed")
            else:
                _require(owner not in result, "Duplicate source run owner")
                result[owner] = original
            identities.add(run_id)
            registered[original] = {"run_id": run_id, "manifest_sha256": digest if archived else None,
                                    "owner": list(owner)}
    _require(registered == registration["sources"] and set(result) == set(product(
        feedback_inputs.PROFILES, feedback_inputs.REPEATS)), "Original source registration differs")
    return result


def _checked_material(files, roots):
    try:
        return feedback_inputs.checked_files(files, roots), False
    except ValueError:
        return {}, True


def _author_chain(original, owner, task_id, entries, plan, registration, roots):
    directory = _relocate(original, roots)
    manifest_path = _contained(directory, "manifest.json")
    manifest = json.loads(manifest_path.read_bytes())
    stages = feedback_inputs.PILOT_TASKS[task_id]
    task, = [task for task in manifest["tasks"] if task["id"] == task_id]
    _require(task["stages"] == stages, "Archived public task differs")
    feedback_inputs._check_manifest(manifest, owner[0], [task])
    previous, requirements, chain_source = {}, [], None
    for checkpoint in range(1, stages + 1):
        folder = Path("tasks") / task_id / str(checkpoint)
        material = _read(directory, folder / "input.json")
        candidate = _read(directory, folder / "candidate.json")
        validate_author_receipt(material, candidate)
        _require(material["files"] == previous, "Broken original author draft ancestry")
        source = original
        if (directory / folder / "author_source.json").exists():
            imported = _read(directory, folder / "author_source.json")
            source = imported["directory"]
            source_dir = _relocate(source, roots)
            _require(_read(source_dir, folder / "input.json") == material
                     and _read(source_dir, folder / "candidate.json") == candidate
                     and not (source_dir / folder / "author_source.json").exists(), "Imported author receipt differs")
        source_dir = _relocate(source, roots)
        source_digest = hashlib.sha256(_contained(source_dir, "manifest.json").read_bytes()).hexdigest()
        registered = registration["sources"][source]
        identity = {"run_id": registered["run_id"], "manifest_sha256": source_digest, "directory": source}
        _require(identity == entries[(task_id, checkpoint, *owner)]["source"]
                 and registered["owner"] == list(owner)
                 and (registered["manifest_sha256"] is None or registered["manifest_sha256"] == source_digest)
                 and (chain_source is None or chain_source == identity), "Original author source differs")
        if source != original:
            source_manifest = _read(source_dir, "manifest.json")
            fields = ("skill_sha", "skill_digest", "model", "effort", "client", "provenance")
            feedback_inputs._check_manifest(source_manifest, owner[0], [task])
            _require(all(source_manifest.get(k) == manifest.get(k) for k in fields)
                     and imported["manifest_sha256"] == source_digest, "Imported source configuration differs")
        chain_source = identity
        entry = entries[(task_id, checkpoint, *owner)]
        assets = entry["asset_roots"]
        requirements.append(material["requirement"])
        input_files, _ = _checked_material(material["files"], assets)
        draft_files, draft_invalid = _checked_material(candidate["files"], assets)
        draft_invalid |= candidate["invalid"] is not None
        previous = candidate["files"]
        prior = plan["prior_checkpoints"][task_id][str(checkpoint)]
        pair = {**entry["key"], "task": task, "asset_roots": assets,
                "prior_specs": [requirements[n - 1] for n in prior],
                "input": {"requirements": list(requirements), "input_files": input_files,
                          "draft_files": {} if draft_invalid else draft_files, "draft_invalid": draft_invalid}}
        yield pair


def _check_saved_pair(root, entry, pair):
    folder = Path("pairs") / fingerprint(entry["key"])
    material = pair["input"]
    saved = _read(root, folder / "input.json")
    draft = _read(root, folder / "D-candidate.json")
    _require(fingerprint(material) == entry["input_sha256"] and material == saved
             and fingerprint(pair["prior_specs"]) == entry["prior_sha256"], "Archived public input differs")
    _require(draft == {"files": material["draft_files"], "invalid": material["draft_invalid"],
                       "files_sha256": fingerprint(material["draft_files"])}, "Archived D candidate differs")


def _pairs(descriptor, metadata):
    plan, registration, entries, bank = metadata
    roots = descriptor["archive_roots"]
    runs = _registered_runs(plan, registration, roots)
    history = {}
    result = []
    for owner, original in runs.items():
        for task_id in feedback_inputs.PILOT_TASKS:
            for pair in _author_chain(original, owner, task_id, entries, plan, registration, roots):
                entry = entries[_key(pair)]
                _check_saved_pair(_contained(descriptor["source"], "feedback"), entry, pair)
                _check_saved_pair(descriptor["r3"], entry, pair)
                stage = str(pair["checkpoint"])
                public = (pair["task"], pair["input"]["requirements"], pair["prior_specs"], pair["asset_roots"])
                _require(history.setdefault((task_id, stage), public) == public, "Archived public history differs across runs")
                suite = bank["inputs"][task_id][stage]
                _require(suite["public_sha256"] == fingerprint(pair["prior_specs"] + pair["input"]["requirements"][-1:])
                         and fingerprint(suite["witnesses"]) == entry["witnesses_sha256"], "Archived public witness differs")
                result.append(gate_inputs._public_pair(pair, descriptor["id"]))
    return result


def load_pairs(descriptor):
    """Return validated public inputs, without reading any evaluation receipts."""
    return _pairs(descriptor, _archive_metadata(descriptor))


def _grade(root, pair, aliases_seen):
    folder = Path("pairs") / fingerprint(feedback_run.key(pair))
    aliases = _read(root, folder / "aliases.json")
    _require(set(aliases) == {"D", "A", "B"} and len(set(aliases.values())) == 3
             and all(isinstance(alias, str) and re.fullmatch(r"[0-9a-f]{32}", alias)
                     and alias not in aliases_seen for alias in aliases.values()), "Invalid archived snapshot aliases")
    aliases_seen.update(aliases.values())
    identity = aliases["D"]
    receipt = _read(root, folder / "evaluations" / (identity + ".json"))
    _require(receipt["snapshot_id"] == identity, "Archived grade snapshot identity differs")
    return receipt["grade"]


def load_grades(descriptor, pairs):
    """Read official R2 grades by their original opaque snapshot identities."""
    expected = load_pairs(descriptor)
    _require(sorted(pairs, key=_key) == sorted(expected, key=_key), "Grades requested for different archive inputs")
    aliases_r2, aliases_r3 = set(), set()
    result = []
    archives = (("R2", _contained(descriptor["source"], "feedback"), aliases_r2),
                ("R3", descriptor["r3"], aliases_r3))
    for pair in pairs:
        grades, missing = [], []
        for name, root, aliases_seen in archives:
            try:
                grade = _grade(root, pair, aliases_seen)
            except FileNotFoundError:
                missing.append(name)
            else:
                _require(grade["status"] == "tested", "Historical official D outcome is not tested")
                grades.append(grade)
        if not missing:
            _require(is_green(grades[0]) == is_green(grades[1]),
                     "Historical official D outcome differs between R2 and R3")
        result.append({**{field: pair[field] for field in gate_metrics.D_FIELDS},
                       "grade": grades[0] if not missing else None,
                       "missing_reason": f"Missing {' and '.join(missing)} grade receipt" if missing else None})
    return result


def _method(r3, task, checkpoint, method, requirements, stages):
    folder = Path("bank") / task / checkpoint / method
    generated = _read(r3, folder / "result.json")
    screened = _read(r3, folder / "reference.json")
    sample = _read(r3, folder / "sample.json")
    intent = _read(r3, folder / "intent.json")
    _require(generated["public_sha256"] == screened["public_sha256"] == fingerprint(requirements)
             and generated["method"] == screened["method"] == method
             and generated["prompt_sha256"] == screened["prompt_sha256"] == sample["prompt_sha256"] == intent["prompt_sha256"]
             and generated.get("witness") == screened.get("witness"), "R3 method provenance differs")
    if screened["status"] != "ready":
        return None
    witness = screened["witness"]
    _require(generated["status"] == "ready" and witness_methods_bank.validate_answer(
        method, sample["answer"], requirements, stages=stages)["witness"] == witness,
        "R3 witness differs from original sample")
    references = screened["references"]
    _require(len(references) == 2, "Missing R3 reference executions")
    for receipt in references:
        witness_methods_bank.validate_trace(method, witness, receipt)
    _require(witness_methods_bank.same_json_value(references[0]["observations"], references[1]["observations"]),
             "R3 reference observations differ")
    return {**witness, "reference_checks": witness_methods_execution.comparison_steps(references[0])}


def load_bank(descriptor):
    """Return the R2 public witnesses and screened R3 M08/M09/M12 scenarios."""
    plan, _, entries, bank = _archive_metadata(descriptor)
    _require(_bank_digest(descriptor["r3"]) == descriptor["r3_bank_sha256"], "Registered R3 bank changed")
    result = {"inputs": {}}
    for task, checkpoint, requirements in public_witness_bank.public_stages(plan["prior_checkpoints"]):
        task_id, checkpoint = task["id"], str(checkpoint)
        suite = bank["inputs"][task_id][checkpoint]
        numbers = plan["prior_checkpoints"][task_id][checkpoint] + [int(checkpoint)]
        _require(suite["public_sha256"] == fingerprint(requirements) and all(
            entry["witnesses_sha256"] == fingerprint(suite["witnesses"])
            for key, entry in entries.items() if key[:2] == (task_id, int(checkpoint))),
            "R2 bank public requirements or witnesses differ")
        for witness in suite["witnesses"]:
            public_witness_bank.validate_witness(witness, requirements)
        methods = [_method(descriptor["r3"], task_id, checkpoint, method, requirements, numbers) for method in METHODS]
        result["inputs"].setdefault(task_id, {})[checkpoint] = {
            "public_sha256": suite["public_sha256"], "witnesses": suite["witnesses"],
            "method_witnesses": [method for method in methods if method is not None]}
    return result
