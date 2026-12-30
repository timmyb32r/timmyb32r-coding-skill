"""Export the public Transferia leaderboard from a private benchmark directory."""

import argparse
from pathlib import Path

from . import artifacts, catalog, report, runtime


_PARTICIPANTS = ("timmy", "vanilla", "ousterhout")


def publish(source: Path, destination: Path) -> None:
    """Read the frozen plan and report, verify their scores, then replace the public JSON.

    A final report requires a matching completion receipt. A provisional report uses
    the fixed participant order and shows pending stages. Failure preserves the destination.
    """
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("Укажи выходной файл вне каталога прогона")
    plan = artifacts.read_json(source / "plan.json")
    summary = artifacts.read_json(source / "summary.json")
    if summary["complete"]:
        receipt = artifacts.read_json(source / "complete.json")
        if receipt["sha256"] != artifacts.digest(summary):
            raise ValueError("Контрольная сумма итогового отчёта не совпадает")

    tasks = _validate_plan(plan, summary)
    results, totals = _verify_scores(tasks, summary)
    order = [arm for group in summary["ranking"] for arm in group] or _PARTICIPANTS
    public = dict(
        schema=1, model=runtime.MODEL, effort=runtime.EFFORT, complete=summary["complete"],
        profiles={arm: plan["arms"][arm]["sha256"] for arm in order},
        projects=len(tasks), stages=sum(task["stages"] for task in tasks),
        participants=[_participant(arm, totals[arm]) for arm in order],
        tasks=[dict(id=task["id"], stages=task["stages"], results={
            arm: _project(result) for arm, result in results[task["id"]].items()
        }) for task in tasks],
    )
    artifacts.write_json(destination, public)


def _validate_plan(plan, summary):
    tasks = list(catalog._transferia())
    if len(tasks) != 31 or sum(task["stages"] for task in tasks) != 60:
        raise ValueError("Ожидаются 31 проект Transferia и 60 этапов")
    if (artifacts.canonical(plan["tasks"]) != artifacts.canonical(tasks)
            or artifacts.canonical(summary["tasks"]) != artifacts.canonical(tasks)):
        raise ValueError("План и отчёт должны совпадать с каталогом Transferia")
    if (plan["runtime"]["model"], plan["runtime"]["effort"]) != (runtime.MODEL, runtime.EFFORT):
        raise ValueError("Изменились условия сравнения")
    # The frozen plan contains all available profiles. Only the report selects participants.
    if summary["arms"].keys() != set(_PARTICIPANTS):
        raise ValueError("Нужны ровно три участника Transferia")
    for arm in _PARTICIPANTS:
        for field in ("name", "sha256"):
            if summary["arms"][arm][field] != plan["arms"][arm][field]:
                raise ValueError("Профиль участника отличается от плана")
    return tasks


def _verify_scores(tasks, summary):
    # Rebuild the report's chains from receipts. Pending rows stand for absent receipts.
    rows = []
    for participants in summary["results"].values():
        for result in participants.values():
            rows.extend(row for row in result["stages"] if row["status"] != "pending")
    arms = summary["arms"]
    chains, missing = report._collect(tasks, arms, rows)
    for name, diagnostic in summary["diagnostics"].items():
        if diagnostic["status"] == "pending":
            missing.append({"diagnostic": name})
    results = {
        task: {arm: report._result(chain) for arm, chain in participants.items()}
        for task, participants in chains.items()
    }
    # JSON sorts profile keys, while the report lists missing stages in run order.
    expected_missing = sorted(map(artifacts.canonical, missing))
    if (summary["complete"] is not (not missing)
            or sorted(map(artifacts.canonical, summary["missing"])) != expected_missing
            or artifacts.canonical(summary["results"]) != artifacts.canonical(report._json_results(results))):
        raise ValueError("Результаты проектов или список ожидающих этапов расходятся с отчётом")

    totals = {arm: report._scores(results, arm) for arm in arms}
    for field in ("families", "suites"):
        if artifacts.canonical(summary[field]) != artifacts.canonical({"transferia": totals}):
            raise ValueError("Итоги Transferia расходятся с результатами проектов")
    for arm, scores in totals.items():
        recorded = {key: arms[arm][key] for key in scores}
        if artifacts.canonical(recorded) != artifacts.canonical(scores):
            raise ValueError("Итоги участника расходятся с результатами проектов")
    if summary["ranking"] != (report._ranking(totals) if not missing else []):
        raise ValueError("Порядок участников расходится с итогами")
    return results, totals


def _participant(arm, totals):
    counts = totals["by_status"]
    return dict(id=arm, passed=totals["passed"], design=totals["design"],
                stages_passed=counts.get("passed", 0), blocked=counts.get("blocked", 0),
                failed=counts.get("failed", 0), skipped=counts.get("skipped", 0),
                pending=counts.get("pending", 0))


def _project(result):
    statuses = [row["status"] for row in result["stages"]]
    # A missing stage leaves the verdict open. A blocked stage explains later skips.
    status = next((name for name in ("pending", "blocked", "failed", "skipped") if name in statuses), "passed")
    score = result["design"]
    project = dict(passed=result["passed"] is True, design=float(score) if score is not None else None,
                   stages_passed=statuses.count("passed"), status=status)
    if not project["passed"] and all(row.get("design") for row in result["stages"]):
        scores = [row["design"]["score"] for row in result["stages"]]
        project["diagnostic_design"] = sum(scores) / len(scores)
    return project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        publish(args.source, args.destination)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # A malformed private field can contain arbitrary source text.
        parser.error("Проверь план, отчёт, подтверждение итогов и путь вывода")


if __name__ == "__main__":
    main()
