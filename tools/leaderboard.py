"""Render the published benchmark results into the offline guide."""

from decimal import Decimal, ROUND_HALF_UP
import json
import re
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


def check_score(row):
    weights = {
        "correctness": 30,
        "architecture": 15,
        "readability": 10,
        "reliability": 10,
        "tests": 10,
    }
    for axis in (*weights, "total"):
        if type(row[axis]) not in (int, float) or not 0 <= row[axis] <= 100:
            raise ValueError("Invalid benchmark score")
    total = sum(row[axis] * weight for axis, weight in weights.items()) / sum(weights.values())
    if row["correctness"] < 50:
        total = min(49, total)
    if abs(row["total"] - total) > 1e-8:
        raise ValueError("Inconsistent benchmark total")


def try05_scores(path):
    """The published holdout has three complete rounds and no external failures."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    expected = set(product(PROFILES, EXERCISES, ("r1", "r2", "r3")))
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
        check_score(row)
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


def try05_row(rank, key, total, rows):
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
    return f"""<details class="result" data-history-profile="{key}">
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


def exercism(benchmark):
    entries = try05_scores(benchmark / "try05/scores.json")
    # Short is a historical control outside the ranking.
    entries.pop("short")
    totals = {key: mean(r["total"] for r in rows) for key, rows in entries.items()}
    keys = sorted(entries, key=totals.get, reverse=True)
    rows = "".join(
        try05_row(i, k, totals[k], entries[k]) for i, k in enumerate(keys, 1)
    )
    return f"""<header>
<div class="kicker">Try 05 · Exercism · 2026-12-17 · gpt-6.2-sol · low</div>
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
</footer>"""


SCB_PROFILES = {
    "timmy": "Timmy",
    "ecc": "ECC Architect",
    "api": PROFILES["api"],
    "ousterhout": label("Ousterhout", "Остерхаут"),
    "matt": "Matt Pocock · Codebase Design",
    "vanilla": "Vanilla",
}
SCB_TASKS = {
    "scb-cfgpipe": 37,
    "scb-circuit-eval": 36,
    "scb-file-merger": 46,
    "scb-l2m": 52,
    "scb-layered-config-synthesizer": 25,
    "scb-log-query": 134,
    "scb-migrate-configs": 23,
    "scb-xjq": 23,
}


def check_scb_score(row):
    if (row["cases"] != SCB_TASKS[row["task"]] or type(row["passed"]) is not int
            or not 0 <= row["passed"] <= row["cases"] or type(row["own"]) is not bool
            or (not row["own"] and row["tests"] != 0)):
        raise ValueError("Check SlopCodeBench outcomes")
    check_score(row)
    if abs(row["correctness"] - 100 * row["passed"] / row["cases"]) > 1e-8:
        raise ValueError("Inconsistent SlopCodeBench correctness")


def try09_scores(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    manifest = data["manifest"]
    modes = {key: "strict" if key == "timmy" else "off" for key in SCB_PROFILES}
    if (manifest["modes"] != modes or manifest["repeats"] != 1
            or manifest["model"] != "gpt-6.2-sol" or manifest["effort"] != "medium"):
        raise ValueError("Check Try 09 conditions")
    expected = set(product(SCB_PROFILES, SCB_TASKS))
    entries = {key: [] for key in SCB_PROFILES}
    for row in data["rows"]:
        slot = row["arm"], row["task"]
        if slot not in expected or row["admitted"] is not True:
            raise ValueError(f"Unexpected, blocked or repeated Try 09 attempt: {slot}")
        expected.remove(slot)
        check_scb_score(row)
        entries[row["arm"]].append(row)
    if expected:
        raise ValueError("Incomplete Try 09")
    return entries


def try08_scores(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    manifest = data["manifest"]
    modes = {key: "off" for key in SCB_PROFILES}
    modes["timmy"] = "strict"
    if manifest["profile_modes"] != modes or manifest["repeats"] != 3:
        raise ValueError("Check Try 08 conditions")
    expected = set(product(SCB_PROFILES, SCB_TASKS, range(1, 4)))
    entries = {key: [] for key in SCB_PROFILES}
    for row in data["rows"]:
        key, task, repeat = row["arm"], row["task"], row["repeat"]
        slot = key, task, repeat
        if type(repeat) is not int or slot not in expected:
            raise ValueError(f"Unexpected or repeated Try 08 attempt: {slot}")
        expected.remove(slot)
        if row["compiled"] is not True or row["test"] not in ("ok", "caught"):
            raise ValueError("Check Try 08 outcomes")
        row["own"] = row["test"] == "ok"
        check_scb_score(row)
        entries[key].append(row)
    if expected:
        raise ValueError("Incomplete Try 08")
    return entries


def scb_row(rank, key, total, rows):
    axes = {axis: number(mean(row[axis] for row in rows))
            for axis in ("correctness", "architecture", "readability", "reliability", "tests")}
    tasks = [(task[4:].replace("-", "_"), number(mean(row["total"] for row in rows if row["task"] == task)))
             for task in SCB_TASKS]
    green = sum(row["passed"] == row["cases"] for row in rows)
    own = sum(row["own"] for row in rows)
    passed = sum(row["passed"] for row in rows)
    cases = sum(row["cases"] for row in rows)
    tasks_heading = label("Score by task", "Балл по задачам") if len(rows) == len(SCB_TASKS) else label(
        "Mean score by task", "Средний балл по задачам")
    return f"""<details class="result" data-profile="{key}">
<summary><span class="place">{rank:02}</span><span class="entrant">{SCB_PROFILES[key]}</span>
<span class="meter" aria-hidden="true"><span style="width:{total}%"></span></span>
<strong style="white-space:nowrap;justify-self:end;font-size:1em">{number(total)}</strong>
<span class="totals"><span>{label("Design", "Дизайн")} {axes["architecture"]}</span>
<span>{label("External", "Внешние")} {green}/{len(rows)}</span>
<span>{label("Own tests", "Свои тесты")} {own}/{len(rows)}</span></span>
</summary>
<div class="breakdown"><div class="run">
<h3>{label("Scores by criterion", "Баллы по критериям")}</h3>
{measures((label(*CRITERIA[axis]), value) for axis, value in axes.items())}
<p>{label("External checks passed", "Пройдено внешних проверок")} {passed}/{cases}</p>
<h3>{tasks_heading}</h3>{measures(tasks)}</div></div>
</details>"""


def scb_table(entries):
    totals = {key: mean(row["total"] for row in rows) for key, rows in entries.items()}
    keys = sorted(entries, key=totals.get, reverse=True)
    rows = "".join(scb_row(i, key, totals[key], entries[key]) for i, key in enumerate(keys, 1))
    return f"""<div class="standings" style="margin-top:24px">
<div class="columns"><span>#</span><span>{label("Profile", "Профиль")}</span>
<span>{label("Score / 100", "Балл / 100")}</span>
<span>{label("Design and passing test suites", "Дизайн и прошедшие наборы тестов")}</span></div>{rows}</div>"""


def try08(benchmark):
    entries = try08_scores(benchmark / "try08/scores.json")
    return f"""<details class="run" data-trial="08">
<summary style="cursor:pointer;font-weight:650">Try 08 · SlopCodeBench · gpt-6.2-sol · medium</summary>
<p>{label(
        "Eight Python tasks, three attempts each. Only Timmy received strict Quality Gate feedback. "
        "All profiles had one revision. Test counts show how many solutions passed each full suite.",
        "Восемь задач на Python, по три попытки. Только у Timmy работал строгий Quality Gate с обратной связью. "
        "У всех была одна доработка. Счётчики показывают, сколько решений прошли весь набор тестов.",
    )}</p>
{scb_table(entries)}
<footer>
<p>{label(
        "The Ousterhout profile draws on his Stanford lectures. Removing circuit_eval would put ECC first.",
        "Профиль Остерхаута составлен по его лекциям в Стэнфорде. Без circuit_eval на первое место выходит ECC.",
    )}</p>
<a href="{TRIALS}/try08/report.md">{label("Analysis (RU)", "Разбор")} ↗</a>
<a href="{TRIALS}/try08/scores.json">{label("144 attempts", "144 попытки")} ↗</a>
</footer>
</details>"""


def slopcodebench(benchmark):
    entries = try09_scores(benchmark / "try09/scores.json")
    return f"""<header>
<div class="kicker">Try 09 · SlopCodeBench · gpt-6.2-sol · medium</div>
<p>{label(
        "Eight Python tasks, one attempt per profile per task. Only Timmy received strict Quality Gate feedback. "
        "Other profiles revised each solution once. Scores average the eight tasks equally. "
        "Test counts show how many solutions passed each full suite.",
        "Каждый профиль решал восемь задач на Python по одному разу. Только у Timmy работал строгий "
        "Quality Gate с обратной связью. Остальные профили дорабатывали каждое решение один раз. "
        "Все задачи имеют одинаковый вес. Счётчики показывают, сколько решений прошли весь набор тестов.",
    )}</p>
</header>
{scb_table(entries)}
<footer>
<a href="{TRIALS}/try09/report.md">{label("Analysis (RU)", "Разбор")} ↗</a>
<a href="{TRIALS}/try09/scores.json">{label("48 attempts", "48 попыток")} ↗</a>
</footer>
{try08(benchmark)}"""


TRANSFERIA_STATUSES = {
    "passed": ("Passed", "Зачёт"),
    "failed": ("Failed", "Ошибка"),
    "blocked": ("Blocked", "Блокировка"),
    "skipped": ("Skipped", "Пропуск"),
    "pending": ("Pending", "Ожидается"),
}


def transferia_design(score):
    if score is None:
        return "—"
    if type(score) not in (int, float) or not 0 <= score <= 4:
        raise ValueError("Invalid Transferia design score")
    text = f"{score:.3f}"
    return label(text, text.replace(".", ","))


def transferia_row(participant, rank, data):
    key = participant["id"]
    passed = participant["passed"]
    projects = data["projects"]
    counts = [
        (label(*title), participant["stages_passed" if status == "passed" else status])
        for status, title in TRANSFERIA_STATUSES.items()
    ]
    profiles = data.get("profiles_by_task", {}).get(key)
    if profiles is None:
        profiles = {task["id"]: data["profiles"][key] for task in data["tasks"]}
    if profiles.keys() != {task["id"] for task in data["tasks"]} or any(
        not re.fullmatch(r"[a-f0-9]{64}", profile) for profile in profiles.values()
    ):
        raise ValueError("Invalid Transferia profile hash")
    versions = list(dict.fromkeys(profiles.values()))
    fingerprints = ", ".join(f"<code>{profile[:12]}</code>" for profile in versions)
    tasks = []
    for task in data["tasks"]:
        result = task["results"][key]
        status = label(*TRANSFERIA_STATUSES[result["status"]])
        stages = f'{result["stages_passed"]}/{task["stages"]}'
        design = transferia_design(result["design"])
        if "diagnostic_design" in result:
            if result["passed"] or result["design"] is not None:
                raise ValueError("Unexpected diagnostic design score for a ranked project")
            score = transferia_design(result["diagnostic_design"])
            design = f'{score} ({label("unranked", "вне зачёта")})'
        details = f"{status} · {stages} · {design}"
        if len(versions) > 1:
            details += f' · <code>{profiles[task["id"]][:12]}</code>'
        tasks.append((escape(task["id"]), details))
    place = f"{rank:02}" if data["complete"] else ""
    return f"""<details class="result" data-transferia="{escape(key)}">
<summary><span class="place">{place}</span><span class="entrant">{SCB_PROFILES[key]}</span>
<span class="meter" aria-hidden="true"><span style="width:{100 * passed / projects}%"></span></span>
<strong>{passed}/{projects}</strong>
<span class="totals">
<span>{label("Design", "Дизайн")} {transferia_design(participant["design"])}</span>
<span>{label("Stages", "Этапы")} {participant["stages_passed"]}/{data["stages"]}</span>
<span>{label("Pending", "Ожидается")} {participant["pending"]}</span>
</span></summary>
<div class="breakdown"><div class="run">
<p>{label("Profiles at run time", "Профили на момент прогона")} {fingerprints}</p>
<h3>{label("Stages by status", "Этапы по статусам")}</h3>{measures(counts)}
<h3>{label("Projects · result, stages passed, design", "Проекты · результат, пройденные этапы, дизайн")}</h3>
{measures(tasks)}</div></div></details>"""


def transferia(benchmark):
    path = benchmark / "transferia/leaderboard.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f'<p>{label("No results published yet.", "Результаты пока не опубликованы.")}</p>'
    if data["schema"] != 1 or type(data["complete"]) is not bool:
        raise ValueError("Unsupported Transferia leaderboard")
    participants = data["participants"]
    if data["complete"] and any(row["pending"] for row in participants):
        raise ValueError("Pending stages in completed Transferia leaderboard")
    rows = []
    previous = None
    for index, participant in enumerate(participants, 1):
        score = participant["passed"], participant["design"]
        if score != previous:
            rank = index
            previous = score
        rows.append(transferia_row(participant, rank, data))
    notice = ""
    if not data["complete"]:
        notice = "<p>" + label(
            "Provisional results. Places will be assigned after all checks finish.",
            "Промежуточные результаты. Места появятся после завершения всех проверок.",
        ) + "</p>"
    if "timmy" in data.get("profiles_by_task", {}):
        notice += "<p>" + label(
            "Timmy used two profiles across separate runs. E02 and L01 stopped without a verdict. "
            "Vanilla and Ousterhout scores come from the earlier comparison.",
            "Timmy использовал два профиля в разных запусках. E02 и L01 прервались без результата. "
            "Оценки Vanilla и Остерхаута взяты из предыдущего сравнения.",
        ) + "</p>"
    return f"""<header>
<div class="kicker">{escape(data["model"])} · {escape(data["effort"])}</div>
{notice}
<p>{label(
        "A project counts only if every stage passes. Ties are broken by the mean design score "
        "of passed projects on a 0–4 scale. Equal scores share a place.",
        "Проект засчитывается, если пройдены все этапы. При равенстве сравниваем средний балл "
        "за дизайн сданных проектов по шкале от 0 до 4. При равных баллах участники делят место.",
    )}</p></header>
<div class="standings" style="margin-top:24px">
<div class="columns"><span>{"#" if data["complete"] else ""}</span><span>{label("Profile", "Профиль")}</span>
<span>{label("Projects passed", "Сдано проектов")}</span>
<span>{label("Design and stages", "Дизайн и этапы")}</span></div>
{"".join(rows)}</div>
<footer>
<a href="{TRIALS}/full/README.md#лидерборд-transferia">{label("Methodology (RU)", "Методика")} ↗</a>
<a href="{TRIALS}/transferia/leaderboard.json">{label("Results", "Результаты")} ↗</a>
</footer>"""


def benchmark_panels(benchmark):
    sections = (
        ("benchmark-transferia", "benchmark-transferia", transferia),
        ("benchmark-scb", "SlopCodeBench", slopcodebench),
        ("benchmark-exercism", "Exercism", exercism),
    )
    controls = []
    panels = []
    for index, (key, title, render) in enumerate(sections):
        selected = index == 0
        controls.append(
            f'<button type="button" aria-controls="{key}" aria-pressed="{str(selected).lower()}">{title}</button>'
        )
        hidden = "" if selected else " hidden"
        panels.append(f'<section id="{key}"{hidden}>{render(benchmark)}</section>')
    return f'<div class="disciplines">{"".join(controls)}</div>{"".join(panels)}'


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
    original = f"""<header>
<div class="kicker">Try 01 · {date.fromisoformat(data["date"])} · {escape(data["model"])}</div>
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
</footer>"""
    if benchmark:
        original = f"""{benchmark_panels(benchmark)}
<h2>SlopCodeBench + Uber Fx · Try 01–04</h2>
{archive(benchmark)}
<details class="run"><summary style="cursor:pointer;font-weight:650">Try 01 · {label("Original comparison", "Первое сравнение")}</summary>
{original}</details>"""
    return f"""<main id="leaderboard" hidden>
<h1>{label("Skill leaderboard", "Рейтинг скиллов")}</h1>
{original}</main>"""
