"""Render the computed scores and link the private evidence of each stage."""

import html
from pathlib import Path
import re
from urllib.parse import quote


_STATUS = {
    "passed": "Зачёт", "failed": "Ошибка", "blocked": "Сбой собственного стенда",
    "skipped": "Этап пропущен", "pending": "Ожидается",
}
_ROLE = {
    "author": "Автор", "tester": "Тестировщик", "reviewer": "Ревьюер", "architect": "Архитектор",
    "judge": "Судья", "other": "Прочие", "total": "Всего",
}


def render(output, tasks, chains, summary, pending):
    profiles = summary["arms"]
    lines = ["# Полный бенчмарк" if summary["complete"] else "# Промежуточный отчёт", "",
             "У каждого участника один проход по всем задачам. Зачёт требует успешной сдачи "
             "каждого этапа, включая внешние и собственные проверки. При равном числе зачётов "
             "место определяет слепая оценка дизайна по вызову и следующей правке. Сначала "
             "усредняем оценки этапов, затем оценки полностью сданных задач.", "",
             "[Расчёт и данные по задачам](summary.json)", ""]
    placements = {}
    if summary["complete"]:
        for group in summary["ranking"]:
            place = len(placements) + 1
            for arm in group:
                placements[arm] = place
    else:
        counts = {"row": 0, "design": 0, "diagnostic": 0}
        for item in summary["missing"]:
            counts[item.get("field", "diagnostic")] += 1
        lines += ["Рейтинг появится после завершения всех проверок. "
                  f"Ожидаются результаты этапов ({counts['row']}), оценки дизайна ({counts['design']}) "
                  f"и вспомогательные проверки ({counts['diagnostic']}).", ""]

    lines += ["## Участники", "",
              "| Место | Профиль | Зачёт задач | Доля | Дизайн из 4 | Зачёт этапов | Ошибки | Сбои стенда | Пропуски |",
              "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for arm in placements or profiles:
        score = profiles[arm]
        counts = score["by_status"]
        lines.append(f"| {placements.get(arm, '—')} | {_text(score['name'])} | {_fraction(score)} | "
                     f"{score['fraction']:.2%} | {_design(score)} | {counts.get('passed', 0)}/{score['stages']} | "
                     f"{counts.get('failed', 0)} | {counts.get('blocked', 0)} | {counts.get('skipped', 0)} |")
    for title, field in (("По наборам", "suites"), ("По семействам", "families")):
        lines += ["", f"## {title}", "", "| Группа | Профиль | Зачёт задач | Дизайн из 4 |", "| --- | --- | ---: | ---: |"]
        for group, entries in summary[field].items():
            for arm, score in entries.items():
                lines.append(f"| {_text(group)} | {_text(profiles[arm]['name'])} | {_fraction(score)} | {_design(score)} |")

    if summary["comparisons"]:
        lines.extend(_comparison(output, summary["comparisons"], profiles, chains))
    lines.extend(_observations(profiles))
    lines.extend(_details(output, tasks, chains, profiles, pending))
    lines += ["", "## Вспомогательные регрессии", "", "Учитываются отдельно от зачёта задач.", ""]
    for name, result in summary["diagnostics"].items():
        status = _STATUS.get(result["status"], result["status"])
        lines.append(f"- **{_text(name)}** · {_text(status)}. {_text(result['summary'])} "
                     f"{_links(output, result['artifacts'])}".rstrip())
    return "\n".join(lines) + "\n"


def _fraction(score):
    return f"{score['passed']}/{score['tasks']}"


def _design(score):
    return "—" if score["design"] is None else f"{score['design']:.3f}"


def _comparison(output, comparisons, profiles, chains):
    lines = ["", "## Сравнение с Timmy", "",
             "Победа означает полный зачёт при незачёте соперника. При двух зачётах отдельно "
             "показано число задач, где у соперника выше оценка дизайна.", "",
             "| Соперник | Победы | Поражения | Равные исходы | Ожидаются | Выше дизайн |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    examples = []
    recommendations = []
    for arm, result in comparisons.items():
        name = _text(profiles[arm]["name"])
        lines.append(f"| {name} | {result['wins']} | {result['losses']} | {result['ties']} | "
                     f"{result['unknown']} | {len(result['design_wins'])} |")
        for task in result["winning_tasks"]:
            failed = next(row for row in chains[task]["timmy"] if row["status"] != "passed")
            winner = chains[task][arm][failed["number"] - 1]
            example = (f"- **{name} · {_text(task)}**. Все этапы сданы. Timmy · этап "
                       f"{failed['number']} · {_failure(failed)}.")
            if review := winner.get("design"):
                example += (f" Оценка дизайна соперника за этот этап — {review['score']} из 4. "
                            f"{_text(review['reason'])} · {_text(review['evidence'])}")
            if recommendation := (failed.get("design") or {}).get("suggestion"):
                example += f" Для Timmy · {_text(recommendation)}."
            ours = _links(output, failed.get("artifacts", {}))
            theirs = _links(output, winner.get("artifacts", {}))
            examples.append(f"{example} Timmy · {ours or '—'} · {name} · {theirs or '—'}")
        for task in result["design_wins"]:
            ours, theirs = chains[task]["timmy"], chains[task][arm]
            old, new = max(zip(ours, theirs), key=lambda pair: pair[1]["design"]["score"] - pair[0]["design"]["score"])
            before, after = old["design"], new["design"]
            recommendation = before.get("suggestion", "")
            if recommendation and not recommendations:
                recommendations.append(f"{_text(task)} · этап {new['number']} · {_text(recommendation)}")
            examples.append(f"- **{name} · {_text(task)}**. На этапе {new['number']} слепая оценка "
                            f"{after['score']} против {before['score']} у Timmy. "
                            f"Timmy · {_text(before['reason'])} · {_text(before['evidence'])} "
                            f"{_text(recommendation)} "
                            f"{_links(output, old.get('artifacts', {}))} "
                            f"{name} · {_text(after['reason'])} · {_text(after['evidence'])} "
                            f"{_links(output, new.get('artifacts', {}))}".rstrip())
    if examples:
        lines += ["", "### Где соперники опередили Timmy", "", *examples]

    for task, participants in chains.items():
        for row in participants["timmy"]:
            grade = row.get("grade")
            details = grade["details"] if grade else {}
            lost = details.get("lost_tests")
            advice = []
            if lost:
                advice.append(f"Восстановите изменённые или удалённые файлы тестов и данных на {_text(task)} "
                              f"для этапа {row['number']}.")
            if row["status"] == "blocked":
                advice.append(f"Проверьте запуск собственного стенда на {_text(task)}. {_text(row['reason'])}")
            elif grade and grade["passed"] and not grade["own"] and not lost:
                advice.append(f"Сверьте ожидания авторских тестов на {_text(task)} с внешней приёмкой. "
                              "Внешние проверки прошли, собственные завершились ошибкой.")
            elif details.get("build_failures"):
                advice.append(f"Проверьте сборку внешнего клиента на {_text(task)} для этапа {row['number']}.")
            elif grade and not grade["passed"] and "invalid_candidate" not in details:
                failed = [name for name, passed in grade["cases"].items() if not passed]
                if failed:
                    advice.append(f"Повторите проверку {_text(failed[0])} на {_text(task)} "
                                  f"после правки этапа {row['number']}. Здесь она завершилась ошибкой.")
            if advice:
                recommendations.append(" ".join(advice))
    if recommendations:
        lines += ["", "### Что перепроверить у Timmy", "", *(f"- {line}" for line in recommendations[:3])]
    return lines


def _failure(row):
    grade = row.get("grade")
    details = grade["details"] if grade else {}
    rejected = "invalid_candidate" in details
    status = row["status"]
    detail = f"{_STATUS[status]} · {_text(row['reason'])}"
    if rejected:
        rejection = f"Сдача отклонена · {_text(details['invalid_candidate'])}"
        detail = f"{detail} · {rejection}" if status == "blocked" else rejection
    elif grade and not details.get("build_failures"):
        failures = [name for name, passed in grade["cases"].items() if not passed]
        if failures:
            detail += " · " + ", ".join(map(_text, failures))
    if packages := details.get("failed_packages"):
        detail += " · ошибка пакета " + ", ".join(map(_text, packages))
    if lost := details.get("lost_tests"):
        detail += " · изменены или удалены файлы · " + ", ".join(map(_text, lost))
    elif skipped := details.get("own_skipped"):
        detail += " · пропущены собственные тесты · " + ", ".join(map(_text, skipped))
    elif grade and not grade["own"] and not rejected:
        detail += " · собственные тесты упали"
    return detail


def _observations(profiles):
    lines = ["", "## Затраты по ролям", "", "Показаны суммы известных значений. "
             "Знак +? указывает на недостающие измерения. Время суммируется по вызовам.", "",
             "| Профиль | Роль | Вызовы | Токены входа | Токены выхода | Секунды |",
             "| --- | --- | ---: | ---: | ---: | ---: |"]
    for profile in profiles.values():
        for role, usage in profile["usage"].items():
            cells = []
            for field, unknown in usage["unknown"].items():
                value = usage[field]
                shown = f"{value:.2f}" if field == "seconds" and value is not None else str(value)
                cells.append("—" if value is None else shown + (" +?" if unknown else ""))
            lines.append(f"| {_text(profile['name'])} | {_text(_ROLE.get(role, role))} | " + " | ".join(cells) + " |")
    if any(profile["observations"] for profile in profiles.values()):
        lines += ["", "## Проверки на снимках", "",
                  "Доля учитывает только проверки, записанные на этих снимках. Каждый сигнал "
                  "учитывается один раз на снимок.", "",
                  "| Профиль | Снимок | Источник | Снимки | Прошли / всего | Сигналы |",
                  "| --- | --- | --- | ---: | ---: | --- |"]
        for profile in profiles.values():
            for entry in profile["observations"]:
                signals = ", ".join(f"{_text(s)} × {n}" for s, n in sorted(entry["signals"].items()))
                source = entry["source"] or "—"
                lines.append(f"| {_text(profile['name'])} | {_text(entry['name'])} | {_text(source)} | "
                             f"{entry['samples']} | {entry['passed']}/{entry['checks']} | {signals or '—'} |")
    lines += ["", "## Изменения между снимками", "",
              "Учитываем изменения по совпадающим идентификаторам проверок за весь интервал. "
              "Между этапами сравниваем итоговые сдачи.", "",
              "| Профиль | От | До | Пар | Сохранено | Исправлено | Потеряно | Добавлено | Убрано |",
              "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for profile in profiles.values():
        for delta in profile["transitions"]:
            lines.append(f"| {_text(profile['name'])} | {_text(delta['before'])} | {_text(delta['after'])} | "
                         f"{delta['samples']} | {delta['retained']} | {delta['gained']} | {delta['lost']} | "
                         f"{delta['added']} | {delta['removed']} |")
    return lines


def _stage_observations(row):
    if row["status"] == "skipped":
        return ["не запускалось"] * 6
    observed = row.get("observations", {})
    response = {"PASS": "Получен", "SUBMITTED": "Получен", "BLOCKED": "Заблокирован",
                "PAUSED": "Вопрос", "rejected": "Отклонён", "uncertain": "Исход неопределён"}
    deadline = {True: "Истёк", False: "Соблюдён"}
    verdict = {"PASS": "Пройден", "FAIL": "Ошибка", "BLOCKED": "Заблокирован", "CHANGES": "Нужны правки"}
    return [response.get(observed.get("response"), "неизвестно"),
            *(verdict.get(observed.get(field), "неизвестно") for field in ("check", "review", "final", "stop")),
            deadline.get(observed.get("deadline"), "неизвестно")]


def _details(output, tasks, chains, profiles, pending):
    lines = ["", "## Результаты по этапам"]
    for task in tasks:
        lines += ["", f"### {_text(task['id'])} · {_text(task['suite'])} · {_text(task['language'])}", "",
                  "| Профиль | Этап | Результат | Внешние | Свои | Ответ | Check | Ревью | "
                  "Финальное ревью | Подтверждение сдачи | Дедлайн | Дизайн | Материалы |",
                  "| --- | ---: | --- | ---: | --- | --- | --- | --- | --- | --- | --- | ---: | --- |"]
        for arm, chain in chains[task["id"]].items():
            for row in chain:
                if row["status"] == "pending":
                    row = {**row, **pending[task["id"], arm, row["number"]]}
                grade, design = row.get("grade"), row.get("design")
                details = grade["details"] if grade else {}
                rejected = "invalid_candidate" in details
                cases = grade["cases"] if grade and not rejected else {}
                unknown = "не запускалось" if row["status"] == "skipped" else "неизвестно"
                external = f"{sum(cases.values())}/{len(cases)}" if cases else unknown
                if details.get("build_failures"):
                    external = "Ошибка сборки"
                own = ("Да" if grade["own"] else "Ошибка") if grade else unknown
                if rejected:
                    own = "Не зачтены"
                elif details.get("lost_tests"):
                    own = "Пройдены (без зачёта)" if details.get("own_tests_passed") else "Не зачтены"
                judge_status = {"uncertain": "Исход судьи неопределён", "received": "Ответ судьи получен",
                                "rejected": "Запрос судьи отклонён"}
                score = design["score"] if design else judge_status.get(row.get("judge"), "—")
                status = _STATUS[row["status"]] if row["status"] in ("passed", "pending") else _failure(row)
                links = _links(output, row.get("artifacts", {})) or "—"
                observed = " | ".join(map(_text, _stage_observations(row)))
                lines.append(f"| {_text(profiles[arm]['name'])} | {row['number']} | {status} | "
                             f"{external} | {own} | {observed} | {score} | {links} |")
    return lines


def _text(value):
    # Model feedback is plain text, even when it contains Markdown or HTML.
    plain = html.escape(" ".join(str(value).split()), quote=False).replace("://", "&#58;//")
    return re.sub(r"([\\`*_\[\]|~])", r"\\\1", plain)


def _links(output, artifacts):
    links = []
    for label, name in artifacts.items():
        path = Path(name)
        if (not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name
                or not (output / path).resolve().is_relative_to(output.resolve()) or not (output / path).exists()):
            raise ValueError(f"Invalid local artifact: {name}")
        links.append(f"[{_text(label)}](./{quote(name)})")
    return " · ".join(links)
