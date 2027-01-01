"""Start a complete run, or resume the active one without changing its inputs."""

import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description="Сравнение скиллов через Codex")
    parser.add_argument("--transferia", action="store_true", help="Только проекты Transferia")
    parser.add_argument("--skills", help="Имена участников Transferia через пробел")
    parser.add_argument("--pause", action="store_true", help="Остановить выдачу новых вызовов Transferia")
    args = parser.parse_args()
    if args.pause and (not args.transferia or args.skills is not None):
        parser.error("--pause доступен только с --transferia без --skills")
    if args.skills is not None and not args.transferia:
        parser.error("--skills доступен только с --transferia")
    home = Path.home() / ".local/share/timmy-benchmarks"
    root = Path(os.environ.get("TIMMY_BENCHMARK_HOME", home)).expanduser().absolute()
    sources = root / "sources"
    # The diagnostic modules resolve their source directories at import time.
    os.environ.setdefault("TIMMY_DIAGNOSTIC_SOURCES", str(sources))
    os.environ.setdefault("TIMMY_TRANSFERIA_SOURCE", str(sources / "transferia.git"))
    os.environ.setdefault("TIMMY_SCB_SOURCE", str(sources / "scb"))
    os.environ.setdefault("TIMMY_SCB_CLARIFICATIONS", "v4")
    os.environ.setdefault("TIMMY_SCB_IMAGE", "timmy-full-scb:20261227")
    os.environ.setdefault("TIMMY_FULL_GO_IMAGE", "timmy-full-go:1.27.1")
    os.environ.setdefault("TIMMY_FULL_PYTHON_IMAGE", "python:3.15.2")
    os.environ.setdefault("TIMMY_FULL_POSTGRES_IMAGE", "timmy-full-postgres:16-wal2json")
    if (sources / "kind").is_dir():
        os.environ.setdefault("TIMMY_FULL_KIND_ROOT", str(sources / "kind"))

    from . import catalog, records, run, runtime

    runs = root / ("leaderboard-transferia" if args.transferia else "runs")
    if args.pause:
        try:
            records.request_pause(runs)
        except RuntimeError as error:
            parser.error(str(error))
        print("Пауза запрошена. Дождись сохранения активных вызовов и завершения прогона.")
        return 0
    with records.locked(runs, pausable=args.transferia):
        output = runs if args.transferia else records.current(runs)
        print(f"Отчёт {output / 'report.md'}", flush=True)
        local = runtime.Runtime.local(output)
        os.environ.setdefault("DOCKER_HOST", local.docker)
        os.environ["TIMMY_TRANSFERIA_GO_IMAGE"] = catalog.transferia.image()
        skills = args.skills.split() if args.skills is not None else None
        return run.evaluate(output, local, transferia=args.transferia, skills=skills)


if __name__ == "__main__":
    sys.exit(main())
