"""Render the published benchmark results into the offline guide."""

from decimal import Decimal, ROUND_HALF_UP
import json
from collections import Counter
from itertools import product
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


TRIALS = REPORT.rsplit("/", 1)[0]
PROFILES = {
    "index": "Timmy Index",
    "short": "Short",
    "api": "97 / API Design",
    "vanilla": "Vanilla",
}
EXERCISES = {
    "react": "React",
    "forth": "Forth",
    "ledger": "Ledger",
    "sgf-parsing": "SGF Parsing",
    "bowling": "Bowling",
    "tree-building": "Tree Building",
    "circular-buffer": "Circular Buffer",
    "tournament": "Tournament",
}


def number(score):
    text = str(Decimal(str(score)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return label(text, text.replace(".", ","))


def latest_scores(path):
    """The published holdout has three complete rounds and no external failures."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    expected = set(product(PROFILES, EXERCISES, ("r1", "r2", "r3")))
    weights = {
        "correctness": 30,
        "architecture": 15,
        "readability": 10,
        "reliability": 10,
        "tests": 10,
    }
    for row in rows:
        key = row["profile"]
        slot = key, row["task"], row["round"]
        if slot not in expected:
            raise ValueError(f"Unexpected or repeated Try 05 attempt: {slot}")
        expected.remove(slot)
        if (
            row["compiled"] is not True
            or row["passed"] != row["cases"]
            or row["cases"] < 1
            or type(row["selftest"]) is not bool
            or float(row["correctness"]) != 100
            or (not row["selftest"] and float(row["tests"]) != 0)
        ):
            raise ValueError("Check published Try 05 outcomes")
        if row["verdict"] not in (
            ("",) if key == "index" else ("timmy", "challenger", "tie", "inconclusive")
        ):
            raise ValueError("Check Try 05 pair")
        for axis in (*weights, "total"):
            if not 0 <= row[axis] <= 100:
                raise ValueError("Invalid Try 05 score")
        total = sum(row[axis] * weight for axis, weight in weights.items()) / sum(
            weights.values()
        )
        if abs(row["total"] - total) > 1e-8:
            raise ValueError("Inconsistent Try 05 total")
    if expected:
        raise ValueError("Incomplete Try 05")
    return {key: [row for row in rows if row["profile"] == key] for key in PROFILES}


def measures(entries):
    return (
        "<dl>"
        + "".join(
            f"<div><dt>{title}</dt><dd>{value}</dd></div>" for title, value in entries
        )
        + "</dl>"
    )


def latest_row(rank, key, total, rows):
    axes = [
        (label(*CRITERIA[k]), number(mean(row[k] for row in rows)))
        for k in ("architecture", "readability", "reliability", "tests")
    ]
    tasks = [
        (title, number(mean(r["total"] for r in rows if r["task"] == task)))
        for task, title in EXERCISES.items()
    ]
    own = sum(r["selftest"] for r in rows)
    votes = Counter(row["verdict"] for row in rows)
    note = label(
        "The default profile includes 16 values and all 233 rule titles.",
        "Основной профиль включает 16 ценностей и заголовки всех 233 правил.",
    )
    if key != "index":
        wins, losses = votes["timmy"], votes["challenger"]
        other = len(rows) - wins - losses
        note = label(
            f"Blind pairs · Index preferred {wins} times, {PROFILES[key]} {losses} times. No clear winner in {other}.",
            f"Слепые пары · Index выбрали {wins} раз, {PROFILES[key]} — {losses}. Без однозначного выбора — {other}.",
        )
    return f"""<details class="result" data-profile="{key}">
<summary><span class="place">{rank:02}</span><span class="entrant">{PROFILES[key]}</span>
<span class="meter" aria-hidden="true"><span style="width:{total}%"></span></span>
<strong style="white-space:nowrap;justify-self:end;font-size:1em">{number(total)}</strong>
<span class="totals"><span>{label("Design", "Дизайн")} {axes[0][1]}</span><span>{label("Readability", "Читаемость")} {axes[1][1]}</span><span>{label("Tests", "Тесты")} {own}/{len(rows)}</span></span>
</summary>
<div class="breakdown"><div class="delta">{note}</div>
<div class="run"><h3>{label("Review scores", "Оценки ревью")}</h3>{measures(axes)}
<h3>{label("Mean score by exercise", "Средний балл по задачам")}</h3>{measures(tasks)}</div></div>
</details>"""


def archive(benchmark):
    original = {
        "timmy": "Timmy",
        "api": PROFILES["api"],
        "clean": "97 / Clean Code",
        "matt": "Matt Pocock",
        "ciembor": "Ciembor",
        "vanilla": "Vanilla",
    }
    modes = {
        **PROFILES,
        "timmy": PROFILES["short"],
        "lookup": label("On demand", "По запросу"),
        "example": label("Examples", "Примеры"),
        "english": label("English index", "Указатель на английском"),
        "compact": label("One sentence", "По предложению"),
        "change": label("Next change", "Следующая правка"),
        "failure": label("Failure first", "Сначала сбой"),
        "tradeoff": label("Trade-off", "Компромисс"),
    }
    del modes["short"]
    titles = {
        "04": label("Eight versions of Index", "Восемь вариантов указателя"),
        "03": label("Optional reading", "Подробности по запросу"),
        "02": label("Updated rules", "Обновлённые правила"),
    }
    sections = []
    for trial, title in titles.items():
        names = modes if trial == "04" else original
        if trial == "02":
            data = json.loads((benchmark / "try03/try02.json").read_text())
            scores = {k: v["mean"] for k, v in data.items()}
        else:
            data = json.loads((benchmark / f"try{trial}/scores.json").read_text())
            scores = {}
            for key, tasks in data.items():
                if tasks.keys() != ({"C"} if key == "fx" else {"A", "B", "C"}):
                    raise ValueError("Incomplete task set")
                if any(
                    len(values) != 3 or not all(0 <= v <= 100 for v in values)
                    for values in tasks.values()
                ):
                    raise ValueError("Check repeated scores")
                scores[key] = mean(mean(values) for values in tasks.values())
        note = label("One attempt per task.", "Одна попытка на задачу.")
        if trial == "03":
            short, fx = number(scores.pop("short")), number(scores.pop("fx"))
            note = f"{label('Three attempts. Controls outside the ranking', 'Три попытки. Вне зачёта')} · Short {short} · Samber (Go) {fx}"
        if trial == "04":
            note = label(
                "Three attempts. API Design and Vanilla ran after the winner was chosen.",
                "Три попытки. API Design и Vanilla запустили после выбора победителя.",
            )
        if scores.keys() != names.keys() or not all(
            0 <= v <= 100 for v in scores.values()
        ):
            raise ValueError("Check the archived leaderboard")
        ranking = measures(
            (names[k], number(scores[k]))
            for k in sorted(scores, key=scores.get, reverse=True)
        )
        link = "try03/try02.json" if trial == "02" else f"try{trial}/scores.json"
        sections.append(f"""<details class="run"><summary style="cursor:pointer;font-weight:650">Try {trial} · {title}</summary>
<p>{note}</p>{ranking}<a href="{TRIALS}/{link}">{label("Scores", "Баллы")} ↗</a></details>""")
    return "".join(sections)


def latest(benchmark):
    entries = latest_scores(benchmark / "try05/scores.json")
    # Short is a historical control. Validate its attempts, then rank only current profiles.
    entries.pop("short")
    totals = {key: mean(r["total"] for r in rows) for key, rows in entries.items()}
    keys = sorted(entries, key=totals.get, reverse=True)
    rows = "".join(
        latest_row(i, k, totals[k], entries[k]) for i, k in enumerate(keys, 1)
    )
    return f"""<header>
<div class="kicker">Try 05 · 2026-12-17 · gpt-6.2-sol · low</div>
<h1>{label("Skill leaderboard", "Рейтинг скиллов")}</h1>
<p>{
        label(
            "Eight new Exercism tasks in Go and Python. Three attempts per task. All 72 solutions in the ranking passed the external checks. Open a row for individual scores and blind comparisons.",
            "Восемь новых задач Exercism на Go и Python. По три попытки на каждую. Все 72 решения в зачёте прошли внешние проверки. Раскрой строку, чтобы увидеть результаты по задачам и слепые сравнения.",
        )
    }</p>
</header>
<div class="standings" style="margin-top:24px">
<div class="columns"><span>#</span><span>{label("Profile", "Профиль")}</span><span>{
        label("Score / 100", "Балл / 100")
    }</span>
<span>{
        label("Review and passing test suites", "Ревью и прошедшие наборы своих тестов")
    }</span></div>{rows}</div>
<footer>
<p>{
        label(
            "The full dataset includes 24 additional attempts with the previous Timmy profile. Eight exercises give limited evidence about larger projects. We reran all 48 Go attempts after clarifying the package name.",
            "В полных данных есть ещё 24 попытки с прежним профилем Timmy. Восьми упражнений мало для выводов о больших проектах. Уточнив имя пакета, мы заново провели все 48 попыток на Go.",
        )
    }</p>
<a href="{TRIALS}/try05/report.md">{label("Analysis (RU)", "Разбор")} ↗</a>
<a href="{TRIALS}/try05/scores.json">{label("96 attempts", "96 попыток")} ↗</a>
<a href="{TRIALS}/try05/README.md">{label("Methodology (RU)", "Методика")} ↗</a>
</footer>
<h2>{label("Earlier trials", "Предыдущие серии")}</h2>
<p>{
        label(
            "Code Search, ETL Pipeline and Uber Fx. These scores use different tasks from Try 05.",
            "Поиск по коду, ETL и Uber Fx. Здесь другой набор задач, сравнивать баллы с Try 05 напрямую нельзя.",
        )
    }</p>
{archive(benchmark)}"""


def render_leaderboard(data, benchmark=None):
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
    opening = latest(benchmark) if benchmark else ""
    if benchmark:
        opening += (
            '<details class="run"><summary style="cursor:pointer;font-weight:650">Try 01 · '
            + label("Original comparison", "Первое сравнение")
            + "</summary>"
        )
    return f"""<main id="leaderboard" hidden>
{opening}<header>
<div class="kicker">Try 01 · {date.fromisoformat(data["date"])} · {escape(data["model"])}</div>
<h3>{label("Skill leaderboard", "Рейтинг скиллов")}</h3>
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
{"</details>" if benchmark else ""}</main>"""
