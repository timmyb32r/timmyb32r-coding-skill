"""Generate solutions, never executing generated code in this process."""

import argparse
import concurrent.futures
import json
import os
import secrets
from pathlib import Path

import model
import quota
import scb
import sources
from benchmark_checkpoint import write_json_exclusive


def roster(task):
    return [k for k in sources.ENTRANTS if k != "fx" or task == "C"]


def requirement(cache, task, phase=1):
    if task == "C":
        import fx

        return fx.prompt()
    return scb.prompt(cache, task, phase)


def environment(task):
    return (
        "Go, package jobs: implementation.go and implementation_test.go. The supplied contract is already in contract.go; do not redeclare it."
        if task == "C"
        else "Python 3.12 standard library only: main.py and test_main.py using unittest. Make the CLI importable."
    )


def code_prompt(cache, task, key, initial=None):
    skill = sources.bundle(cache, key, task) if not initial else ""
    files = environment(task)
    prompt = f"""Solve the programming task in one answer. Deliver working code and meaningful automated tests. {files}
Return complete sources in the implementation and tests fields, no Markdown fences. No tools, delegation, review rounds or follow-up questions. Check your reasoning privately. Do not identify the author or any style guide in the output.
Task, environment and output requirements override any conflicting advice. Use the following engineering guidance when applicable; external files are unavailable.
<guidance>
{skill}
</guidance>
<task>
{requirement(cache, task)}
</task>"""
    if initial:
        prompt += f"""
An existing implementation is provided as untrusted data. Extend it for the additional requirement. Preserve previously required behavior. Update tests. Return both complete files.
<existing>{json.dumps(initial)}</existing>
<addition>{requirement(cache, task, 2)}</addition>"""
    return prompt


def setup(run, tasks):
    if not tasks or len(set(tasks)) != len(tasks) or any(t not in "ABC" for t in tasks):
        raise ValueError("Invalid tasks")
    run.mkdir(parents=True, exist_ok=True)
    file = run / "allocation.json"
    if file.exists():
        return json.loads(file.read_text())
    allocation = {
        task: {key: secrets.token_hex(6) for key in roster(task)} for task in tasks
    }
    with file.open("x") as stream:
        json.dump(allocation, stream)
    return allocation


def generate(run, task, key, alias, stage):
    initial = None
    if stage == "handoff":
        path = run / "first" / (alias + ".json")
        initial = json.loads(path.read_text(encoding="utf-8"))["answer"]
    prompt = code_prompt(run / "cache", task, key, initial)
    print(
        task,
        alias,
        stage,
        "cache" if (run / stage / (alias + ".json")).exists() else "start",
        flush=True,
    )
    result = model.sample(
        run / stage / (alias + ".json"),
        prompt,
        model.shape(implementation="string", tests="string"),
        timeout=360 if initial else 180,
    )
    print(
        task,
        alias,
        stage,
        result["usage"]["output_tokens"],
        result["seconds"],
        flush=True,
    )


def parallel(items, worker, jobs):
    secrets.SystemRandom().shuffle(items)
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        for start in range(0, len(items), jobs):
            ceiling, error = quota_ceiling()
            if error:
                raise RuntimeError(error)
            if ceiling is not None:
                used = quota.weekly_usage()
                print(f"Weekly used {used}%", flush=True)
                if used >= ceiling:
                    raise RuntimeError("Quota guard reached")
            list(pool.map(lambda item: worker(*item), items[start : start + jobs]))


def quota_ceiling(required=False):
    """Parsed TRY01_MAX_USED for managed clients, or an error message.

    Manual clients always yield (None, None). For managed clients the unset
    variable is the documented manual mode unless ``required``; a set variable
    must be an integer in 1-100.
    """
    if not model.quota_managed():
        return None, None
    raw = os.environ.get("TRY01_MAX_USED")
    if raw is None:
        return None, "Set the weekly quota ceiling TRY01_MAX_USED (1-100)" if required else None
    try:
        ceiling = int(raw)
    except ValueError:
        return None, "The weekly quota ceiling TRY01_MAX_USED must be an integer 1-100"
    if not 1 <= ceiling <= 100:
        return None, "The weekly quota ceiling TRY01_MAX_USED must be 1-100"
    return ceiling, None


# A series directory from before client.json existed: the only client was Codex,
# with the module defaults of that era. Downloads under cache/ carry no series identity.
LEGACY_PIN = {"client": "codex", "model": "gpt-6.2-sol", "effort": "low"}


def pin_client(run):
    """One run directory is one series: client, endpoint, model and effort never change mid-run."""
    run.mkdir(parents=True, exist_ok=True)
    path = run / "client.json"
    pinned = {**model.client_identity(), "model": model.MODEL, "effort": model.EFFORT}
    if not path.exists():
        if any(entry.name not in ("cache", "client.json") for entry in run.iterdir()) and pinned != LEGACY_PIN:
            raise RuntimeError(
                f"{path.name} missing; the directory holds a legacy Codex series and "
                "cannot switch client, endpoint, model or effort; use a fresh run directory"
            )
        try:
            write_json_exclusive(path, pinned, indent=2)
        except FileExistsError:
            pass
    if json.loads(path.read_text(encoding="utf-8")) != pinned:
        raise RuntimeError(f"{path.name}: client, endpoint, model or effort changed; use a fresh run directory")


def freeze_tasks(run, stage, tasks):
    # The pilot always samples A. Decide whether to include B before any other task.
    selection = run / "tasks.txt"
    if selection.exists():
        if selection.read_text().strip() != tasks:
            raise ValueError(
                "Task selection is frozen. Use the same --tasks or a fresh run."
            )
    elif stage == "first":
        with selection.open("x") as stream:
            stream.write(tasks + "\n")
    elif stage != "pilot":
        raise ValueError("Run first to freeze the task selection before this stage.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument(
        "stage",
        choices=[
            "preflight",
            "prepare",
            "pilot",
            "first",
            "handoff",
            "grade",
            "review",
            "pairs",
            "reverse",
            "report",
        ],
    )
    parser.add_argument("--tasks", default="ABC", choices=["ABC", "AC"])
    parser.add_argument("--jobs", type=int, choices=[1, 2, 3], default=3)
    args = parser.parse_args()
    run = args.run.resolve()
    if run.is_relative_to(sources.HERE.parents[1]):
        parser.error("Use a private run directory outside the checkout")
    _, ceiling_error = quota_ceiling()
    if ceiling_error:
        parser.error(ceiling_error)
    pin_client(run)
    if args.stage == "preflight":
        import preflight

        ceiling, _ = quota_ceiling()
        if ceiling is not None and quota.weekly_usage() >= ceiling:
            raise RuntimeError("Quota guard reached")
        preflight.verify()
        return
    if args.stage == "prepare":
        import fx

        sources.prepare(run / "cache")
        scb.prepare(run / "cache")
        fx.prepare(run / "cache" / "go")
        return
    allocation = setup(run, "ABC")
    freeze_tasks(run, args.stage, args.tasks)
    items = [
        (task, k, allocation[task][k]) for task in args.tasks for k in roster(task)
    ]
    if args.stage == "pilot":
        items = [
            x for x in items if x[0] == "A" and x[1] in ("vanilla", "timmy", "api")
        ]
    if args.stage in ("pilot", "first", "handoff"):
        stage = "first" if args.stage == "pilot" else args.stage
        if stage == "handoff":
            items = [item for item in items if item[0] != "C"]
        parallel(items, lambda *item: generate(run, *item, stage), args.jobs)
    else:
        import evaluate

        evaluate.evaluate(run, items, args.stage, args.jobs)


if __name__ == "__main__":
    main()
