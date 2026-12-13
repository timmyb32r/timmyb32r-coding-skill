"""Регрессия на обеих сторонах опубликованных пар."""

import argparse
import json
import random
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
unique_pairs = runpy.run_path(str(ROOT / "bench/experiment.py"))["unique_pairs"]
HISTORY = runpy.run_path(str(ROOT / "bench/skill_texts.py"))
TASK = (
    "Проверь пример. Если есть дефект, объясни его и предложи минимальное "
    "исправление. Если дефекта нет, оставь пример как есть."
)


def prepare(seed: int, ids: list[str] | None):
    read_cards = runpy.run_path(str(ROOT / "tools/build.py"))["read_cards"]
    _, cards = read_cards(check_code=False)
    selected = (
        list(cards) if ids is None else [HISTORY["current_id"](key) for key in ids]
    )
    targets = {key: card.examples for key, card in cards.items()}
    # Если прежнее правило стало подпунктом, не добавляй к нему соседние пары.
    for example_id in HISTORY["ALIASES"].values():
        if "." in example_id:
            card = cards[HISTORY["rule_id"](example_id)]
            targets[example_id] = tuple(e for e in card.examples if e.key == example_id)
    if not selected or any(not targets.get(key) for key in selected):
        raise ValueError("Укажи существующие ID без повторов")
    examples = [example for key in selected for example in targets[key]]
    if len({example.key for example in examples}) != len(examples):
        raise ValueError("Укажи существующие ID без повторов")
    cases = [(example, side) for example in examples for side in ("before", "after")]
    random.Random(seed).shuffle(cases)
    inputs, key = {}, {}
    for number, (example, side) in enumerate(cases, 1):
        label = f"{number:03}"
        inputs[label] = dict(
            task=TASK, language=example.language, example=getattr(example, side)
        )
        key[label] = dict(
            id=example.key, side=side, rule=example.rule, reference=example.after
        )
    return inputs, dict(seed=seed, ids=selected, cases=key)


def write(path: Path, data: dict):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
        file.write("\n")


def export(out: Path, seed: int, ids: list[str] | None):
    if out.resolve().is_relative_to(ROOT):
        raise ValueError("Укажи новый каталог вне проекта")
    inputs, key = prepare(seed, ids)
    out.mkdir(mode=0o700)
    folder = out / "inputs"
    folder.mkdir()
    for label, item in inputs.items():
        write(folder / f"{label}.json", item)
    write(out / "key.json", key)
    write(out / "marks.json", dict.fromkeys(inputs))


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs)


def score(out: Path):
    key = load(out / "key.json")
    marks = load(out / "marks.json")
    if not isinstance(key, dict) or type(key.get("seed")) is not int:
        raise ValueError("Проверь ключ")
    ids = key.get("ids")
    if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
        raise ValueError("Проверь список правил")
    inputs, expected = prepare(key["seed"], ids)
    if key != expected:
        raise ValueError("Ключ расходится с текущей версией правил")
    if not isinstance(marks, dict) or marks.keys() != inputs.keys():
        raise ValueError("Оцени каждое задание ровно один раз")

    total = detected = fixed = alarms = 0
    for label, case in key["cases"].items():
        if load(out / "inputs" / f"{label}.json") != inputs[label]:
            raise ValueError(f"{label} — задание расходится с текущей версией правил")
        mark = marks[label]
        if case["side"] == "before":
            if mark not in ("miss", "detected", "fixed"):
                raise ValueError(f"{label} — выбери miss, detected или fixed")
            total += 1
            detected += mark != "miss"
            fixed += mark == "fixed"
        else:
            if mark not in ("leave", "alarm"):
                raise ValueError(f"{label} — выбери leave или alarm")
            alarms += mark == "alarm"
    return (
        f"Обнаружено {detected}/{total}, подтверждено исправлений {fixed}/{total}, "
        f"ложных срабатываний {alarms}/{total}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    pack = commands.add_parser("export")
    pack.add_argument("out", type=Path)
    pack.add_argument("--seed", type=int, required=True)
    pack.add_argument("--ids", nargs="+")
    commands.add_parser("score").add_argument("out", type=Path)
    args = parser.parse_args()
    if args.action == "export":
        export(args.out, args.seed, args.ids)
    else:
        print(score(args.out))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
