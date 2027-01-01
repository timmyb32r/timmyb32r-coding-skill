"""Run a sealed, paired Timmy pilot. Only --run admits model calls."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
import tempfile

from . import artifacts, profiles, quota, records, report, run, runtime, workflow
from .pilot_catalog import PilotCatalog


_RULES = ("skills/timmy-code-style/SKILL.md", "skills/timmy-code-style/references/review.md")


def _editions(pilot, output):
    current, _ = profiles._load("timmy", output)
    previous = {**current, **{name: pilot.files["rules/" + name].decode() for name in _RULES}}
    if current == previous:
        raise ValueError("The two rule editions are identical")
    return {"old": previous, "new": current}


def _freeze(output, files):
    root = output / "profiles"
    manifest = {"timmy": profiles._profile("timmy", files, None)}
    if not root.exists():
        with tempfile.TemporaryDirectory(dir=output) as work:
            stage = Path(work) / "profiles"
            for name, content in files.items():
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
    try:
        workflow.catalog = pilot
        profiles._NAMES = {"timmy": original_names["timmy"]}
        yield
    finally:
        profiles._NAMES = original_names
        workflow.catalog = original_catalog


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


def _plans(pilot, output, local, reference_id):
    common = dict(tasks=pilot.tasks, fingerprint=pilot.fingerprint, runtime=local.identity(),
                  checkout=run._checkout(), protocol=pilot.protocol, reference_id=reference_id)
    plans = {}
    for edition, files in _editions(pilot, output).items():
        folder = output / edition
        folder.mkdir(mode=0o700, exist_ok=True)
        arms = _freeze(folder, files)
        plan = dict(common, arms=arms, edition=edition)
        if records.once(folder / "plan.json", plan, lambda: plan) != plan:
            raise ValueError("Changed pilot plan")
        plans[edition] = plan
    for edition, plan in plans.items():
        folder = output / edition
        records.once(folder / "sessions.json", plan, lambda: run._profiles(folder, local, plan))
    return plans


def _pair(output, plans, task, index, local, budget):
    order = ("old", "new") if index % 2 == 0 else ("new", "old")
    for edition in order:
        run._run_chain(output / edition, plans[edition], task, "timmy", local, budget)


def _summarize(output, plans, problems):
    rows = []
    arms = {}
    pending = {}
    for edition, plan in plans.items():
        arms[edition] = {**plan["arms"]["timmy"], "name": f"Timmy {edition}"}
        folder = output / edition
        results = list(workflow.rows(folder, plan))
        summary = report.build(folder, plan, results, {})
        for item in summary["pending_observations"]:
            key = item["task"], edition, item["number"]
            pending[key] = {name: item[name] for name in ("observations", "grade", "judge") if name in item}
        for row in results:
            links = {label: f"{edition}/{path}" for label, path in row.get("artifacts", {}).items()}
            rows.append({**row, "arm": edition, "artifacts": links})
    checks = {}
    if problems:
        artifacts.write_json(output / "interruptions.json", problems)
        checks["Прерванные операции"] = dict(status="pending", summary="Сравнение прервано.",
                                            artifacts={"Список": "interruptions.json"})
    summary = report.build(output, dict(tasks=plans["old"]["tasks"], arms=arms), rows, checks, pending_rows=pending)
    if summary["complete"]:
        records.once(output / "complete.json", plans, lambda: {"sha256": artifacts.digest(summary)})


def _run(pilot, output, reference_id):
    local = runtime.Runtime.local(output)
    budget = quota.Budget(local, current_window=True, pause=output / ".pause")
    with _pilot_session(pilot):
        plans = _plans(pilot, output, local, reference_id)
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
    parser.add_argument("--run", action="store_true", help="Run both paid editions after budget approval")
    args = parser.parse_args()
    pilot = PilotCatalog(args.root, args.fingerprint)
    output = args.output.resolve()
    if output.is_relative_to(runtime.REPO) or pilot.root.is_relative_to(output):
        raise ValueError("Keep pilot results outside the input and source trees")
    if output.is_relative_to(pilot.root) and output.relative_to(pilot.root).parts[0] != "results":
        raise ValueError("Use the results directory for output within the private pilot directory")
    with records.locked(output, pausable=args.run):
        reference_id = _check_references(pilot, output)
        if args.run:
            _run(pilot, output, reference_id)


if __name__ == "__main__":
    main()
