"""Run a sealed, paired Timmy pilot. Only --run admits model calls."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

from . import artifacts, profiles, quota, records, report, run, runtime, workflow
from .pilot_catalog import PilotCatalog


def _python(source, script, *args):
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    return dict(args=[sys.executable, "-B", "-P", "-c", script, str(source), *map(str, args)],
                cwd=source, env=env, text=True)


def _load_edition(source, revision):
    """Run each trusted checkout's own profile loader and instruction builder."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=source, text=True, timeout=60).strip()

    def verify():
        if (Path(git("rev-parse", "--show-toplevel")).resolve() != source
                or git("rev-parse", "HEAD") != revision
                or git("status", "--porcelain", "--untracked-files=all", "--ignored")):
            raise ValueError("Expected a clean checkout at the declared pilot revision")

    verify()
    command = _python(source, """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from benchmark.full import profiles, runtime
files, _ = profiles._load("timmy", Path(sys.argv[1]))
print(json.dumps([files, runtime._timmy_instructions({"language": "go"})]))
""")
    files, instructions = json.loads(subprocess.check_output(**command, timeout=60))
    verify()
    if not instructions:
        raise ValueError("Missing pilot author instructions")
    hashes = []
    for name in ("timmy-code-style", "timmy-posd"):
        skill = files[f"skills/{name}/SKILL.md"]
        hashes.append(f"using {name} sha256={sha256(skill.encode()).hexdigest()[:12]}")
    instructions += ("\nAfter reading both skills, report these verified hashes and include them in "
                     "the review handoff. No shell command is needed.\n" + "\n".join(hashes))
    return dict(files=files, instructions=instructions)


def _editions(pilot, sources):
    revisions = pilot.protocol["editions"]
    if revisions.keys() != sources.keys() or sources.keys() != {"old", "new"}:
        raise ValueError("Expected two declared pilot editions")
    snapshots = {name: _load_edition(source, revisions[name]) for name, source in sources.items()}
    if snapshots["old"] == snapshots["new"]:
        raise ValueError("The two Timmy editions are identical")
    return snapshots


def _freeze(output, snapshot):
    root = output / "profiles"
    files = snapshot["files"]
    manifest = {"timmy": profiles._profile("timmy", files, None, instructions=snapshot["instructions"])}
    if not root.exists():
        with tempfile.TemporaryDirectory(dir=output) as work:
            stage = Path(work) / "profiles"
            for name, content in files.items():
                if Path(name).is_absolute() or ".." in Path(name).parts:
                    raise ValueError("Invalid pilot profile path")
                artifacts.write_text(stage / "timmy" / name, content)
            artifacts.write_json(stage / "manifest.json", manifest)
            stage.rename(root)
    if profiles.freeze(root) != manifest:
        raise ValueError("The frozen Timmy profile changed")
    return manifest


@contextmanager
def _pilot_session(pilot):
    # This dedicated CLI installs one catalog before starting the workers. Restrict its profile loader
    # to Timmy so the other five profiles are never fetched or installed.
    original_catalog = workflow.catalog
    original_names = profiles._NAMES
    original_author = workflow.author
    try:
        workflow.catalog = pilot
        profiles._NAMES = {"timmy": original_names["timmy"]}
        workflow.author = SimpleNamespace(conversation=_conversation)
        yield
    finally:
        workflow.author = original_author
        profiles._NAMES = original_names
        workflow.catalog = original_catalog


def _send(stream, value):
    print(artifacts.canonical(value), file=stream, flush=True)


def _receive(stream):
    line = stream.readline()
    if not line:
        raise records.Interrupted("Pilot driver exited without a reply")
    return json.loads(line)


@contextmanager
def _driver(local, frozen, home, project, arm, participant, profile, *, preflight=False):
    # A generation uses the same gate package for client-side Stop and the installed hooks.
    # The parent alone owns the evaluator and reserves quota before each submission.
    command = _python(runtime.REPO, """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import benchmark.full
frozen = Path(sys.argv[2])
sys.path[:0] = [str(frozen), str(frozen / "integrations/codex")]
from benchmark.full import pilot
pilot._serve_driver(frozen)
""", frozen)
    with subprocess.Popen(**command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            _send(process.stdin, dict(local={key: str(value) for key, value in asdict(local).items()},
                                      home=str(home), project=str(project), arm=arm,
                                      participant=participant, profile=profile, preflight=preflight))
            yield process
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
        if process.returncode:
            raise records.Interrupted("Pilot driver failed")


def _serve_driver(frozen):
    from . import author

    request = _receive(sys.stdin)
    settings = request["local"]
    local = runtime.Runtime(**{key: value if key == "docker" else Path(value) for key, value in settings.items()})
    home, project = Path(request["home"]), Path(request["project"])
    arm, participant, profile = request["arm"], request["participant"], request["profile"]
    profiles._NAMES = {"timmy": profiles._NAMES["timmy"]}
    if (arm != "timmy" or participant != profiles.freeze(frozen.parent)[arm]
            or not participant["developer_instructions"]
            or Path(runtime.contracts.__file__).resolve() != frozen / "integrations/codex/gate/contracts.py"):
        raise ValueError("Pilot driver and frozen edition disagree")
    if request["preflight"]:
        env = runtime.provision(local, frozen, home, project, arm, participant, profile)
        _send(sys.stdout, runtime.verify_session(local, project, home, arm, env))
        return

    def reserve():
        _send(sys.stdout, "reserve")
        if _receive(sys.stdin) != "admitted":
            raise records.Interrupted("Pilot admission refused")

    with author.conversation(local, frozen, home, project, arm, participant, profile) as session:
        _send(sys.stdout, "ready")
        for line in sys.stdin:
            stage = json.loads(line)
            _send(sys.stdout, session.run(**stage, before_send=reserve))


@contextmanager
def _conversation(local, frozen, home, project, arm, participant, profile):
    with _driver(local, frozen, home, project, arm, participant, profile) as process:
        if _receive(process.stdout) != "ready":
            raise records.Interrupted("Pilot driver did not start")

        def submit(prompt, profile, *, before_send):
            _send(process.stdin, dict(prompt=prompt, profile=profile))
            if _receive(process.stdout) != "reserve":
                raise records.Interrupted("Missing pilot admission request")
            before_send()
            _send(process.stdin, "admitted")
            return _receive(process.stdout)

        yield SimpleNamespace(run=submit)


def _preflight(folder, local, plan):
    with tempfile.TemporaryDirectory(prefix="timmy-profile-") as work:
        root = Path(work).resolve()
        project = root / "project"
        stage = workflow.stage_input(plan["tasks"][0], 1, project)
        with _driver(local, folder / "profiles/timmy", root / "home", project, "timmy",
                     plan["arms"]["timmy"], stage["profile"], preflight=True) as process:
            return _receive(process.stdout)


def _check_references(pilot, output):
    def check(task):
        for number in range(1, task["stages"] + 1):
            path = output / "references" / run_id / task["id"] / str(number) / "reference.json"
            inputs = [pilot.fingerprint, task, number, run_id]
            records.once(path, inputs, lambda: pilot.verify_stage(task, number))
            print(f"{task['id']} · {number} · OK", flush=True)

    pilot.verify_runtime()
    sources = [Path(__file__).with_name(name) for name in ("pilot_catalog.py", "catalog_checks.py")]
    sources.append(runtime.REPO / "integrations/codex/gate/go_cli.py")
    run_id = artifacts.digest([source.read_text() for source in sources])
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(check, pilot.tasks))
    return run_id


def _plans(pilot, output, local, reference_id, snapshots):
    common = dict(tasks=pilot.tasks, fingerprint=pilot.fingerprint, runtime=local.identity(),
                  checkout=run._checkout(), protocol=pilot.protocol, reference_id=reference_id)
    plans = {}
    for edition, snapshot in snapshots.items():
        folder = output / edition
        folder.mkdir(mode=0o700, exist_ok=True)
        arms = _freeze(folder, snapshot)
        plan = dict(common, arms=arms, edition=edition)
        if records.once(folder / "plan.json", plan, lambda: plan) != plan:
            raise ValueError("Changed pilot plan")
        plans[edition] = plan
    for edition, plan in plans.items():
        folder = output / edition
        records.once(folder / "sessions.json", plan, lambda: _preflight(folder, local, plan))
    return plans


def _pair(output, plans, task, index, local, budget):
    order = ("old", "new") if index % 2 == 0 else ("new", "old")
    for edition in order:
        run._run_chain(output / edition, plans[edition], task, "timmy", local, budget)


def _attempts(folder, task, number):
    """Include quota refusals and unconfirmed dispatches even without a stage verdict."""
    stage = workflow._folder(folder, task, "timmy", number)
    attempts = Counter()
    for path in stage.glob("*.intent"):
        match = records._ATTEMPT.fullmatch(path.name)
        if not match:
            continue
        kind = match[1]
        attempts[kind] += 1
        try:
            reply = records.retrieve(path.with_suffix(".json"), artifacts.read_json(path))
        except (OSError, ValueError, KeyError, TypeError):
            attempts["uncertain"] += 1
        else:
            if reply.get("quota") == "rejected":
                attempts["rejected"] += 1
    return attempts


def _summarize(output, plans, problems):
    rows = []
    arms = {}
    pending = {}
    checks = {}
    for edition, plan in plans.items():
        arms[edition] = {**plan["arms"]["timmy"], "name": f"Timmy {edition}"}
        folder = output / edition
        results = list(workflow.rows(folder, plan))
        summary = report.build(folder, plan, results, {})
        attempts = Counter()
        for task in plan["tasks"]:
            for number in range(1, task["stages"] + 1):
                attempts.update(_attempts(folder, task, number))
        checks[f"Попытки · {edition}"] = dict(
            status="passed",
            summary=(f"Автор — {attempts['author']}, судья — {attempts['judge']}, "
                     f"отказов по квоте — {attempts['rejected']}, без ответа — {attempts['uncertain']}."),
            artifacts={"Профиль": f"{edition}/profiles/manifest.json"}, attempts=dict(attempts))
        for item in summary["pending_observations"]:
            key = item["task"], edition, item["number"]
            pending[key] = {name: item[name] for name in ("observations", "grade", "judge") if name in item}
        for row in results:
            links = {label: f"{edition}/{path}" for label, path in row.get("artifacts", {}).items()}
            rows.append({**row, "arm": edition, "artifacts": links})
    if problems:
        artifacts.write_json(output / "interruptions.json", problems)
        checks["Прерванные операции"] = dict(status="pending", summary="Сравнение прервано.",
                                            artifacts={"Список": "interruptions.json"})
    summary = report.build(output, dict(tasks=plans["old"]["tasks"], arms=arms), rows, checks, pending_rows=pending)
    if summary["complete"]:
        receipt = {"sha256": artifacts.digest(summary)}
        if records.once(output / "complete.json", plans, lambda: receipt) != receipt:
            raise ValueError("Changed completed pilot report")


def _run(pilot, output, reference_id, snapshots):
    local = runtime.Runtime.local(output)
    budget = quota.Budget(local, current_window=True, pause=output / ".pause")
    with _pilot_session(pilot):
        plans = _plans(pilot, output, local, reference_id, snapshots)
        problems = {}
        try:
            for edition, plan in plans.items():
                workflow.verify_submissions(output / edition, plan)
            with ThreadPoolExecutor(max_workers=3) as pool:
                jobs = {pool.submit(_pair, output, plans, task, index, local, budget): task["id"]
                        for index, task in enumerate(pilot.tasks)}
                for job in as_completed(jobs):
                    if error := job.exception():
                        problems[jobs[job]] = str(error)
                    _summarize(output, plans, problems)
            if problems:
                raise records.Interrupted("Пилот прерван. См. interruptions.json")
        except Exception as error:
            if not problems:
                problems["pilot"] = str(error)
            raise
        finally:
            _summarize(output, plans, problems)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("fingerprint")
    parser.add_argument("output", type=Path)
    parser.add_argument("--old", type=Path, required=True, help="Trusted clean checkout of the old edition")
    parser.add_argument("--new", type=Path, required=True, help="Trusted clean checkout of the new edition")
    parser.add_argument("--run", action="store_true", help="Run both paid editions after budget approval")
    args = parser.parse_args()
    sources = {"old": args.old.resolve(strict=True), "new": args.new.resolve(strict=True)}
    root = args.root.resolve(strict=True)
    output = args.output.resolve()
    for source in (*sources.values(), runtime.REPO):
        if any(path.is_relative_to(source) or source.is_relative_to(path) for path in (root, output)):
            raise ValueError("Keep the pilot inputs and results outside trusted checkouts")
    pilot = PilotCatalog(root, args.fingerprint)
    if pilot.root.is_relative_to(output):
        raise ValueError("Keep pilot results outside the input and source trees")
    if output.is_relative_to(pilot.root) and output.relative_to(pilot.root).parts[0] != "results":
        raise ValueError("Use the results directory for output within the private pilot directory")
    with records.locked(output, pausable=args.run):
        snapshots = _editions(pilot, sources)
        with _pilot_session(pilot):
            for name, snapshot in snapshots.items():
                folder = output / name
                folder.mkdir(mode=0o700, exist_ok=True)
                _freeze(folder, snapshot)
        reference_id = _check_references(pilot, output)
        if args.run:
            _run(pilot, output, reference_id, snapshots)


if __name__ == "__main__":
    main()
