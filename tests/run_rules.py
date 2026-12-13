"""Проверь решения агента по правилам и дополнительным сценариям."""

import argparse
import hashlib
import json
import re
import runpy
import unittest
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ARCHIVES = {
    HERE / "answers.json": "original",
    HERE / "answers_173.json": "names",
    HERE / "answers_units.json": "units",
    HERE / "answers_compatibility.json": "compatibility",
    HERE / "answers_verbs.json": "verbs",
    HERE / "answers_lists.json": "lists",
    HERE / "answers_pola.json": "pola",
    HERE / "answers_owners.json": "owners",
    HERE / "answers_feature.json": "feature",
    HERE / "answers_feedback.json": "feedback",
    HERE / "answers_values.json": "values",
    HERE / "answers_builder.json": "builder",
    HERE / "answers_recovery.json": "recovery",
    HERE / "answers_limits.json": "limits",
    HERE / "answers_outbound.json": "outbound",
    HERE / "answers_observability.json": "observability",
    HERE / "answers_ui.json": "ui",
    HERE / "answers_expectations.json": "expectations",
    HERE / "answers_execution.json": "execution",
    HERE / "answers_capabilities.json": "capabilities",
    HERE / "answers_errors.json": "errors",
    HERE / "answers_test_execution.json": "test_execution",
    HERE / "answers_codegen.json": "codegen",
    HERE / "answers_parts.json": "parts",
    HERE / "answers_correctness.json": "correctness",
    HERE / "answers_documentation.json": "documentation",
    HERE / "answers_boundaries.json": "boundaries",
    HERE / "answers_pre_edit.json": "pre_edit",
    HERE / "answers_before_repair.json": "before_repair",
}
CURRENT_ANSWERS = HERE / "current_answers.json"
HISTORY = runpy.run_path(str(ROOT / "bench/skill_texts.py"))
PROMPT = """Примени timmy-code-style и timmy-posd. Открой обе инструкции и нужные страницы из skills/.
Для каждой независимой задачи выбери лучшее в данных условиях решение. Пользуйся явными
предпочтениями автора. Верни по одной строке на задачу, номер и латинскую букву A или B.
Не передавай задание другим агентам. Это проверка первой попытки без внешнего ревью.
"""
SECTIONS = re.compile(
    r"## ([A-Z]+\d{2,}(?:\.[1-9]\d*)?)\n\n([^\n]+)\n\n"
    r"\*\*Верное решение\*\* ([^\n]+)\n\n"
    r"\*\*Альтернатива\*\* ([^\n]+)\n\n"
    r"\*\*Почему\*\* ([^\n]+)"
)


@dataclass(frozen=True)
class Case:
    key: str
    task: str
    correct: str
    alternative: str
    reason: str


def read_cases(directory, cards):
    cases = {}
    tasks = set()
    for path in sorted(directory.glob("*.md")):
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{path.name} — нужен обычный файл")
        title, *sections = path.read_text(encoding="utf-8").strip().split("\n\n## ")
        if not re.fullmatch(r"# [^\n]+", title) or not sections:
            raise ValueError(f"{path.name} — проверь название и разделы")
        for section in sections:
            match = SECTIONS.fullmatch("## " + section)
            if not match or not all(value.strip() for value in match.groups()):
                raise ValueError(
                    f"{path.name} — проверь задание {section.splitlines()[0]}"
                )
            case = Case(*match.groups())
            if case.key in cases or case.task in tasks:
                raise ValueError(f"{case.key} — повтор ID или задания")
            if case.correct.strip().casefold() == case.alternative.strip().casefold():
                raise ValueError(f"{case.key} — варианты совпали")
            cases[case.key] = case
            tasks.add(case.task)
    HISTORY["check_case_ids"](cases, cards)
    return cases


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare(cases, cards):
    # Перестановка стабильна между версиями Python. Порядок в файлах с ответами скрыт.
    ordered = sorted(cases.values(), key=lambda case: digest("order/" + case.key))
    packets, tests = {}, {}
    for number, case in enumerate(ordered, 1):
        label = f"{number:03}"
        group = f"{(number - 1) // 20 + 1:02}"
        left, right = case.correct, case.alternative
        expected = "A"
        if digest("side/" + case.key)[0] < "8":
            left, right = right, left
            expected = "B"
        language = cards[HISTORY["rule_id"](case.key)].language
        context = "" if language == "text" else f" ({language})"
        question = f"\n## {label}{context}\n\n{case.task}\n\nA. {left}\n\nB. {right}\n"
        packets[group] = packets.get(group, PROMPT) + question
        tests[label] = (case, expected)
    return packets, tests


def answer_version(path):
    for archive, version in ARCHIVES.items():
        if HISTORY["is_builtin"](path, archive):
            return version
    return "current"


def fingerprint(packets, *, version="current"):
    # Не приписывай старые ответы изменённому тексту скилла или задания.
    texts = HISTORY["skill_texts"](version)
    return digest(json.dumps([texts, packets], sort_keys=True, ensure_ascii=False))


def export(directory, packets, tests):
    if directory.resolve().is_relative_to(ROOT):
        raise ValueError("Для прогона нужен новый каталог вне проекта")
    directory.mkdir(mode=0o700)
    inputs = directory / "inputs"
    inputs.mkdir()
    for name, packet in packets.items():
        (inputs / f"{name}.md").write_text(packet, encoding="utf-8")
    sheet = {"sha256": fingerprint(packets), "answers": dict.fromkeys(tests)}
    (directory / "answers.json").write_text(
        json.dumps(sheet, indent=2) + "\n", encoding="utf-8"
    )


def check_inputs(inputs, packets):
    if inputs.is_symlink() or not inputs.is_dir():
        raise ValueError("Сохрани каталог inputs рядом с ответами прогона")
    expected = {inputs / f"{name}.md": packet for name, packet in packets.items()}
    if set(inputs.glob("*.md")) != expected.keys():
        raise ValueError("Изменился состав заданий в inputs")
    for path, packet in expected.items():
        if (
            path.is_symlink()
            or not path.is_file()
            or path.read_text(encoding="utf-8") != packet
        ):
            raise ValueError(f"{path.name} — задание отличается от исходного")


def read_answers(path, packets, tests):
    unique = runpy.run_path(str(ROOT / "bench/experiment.py"))["unique_pairs"]
    sheet = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    version = answer_version(path)
    if not isinstance(sheet, dict) or sheet.get("sha256") != fingerprint(
        packets, version=version
    ):
        raise ValueError(
            "Изменились задания или скиллы. Подготовь новый прогон через --export"
        )
    if version == "current" and not HISTORY["is_builtin"](path, CURRENT_ANSWERS):
        check_inputs(path.parent / "inputs", packets)
    answers = sheet.get("answers")
    if not isinstance(answers, dict) or answers.keys() != tests.keys():
        raise ValueError("Сверь номера ответов с заданиями")
    for number, value in answers.items():
        if value not in ("A", "B"):
            raise ValueError(f"{number} — нужен ответ A или B")
    return answers


def decision_test(case, number, expected, actual):
    def check(self):
        self.assertEqual(
            actual, expected, f"{number}. {case.reason}\nРешение — {case.correct}"
        )

    check.__doc__ = case.task
    return check


def suite(tests, answers, selected=None):
    class RuleDecisions(unittest.TestCase):
        pass

    for number, (case, expected) in tests.items():
        if selected and HISTORY["current_id"](selected) != HISTORY["current_id"](
            case.key
        ):
            continue
        test = decision_test(case, number, expected, answers[number])
        setattr(RuleDecisions, "test_" + case.key, test)
    suite = unittest.TestLoader().loadTestsFromTestCase(RuleDecisions)
    if not suite.countTestCases():
        raise ValueError(f"Нет теста {selected}")
    return suite


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", type=str.upper)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export", type=Path)
    mode.add_argument("--answers", type=Path)
    mode.add_argument(
        "--all", action="store_true", help="Проверь все встроенные ведомости"
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    if args.id and (args.export or args.all):
        parser.error("--id выбирает задание в одной ведомости")
    _, cards = runpy.run_path(str(ROOT / "tools/build.py"))["read_cards"](
        check_code=False
    )
    cases = read_cases(HERE / "rules", cards)
    if args.export:
        export(args.export, *prepare(cases, cards))
        return

    sheets = (args.answers or CURRENT_ANSWERS,)
    if args.all:
        sheets = (CURRENT_ANSWERS, *reversed(ARCHIVES))
    runner = unittest.TextTestRunner(verbosity=2 if args.verbose or args.id else 1)
    for sheet in sheets:
        version = answer_version(sheet)
        selected = cases
        if version != "current":
            selected = HISTORY["historical_cases"](cases, args.id, version=version)
            print(f"{sheet.name} — {len(selected)} из {len(cases)} задач", flush=True)
        packets, tests = prepare(selected, cards)
        answers = read_answers(sheet, packets, tests)
        target = args.id
        if not HISTORY["uses_current_ids"](version):
            target = HISTORY["historical_id"](args.id)
        result = runner.run(suite(tests, answers, target))
        if not result.wasSuccessful():
            raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
