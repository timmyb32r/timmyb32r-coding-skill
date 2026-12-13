"""Собирает пакеты, перемешивает ответы и суммирует выставленные вручную оценки."""

import argparse
import json
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILLS = HERE.parent / "skills"
LANGUAGES = {
    "architecture": ("go", "python"),
    "calibration": ("go", "cpp", "python"),
    "transfer": ("go", "java", "rust"),
}
PROFILES = ("core", "routed", "baseline")


def prompt(stage: str, profile: str, baseline: Path | None = None) -> str:
    if (profile == "baseline") != (baseline is not None):
        raise ValueError("Укажи --baseline DIR только для варианта baseline")
    root = baseline if baseline is not None else SKILLS
    main = root / "timmy-code-style"
    design = root / "timmy-posd"
    files = [main / "SKILL.md", design / "SKILL.md"]
    if profile != "core":
        for language in LANGUAGES[stage]:
            filename = (
                "other" if baseline is not None and language == "python" else language
            )
            folder = (
                design if baseline is not None or language in {"java", "rust"} else main
            )
            files.append(folder / "references" / f"{filename}.md")
    files.append(HERE / f"{stage}.md")
    return (
        "\n\n".join(path.read_text(encoding="utf-8").strip() for path in files) + "\n"
    )


def tasks(text: str) -> list[str]:
    return re.findall(r"^## (\w+)$", text, re.MULTILINE)


def rubric(stage: str) -> dict[str, set[str]]:
    names = tasks((HERE / f"{stage}.md").read_text(encoding="utf-8"))
    sections = re.split(
        r"^## (\w+)$",
        (HERE / "rubric.md").read_text(encoding="utf-8"),
        flags=re.MULTILINE,
    )
    criteria = {}
    for task, body in zip(sections[1::2], sections[2::2], strict=True):
        ids = re.findall(r"^- ([KS]\d+)\. ", body, re.MULTILINE)
        if task in criteria or not ids or len(ids) != len(set(ids)):
            raise ValueError(f"{task} — проверь номера в рубрике")
        criteria[task] = set(ids)
    if not names or len(names) != len(set(names)) or set(names) - criteria.keys():
        raise ValueError(f"{stage} — сверь задания с рубрикой")
    return {task: criteria[task] for task in names}


def write_json(path: Path, data: dict) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def blind(stage: str, answers: Path, out: Path, seed: int | None) -> None:
    criteria = rubric(stage)
    roles = list(PROFILES)
    if not (answers / f"baseline-{stage}.md").exists():
        roles.remove("baseline")
    random.Random(seed).shuffle(roles)
    key = dict(zip("ABC"[: len(roles)], roles, strict=True))
    copies = {}
    for label, role in key.items():
        path = answers / f"{role}-{stage}.md"
        data = path.read_bytes()
        if tasks(data.decode("utf-8")) != list(criteria):
            raise ValueError(f"{path.name} — сверь номера заданий")
        copies[label] = data
    # В каталог судьи попадают только ответы и пустая ведомость.
    out.mkdir(mode=0o700)
    judge = out / "judge"
    judge.mkdir()
    for label, data in copies.items():
        (judge / f"{label}.md").write_bytes(data)
    write_json(
        judge / "misses.json",
        {stage: {label: dict.fromkeys(criteria) for label in key}},
    )
    write_json(out / "key.json", {stage: key})


def unique_pairs(items: list) -> dict:
    entries = dict(items)
    if len(entries) != len(items):
        raise ValueError("Повтор поля в JSON")
    return entries


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)
    if not isinstance(data, dict) or not data or data.keys() - LANGUAGES.keys():
        raise ValueError("Проверь название этапа")
    return data


def tally(criteria: dict, marks: dict) -> tuple[int, int, int, int]:
    if not isinstance(marks, dict) or marks.keys() != criteria.keys():
        raise ValueError("Оцени каждое задание ровно один раз")
    earned = {"K": 0, "S": 0}
    total = {"K": 0, "S": 0}
    for task, ids in criteria.items():
        failed = marks[task]
        if not isinstance(failed, dict) or failed.keys() - ids:
            raise ValueError(f"{task} — не заполнена оценка или неизвестен критерий")
        if any(not isinstance(why, str) or not why.strip() for why in failed.values()):
            raise ValueError(f"{task} — объясни каждый потерянный балл")
        for code in ids:
            total[code[0]] += 1
            if code not in failed:
                earned[code[0]] += 1
    return earned["K"], total["K"], earned["S"], total["S"]


def score(misses: Path, key: Path | None = None) -> list[str]:
    sheets = load(misses)
    labels = load(key) if key else None
    if labels and sheets.keys() != labels.keys():
        raise ValueError("Ключ относится к другому этапу")
    rows = []
    for stage, sheet in sheets.items():
        if not isinstance(sheet, dict):
            raise ValueError("Ожидается ведомость для каждого варианта")
        roles = labels[stage] if labels else {name: name for name in sheet}
        if (
            not isinstance(roles, dict)
            or roles.keys() != sheet.keys()
            or any(role not in PROFILES for role in roles.values())
            or len(set(roles.values())) != len(roles)
            or not {"core", "routed"}.issubset(roles.values())
        ):
            raise ValueError("Проверь состав вариантов и ключ")
        criteria = rubric(stage)
        for label, marks in sheet.items():
            correct, checks, style, ratings = tally(criteria, marks)
            rows.append(
                f"{stage} {roles[label]}  K {correct}/{checks}  S {style}/{ratings}  {correct + style}/{checks + ratings}"
            )
    return sorted(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    pack = commands.add_parser("prompt", help="Вывести один пакет в stdout")
    pack.add_argument("stage", choices=LANGUAGES)
    pack.add_argument("profile", choices=PROFILES)
    pack.add_argument("--baseline", type=Path)
    shuffle = commands.add_parser("blind", help="Разделить ключ и материалы для судьи")
    shuffle.add_argument("stage", choices=LANGUAGES)
    shuffle.add_argument("answers", type=Path)
    shuffle.add_argument("out", type=Path)
    shuffle.add_argument("--seed", type=int)
    sum_up = commands.add_parser("score", help="Посчитать оценки по номерам провалов")
    sum_up.add_argument(
        "misses", type=Path, nargs="?", default=HERE / "observed/misses.json"
    )
    sum_up.add_argument("--key", type=Path)
    args = parser.parse_args()
    if args.action == "prompt":
        sys.stdout.buffer.write(
            prompt(args.stage, args.profile, args.baseline).encode()
        )
    elif args.action == "blind":
        blind(args.stage, args.answers, args.out, args.seed)
    else:
        print(*score(args.misses, args.key), sep="\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
