"""Validate frozen first submissions and prepare public-only paired revision inputs."""

import hashlib
import json
import tempfile
from pathlib import Path

import diagnostic
import gate
import public_witness
import slop
import witness_methods_execution
import witness_methods_statistics
from compare_full import validate_author_receipt


PILOT_TASKS = {
    "scb-file-query-tool": 5,
    "scb-dynamic-buffer": 4,
    "scb-mvvault": 6,
    "scb-execution-server": 6,
}
PROFILES = {
    "vanilla": "none",
    "baseline": "29e04dcf0b8351154d07439e44bd5af3401d9623",
    "current": "7e98329b3fe941a8bd469e717034b1fd763b1cd3",
}
REPEATS = (1, 2, 3)


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _manifest_digest(directory):
    return hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest()


def default_prior_checkpoints():
    """Template for operator review against public conditions before freezing a plan."""
    return {task: {str(number): list(range(1, number))
                   for number in range(1, count + 1)}
            for task, count in PILOT_TASKS.items()}


def _prior_checkpoints(plan):
    history = plan["prior_checkpoints"]
    if set(history) != set(PILOT_TASKS):
        raise ValueError("Public history must cover all pilot tasks")
    for task, count in PILOT_TASKS.items():
        stages = history[task]
        if set(stages) != {str(number) for number in range(1, count + 1)}:
            raise ValueError("Public history must cover all checkpoints")
        for number in range(1, count + 1):
            prior = stages[str(number)]
            if (not isinstance(prior, list)
                    or any(type(value) is not int or not 1 <= value < number for value in prior)
                    or prior != sorted(set(prior))):
                raise ValueError("Invalid public history checkpoint selection")
    return history


def _run_identity(directory):
    run_id = _read(directory / "run_id.json")["run_id"]
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("Missing original run identity")
    return run_id


def _check_manifest(manifest, profile, tasks):
    if (manifest["arm"] != profile or manifest["skill_sha"] != PROFILES[profile]
            or manifest["scope"] not in ("slop", None)):
        raise ValueError("Source profile or scope mismatch")
    digest = manifest["skill_digest"]
    if profile == "vanilla" and digest != "none":
        raise ValueError("Vanilla must have no skill content")
    if profile != "vanilla" and (not isinstance(digest, str) or len(digest) != 64):
        raise ValueError("Missing source skill digest")
    by_id = {task["id"]: task for task in manifest["tasks"]}
    if any(by_id.get(task["id"]) != task for task in tasks):
        raise ValueError("Source task set differs from pinned public tasks")


def _original_source(directory, folder, task_id, checkpoint, material, draft):
    source = folder / "author_source.json"
    if not source.exists():
        return directory
    origin = _read(source)
    original = Path(origin["directory"]).resolve(strict=True)
    if _manifest_digest(original) != origin["manifest_sha256"]:
        raise ValueError("Imported source manifest has changed")
    original_folder = original / "tasks" / task_id / str(checkpoint)
    if (_read(original_folder / "input.json") != material
            or _read(original_folder / "candidate.json") != draft
            or (original_folder / "author_source.json").exists()):
        raise ValueError("Imported author's original receipt cannot be confirmed")
    return original


def checked_files(files, asset_roots):
    safe = diagnostic.safe_files([{"path": name, "contents": value}
                                  for name, value in files.items()])
    slop.validate_asset_paths(safe, asset_roots)
    # Reuse the grader's actual staging path to catch invalid names, encoding
    # and filesystem collisions before either author receives the workspace.
    with tempfile.TemporaryDirectory(prefix="timmy-feedback-input-") as directory:
        slop._write_files(Path(directory), safe)
    return safe


def _read_chain(task, descriptor, directory, manifest, history):
    task_id = task["id"]
    previous = None
    public_requirements = []
    chain_origin = None
    asset_roots = slop._assets(task["name"])
    for checkpoint in range(1, task["stages"] + 1):
        public = slop.stage(task, checkpoint)
        public_requirements.append(public["requirement"])
        folder = directory / "tasks" / task_id / str(checkpoint)
        material = _read(folder / "input.json")
        draft = _read(folder / "candidate.json")
        validate_author_receipt(material, draft)
        expected = {"requirement": public["requirement"],
                    "files": public["files"] if previous is None else previous}
        if material != expected:
            raise ValueError(f"Broken public input or draft ancestry: {task_id}/{checkpoint}")
        original = _original_source(directory, folder, task_id, checkpoint, material, draft)
        identity = {"run_id": _run_identity(original),
                    "manifest_sha256": _manifest_digest(original), "directory": str(original)}
        if chain_origin is None:
            chain_origin = identity
        elif identity != chain_origin:
            raise ValueError(f"Mixed original run within chain: {task_id}/{checkpoint}")
        original_manifest = _read(original / "manifest.json")
        _check_manifest(original_manifest, descriptor["profile"], [task])
        # Imported replies must have been produced under the same model and profile.
        fields = ("skill_sha", "skill_digest", "model", "effort", "client", "provenance")
        if any(original_manifest.get(field) != manifest.get(field) for field in fields):
            raise ValueError("Imported source configuration differs")
        try:
            input_files = checked_files(material["files"], asset_roots)
        except ValueError:
            input_files = {}
        previous = draft["files"]
        draft_invalid = draft["invalid"] is not None
        try:
            draft_files = checked_files(previous, asset_roots)
        except ValueError:
            draft_files, draft_invalid = {}, True
        if draft_invalid:
            draft_files = {}
        yield {
            "task_id": task_id, "checkpoint": checkpoint,
            "profile": descriptor["profile"], "repeat": descriptor["repeat"],
            "task": task, "manifest": manifest,
            "asset_roots": asset_roots,
            "origin": identity,
            "input": {"requirements": list(public_requirements), "input_files": input_files,
                      "draft_files": draft_files, "draft_invalid": draft_invalid},
            "prior_specs": [public_requirements[number - 1]
                            for number in history[str(checkpoint)]],
        }


def validate_plan_sources(plan):
    """Bind independent source identities before draft generation or reuse.

    Draft manifests need not exist yet. Only archived originals bind an existing
    manifest digest, so new draft generation does not change the registration.
    """
    _prior_checkpoints(plan)
    expected_runs = {(profile, repeat) for profile in PROFILES for repeat in REPEATS}
    descriptors = plan["runs"]
    keys = [(entry["profile"], entry["repeat"]) for entry in descriptors]
    if (len(keys) != len(expected_runs) or set(keys) != expected_runs
            or any(type(repeat) is not int for _, repeat in keys)):
        raise ValueError("Expected one source per profile and repeat")
    registered = {}
    identities = set()
    archives = plan.get("original_runs", [])
    for entry, archived in [(entry, False) for entry in descriptors] + [(entry, True) for entry in archives]:
        owner = entry["profile"], entry["repeat"]
        if owner not in expected_runs or type(owner[1]) is not int:
            raise ValueError("Unrecognized source owner")
        directory = Path(entry["directory"]).resolve(strict=True)
        run_id = _run_identity(directory)
        if str(directory) in registered or run_id in identities or run_id != entry["run_id"]:
            raise ValueError("Duplicate or incorrect source run identity")
        identities.add(run_id)
        manifest_digest = None
        if archived:
            manifest_digest = _manifest_digest(directory)
            if entry.get("manifest_sha256") != manifest_digest:
                raise ValueError("Registered original manifest has changed")
        registered[str(directory)] = {
            "run_id": run_id, "manifest_sha256": manifest_digest,
            "owner": list(owner),
        }
    return registered


def load_pairs(plan):
    """Load complete paired inputs, preserving original rather than revised ancestry."""
    registered = validate_plan_sources(plan)
    history = plan["prior_checkpoints"]
    descriptors = plan["runs"]
    tasks = [task for task in slop.load_tasks() if task["id"] in PILOT_TASKS]
    if {task["id"]: task["stages"] for task in tasks} != PILOT_TASKS:
        raise ValueError("Pinned pilot task set differs")
    result = []
    for entry in descriptors:
        key = [entry["profile"], entry["repeat"]]
        directory = Path(entry["directory"]).resolve(strict=True)
        manifest = _read(directory / "manifest.json")
        manifest_digest = _manifest_digest(directory)
        _check_manifest(manifest, entry["profile"], tasks)
        for task in tasks:
            for pair in _read_chain(task, entry, directory, manifest, history[task["id"]]):
                origin = pair["origin"]
                registration = registered.get(origin["directory"])
                if registration is None:
                    raise ValueError("Unregistered original author run")
                if registration["owner"] != key:
                    raise ValueError("Original author run reused for another repeat")
                expected_digest = registration["manifest_sha256"]
                if expected_digest is None:
                    expected_digest = manifest_digest
                if (registration["run_id"] != origin["run_id"]
                        or expected_digest != origin["manifest_sha256"]):
                    raise ValueError("Original author run identity has changed")
                result.append(pair)
    return result


def base_signal(feedback):
    if not feedback:
        return False
    if feedback.get("entry") == "missing" or feedback.get("submission", {}).get("valid") is False:
        return True
    checks = [feedback.get("syntax", {}), feedback.get("import", {}),
              *feedback.get("static", []), *feedback.get("build", []),
              *feedback.get("commands", []), *feedback.get("semantic_witnesses", [])]
    return any(check.get("status") == "caught" for check in checks)


def has_signal(feedback):
    return base_signal(feedback) or bool(feedback and feedback.get("method_feedback"))


def draft_context(pair):
    context = slop.public_context(pair["task"]["name"], pair["checkpoint"])
    return {**context, "prior_specs": pair["prior_specs"],
            "requirement": pair["input"]["requirements"][-1]}


def method_report(pair):
    witnesses = pair["method_witnesses"]
    context = draft_context(pair)
    rows = []
    for witness in witnesses:
        result = witness_methods_execution.run_cell(
            pair["input"]["draft_files"], context, {"status": "ready", "witness": witness})
        rows.append({"method": witness["id"], **result})
    details = witness_methods_statistics.feedback_details(
        rows, [witness["id"] for witness in witnesses], include_class=False,
    )
    return {**details, "observed": any(row["stable"] for row in rows), "checks": rows}


def has_program(files, invalid):
    """Missing entry points are a single input defect shared by all methods."""
    return not invalid and gate.ENTRY_FILE in files


def public_feedback(pair):
    """Return only feedback about the draft, never official grader output."""
    material = pair["input"]
    if not has_program(material["draft_files"], material["draft_invalid"]):
        if material["draft_invalid"]:
            feedback = {"submission": {"valid": False}, "summary": "Invalid draft file paths; no public checks ran."}
        else:
            feedback = {"entry": "missing", "summary": f"Missing {gate.ENTRY_FILE}; no public checks ran."}
        if "witnesses" in pair:
            feedback["semantic_witnesses"] = evaluate_witnesses(pair, pair["witnesses"])
        return feedback
    context = draft_context(pair)
    verdict = gate.gate_from_context(material["draft_files"], context)
    if "witnesses" not in pair:
        return gate.feedback(verdict)
    # Running a command without a documented expected exit cannot establish
    # its behavior, even when it happens to return zero.
    for command in verdict["commands"]:
        if command["status"] == "ok" and command.get("expect") is None:
            command["status"] = "inconclusive"
    feedback = gate.feedback(verdict)
    for command, result in zip(feedback["commands"], verdict["commands"], strict=True):
        if result["status"] == "caught":
            command["evidence"] = result.get("evidence", "")[-400:]
    feedback["semantic_witnesses"] = evaluate_witnesses(pair, pair["witnesses"], context=context)
    return feedback


def evaluate_witnesses(pair, witnesses, *, context=None):
    """Run public witnesses and expose concrete observations, never grader data."""
    if not witnesses:
        return []
    material = pair["input"]
    if not has_program(material["draft_files"], material["draft_invalid"]):
        return [
            {"id": witness["id"], "description": witness["description"], "status": "inconclusive",
             "evidence": "Invalid draft; witness did not run"}
            for witness in witnesses
        ]
    if context is None:
        context = draft_context(pair)
    results = public_witness.evaluate(material["draft_files"], context, witnesses)
    if [result["id"] for result in results] != [witness["id"] for witness in witnesses]:
        raise ValueError("Public witness results must correspond to the frozen bank")
    entries = []
    for witness, result in zip(witnesses, results, strict=True):
        status = result["status"]
        entry = {"id": witness["id"], "description": witness["description"], "status": status}
        for field in ("expected", "observed", "evidence"):
            if field in result:
                entry[field] = str(result[field])[-400:]
        if status == "caught":
            entry.update(requirement=witness["requirement"], code=witness["code"])
        entries.append(entry)
    return entries
