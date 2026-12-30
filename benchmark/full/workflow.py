"""One native conversation per task and participant, with independent acceptance after submission."""

from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile

from integrations.codex.gate import go_cli, python_cli, snapshot

from . import artifacts, author, catalog, catalog_checks, judge, quota, records

_TEST_PATTERNS = {"go": go_cli.TEST_FILES, "python": python_cli.TEST_FILES}


def _restore(project, files):
    """Rebuild a private project from measured data, never from another participant's workspace."""
    project.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(project.iterdir()):
        raise ValueError("Для восстановления нужен пустой проект")
    for name, content in files.items():
        target = Path(name)
        if target.is_absolute() or ".." in target.parts or ".git" in target.parts:
            raise ValueError("Недопустимый путь в снимке")
        path = project / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def stage_input(task, number, project):
    stage = catalog.prepare(task, number, project)
    profile = {**stage["profile"], "image": catalog.image(task)}
    pattern = _TEST_PATTERNS[task["language"]]
    prompt = stage["prompt"] + (
        f"\nKeep existing {pattern} files and files inside testdata directories unchanged. "
        "Use the available project tools, run tests and deliver the finished change. "
        "Only behavior specified by the public contract is required. "
        "Document reasonable assumptions where the contract leaves a choice.")
    return {"prompt": prompt, "profile": profile}


def _candidate(output, project, session, stage, reserve):
    receipt = session.run(stage["prompt"], stage["profile"], before_send=reserve)
    try:
        files = catalog_checks.files(project)
    except catalog_checks.InvalidCandidate as error:
        receipt["result"].update(status="BLOCKED", reason=str(error))
        files = {}
    return {"snapshot": records.snapshot(output, files), "receipt": receipt}


def _external_grade(output, task, number, files):
    """The grader sees the saved submission, never the active workspace."""
    reference = output / "references" / task["id"] / str(number)
    with tempfile.TemporaryDirectory() as work:
        project = Path(work) / "submission"
        _restore(project, files)
        return catalog.grade(task, number, project, reference)


def _protected_tests(before, after, language):
    pattern = _TEST_PATTERNS[language]
    return sorted(name for name, data in before.items()
                  if after.get(name) != data and snapshot.is_test_path(Path(name), pattern))


def _artifacts(output, path):
    names = {"Запрос": "input.json", "Сдача и события": "author.json", "Внешние проверки": "grade.json",
             "Вход оценщика": "judge.txt", "Оценка дизайна": "judge.json", "Изменения": "changes.json"}
    for file in sorted(path.glob("author-*.json")):
        names[f"Повтор после обновления квоты {file.stem.split('-')[-1]}"] = file.name
    return {name: (path / file).relative_to(output).as_posix()
            for name, file in names.items() if (path / file).is_file()}


def _judge(folder, local, budget, requirement, before, after):
    prompt = judge.packet(requirement, before, after)
    artifacts.write_text(folder / "judge.txt", prompt)

    def evaluate(reserve):
        try:
            return judge.assess(local, prompt, before_send=reserve)
        except RuntimeError as error:
            if not quota.rate_limited([str(error)]):
                raise
            return {"quota": "rejected", "reason": str(error)}

    return _request(folder, "judge", prompt, budget, evaluate)


def _evaluate(output, task, arm, number, folder, local, budget, stage, receipt, before, after):
    result = receipt["result"]
    status = "blocked" if result["status"] == "BLOCKED" else "failed"
    row = dict(task=task["id"], arm=arm, number=number, status=status,
               reason=result.get("reason", ""), usage=receipt["usage"], phases=receipt["phases"],
               design=None, grade=None)
    if after and (before != after or status != "blocked"):
        changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
        artifacts.write_json(folder / "changes.json", {name: {
            "before": before.get(name, b"").decode("utf-8", "replace"),
            "after": after.get(name, b"").decode("utf-8", "replace"),
        } for name in changed if name != "timmy_regressions.json"})
        grade = records.once(folder / "grade.json", [task, number, records.snapshot(output, after)],
                             lambda: _external_grade(output, task, number, after))
        lost = _protected_tests(before, after, task["language"])
        if lost:
            details = {**grade["details"], "lost_tests": lost, "own_tests_passed": grade["own"]}
            grade = {**grade, "own": False, "details": details}
        row["grade"] = grade
        if row["status"] != "blocked":
            if grade["passed"] and grade["own"]:
                row["status"] = "passed"
            elif not grade["passed"]:
                row["reason"] = ("Ошибка сборки внешних проверок" if grade["details"].get("build_failures")
                                 else "Провалена внешняя приёмка")
            elif lost:
                row["reason"] = "Нарушено требование сохранить тесты и тестовые данные"
            else:
                row["reason"] = "Провалены собственные тесты или изменены прежние тесты"
        design = _judge(folder, local, budget, stage["prompt"], before, after)
        row["design"] = design["design"]
        row["usage"]["judge"] = design["usage"]
    row["artifacts"] = _artifacts(output, folder)
    return row


def _folder(output, task, arm, number):
    return output / "runs" / task["id"] / arm / str(number)


def _request(folder, name, inputs, budget, submit, *, prepare=None):
    """Keep distinct receipts for quota refusals. Only an explicit rejection may be repeated."""
    attempt = 0
    while True:
        path = folder / (f"{name}.json" if not attempt else f"{name}-{attempt}.json")
        if path.exists():
            value = records.retrieve(path, inputs)
        else:
            if path.with_suffix(".intent").exists():
                if budget.current_window:
                    budget.rejected()
                raise records.Interrupted(f"Нет подтверждённого ответа для {path}")
            budget.require_active()
            if prepare is not None:
                budget.wait()
                prepare()
            def reserve():
                budget.wait(reserve=lambda: records.reserve(path, inputs))

            try:
                value = records.accept(path, inputs, submit(reserve))
            except Exception:
                if budget.current_window and path.with_suffix(".intent").exists():
                    budget.rejected()
                raise
            if value.get("quota") in {"rejected", "interrupted"}:
                budget.rejected()
        if value.get("quota") != "rejected":
            return value
        attempt += 1


def run_chain(output, plan, task, arm, local, budget):
    """Keep the original order and project for a chain. All external tests run on copies."""
    participant = plan["arms"][arm]
    identity = [artifacts.digest(plan), task["id"], arm]
    previous = None
    with tempfile.TemporaryDirectory(prefix="timmy-author-") as workspace, ExitStack() as stack:
        root = Path(workspace).resolve()
        project = root / "project"
        session = None
        for number in range(1, task["stages"] + 1):
            folder = _folder(output, task, arm, number)
            if previous and previous["status"] in {"blocked", "skipped"}:
                row = dict(task=task["id"], arm=arm, number=number, status="skipped",
                           reason="Предыдущий этап не сдан", usage={}, phases=[], artifacts={})
                previous = records.once(folder / "result.json", identity + [number], lambda: row)
                continue
            stage = stage_input(task, number, project)
            before = catalog_checks.files(project)
            inputs = {"plan": identity, "stage": number, "request": stage,
                      "baseline": records.snapshot(output, before), "profile": participant["sha256"]}
            if records.once(folder / "input.json", identity + [number], lambda: inputs) != inputs:
                raise ValueError("Входы этапа изменились")
            def prepare():
                nonlocal session
                if session is None:
                    subprocess.run(["git", "init", "-q", project], check=True, timeout=15)
                    home = Path(tempfile.mkdtemp(prefix="session-", dir=root)) / "home"
                    session = stack.enter_context(author.conversation(
                        local, output / "profiles" / arm, home, project, arm, participant, stage["profile"]))

            def submit(reserve):
                nonlocal session
                submitted = _candidate(output, project, session, stage, reserve)
                refusal = submitted["receipt"].get("quota")
                if refusal == "rejected" and submitted["snapshot"] == inputs["baseline"]:
                    session = None
                    submitted["quota"] = refusal
                elif refusal:
                    submitted["quota"] = "interrupted"
                return submitted

            candidate = _request(folder, "author", inputs, budget, submit, prepare=prepare)
            after = records.load_snapshot(output, candidate["snapshot"])
            if session is None:
                project = root / f"restored-{number}"
                _restore(project, after)
            result = candidate["receipt"]["result"]
            if result["status"] == "PAUSED":
                # The saved receipt is terminal for this unattended worker, not a verdict.
                raise records.Interrupted(f"Этап {number} ожидает ответа пользователя. {result['question']!r}")
            if candidate.get("quota") == "interrupted":
                raise records.Interrupted(f"Квота исчерпана во время вызова {task['id']} / {arm} / {number}")
            previous = records.once(
                folder / "result.json", identity + [number],
                lambda: _evaluate(output, task, arm, number, folder, local, budget, stage,
                                  candidate["receipt"], before, after))
            print(f"{task['id']} · {arm} · {number}/{task['stages']} · {previous['status']}", flush=True)


def rows(output, plan):
    """Rebuild the report from immutable, position-bound records."""
    digest = artifacts.digest(plan)
    for task in plan["tasks"]:
        for arm in plan["arms"]:
            for number in range(1, task["stages"] + 1):
                result = _folder(output, task, arm, number) / "result.json"
                if result.exists():
                    yield records.retrieve(result, [digest, task["id"], arm, number])
