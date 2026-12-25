"""Render a partial or final report from saved benchmark receipts."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path


SEVERITY = {"critical": 0, "major": 1, "minor": 2, "hypothesis": 3}
GROUP_NAMES = {
    "ex-go": "Exercism Go",
    "ex-python": "Exercism Python",
    "fx": "Uber Fx",
    "slop": "SlopCodeBench",
}
SCOPES = {
    None: frozenset(GROUP_NAMES),
    "host": frozenset(("ex-go", "ex-python", "fx")),
    **{group: frozenset((group,)) for group in GROUP_NAMES},
}
USAGE_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class Stage:
    task: dict
    number: int
    folder: Path | None
    grade: dict | None
    result: dict | None

    @property
    def label(self):
        return f"{self.task['id']} / {self.number}"

    @property
    def blocked(self):
        return bool(self.task.get("blocked"))

    def link(self, filename="result.json"):
        if self.result and self.result.get("normalization") and filename in {"grade.json", "result.json"}:
            filename = "normalized_" + filename
        return f"[{self.label}](<{self.folder / filename}>)"


def stages_for(root, task):
    for number in range(1, task["stages"] + 1):
        if root is None:
            yield Stage(task, number, None, None, None)
            continue
        folder = root / "tasks" / task["id"] / str(number)
        normalized = read(folder / "normalized_result.json")
        if normalized and (folder / "normalization_audit.json").is_file():
            yield Stage(task, number, folder, read(folder / "normalized_grade.json"), normalized)
        else:
            result = read(folder / "result.json")
            grade = read(folder / "grade.json")
            if grade and grade.get("log", "").startswith("Submission attempted to add or change unexpected files: "):
                grade = {**grade, "status": "invalid_submission"}
            yield Stage(task, number, folder, grade, result)


def coverage(tasks, groups):
    yield (
        "| Набор | Задачи | Этапы | Со слепым вердиктом | Все проверки "
        "прошли | Есть непройденные | Только прошедшие и пропущенные | Некорректная сдача | Без результата | Заблокировано |"
    )
    yield "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
    for group, stages in groups.items():
        name = GROUP_NAMES.get(group, group)
        task_count = sum(task["group"] == group for task in tasks)
        complete = sum(stage.result is not None for stage in stages)
        blocked = sum(stage.blocked and stage.result is None for stage in stages)
        missing = len(stages) - complete - blocked
        grades = [stage.grade for stage in stages if stage.grade]
        tested = [grade for grade in grades if grade["status"] == "tested"]
        passed = sum(grade["passed"] == grade["total"] and not grade.get("skipped") for grade in tested)
        partial = sum(grade["passed"] == grade["total"] and bool(grade.get("skipped")) for grade in tested)
        invalid = sum(grade["status"] == "invalid_submission" for grade in grades)
        yield (
            f"| {name} | {task_count} | {len(stages)} | {complete} | {passed} | "
            f"{len(tested) - passed - partial} | {partial} | {invalid} | {missing} | {blocked} |"
        )


def model_receipts(stages):
    for stage in stages:
        if stage.folder is None:
            continue
        for action in ("writer", "writer_detail", "writer_delta", "writer_delta_retry"):
            for suffix in (".json", ".tool-retry"):
                yield stage.folder / (action + suffix)
        submission = read(stage.folder / "candidate.json") or {}
        study = stage.folder.parents[3].resolve()
        for source in submission.get("author_receipts", []):
            path = Path(source).resolve()
            if path.is_relative_to(study) and not (stage.folder / path.name).exists():
                yield path
        blind = stage.folder.parents[2] / "blind"
        for name in ("anonymous.json", "normalized_anonymous.json"):
            anonymous = read(stage.folder / name)
            if anonymous is not None:
                for variant in (anonymous["id"], f"{anonymous['id']}-second"):
                    for suffix in (".json", ".tool-retry"):
                        yield blind / (variant + suffix)


def usage(stages):
    calls = 0
    tokens = Counter()
    for path in dict.fromkeys(model_receipts(stages)):
        receipt = read(path)
        fields = receipt.get("usage") if receipt else None
        if fields is None:
            continue
        calls += 1
        for key in USAGE_FIELDS:
            tokens[key] += fields.get(key, 0)
    return calls, tokens


def short(value):
    return " ".join(str(value).split())


def findings(stages):
    by_category = defaultdict(list)
    for stage in stages:
        if stage.result is None or (stage.grade or {}).get("status") == "invalid_submission":
            continue
        for finding in stage.result["initial"]["findings"]:
            category = short(finding["category"]).casefold() or "без категории"
            by_category[category].append((stage, finding))
    return sorted(
        by_category.items(),
        key=lambda item: (
            min(SEVERITY[pair[1]["severity"]] for pair in item[1]),
            -len(item[1]),
            item[0],
        ),
    )


def themes(stages):
    categories = findings(stages)
    severity = Counter(
        issue["severity"] for _, examples in categories for _, issue in examples
    )
    yield "## Наблюдения слепого судьи"
    yield ""
    issue_stages = sum(
        stage.result is not None and (stage.grade or {}).get("status") != "invalid_submission"
        and bool(stage.result["initial"]["findings"])
        for stage in stages
    )
    yield (
        f"Замечания на {issue_stages} этапах. "
        f"Критичные — {severity['critical']}, существенные — {severity['major']}, "
        f"небольшие — {severity['minor']}, гипотезы — {severity['hypothesis']}."
    )
    second_reviews = sum(
        stage.result is not None and stage.result.get("second") is not None
        for stage in stages
    )
    yield f"Повторных слепых оценок — {second_reviews}. Счётчики относятся к первой оценке."
    yield ""
    if not categories:
        return
    yield "Категории взяты из вердиктов. Они могут описывать одну проблему разными словами."
    yield ""
    for category, examples in categories[:12]:
        yield f"### {category.capitalize()} · {len(examples)} замечаний"
        yield ""
        for stage, issue in sorted(
            examples, key=lambda pair: (SEVERITY[pair[1]["severity"]], pair[0].label)
        )[:3]:
            qualifier = "**Гипотеза.** " if issue["severity"] == "hypothesis" else ""
            yield (
                f"- {stage.link()} · {short(issue['location'])}. {qualifier}"
                f"{short(issue['scenario'])} → {short(issue['consequence'])} "
                f"Предложенная правка решения — {short(issue['minimal_change'])}"
            )
        yield ""
    if len(categories) > 12:
        yield f"Других категорий — {len(categories) - 12}. Вердикты сохранены для всех этапов."
        yield ""


def failed_checks(groups):
    examples = []
    for stages in groups.values():
        failures = [
            stage for stage in stages
            if stage.grade and stage.grade["status"] == "tested"
            and (stage.grade["passed"] < stage.grade["total"] or stage.grade.get("skipped"))
        ]
        examples.extend(
            sorted(failures, key=lambda stage: stage.grade["passed"] / stage.grade["total"])[:3]
        )
    if not examples:
        return
    yield "## Примеры непройденных и пропущенных проверок"
    yield ""
    for stage in examples:
        grade = stage.grade
        outcome = f"{grade['passed']}/{grade['total']}"
        if grade.get("skipped"):
            outcome += f", пропущено раннером — {grade['skipped']}"
        log = grade.get("log", "")
        summary = next(
            (line for line in log.splitlines() if line.startswith("Official failures:")), ""
        )
        suffix = f". {short(summary)[:240]}" if summary else ""
        yield f"- {stage.link('grade.json')} · {outcome}{suffix}"
    yield ""


def diagnostic_signals(groups):
    host = [stage for group, items in groups.items() if group != "slop" for stage in items]
    green_candidate = [
        stage for stage in host if stage.grade and stage.grade.get("status") == "tested"
        and stage.grade.get("selftest") is True
    ]
    missed = sum(stage.grade["passed"] < stage.grade["total"] for stage in green_candidate)
    if green_candidate:
        yield (f"У {missed} из {len(green_candidate)} этапов с зелёными тестами автора "
               "не прошла хотя бы одна штатная проверка.")
    chains = defaultdict(list)
    for stage in groups.get("slop", []):
        chains[stage.task["id"]].append(stage)

    def fully_green(stage):
        grade = stage.grade or {}
        return (grade.get("status") == "tested" and grade["passed"] == grade["total"]
                and not grade.get("skipped"))

    green_start = [stages for stages in chains.values() if fully_green(stages[0])
                   and all(stage.result for stage in stages)]
    lost = sum(not all(map(fully_green, stages)) for stages in green_start)
    if green_start:
        yield (f"У {lost} из {len(green_start)} полностью оценённых цепочек с зелёной "
               "первой точкой хотя бы одна следующая точка не прошла все проверки.")


def positives(groups):
    yield "## Решения, которые стоит сохранить"
    yield ""
    shown = 0
    for stages in groups.values():
        for stage in stages:
            grade = stage.grade or {}
            if not stage.result or grade.get("status") != "tested":
                continue
            if grade["passed"] != grade["total"] or grade.get("skipped"):
                continue
            strength = short(stage.result["initial"]["strength"])
            if strength:
                yield f"- {stage.link()} · {strength}"
                shown += 1
                break
    if not shown:
        yield "Пока нет решений с пройденными проверками и слепым вердиктом."
    yield ""


def interruptions(roots, stages):
    blocked = [stage for stage in stages if stage.blocked and stage.result is None]
    incident_paths = sorted(path for root in roots for path in root.glob("failure-*.json"))
    unresolved = [
        stage for stage in stages
        if stage.folder is not None and stage.grade is None
        and any(stage.folder.glob("grade_error_*.json"))
    ]
    if not blocked and not incident_paths and not unresolved:
        return
    yield "## Пропуски и технические сбои"
    yield ""
    reasons = Counter(short(stage.task["blocked"]) for stage in blocked)
    for reason, count in reasons.most_common():
        yield f"- {count} этапов · {reason}"
    if unresolved:
        yield f"- {len(unresolved)} этапов с ошибкой раннера и без результата проверки."
        for stage in unresolved[:5]:
            error = sorted(stage.folder.glob("grade_error_*.json"))[-1]
            yield f"  - {stage.link(error.name)} · {short(read(error)['error'])[:240]}"
    if incident_paths:
        yield f"- Записей о технических инцидентах в каталогах оценивания — {len(incident_paths)}. Сюда входят устранимые при повторе."
        for path in incident_paths[-5:]:
            receipt = read(path)
            if receipt:
                yield f"  - [{path.stem}](<{path}>) · {short(receipt['error'])}"
    yield ""


def load_runs(roots, overrides=()):
    common = None
    roots_by_task = {}
    for root in roots:
        manifest_path = root / "manifest.json"
        manifest = read(manifest_path)
        if manifest is None:
            raise FileNotFoundError(f"Манифест ещё не создан: {manifest_path}")
        comparable = {key: manifest[key] for key in ("skill_sha", "model", "effort", "tasks")}
        if not manifest.get("client"):
            raise ValueError(f"В манифесте не указан клиент: {manifest_path}")
        comparable["client"] = manifest["client"]
        comparable["endpoint"] = manifest.get("provenance", {}).get("endpoint")
        if common is not None and comparable != common:
            raise ValueError(f"Разные параметры запуска в манифестах: {manifest_path}")
        common = comparable
        scope = manifest.get("scope")
        selected = SCOPES.get(scope)
        if selected is None:
            raise ValueError(f"Неизвестная область прогона {scope!r}: {manifest_path}")
        if scope is None:
            selected = {task["group"] for task in comparable["tasks"]}
        ids = {task["id"] for task in comparable["tasks"] if task["group"] in selected}
        if "selected_ids" in manifest:
            subset = set(manifest["selected_ids"])
            if not subset <= ids:
                raise ValueError(f"Манифест выбрал задачи вне своего набора: {manifest_path}")
            ids = subset
        overlap = ids & roots_by_task.keys()
        if root in overrides:
            if overlap != ids or not manifest.get("evaluation_correction"):
                raise ValueError(f"Перепроверка должна явно исправлять уже учтённые задачи: {manifest_path}")
        elif overlap:
            raise ValueError(f"Задачи указаны несколько раз: {', '.join(sorted(overlap))}")
        roots_by_task.update(dict.fromkeys(ids, root))
    return common, roots_by_task


def render(root, *other_roots, overrides=()):
    corrected = {path.resolve() for path in overrides}
    roots = list(dict.fromkeys(path.resolve() for path in (root, *other_roots, *overrides)))
    manifest, roots_by_task = load_runs(roots, corrected)
    tasks = manifest["tasks"]
    groups = defaultdict(list)
    for task in tasks:
        group = task["group"]
        groups[group].extend(stages_for(roots_by_task.get(task["id"]), task))
    stages = [stage for group in groups.values() for stage in group]
    complete = sum(stage.result is not None for stage in stages)
    calls, tokens = usage(stages)

    yield "# Диагностический прогон Timmy Code Style"
    yield ""
    yield f"Скилл — `{manifest['skill_sha']}`. Модель — `{manifest['model']}` / `{manifest['effort']}`."
    yield f"Этапов со слепым вердиктом — **{complete} из {len(stages)}**. Задач в манифесте — **{len(tasks)}**."
    for basedir in roots:
        counts = Counter(
            GROUP_NAMES.get(task["group"], task["group"]) for task in tasks
            if roots_by_task.get(task["id"]) == basedir
        )
        names = ", ".join(f"{name} ({count})" for name, count in sorted(counts.items()))
        if names:
            suffix = " · перепроверка после исправления раннера" if basedir in corrected else ""
            yield f"- [{names}](<{basedir / 'manifest.json'}>){suffix}"
    absent = [f"{GROUP_NAMES.get(group, group)} ({sum(stage.folder is None for stage in items)})"
              for group, items in groups.items() if any(stage.folder is None for stage in items)]
    if absent:
        yield f"- Каталог результатов не передан для {', '.join(absent)}."
    yield ""
    yield from coverage(tasks, groups)
    yield ""
    normalized = sum(bool(stage.result and stage.result.get("normalization")) for stage in stages)
    if normalized:
        certified = [
            stage for stage in stages if stage.result and stage.result.get("normalization")
            and (stage.folder / "normalization_audit.json").is_file()
        ]
        proof = f" Подтверждено повторным запуском — {len(certified)}."
        if certified:
            proof += f" Например, {certified[0].link('normalization_audit.json')}."
        yield f"Go-модуль стандартизован при повторной оценке {normalized} сдач." + proof
    yield "Результат тестов появляется раньше вердикта. Столбцы тестов учитывают и такие этапы."
    yield (
        f"Вызовов модели по вошедшим в отчёт квитанциям — {calls}. Входных токенов — {tokens['input_tokens']:,}, "
        f"из них кэшированных — {tokens['cached_input_tokens']:,}. "
        f"Выходных — {tokens['output_tokens']:,}, из них рассуждений — {tokens['reasoning_output_tokens']:,}."
    )
    yield "Сюда не входят вытесненные при перепроверке квитанции, незавершённые авторские пачки и оборванные вызовы без квитанции."
    yield ""
    for stage in stages:
        if stage.folder is None:
            continue
        if (read(stage.folder / "candidate.json") or {}).get("transport"):
            receipt = stage.link("result.json" if stage.result else "candidate.json")
            yield f"- {receipt} · После таймаутов автор вернул только изменения к предыдущему снимку."
    yield from diagnostic_signals(groups)
    yield ""
    yield from failed_checks(groups)
    yield from themes(stages)
    yield from positives(groups)
    yield from interruptions(roots, stages)
    yield (
        "Прогон показывает, что происходило со скиллом. Для вывода о причине "
        "ошибки нужна проверка на том же кейсе без скилла или с изменённой инструкцией."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="*", type=Path)
    parser.add_argument("--override", action="append", type=Path, default=[])
    args = parser.parse_args()
    print("\n".join(render(*(args.runs or [Path(__file__).parent / "run"]), overrides=args.override)))


if __name__ == "__main__":
    main()
