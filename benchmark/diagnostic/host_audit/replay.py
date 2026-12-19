"""Replay independent host witnesses against a pinned diagnostic run."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
STAGE = 1
COMPILED_MARKER = "TIMMY_WITNESS_COMPILED"
PASSED_MARKER = "TIMMY_WITNESS_PASSED"
PYTHON_RUNNER = f"""import sys
sys.path.insert(0, "/case")
implementation = sys.argv[1]
compile(open(implementation, "rb").read(), implementation, "exec")
print({COMPILED_MARKER!r}, flush=True)
exec(compile(open("/case/witness.py", "rb").read(), "/case/witness.py", "exec"), {{"__name__": "__main__"}})
print({PASSED_MARKER!r}, flush=True)
"""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_witnesses(folder=ROOT):
    witnesses = read_json(folder / "witnesses.json")
    recorded = {row["id"]: row for row in read_json(folder / "witness_results.json")}
    annotations = read_json(folder / "annotations.json")
    indexed = {row["task"]: set(row["witness_ids"]) for row in annotations}
    if len(witnesses) != 12 or len(recorded) != len(witnesses):
        raise ValueError("Host witness set is incomplete")
    observed = set()
    for witness in witnesses:
        witness_id = witness["id"]
        receipt = recorded.get(witness_id)
        if witness_id in observed or receipt is None:
            raise ValueError("Duplicate or missing witness receipt")
        observed.add(witness_id)
        if (
            receipt["task"] != witness["task"]
            or digest(witness["test"]) != receipt["test_sha256"]
            or witness_id not in indexed.get(witness["task"], set())
        ):
            raise ValueError(f"Witness provenance mismatch: {witness_id}")
        if witness["language"] not in ("python", "go"):
            raise ValueError(f"Unsupported host witness language: {witness_id}")
    if observed != set().union(*indexed.values()):
        raise ValueError("Host annotation links disagree with witness set")
    return witnesses


def load_loss_witnesses(folder=ROOT):
    witnesses = read_json(folder / "known_losses.json")
    receipts = read_json(folder / "known_losses_results.json")
    expected = {(witness["id"], arm): witness for witness in witnesses for arm in ("current", "baseline", "vanilla")}
    for receipt in receipts:
        witness = expected.pop((receipt["id"], receipt["arm"]), None)
        if witness is None or receipt["task"] != witness["task"] or receipt["test_sha256"] != digest(witness["test"]):
            raise ValueError("Loss witness provenance mismatch")
    if len(witnesses) != 4 or expected:
        raise ValueError("Loss witness receipts are incomplete")
    return witnesses


def load_contracts(witnesses, folder=ROOT):
    """Bind contract decisions and semantic variants to the original witness."""
    original = {witness["id"]: witness for witness in witnesses}
    contracts = {}
    for row in read_json(folder / "contracts.json"):
        witness_id = row["id"]
        witness = original.get(witness_id)
        if (
            witness_id in contracts or witness is None
            or row["task"] != witness["task"]
            or row["test_sha256"] != digest(witness["test"])
            or row["status"] not in ("confirmed", "confirmed_semantic", "ambiguous")
            or not row["reason"]
        ):
            raise ValueError(f"Witness contract provenance mismatch: {witness_id}")
        semantic = row.get("semantic_witness")
        if row["status"] == "confirmed_semantic":
            if not semantic or digest(semantic["test"]) != semantic["test_sha256"]:
                raise ValueError(f"Semantic witness provenance mismatch: {witness_id}")
        elif semantic is not None:
            raise ValueError(f"Unexpected semantic witness: {witness_id}")
        contracts[witness_id] = row
    if contracts.keys() != original.keys() or len(original) != len(witnesses):
        raise ValueError("Witness contract coverage is incomplete")
    return contracts


def semantic_witness(witness, contract):
    variant = contract.get("semantic_witness")
    return {**witness, "test": variant["test"]} if variant else witness


def contract_result(witness, contract, location, task, exercises, image, scratch):
    """Do not impose a specification assumption on an independent test result."""
    original = replay_one(witness, location, task, exercises, image, scratch)
    result = {
        **original,
        "contract_status": contract["status"],
        "contract_reason": contract["reason"],
    }
    if contract["status"] == "ambiguous":
        return {**result, "contract_result": "not_required"}
    if contract["status"] == "confirmed_semantic":
        semantic = replay_one(
            semantic_witness(witness, contract), location, task, exercises, image, scratch
        )
        return {**result, "semantic_result": semantic, "contract_result": semantic["status"]}
    return {**result, "contract_result": original["status"]}


def selected_roots(roots, tasks):
    """Use explicit scopes; never overwrite another receipt's task lineage."""
    identity = None
    locations = {}
    for root in roots:
        manifest = read_json(root / "manifest.json")
        if (manifest.get("client") or "codex") != "codex":
            raise ValueError(f"Host witness inputs must come from the Codex series: {root}")
        key = tuple(
            manifest.get(field)
            for field in ("arm", "model", "effort", "skill_sha", "skill_digest")
        )
        if identity is not None and key != identity:
            raise ValueError("Host witness inputs must belong to one arm")
        identity = key
        declared = {task["id"]: task for task in manifest["tasks"]}
        eligible = set(manifest.get("selected_ids", declared)) & set(
            manifest.get("task_filter", declared)
        )
        scope = manifest.get("scope")
        for task_id, official in tasks.items():
            if task_id not in eligible or scope not in (
                None,
                "host",
                official["group"],
            ):
                continue
            task = declared.get(task_id)
            if not task or any(
                task.get(field) != official.get(field)
                for field in ("id", "group", "lang", "slug", "stages", "revision")
            ):
                raise ValueError(f"Manifest disagrees with pinned metadata: {task_id}")
            if task_id in locations:
                raise ValueError(f"Overlapping run scopes: {task_id}")
            locations[task_id] = root / "tasks" / task_id / str(STAGE)
    return identity, locations


def python_status(returncode, stdout):
    markers = set(stdout.splitlines())
    if returncode in (125, 126, 127):
        return "infrastructure", "Docker did not start the witness runtime"
    if returncode == 0 and PASSED_MARKER in markers and COMPILED_MARKER in markers:
        return "passed", "Witness completed"
    if COMPILED_MARKER not in markers:
        if returncode in (137, 143):
            return "infrastructure", "Runtime stopped before compilation"
        return (
            "compile_error",
            "Implementation did not compile or runtime could not load it",
        )
    return "failed", "Witness assertion, exception or resource limit"


def replay_python(exercise, metadata, source, test, image, scratch):
    with tempfile.TemporaryDirectory(dir=scratch) as name:
        # Keep the host parent private. The mounted child is traversable by the
        # sandbox UID, without exposing other files from the private parent.
        work = Path(name).resolve() / "candidate"
        work.mkdir(mode=0o755)
        (implementation,) = metadata["solution"]
        (work / implementation).write_text(source, encoding="utf-8")
        for helper in metadata.get("editor", []):
            shutil.copyfile(exercise / helper, work / helper)
        (work / "witness.py").write_text(test, encoding="utf-8")
        (work / "runner.py").write_text(PYTHON_RUNNER, encoding="utf-8")
        container = f"timmy-host-witness-{uuid.uuid4().hex}"
        command = [
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--name",
            container,
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "32",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--user",
            "65534:65534",
            "--workdir",
            "/case",
            "--mount",
            f"type=bind,source={work},target=/case,readonly",
            image,
            "python3",
            "-I",
            "-B",
            "/case/runner.py",
            implementation,
        ]
        try:
            with tempfile.TemporaryFile() as logs:
                result = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=logs,
                    stderr=logs,
                    timeout=20,
                )
                logs.seek(0)
                output = logs.read(1 << 20).decode(errors="replace")
        except subprocess.TimeoutExpired:
            # Docker client timeout is not necessarily a container stop.
            subprocess.run(
                ["docker", "rm", "-f", container], capture_output=True, timeout=10
            )
            return "failed", "Witness exceeded 20-second runtime limit"
        except OSError:
            return "infrastructure", "Docker executable unavailable"
    return python_status(result.returncode, output)


def replay_go(exercises, exercise, metadata, source, test):
    try:
        compiled, ok, passed, logs = exercises._go_run(exercise, metadata, source, test)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "infrastructure", "Isolated Go compiler or runtime failed to start"
    if not compiled:
        if any("timed out" in log for log in logs):
            return "infrastructure", "Go compilation timed out"
        return "compile_error", "Implementation and witness did not compile together"
    if ok and "TestWitness" in passed:
        return "passed", "Witness completed"
    return "failed", "Witness assertion, exception or runtime failure"


def replay_one(witness, location, task, exercises, image, scratch):
    row = {
        "id": witness["id"],
        "task": witness["task"],
        "checkpoint": STAGE,
        "test_sha256": digest(witness["test"]),
    }
    if location is None or not (location / "candidate.json").is_file():
        return {**row, "status": "missing", "reason": "Candidate receipt unavailable"}
    record = read_json(location / "candidate.json")
    files = record.get("files", {})
    exercise = exercises._exercise(task)
    metadata = exercises._files(exercise)
    (implementation,) = metadata["solution"]
    source = files.get(implementation)
    if record.get("invalid") or not isinstance(source, str) or not source.strip():
        return {
            **row,
            "status": "missing",
            "reason": "No accepted implementation in receipt",
        }
    row["candidate_sha256"] = digest(source)
    if witness["language"] != task["lang"]:
        raise ValueError(f"Witness language mismatch: {witness['id']}")
    if witness["language"] == "go":
        status, reason = replay_go(
            exercises, exercise, metadata, source, witness["test"]
        )
    else:
        status, reason = replay_python(
            exercise, metadata, source, witness["test"], image, scratch
        )
    return {**row, "status": status, "reason": reason}


def report(roots, exercises, image, scratch, jobs):
    witnesses = load_witnesses() + load_loss_witnesses()
    contracts = load_contracts(witnesses)
    official = {task["id"]: task for task in exercises.load_tasks()}
    tasks = {witness["task"]: official[witness["task"]] for witness in witnesses}
    identity, locations = selected_roots(roots, tasks)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        rows = list(
            pool.map(
                lambda witness: contract_result(
                    witness,
                    contracts[witness["id"]],
                    locations.get(witness["task"]),
                    tasks[witness["task"]],
                    exercises,
                    image,
                    scratch,
                ),
                witnesses,
            )
        )
    counts = Counter(row["status"] for row in rows)
    return {
        "arm": identity[0],
        "model": identity[1],
        "effort": identity[2],
        "skill_sha": identity[3],
        "skill_digest": identity[4],
        "counts": dict(counts),
        "contract_counts": dict(Counter(row["contract_result"] for row in rows)),
        "witnesses": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, action="append", required=True)
    parser.add_argument("--diagnostic-dir", type=Path, default=ROOT.parent)
    parser.add_argument("--python-image", default="python:3.12.13")
    parser.add_argument(
        "--scratch",
        type=Path,
        help="Private Docker-shared temporary directory (required for Colima if system TMP is not mounted)",
    )
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    sys.path.insert(0, str(args.diagnostic_dir))
    import diagnostic
    error = diagnostic.model.codex_only_error('host_audit replay')
    if error:
        parser.error(error)
    if args.scratch is not None:
        args.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
    exercises = importlib.import_module("exercises")
    result = report(args.run, exercises, args.python_image, args.scratch, args.jobs)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if all(row["contract_result"] in ("passed", "not_required")
                    for row in result["witnesses"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
