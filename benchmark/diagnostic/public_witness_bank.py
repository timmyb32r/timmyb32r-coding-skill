"""Generate and freeze public-contract witnesses independently of candidate code."""

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import subprocess
from threading import Lock

import diagnostic
import feedback_inputs
import gate
import public_witness
import slop
from diagnostic import model, read, record


MAX_WITNESSES = 3
WITNESS_FIELDS = {"id", "requirement", "description", "code"}
SCHEMA = model.shape(witnesses={"type": "array", "items": model.shape(
    id="string", requirement="string", description="string", code="string")})


def digest(value):
    return model.digest(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def public_stages(history):
    feedback_inputs._prior_checkpoints({"prior_checkpoints": history})
    tasks = {task["id"]: task for task in slop.load_tasks() if task["id"] in feedback_inputs.PILOT_TASKS}
    if set(tasks) != set(history):
        raise ValueError("Pinned public tasks differ from requested history")
    for task_id, checkpoints in sorted(history.items()):
        task = tasks[task_id]
        for checkpoint, prior in sorted(checkpoints.items(), key=lambda row: int(row[0])):
            number = int(checkpoint)
            requirements = [slop.stage(task, previous)["requirement"] for previous in prior + [number]]
            yield task, number, requirements


def generation_prompt(requirements):
    return (
        "Independently design one to three small executable witnesses for the PUBLIC contract below. "
        "Test observable behavior through the documented main.py entry point, using small self-contained "
        "input fixtures and independently derived expected results. Include a still-active prior guarantee "
        "when appropriate; respect superseding requirements. Prefer diverse meaningful semantic checks "
        "over syntax, import, or exit status alone. Use a short verbatim quote from the supplied requirements "
        "for each requirement field. Do not rely on implementation details, external networks, hidden tests, "
        "or assumed fixture files. Return unique simple IDs and concise descriptions. "
        "Use check(condition, expected, observed) at least once on an actual public result. "
        "Do not execute tools. The executable witness API is:\n" + public_witness.PROMPT_API
        + "\nPublic requirements (oldest to current):\n"
        + json.dumps(requirements, ensure_ascii=False)
    )


def validate_witness(witness, requirements):
    if not isinstance(witness, dict) or set(witness) != WITNESS_FIELDS:
        raise ValueError("Invalid witness fields")
    limits = {"id": 64, "requirement": 1000, "description": 500, "code": 8000}
    for key, limit in limits.items():
        value = witness[key]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"Invalid witness {key}")
        value.encode("utf-8")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", witness["id"]):
        raise ValueError("Invalid witness ID")
    if not any(witness["requirement"] in spec for spec in requirements):
        raise ValueError("Requirement is not a verbatim public quote")
    try:
        tree = ast.parse(witness["code"])
    except SyntaxError as error:
        raise ValueError("Invalid witness Python") from error
    calls = {node.func.id for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    if "check" not in calls:
        raise ValueError("Witness must check a public result")
    if "run_cli" not in calls and not any(
        isinstance(node, ast.Name) and node.id == "subprocess" for node in ast.walk(tree)
    ):
        raise ValueError("Witness must invoke the public program")


def select_witnesses(answer, requirements):
    if not isinstance(answer, dict) or not isinstance(answer.get("witnesses"), list):
        return [], [{"reason": "invalid model response"}]
    accepted, rejected = [], []
    ids, codes = set(), set()
    for index, witness in enumerate(answer["witnesses"]):
        try:
            if index >= MAX_WITNESSES:
                raise ValueError("Witness limit exceeded")
            validate_witness(witness, requirements)
            if witness["id"] in ids or witness["code"].strip() in codes:
                raise ValueError("Duplicate witness")
        except (ValueError, UnicodeError) as error:
            rejected.append({"index": index, "reason": str(error)})
        else:
            ids.add(witness["id"])
            codes.add(witness["code"].strip())
            accepted.append(witness)
    return accepted, rejected


def reference_files(task, checkpoint):
    """Adapt the official implementation's configured entry point, without its tests."""
    name = task["name"]
    root = slop.UPSTREAM / name / "solutions" / f"checkpoint_{checkpoint}"
    if not root.is_dir():
        raise ValueError("Public reference implementation unavailable")
    files = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or any(
            part.lower() in {"test", "tests", "test_data", "fixtures", "__pycache__", "solutions"}
            or part.startswith("test_") or part.endswith("_test.py") for part in relative.parts
        ):
            continue
        files[relative.as_posix()] = path.read_text(encoding="utf-8")
    entry = slop._metadata()[name]["entry_file"]
    if not isinstance(entry, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", entry):
        raise ValueError("Unsupported public reference entry point")
    if f"{entry}.py" not in files:
        raise ValueError("Public reference entry point unavailable")
    if entry != "main":
        if "main.py" in files:
            raise ValueError("Reference entry point conflicts with main.py")
        files["main.py"] = (
            "import runpy\n\n"
            f"runpy.run_module({entry!r}, run_name='__main__', alter_sys=True)\n"
        )
    return files


def check_reference(task, checkpoint, requirements, witnesses):
    """Keep evaluator-only implementation and observations outside the author prompt."""
    if not witnesses:
        return [], []
    files = reference_files(task, checkpoint)
    name = task["name"]
    context = {"requirement": requirements[-1], "prior_specs": requirements[:-1],
               "assets": slop.read_assets(name), "asset_roots": slop._assets(name),
               "image": slop.resolve_image(name), "task_name": name,
               "env": slop.task_environment(name, f"checkpoint_{checkpoint}")}
    results = public_witness.evaluate(files, context, witnesses)
    if [row["id"] for row in results] != [witness["id"] for witness in witnesses]:
        raise ValueError("Reference evaluator returned mismatched witness IDs")
    accepted, rejected = [], []
    for witness, result in zip(witnesses, results, strict=True):
        if result["status"] == "ok":
            accepted.append(witness)
        else:
            rejected.append({"id": witness["id"], "reason": "reference " + result["status"]})
    return accepted, rejected


def provenance():
    images = slop.pin_images(True, families={"default", "dynamic_buffer"})
    source_paths = {
        "generator": Path(__file__),
        "executor": Path(public_witness.__file__),
        "driver": Path(public_witness.__file__).with_name("public_witness_driver.py"),
        "gate": Path(gate.__file__),
        "slop": Path(slop.__file__),
        "model": Path(model.__file__),
    }
    return {
        "source_revision": slop.REVISION,
        "archive_sha256": slop.ARCHIVE_SHA256,
        "provider": model.client_identity(),
        "model": model.MODEL,
        "effort": model.EFFORT,
        "image_ids": images,
        "source_sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest()
                          for name, path in source_paths.items()},
        "api_sha256": model.digest(public_witness.PROMPT_API),
    }


def load_bank(path, prior_checkpoints):
    """Verify the frozen bank against the current public inputs and executor."""
    bank = read(Path(path))
    if bank["provenance"] != provenance():
        raise ValueError("Witness bank provenance differs")
    inputs = bank["inputs"]
    if set(inputs) != set(prior_checkpoints):
        raise ValueError("Witness bank task coverage differs")
    for task, checkpoint, requirements in public_stages(prior_checkpoints):
        task_id = task["id"]
        if set(inputs[task_id]) != set(prior_checkpoints[task_id]):
            raise ValueError("Witness bank checkpoint coverage differs")
        entry = inputs[task_id][str(checkpoint)]
        if entry["public_sha256"] != digest(requirements):
            raise ValueError("Witness bank public input differs")
        accepted, rejected = select_witnesses({"witnesses": entry["witnesses"]}, requirements)
        if rejected or accepted != entry["witnesses"]:
            raise ValueError("Invalid frozen witnesses")
    return bank


def generate_stage(output, task, checkpoint, requirements, quota_lock):
    folder = output / task["id"] / str(checkpoint)
    prompt = generation_prompt(requirements)
    result_path = folder / "result.json"
    if result_path.exists():
        result = read(result_path)
        if result["public_sha256"] != digest(requirements):
            raise ValueError("Witness public input changed")
        return result
    sample_path = folder / "sample.json"
    intent_path = folder / "intent.json"
    if not sample_path.exists():
        if intent_path.exists():
            raise ValueError("Unconfirmed witness model call; operator reconciliation required")
        with quota_lock:
            if model.quota_managed() and diagnostic.quota_state(diagnostic.weekly_usage()):
                raise RuntimeError("Quota unavailable or exhausted")
            record(intent_path, {"prompt_sha256": model.digest(prompt)})
    try:
        sample = model.sample(sample_path, prompt, SCHEMA, timeout=300, allow_invalid=True)
    except subprocess.TimeoutExpired:
        accepted, rejected = [], [{"reason": "witness author timeout"}]
    else:
        accepted, rejected = select_witnesses(sample.get("answer"), requirements)
        accepted, reference_rejected = check_reference(task, checkpoint, requirements, accepted)
        rejected.extend(reference_rejected)
    return record(result_path, {"public_sha256": digest(requirements),
                                "witnesses": accepted, "rejected": rejected})


def generate(output, history, jobs):
    output = diagnostic.private_output(output)
    with diagnostic.acquire_output_lock(output):
        stages = list(public_stages(history))
        registration = {"provenance": provenance(),
                        "public": {f"{task['id']}/{number}": digest(requirements)
                                   for task, number, requirements in stages}}
        record(output / "registration.json", registration)
        bank_path = output / "bank.json"
        if bank_path.exists():
            return load_bank(bank_path, history)
        quota_lock = Lock()
        inputs = {}
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futures = [(task["id"], number, pool.submit(generate_stage, output, task, number,
                                                         requirements, quota_lock))
                       for task, number, requirements in stages]
            for task_id, number, future in futures:
                result = future.result()
                inputs.setdefault(task_id, {})[str(number)] = result
                print(f"{task_id}/{number}: {len(result['witnesses'])} accepted, "
                      f"{len(result['rejected'])} rejected", flush=True)
        return record(bank_path, {"provenance": registration["provenance"], "inputs": inputs})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", required=True, type=Path,
                        help="Registered experiment plan; only prior_checkpoints is used")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--jobs", default=4, type=int)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("jobs must be positive")
    if model.CLIENT != "codex":
        parser.error("Public witness generation is fixed to Codex")
    slop.verify_source()
    bank = generate(args.output, read(args.history)["prior_checkpoints"], args.jobs)
    print(json.dumps({"checkpoints": sum(len(stages) for stages in bank["inputs"].values()),
                      "accepted": sum(len(entry["witnesses"]) for stages in bank["inputs"].values()
                                      for entry in stages.values())}))


if __name__ == "__main__":
    main()
