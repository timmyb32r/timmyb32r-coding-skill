"""Render bilingual test cases without modifying benchmark inputs."""

import re
import runpy
from hashlib import sha256
from html import escape

SUITES = {
    "synthetic": ("Practice", "Практика", "en"),
    "history": ("Adapted case", "Из практики автора", "en"),
    "regressions": ("Additional regression", "Дополнительная регрессия", "en"),
    "repair": ("Code repair", "Исправление кода", "ru"),
    "choice": ("Choose a solution", "Выбор решения", "ru"),
}


def label(english, russian):
    return f'<span lang="en">{english}</span><span lang="ru">{russian}</span>'


def inline(text):
    return re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escape(text))


def source_digest(task):
    return sha256((task["input"] + "\0" + task["expect"]).encode()).hexdigest()


def translate_case(key, task, translations):
    entry = translations.get(key)
    if not entry or entry.get("source_sha256") != source_digest(task):
        raise ValueError(f"{key} — проверь перевод в tools/guide-cases.ru.json, "
                         f"source_sha256 = {source_digest(task)}")
    notes = entry.get("notes", {})
    if not isinstance(notes, dict) or any(
        not fragment or fragment not in task["input"].partition("\n")[2] for fragment in notes
    ):
        raise ValueError(f"{key} — проверь исходные комментарии")
    for text in (entry.get("prompt"), entry.get("expect"), *notes.values()):
        if not isinstance(text, str) or not re.search("[А-Яа-яЁё]", text):
            raise ValueError(f"{key} — нужен русский перевод")
    return entry


def code_block(body, notes):
    body = body.strip("\n")
    fenced = re.fullmatch(r"```\w*\n(.*?)\n```", body, re.S)
    code = fenced[1] if fenced else body
    if not code:
        return ""
    markup = escape(code)
    if notes:
        # Keep the executable example shared. Only prose differs between languages.
        for fragment, translation in notes.items():
            code = code.replace(fragment, translation)
        markup = label(markup, escape(code))
    # Preserve the space before a tab in unified diffs without Git whitespace warnings.
    markup = markup.replace("\t", "&#9;")
    return f"<pre><code>{markup}</code></pre>"


def render_case(suite, task, expected, *, key="", choices=(), translation=None):
    english, russian, language = SUITES[suite]
    title, _, body = task.partition("\n")
    prompt = inline(title)
    criterion = inline(expected)
    kind = label(english, russian)
    if translation:
        prompt = label(prompt, inline(translation["prompt"]))
        criterion = label(criterion, inline(translation["expect"]))
    else:
        # The original repair and multiple-choice exercises are Russian in both views.
        kind += f" · {language.upper()}"
    content = code_block(body, translation.get("notes") if translation else None)
    if choices:
        content += '<ol type="A">' + "".join(f"<li>{inline(item)}</li>" for item in choices) + "</ol>"
        reveal = label("Answer and reasoning", "Ответ и обоснование")
    else:
        reveal = label("Acceptance criteria", "Критерий проверки")
    reference = f" · {escape(key)}" if key else ""
    lang = "" if translation else f' lang="{language}"'
    return (
        f'<details class="case" data-suite="{suite}"{lang}><summary>'
        f'<span class="case-kind">{kind}{reference}</span>'
        f'<span class="prompt">{prompt}</span></summary>'
        f'<div class="task">{content}'
        f'<details class="answer"><summary>{reveal}</summary><p>{criterion}</p>'
        '</details></div></details>'
    )


def render_cases(root, cards):
    tests = root / "tests"
    groups = {key: [] for key in cards}
    practice = runpy.run_path(str(root / "bench/practice.py"))
    translations = practice["load_unique"](root / "tools/guide-cases.ru.json")
    used = set()
    for suite in ("history", "synthetic", "regressions"):
        source = practice["load_unique"](tests / "practice" / f"{suite}.json")
        practice["validate_cases"](source, cards.keys(), full=suite != "regressions")
        for rule, tasks in source.items():
            for number, task in enumerate(tasks, 1):
                key = f"{suite}/{rule}.{number}"
                translation = translate_case(key, task, translations)
                used.add(key)
                groups[rule].append(
                    render_case(suite, task["input"], task["expect"], translation=translation)
                )
    unused = translations.keys() - used
    if unused:
        raise ValueError(f"Лишние переводы заданий: {sorted(unused)}")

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
