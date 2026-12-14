"""При воспроизведении предыдущих опытов восстанавливаем только изменившиеся страницы."""

import json
import re
import runpy
from dataclasses import replace
from pathlib import Path

BENCH = Path(__file__).resolve().parent
SKILLS = BENCH.parent / "skills"
unique_pairs = runpy.run_path(str(BENCH / "experiment.py"))["unique_pairs"]

# Восстанови общие страницы от новых к старым, затем отличия нужного опыта.
AFTER_CAUSE = ("after_cause",)
BEFORE_REPAIR = AFTER_CAUSE + ("before_repair",)
PRE_EDIT = BEFORE_REPAIR + ("pre_edit",)
BOUNDARIES = PRE_EDIT + ("boundaries",)
DOCUMENTATION = BOUNDARIES + ("documentation",)
CORRECTNESS = DOCUMENTATION + ("correctness",)
PARTS = CORRECTNESS + ("parts",)
CODEGEN = PARTS + ("codegen",)
TEST_EXECUTION = CODEGEN + ("test_execution",)
ERRORS = TEST_EXECUTION + ("errors",)
CAPABILITIES = ERRORS + ("capabilities",)
EXECUTION = CAPABILITIES + ("execution",)
EXPECTATIONS = EXECUTION + ("expectations",)
UI = EXPECTATIONS + ("ui",)
OBSERVABILITY = UI + ("observability",)
OUTBOUND = OBSERVABILITY + ("outbound",)
LIMITS = OUTBOUND + ("limits",)
RECOVERY = LIMITS + ("recovery",)
BUILDER = RECOVERY + ("builder",)
VALUES = BUILDER + ("values",)
FEEDBACK = VALUES + ("feedback",)
FEATURE = FEEDBACK + ("feature",)
OWNERS = FEATURE + ("owners",)
POLA = OWNERS + ("pola",)
LISTS = POLA + ("lists",)
VERBS = LISTS + ("verbs",)
COMPATIBILITY = VERBS + ("compatibility",)
UNITS = COMPATIBILITY + ("units",)
RETEST = UNITS + ("retest",)
LAYERS = {
    "current": (),
    "study_207": (),
    "after_cause": AFTER_CAUSE,
    "before_repair": BEFORE_REPAIR,
    "pre_edit": PRE_EDIT,
    "boundaries": BOUNDARIES,
    "documentation": DOCUMENTATION,
    "correctness": CORRECTNESS,
    "parts": PARTS,
    "codegen": CODEGEN,
    "test_execution": TEST_EXECUTION,
    "errors": ERRORS,
    "capabilities": CAPABILITIES,
    "execution": EXECUTION,
    "expectations": EXPECTATIONS,
    "ui": UI,
    "observability": OBSERVABILITY,
    "outbound": OUTBOUND,
    "limits": LIMITS,
    "recovery": RECOVERY,
    "builder": BUILDER,
    "values": VALUES,
    "feedback": FEEDBACK,
    "feature": FEATURE,
    "owners": OWNERS,
    "pola": POLA,
    "lists": LISTS,
    "verbs": VERBS,
    "compatibility": COMPATIBILITY,
    "units": UNITS,
    "names": UNITS + ("names",),
    "retest": RETEST,
    "original": RETEST + ("original",),
    "intermediate": RETEST + ("intermediate",),
}


def read_snapshot(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name} — нужен обычный файл")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)


ALIASES = read_snapshot(BENCH.parent / "tools/aliases.json")
# F01 остался номером правила. Только его прежнее задание переехало в D51.2.
PRE_EDIT_TASKS = ALIASES | {"F01": "D51.2"}
FORMER_TASKS = {new: old for old, new in PRE_EDIT_TASKS.items()}
EXTRA_CASES = {"D11.2", "D51.2", "I04.2"}
CHOICE_FIELDS = {"task", "correct", "alternative", "reason"}


def current_id(key):
    return ALIASES.get(key, key)


def historical_id(key):
    return FORMER_TASKS.get(key, key)


def rule_id(key):
    return current_id(key).partition(".")[0]


def study_207():
    snapshot = read_snapshot(BENCH / "study_207_skills.json")
    if not isinstance(snapshot, dict) or snapshot.keys() != {"pages", "cards", "topics"}:
        raise ValueError("Проверь поля снимка эксперимента на 207 задачах")
    pages, cards = snapshot["pages"], snapshot["cards"]
    if not isinstance(pages, dict) or not pages or not all(
        re.fullmatch(r"[a-z0-9-]+/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md", path)
        and isinstance(text, str)
        and text.strip()
        for path, text in pages.items()
    ):
        raise ValueError("Проверь страницы снимка эксперимента на 207 задачах")
    if not isinstance(cards, dict) or not cards or not all(
        re.fullmatch(r"[A-Z]+\d{2,}", key)
        and isinstance(card, dict)
        and card.keys() == {"title", "language"}
        and all(isinstance(value, str) and value.strip() for value in card.values())
        for key, card in cards.items()
    ):
        raise ValueError("Проверь карточки снимка эксперимента на 207 задачах")
    topics = snapshot["topics"]
    if not isinstance(topics, dict) or not topics or topics.keys() - pages.keys():
        raise ValueError("Проверь темы снимка эксперимента на 207 задачах")
    return snapshot


def check_case_ids(cases):
    cards = study_207()["cards"]
    expected = cards.keys() | EXTRA_CASES
    differences = sorted(expected ^ cases.keys())
    if differences:
        raise ValueError("Разные ID правил и тестов — " + ", ".join(differences))


def is_builtin(path, expected):
    # Внешняя ссылка на старые ответы не даёт права пропустить проверку входа.
    return path.absolute() == expected and path.resolve() == expected


def skill_texts(version="current"):
    if version not in LAYERS:
        raise ValueError(f"Нет версии {version}")
    if version == "current":
        pages = {}
        for page in SKILLS.rglob("*.md"):
            name = page.relative_to(SKILLS).as_posix()
            if page.is_symlink() or not page.is_file():
                raise ValueError(f"{page.name} — нужен обычный файл")
            pages[name] = page.read_text(encoding="utf-8")
        return pages
    pages = study_207()["pages"]
    for layer in LAYERS[version]:
        # Более новые снимки могут содержать правки страниц UI.
        if layer == "observability":
            pages = {
                name: text
                for name, text in pages.items()
                if not name.startswith("timmy-ui/")
            }
        saved = read_snapshot(BENCH / f"{layer}_skills.json")
        if not isinstance(saved, dict) or not saved or saved.keys() - pages.keys():
            raise ValueError("Проверь состав исходных страниц скиллов")
        if not all(isinstance(text, str) and text.strip() for text in saved.values()):
            raise ValueError("Проверь тексты исходных страниц скиллов")
        pages.update(saved)
    return pages


def historical_ids(cases, pages):
    keys = {
        key
        for path, text in pages.items()
        if "/references/rules/" in path
        for key in re.findall(r"^## ([A-Z]+\d{2,})\.", text, re.M)
    }
    if missing := {key for key in keys if PRE_EDIT_TASKS.get(key, key) not in cases}:
        raise ValueError(f"Не хватает заданий из исходного опыта — {sorted(missing)}")
    return keys


def case_changes():
    # Номер задаёт каталог. Из снимка берём только текст заданий с выбором.
    changes = read_snapshot(BENCH / "pre_edit_cases.json")
    if not isinstance(changes, dict):
        raise ValueError("Проверь состав архивных заданий")
    for key, fields in changes.items():
        if (
            not re.fullmatch(r"[A-Z]+\d{2,}", key)
            or not isinstance(fields, dict)
            or not fields
            or fields.keys() - CHOICE_FIELDS
            or not all(
                isinstance(value, str) and value.strip() for value in fields.values()
            )
        ):
            raise ValueError(f"{key} — проверь поля архивного задания")
    return changes


def restore_case_ids(cases, selected, version):
    # Даже одна новая задача меняет номера остальных при перемешивании.
    keys = historical_ids(cases, skill_texts(version))
    if current_id(selected) in cases and historical_id(selected) not in keys:
        raise ValueError(f"{selected} — для этого правила нет сохранённого ответа")
    return {
        key: replace(cases[PRE_EDIT_TASKS.get(key, key)], key=key)
        for key in sorted(keys)
    }


def uses_current_ids(version):
    return "pre_edit" not in LAYERS[version]


def historical_cases(cases, selected=None, *, version="retest"):
    if uses_current_ids(version):
        return cases.copy()
    saved = restore_case_ids(cases, selected, version)
    for key, fields in case_changes().items():
        if key in saved:
            saved[key] = replace(saved[key], **fields)
    return saved
