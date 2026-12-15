"""Render public test inputs and rubrics once, in their original languages."""

import re
import runpy
from html import escape

SUITES = {
    "synthetic": ("Practice", "Практика", "en"),
    "history": ("Adapted case", "Из практики автора", "en"),
    "repair": ("Code repair", "Исправление кода", "ru"),
    "choice": ("Choose a solution", "Выбор решения", "ru"),
}


def label(english, russian):
    return f'<span lang="en">{english}</span><span lang="ru">{russian}</span>'


def inline(text):
    return re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escape(text))


def render_case(suite, task, expected, *, key="", choices=()):
    english, russian, language = SUITES[suite]
    title, _, body = task.partition("\n")
    body = body.strip("\n")
    fenced = re.fullmatch(r"```\w*\n(.*?)\n```", body, re.S)
    code = fenced[1] if fenced else body
    # Preserve the space before a tab in unified diffs without Git whitespace warnings.
    escaped_code = escape(code).replace("\t", "&#9;")
    content = f"<pre><code>{escaped_code}</code></pre>" if code else ""
    if choices:
        content += '<ol type="A">' + "".join(f"<li>{inline(item)}</li>" for item in choices) + "</ol>"
        reveal = label("Answer and reasoning", "Ответ и обоснование")
    else:
        reveal = label("Acceptance criteria", "Критерий проверки")
    reference = f" · {escape(key)}" if key else ""
    return (
        f'<details class="case" data-suite="{suite}"><summary>'
        f'<span class="case-kind">{label(english, russian)}{reference} · {language.upper()}</span>'
        f'<span class="prompt" lang="{language}">{inline(title)}</span></summary>'
        f'<div class="task" lang="{language}">{content}'
        f'<details class="answer"><summary>{reveal}</summary><p>{inline(expected)}</p>'
        '</details></div></details>'
    )


def render_cases(root, cards):
    tests = root / "tests"
    groups = {key: [] for key in cards}
    practice = runpy.run_path(str(root / "bench/practice.py"))
    for suite in ("history", "synthetic"):
        source = practice["load_unique"](tests / "practice" / f"{suite}.json")
        cases = practice["validate_cases"](source, cards.keys(), full=suite == "synthetic")
        for rule, task in cases.values():
            groups[rule].append(render_case(suite, task["input"], task["expect"]))

    repair = runpy.run_path(str(tests / "repair/experiment.py"))
    choice = runpy.run_path(str(tests / "run_rules.py"))
    rule_id = repair["HISTORY"]["rule_id"]
    for case in repair["read_case_files"](tests / "repair/cases").values():
        groups[rule_id(case.key)].append(
            render_case("repair", case.task, case.criterion, key=case.key)
        )
    for case in choice["read_cases"](tests / "rules").values():
        options = [case.correct, case.alternative]
        if choice["digest"]("side/" + case.key)[0] < "8":
            options.reverse()
        answer = "A" if options[0] == case.correct else "B"
        groups[rule_id(case.key)].append(
            render_case("choice", case.task, f"{answer}. {case.reason}", key=case.key, choices=options)
        )

    heading = label("Test cases", "Тест-кейсы")
    return {
        key: f'<details class="cases"><summary>{heading}<span class="case-count">{len(items)}</span></summary>'
        + "".join(items) + "</details>"
        for key, items in groups.items()
    }
