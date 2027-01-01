"""Coordinate one full comparison and publish progress from accepted records."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from . import artifacts, catalog, diagnostics, profiles, quota, records, report, runtime, workflow


_WORKERS = 3
_CHECKS = "Проверки репозитория"
_REFERENCES = "Эталоны и внешняя приёмка"
_SESSIONS = "Профили Codex"
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _checkout():
    """Include the actual working tree, including new files, without touching the Git index."""
    repo = runtime.REPO
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    paths = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                                    cwd=repo).split(b"\0")
    files = {}
    for raw in paths:
        if not raw:
            continue
        name = raw.decode()
        path = repo / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Недоступен исходный файл {name}")
        with path.open("rb") as stream:
            files[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(revision=revision, files=files, python=sys.version, command=sys.executable)


def _check_settings():
    sources = Path(os.environ["TIMMY_DIAGNOSTIC_SOURCES"])
    cache = sources / "checks"
    return dict(PYTHON=str(cache / "environment/bin/python3"),
                TIMMY_TRANSFERIA_GO_IMAGE=catalog.transferia.image(),
                TIMMY_TRANSFERIA_SOURCE=str(catalog.transferia.repository()),
                TIMMY_GATE_GO_IMAGE=catalog.checks.image_id(os.environ["TIMMY_FULL_GO_IMAGE"]),
                TIMMY_GATE_PYTHON_IMAGE=catalog.checks.image_id(os.environ["TIMMY_FULL_PYTHON_IMAGE"]),
                TRY01_TEST_GO="1", TRY01_TEST_SCB=str(cache / "try01"),
                GOMODCACHE=str(cache / "fx-modules"), GOCACHE=str(cache / "go-build"),
                TRY05_PRACTICE=str(sources / "external/exercises/practice"),
                EXERCISM_GO_PRACTICE=str(sources / "extgo/exercises/practice"))


def _check(output, checkout, settings):
    env = {key: value for key, value in os.environ.items() if not key.startswith("TIMMY_")}
    env.update(settings)
    log = output / "check.log"
    with log.open("wb") as stream:
        call = subprocess.run(["make", "-j2", "check", f"PYTHON={settings['PYTHON']}"], cwd=runtime.REPO,
                              env=env, stdout=stream, stderr=subprocess.STDOUT)
    if call.returncode:
        raise RuntimeError(f"Ошибка make check. Подробности в {log}")
    if b"OK (skipped=" in log.read_bytes():
        raise RuntimeError(f"Не все тесты make check выполнены. Подробности в {log}")
    if checkout != _checkout():
        raise ValueError("Исходники изменились во время проверки")
    return dict(status="passed", summary="make check завершился успешно без пропусков.", artifacts={"Журнал": log.name})


def _profiles(output, local, plan):
    """No model call is allowed until every participant has passed the same isolation check."""
    sample = plan["tasks"][0]
    results = []
    for arm, participant in plan["arms"].items():
        with tempfile.TemporaryDirectory(prefix="timmy-profile-") as work:
            root = Path(work).resolve()
            project = root / "project"
            stage = workflow.stage_input(sample, 1, project)
            env = runtime.provision(local, output / "profiles" / arm, root / "home", project, arm,
                                    participant, stage["profile"])
            results.append(runtime.verify_session(local, project, root / "home", arm, env))
    return results


def _plan(output, local, checkout, *, transferia=False):
    tasks = catalog.tasks()
    if transferia:
        tasks = [task for task in tasks if task["family"] == "transferia"]
    arms = profiles.freeze(output / "profiles")
    identity = dict(checkout=checkout, runtime=local.identity(), tasks=tasks, arms=arms,
                    environment=catalog.preflight(transferia_only=transferia))
    path = output / "plan.json"
    if path.exists():
        saved = artifacts.read_json(path)
        if saved != identity:
            raise ValueError("Изменились условия активного прогона. Восстанови его исходные версии.")
    else:
        artifacts.write_json(path, identity)
    return identity


def _participants(output, plan, skills):
    """Keep the plan immutable. Only the list of participants in the report can grow."""
    path = output / "participants.json"
    requested = ["timmy", "ousterhout"] if skills is None else skills
    def validate(group):
        if (not isinstance(group, list) or not group or not all(isinstance(name, str) for name in group)
                or len(set(group)) != len(group) or not set(group) <= plan["arms"].keys()):
            raise ValueError("Укажи уникальные имена участников Transferia")

    validate(requested)
    names = []
    if path.exists():
        names = artifacts.read_json(path)
        validate(names)
    new = [name for name in requested if name not in names]
    if names and new:
        complete = output / "complete.json"
        if not complete.is_file() or not (output / "summary.json").is_file():
            raise ValueError("Сначала заверши сравнение текущих участников")
        summary = artifacts.read_json(output / "summary.json")
        if (not summary["complete"] or set(summary["arms"]) != set(names)
                or artifacts.read_json(complete)["sha256"] != artifacts.digest(summary)):
            raise ValueError("Нет подтверждения итогов предыдущего сравнения")
    if new:
        names.extend(new)
        artifacts.write_json(path, names)
        (output / "complete.json").unlink(missing_ok=True)
    return {**plan, "arms": {name: plan["arms"][name] for name in names}}


def _reference(output, task):
    for number in range(1, task["stages"] + 1):
        folder = output / "references" / task["id"] / str(number)
        with tempfile.TemporaryDirectory(prefix="timmy-reference-") as work:
            result = catalog.reference(task, number, Path(work) / "reference", folder, retry=True)
        if not catalog.usable_reference(task, result):
            failed = [name for name, ok in result["cases"].items() if not ok]
            reason = result["details"].get("integration") or ", ".join(failed) or "Пропущенные проверки"
            raise catalog.Blocked(f"Эталон {task['id']} / {number} не прошёл. {reason}")
        if not result["passed"]:
            print(f"{task['id']} · {number} · исходный пример не прошёл все активные проверки. "
                  "Сохраняем полную приёмку.", flush=True)
    return task["stages"]


def _prepare(output, plan, start):
    """Release each project only after its whole chain has been checked."""
    ready = []
    problems = {}
    stages = 0

    def finish(task, job):
        nonlocal stages
        try:
            stages += job.result()
        except (catalog.Blocked, OSError, subprocess.SubprocessError) as error:
            problems[task["id"]] = str(error)
        else:
            ready.append(task["id"])
            start(task)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {pool.submit(_reference, output, task): task for task in plan["tasks"]}
        interrupted = []
        for done in as_completed(jobs):
            task = jobs[done]
            if isinstance(done.exception(), catalog.StandUnavailable):
                interrupted.append(task)
            else:
                finish(task, done)
            count = len(ready) + len(problems)
            if count and count % 20 == 0:
                print(f"Эталоны {count}/{len(jobs)} · проверено этапов {stages}", flush=True)
        # Try once at lower load, after the other reference checks have finished.
        for task in interrupted:
            print(f"Повтор внешней проверки эталона · {task['id']}", flush=True)
            finish(task, pool.submit(_reference, output, task))
    path = output / "references.json"
    artifacts.write_json(path, dict(ready=sorted(ready), problems=problems, stages=stages))
    return dict(status="pending" if problems else "passed",
                summary=f"Подтверждены {len(ready)} проектов и {stages} этапов. "
                        f"Ожидают исправления стенда {len(problems)}.",
                artifacts={"Сверка": path.name})


def _publish(output, plan, checks, problems, *, selected=None):
    if problems:
        path = output / "interruptions.json"
        artifacts.write_json(path, problems)
        checks["Прерванные операции"] = dict(status="pending", summary=f"Ожидают продолжения {len(problems)}.",
                                              artifacts={"Список": path.name})
    active = selected or plan
    rows = [row for row in workflow.rows(output, plan) if row["arm"] in active["arms"]]
    return report.build(output, active, rows, checks, source_plan=plan)


def _compare(output, plan, local, checks, *, selected=None):
    workflow.verify_submissions(output, plan)
    control = output / ".pause"
    budget = quota.Budget(local, current_window=selected is not None, pause=control if control.exists() else None)
    active = selected or plan
    problems = {}
    completed = {(row["task"], row["arm"], row["number"]) for row in workflow.rows(output, plan)}
    with ThreadPoolExecutor(max_workers=_WORKERS) as pool, ThreadPoolExecutor(max_workers=2) as controls:
        jobs = {}

        def start(task):
            for arm in active["arms"]:
                if all((task["id"], arm, number) in completed for number in range(1, task["stages"] + 1)):
                    continue
                job = pool.submit(_run_chain, output, plan, task, arm, local, budget)
                jobs[job] = (task["id"], arm)

        preparation = controls.submit(_prepare, output, plan, start)
        pending = {preparation}
        archived = None
        if selected is None:
            archived = controls.submit(diagnostics.run, output)
            pending.add(archived)
        while pending:
            done, pending = wait(pending, timeout=60, return_when=FIRST_COMPLETED)
            if archived in done:
                checks.update(archived.result())
            if preparation in done:
                checks[_REFERENCES] = preparation.result()
            _publish(output, plan, checks, {}, selected=selected)
        last = time.monotonic()
        for job in as_completed(jobs):
            task, arm = jobs[job]
            try:
                job.result()
            except quota.Paused:
                checks["Пауза"] = dict(status="pending", summary="Сохранены ответы активных вызовов.", artifacts={})
            except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as error:
                problems[f"{task}/{arm}"] = str(error)
                print(f"Ожидает продолжения {task} · {arm} · {error}", flush=True)
            if time.monotonic() - last >= 60:
                _publish(output, plan, checks, problems, selected=selected)
                last = time.monotonic()
    return _publish(output, plan, checks, problems, selected=selected)


def _run_chain(output, plan, task, arm, local, budget):
    budget.require_active()
    if plan["checkout"] != _checkout():
        raise records.Interrupted("Исходники изменились. Восстанови версию из плана до продолжения.")
    try:
        workflow.run_chain(output, plan, task, arm, local, budget)
    except catalog.Blocked:
        # A failed external check has no accepted grade. The author and judge have
        # their own receipts and cannot be billed again on this path.
        print(f"Повтор внешней проверки · {task['id']} · {arm}", flush=True)
        workflow.run_chain(output, plan, task, arm, local, budget)


def evaluate(output, local, *, transferia=False, skills=None):
    if skills is not None and not transferia:
        raise ValueError("Выбор участников доступен только для Transferia")
    checkout = _checkout()
    checks = {} if transferia else diagnostics.pending()
    settings = _check_settings()
    checks[_CHECKS] = records.once(output / "check.json", [checkout, settings],
                                  lambda: _check(output, checkout, settings))
    plan = _plan(output, local, checkout, transferia=transferia)
    selected = _participants(output, plan, skills) if transferia else None
    sessions = _profiles(output, local, selected or plan)
    artifacts.write_json(output / "sessions.json", sessions)
    checks[_SESSIONS] = dict(status="passed", summary="Проверена изоляция всех участников и доверие к хукам.",
                             artifacts={"Профили": "sessions.json", "План": "plan.json"})
    checks[_REFERENCES] = dict(status="pending", summary="Идёт проверка исходных решений.", artifacts={})
    _publish(output, plan, checks, {}, selected=selected)
    result = _compare(output, plan, local, checks, selected=selected)
    if not result["complete"]:
        return 2
    if checkout != _checkout():
        raise ValueError("Исходники изменились после начала сравнения")
    artifacts.write_json(output / "complete.json", dict(sha256=artifacts.digest(result),
                                                         at=time.strftime(_TIME_FORMAT, time.gmtime())))
    return 0
