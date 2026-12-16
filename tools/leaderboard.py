"""Render the published try01 measurements into the offline guide."""

from datetime import date
from html import escape
from math import isfinite
from statistics import mean
from urllib.parse import urlsplit


REPORT = "https://github.com/timmyb32r/timmyb32r-coding-skill/blob/main/benchmark/try01"
GENERAL = {"timmy", "vanilla", "clean", "api", "matt", "ciembor"}
CRITERIA = {
    "correctness": ("Correctness", "Корректность"),
    "evolution": ("Maintenance", "Доработка"),
    "architecture": ("Architecture", "Архитектура"),
    "readability": ("Readability", "Читаемость"),
    "reliability": ("Reliability", "Надёжность"),
    "tests": ("Tests", "Тесты"),
}


def label(en, ru):
    return f'<span lang="en">{escape(en)}</span><span lang="ru">{escape(ru)}</span>'


def nonempty(text):
    return isinstance(text, str) and bool(text.strip())


def pass_rate(run, passed, checks):
    count, total = run[passed], run[checks]
    if (
        type(count) is not int
        or type(total) is not int
        or not 0 <= count <= total
        or not total
    ):
        raise ValueError(f"Проверь счётчики {passed} и {checks}")
    return 100 * count / total


def check_run(task, run, weights):
    if task == "C" and type(run.get("startup_and_lifecycle_failed")) is not bool:
        raise ValueError("Укажи результат проверки запуска и жизненного цикла")
    if any(type(run[key]) is not bool for key in ("compiled", "selftest")):
        raise ValueError(f"{task} — проверь результаты сборки и тестов")
    if type(run["tokens"]) is not int or run["tokens"] < 0:
        raise ValueError(f"{task} — проверь число токенов")
    seconds = run["seconds"]
    if type(seconds) not in (int, float) or not isfinite(seconds) or seconds < 0:
        raise ValueError(f"{task} — проверь время")
    if not all(nonempty(run["note"][lang]) for lang in ("en", "ru")):
        raise ValueError(f"{task} — добавь пояснение на обоих языках")

    check_scores(task, run, weights)


def check_scores(task, run, weights):
    if (task == "C") != (run["evolution"] is None):
        raise ValueError(f"{task} — доработка есть только у задач на Python")
    active = {key: share for key, share in weights.items() if run[key] is not None}
    for key in (*CRITERIA, "total"):
        if key == "evolution" and task == "C":
            continue
        score = run[key]
        if type(score) not in (int, float) or not 0 <= score <= 100:
            raise ValueError(f"{task} — проверь оценку {key}")
    total = run["total"]
    correctness = pass_rate(run, "passed", "checks")
    if abs(correctness - run["correctness"]) > 0.051:
        raise ValueError(f"{task} — оценка не совпадает с числом пройденных проверок")
    if task != "C":
        new = pass_rate(run, "new_passed", "new_checks")
        retained = pass_rate(run, "retained", "checks")
        if abs((2 * new + retained) / 3 - run["evolution"]) > 0.051:
            raise ValueError(f"{task} — проверь оценку доработки")

    # Allow one decimal of precision in both the scores and the published total.
    weighted = sum(run[key] * share for key, share in active.items()) / sum(
        active.values()
    )
    if not run["compiled"]:
        weighted = 0
    elif correctness < 50 or (task == "C" and run["startup_and_lifecycle_failed"]):
        weighted = min(weighted, 49)
    if (not run["selftest"] and run["tests"] != 0) or abs(weighted - total) > 0.11:
        raise ValueError(f"{task} — проверь итоговую оценку")


def check_results(data):
    weights = data["weights"]
    if (
        weights.keys() != CRITERIA.keys()
        or any(type(w) is not int or w <= 0 for w in weights.values())
        or sum(weights.values()) != 100
    ):
        raise ValueError("Проверь веса критериев try01")
    tasks = data["tasks"]
    if set(tasks) not in ({"A", "B", "C"}, {"A", "C"}):
        raise ValueError("Проверь состав задач try01")
    if not nonempty(data["model"]) or not all(
        nonempty(title) for title in tasks.values()
    ):
        raise ValueError("Укажи модель и названия задач")
    rows = data["rows"]
    if len(rows) != len(GENERAL) + 1 or {row["id"] for row in rows} != GENERAL | {"fx"}:
        raise ValueError("Проверь состав участников try01")
    for row in rows:
        expected = {"C"} if row["id"] == "fx" else set(tasks)
        if set(row["runs"]) != expected or not nonempty(row["name"]):
            raise ValueError(f"{row['id']} — проверь имя и набор задач")
        if row["url"] is not None:
            url = urlsplit(row["url"])
            if url.scheme != "https" or not url.hostname or url.username is not None:
                raise ValueError(f"{row['id']} — нужна ссылка HTTPS")
        for task, run in row["runs"].items():
            check_run(task, run, weights)


def outcomes(run):
    build = (
        label("Build passed", "Сборка прошла")
        if run["compiled"]
        else label("Build failed", "Ошибка сборки")
    )
    tests = (
        label("Own tests passed", "Свои тесты прошли")
        if run["selftest"]
        else label(
            "Own tests failed or missing", "Свои тесты не прошли или отсутствуют"
        )
    )
    parts = [build, tests]
    if run.get("startup_and_lifecycle_failed"):
        parts.append(
            label(
                "49-point cap · startup and lifecycle failed",
                "Потолок 49 баллов · сбои запуска и жизненного цикла",
            )
        )
    elif run["compiled"] and run["correctness"] < 50:
        parts.append(
            label(
                "49-point cap · fewer than half the checks passed",
                "Потолок 49 баллов · прошло меньше половины проверок",
            )
        )
    if run["evolution"] is not None:
        parts.append(
            f"{label('After handoff', 'После доработки')} · "
            f"{label('new', 'новые')} {run['new_passed']}/{run['new_checks']} · "
            f"{label('original', 'исходные')} {run['retained']}/{run['checks']}"
        )
    return " · ".join(parts)


def render_run(title, run, weights):
    denominator = sum(share for key, share in weights.items() if run[key] is not None)
    metrics = []
    for key, (en, ru) in CRITERIA.items():
        weight = weights[key]
        value = run[key]
        if value is not None:
            metrics.append(
                f"<div><dt>{label(en, ru)} · {weight / denominator:.1%}</dt><dd>{round(value, 1):g}</dd></div>"
            )
    heading = f"<h3>{escape(title)} · {run['total']:.1f}</h3>" if title else ""
    usage = f"<small>{stats([run])}</small>" if title else ""
    return f"""<div class="run">{heading}
<p><b>{label("Blind review", "Слепое ревью")}</b> · {label(**run["note"])}</p>
<div class="outcomes">{outcomes(run)}</div>
<dl>{"".join(metrics)}</dl>
{usage}</div>"""


def stats(runs):
    passed = sum(run["passed"] for run in runs)
    checks = sum(run["checks"] for run in runs)
    tokens = sum(run["tokens"] for run in runs)
    seconds = round(sum(run["seconds"] for run in runs), 1)
    token_count = f"{tokens:,}".replace(",", " ")
    return (
        f"<span>{label('Checks', 'Проверки')} {passed}/{checks}</span>"
        f"<span>{token_count} {label('tokens', 'ток.')}</span>"
        f"<span>{seconds:g} {label('s', 'с')}</span>"
    )


def render_row(rank, score, row, tasks, weights, baseline):
    name = escape(row["name"])
    runs = [row["runs"][task] for task in tasks]
    details = "".join(
        render_run(title if len(tasks) > 1 else "", run, weights)
        for title, run in zip(tasks.values(), runs, strict=True)
    )
    if row["id"] == "vanilla":
        difference = label("Baseline without a skill", "Контроль без скилла")
    else:
        delta = score - baseline
        difference = label(
            f"{delta:+.1f} points vs Vanilla", f"Разница с Vanilla · {delta:+.1f}"
        )
    link = ""
    if row["url"]:
        link = f'<a href="{escape(row["url"])}">{name} ↗</a>'
    return f"""<details class="result" data-skill="{row["id"]}">
<summary>
<span class="place">{rank:02}</span>
<span class="entrant">{name}</span>
<span class="meter" aria-hidden="true"><span style="width:{score}%"></span></span>
<strong>{score:.1f}</strong>
<span class="totals">{stats(runs)}</span>
</summary>
<div class="breakdown"><div class="delta">{difference}</div>{details}{link}</div>
</details>"""


def render_ranking(data, tasks):
    scores = []
    for row in data["rows"]:
        runs = row["runs"]
        if tasks.keys() <= runs.keys():
            score = mean(runs[key]["total"] for key in tasks)
            scores.append((score, row))
    baseline = next(score for score, row in scores if row["id"] == "vanilla")
    results = []
    previous = None
    for index, (score, row) in enumerate(
        sorted(scores, key=lambda entry: -entry[0]), 1
    ):
        if round(score, 1) != previous:
            rank = index
            previous = round(score, 1)
        results.append(render_row(rank, score, row, tasks, data["weights"], baseline))
    return "\n".join(results)


def render_leaderboard(data):
    check_results(data)
    tasks = data["tasks"]
    controls = []
    panels = []
    for key in ("all", *tasks):
        overall = key == "all"
        title = label("Overall", "Общий зачёт") if overall else escape(tasks[key])
        ranking = render_ranking(data, tasks if overall else {key: tasks[key]})
        controls.append(
            f'<button type="button" aria-controls="scores-{key}" '
            f'aria-pressed="{str(overall).lower()}">{title}</button>'
        )
        hidden = "" if overall else " hidden"
        panels.append(f'<div id="scores-{key}"{hidden}>{ranking}</div>')
    summary = label(
        "One submission per task. Small gaps can reflect judge variability. We average scores across tasks. "
        "Vanilla uses no skill. Samber entered only the Fx task.",
        "По одной сдаче на задачу. Небольшой разрыв может объясняться разбросом оценок судьи. В зачёте берём средний балл. "
        "Vanilla работает без скилла. Samber участвовал только в задаче на Fx.",
    )
    method = label(
        "Open a row for the review. Percentages show each criterion’s weight. "
        "A fresh agent without a skill handled the follow-up on Python tasks. "
        "Checks, output tokens (including reasoning) and time cover the first submission only.",
        "Раскрой строку, чтобы увидеть разбор. Проценты показывают вес критерия. "
        "Задачи на Python дорабатывал новый агент без скилла. "
        "Проверки, токены ответа (включая рассуждения) и время относятся к первому решению.",
    )
    return f"""<main id="leaderboard" hidden>
<header>
<div class="kicker">Try 01 · {date.fromisoformat(data["date"])} · {escape(data["model"])}</div>
<h1>{label("Skill leaderboard", "Рейтинг скиллов")}</h1>
<p>{summary}</p>
</header>
<div class="disciplines">{"".join(controls)}</div>
<div class="standings">
<div class="columns">
<span>#</span><span>{label("Skill", "Скилл")}</span><span>{label("Score / 100", "Балл / 100")}</span>
<span>{label("First submission", "Первое решение")}</span>
</div>
{"".join(panels)}
</div>
<footer>
<p>{method}</p>
<a href="{REPORT}/README.md">{label("Methodology", "Методика")} ↗</a>
<a href="{REPORT}/COMPETITIVE_ANALYSIS.md">{label("Full analysis", "Подробный разбор")} ↗</a>
</footer>
</main>"""
