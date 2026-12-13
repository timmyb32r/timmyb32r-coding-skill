"""Сверить новые исправления с прежними и отделить смену оценок от смены кода."""

import argparse
import runpy
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN = runpy.run_path(str(HERE / "experiment.py"))
READ = RUN["read"]
SAVE = RUN["save"]
FOCUS = ("O04", "E05", "C07", "I02", "N05", "D28", "D29", "OG01")


@dataclass(frozen=True)
class Grades:
    original: str
    previous: str
    current: str

    def trace(self):
        return " → ".join((self.original, self.previous, self.current))


def restore(directory, groups, observed, retest):
    # В репозитории хранится только один экземпляр старых ответов.
    # Оба отпечатка берём из архива, чтобы score проверял их при восстановлении.
    for file in ("input.txt", "blind.json"):
        SAVE(directory / file, READ(retest / file))
    sources = {"base": observed / "style", "style": retest / "style"}
    for panel in RUN["PANELS"]:
        sources[panel.marks] = retest / panel.marks
    for target, source in sources.items():
        (directory / target).mkdir()
        for name in groups:
            SAVE(directory / target / name, READ(source / name))
    (directory / "exam").mkdir()
    for name, group in groups.items():
        SAVE(directory / "exam" / name, RUN["prompt"](group))
    for panel in RUN["PANELS"]:
        (directory / panel.packets).mkdir()
        version = RUN["comparison_version"](retest)
        packets = RUN["prepare_judging"](directory, groups, panel, version=version)
        for name, text in packets.items():
            SAVE(directory / panel.packets / name, text)


def compare(directory, groups, observed, retest):
    restore(directory, groups, observed, retest)
    results = []
    for panel in RUN["PANELS"]:
        original = RUN["score"](observed, groups, panel)
        revised = RUN["score"](directory, groups, panel, snapshot=retest)
        results.append(
            {
                key: Grades(original[key]["style"], pair["base"], pair["style"])
                for key, pair in revised.items()
            }
        )
    return results


def changes(rows, field):
    differences = {}
    for key, grades in sorted(rows.items()):
        before = getattr(grades, field)
        if before != grades.current:
            differences.setdefault(f"{before} → {grades.current}", []).append(key)
    return differences


def check_regressions(*panels):
    rank = {"M": 0, "P": 1, "F": 2}
    failures = set()
    for rows in panels:
        for key, grades in rows.items():
            previous = max(rank[grades.original], rank[grades.previous])
            if rank[grades.current] < previous:
                failures.add(key)
            if key in FOCUS and grades.current != "F":
                failures.add(key)
    if failures:
        raise ValueError(
            "Проверь регрессии и целевые задачи — " + ", ".join(sorted(failures))
        )


def summary(main, audit):
    for title, rows in (("Основная оценка", main), ("Повторная оценка", audit)):
        print(title)
        for label, field in (
            ("В первом опыте", "original"),
            ("Прежний ответ в новой паре", "previous"),
            ("Новое решение", "current"),
        ):
            counts = Counter(getattr(grades, field) for grades in rows.values())
            print(f"{label} —", " ".join(f"{mark}={counts[mark]}" for mark in "FPM"))
        for label, field in (
            ("К первому опыту", "original"),
            ("В новой паре", "previous"),
        ):
            transitions = changes(rows, field)
            print(label if transitions else f"{label} — без изменений")
            for transition, keys in sorted(transitions.items()):
                print(f"  {transition} ({len(keys)})", " ".join(keys))
    print("Первый опыт → переоценка старого ответа → новый ответ. Основная / повторная")
    for key in FOCUS:
        print(key, main[key].trace(), "/", audit[key].trace())


def table(groups, main, audit, run="retest"):
    version = "промежуточной" if run == "intermediate" else "новой"
    lines = [
        f"# Сравнение первой и {version} редакций скиллов",
        "",
        "Номер правила ведёт к заданию, оценки — к ответам. В каждой ячейке сначала основная оценка, затем повторная. F — принято, P — частично, M — пропуск.",
        "",
        "«Первый опыт» показывает [исходные оценки](results.md). Новые проверяющие заново оценили тот же ответ рядом с новым. В последних двух столбцах указано, чей ответ стоял на месте X. У N05 сохранены оценки проверяющих с [известной ошибкой](../../docs/results.md#repair).",
        "",
        "| Правило | № | Первый опыт | Прежний ответ | Новый ответ | Основная | Повторная |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, group in groups.items():
        for number, case in group.items():
            key = case.key
            cells = [case.report_link(), number]
            for field, source in (
                ("original", "observed"),
                ("previous", "observed"),
                ("current", run),
            ):
                marks = f"{getattr(main[key], field)} / {getattr(audit[key], field)}"
                cells.append(f"[{marks}]({source}/style/{name}#{number})")
            for panel in RUN["PANELS"]:
                first = "прежний" if panel.order(number)[0] == "base" else "новый"
                cells.append(f"[X={first}]({run}/{panel.marks}/{name})")
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--intermediate", action="store_true", help="Сравнить с промежуточной версией"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--id", type=str.upper)
    mode.add_argument("--table", action="store_true")
    mode.add_argument(
        "--check",
        action="store_true",
        help="Завершиться с ошибкой при падении оценки или неполном решении целевой задачи",
    )
    args = parser.parse_args()
    args.id = RUN["HISTORY"]["historical_id"](args.id)
    run = "intermediate" if args.intermediate else "retest"
    path = HERE / ("intermediate.md" if args.intermediate else "changes.md")
    cases = RUN["historical_cases"](RUN["read_cases"](), args.id)
    groups = RUN["packets"](cases)
    with tempfile.TemporaryDirectory() as work:
        directory = Path(work)
        primary, audit = compare(directory, groups, RUN["OBSERVED"], HERE / run)
        report = table(groups, primary, audit, run)
        if args.table:
            print(report, end="")
            return
        if READ(path) != report:
            raise ValueError(f"Проверь таблицу {path.name}")
        if args.id is None:
            summary(primary, audit)
            if args.check:
                check_regressions(primary, audit)
            return
        if args.id not in primary:
            parser.error(f"Нет теста {args.id}")
        print("Первый опыт → переоценка старого ответа → новый ответ")
        print(primary[args.id].trace(), "/", audit[args.id].trace())
        print("base — прежняя редакция, style — новая")
        RUN["show_case"](directory, groups, args.id)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
