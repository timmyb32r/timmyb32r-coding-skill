"""Compare complete reruns of the same offline leaderboard using a frozen manifest."""

import argparse
import json
import os
import random
import sys
import tempfile
from itertools import product
from math import isclose
from pathlib import Path
from stat import S_IMODE, S_IRUSR, S_ISREG, S_IWUSR
from statistics import mean

TRY01 = Path(__file__).resolve().parents[1] / "try01"
sys.path.insert(0, str(TRY01))
import report
import scoring

PROFILES = ("timmy", "api", "vanilla")
ATTEMPTS = ("r1", "r2", "r3")
METRICS = ("total", "correctness", "architecture", "readability", "reliability", "tests")
CHECKS = ("compiled", "passed", "own", "external", "both")
VERDICTS = ("timmy", "challenger", "tie", "inconclusive")
SAMPLES = 20_000
SEED = 62017


def _validate_pair(row):
    votes = row["votes"]
    if len(votes) != 2 or {type(vote["challenger_first"]) for vote in votes} != {bool}:
        raise ValueError("Expected two ballots with a declared order")
    if len({vote["challenger_first"] for vote in votes}) != 2:
        raise ValueError("Expected opposite ballot orders")
    if any(vote["winner"] not in VERDICTS[:3] for vote in votes):
        raise ValueError("Unknown winner")
    if row["verdict"] != report.verdict(votes):
        raise ValueError("Verdict differs from the ballots")


def direct_verdict(votes):
    """Decode anonymous X/Y choices and require agreement in both directions."""
    if len(votes) != 2 or {vote["x"] for vote in votes} != {"old", "new"}:
        raise ValueError("Expected both presentations of the same pair")
    decoded = []
    for vote in votes:
        choice = vote["choice"]
        if choice not in ("X", "Y", "tie"):
            raise ValueError("Unknown anonymous choice")
        other = "new" if vote["x"] == "old" else "old"
        decoded.append({"winner": {"X": vote["x"], "Y": other, "tie": "tie"}[choice]})
    return report.verdict(decoded)


def score(checks, review):
    """Reuse the leaderboard weights and cap for the counted-checks format."""
    total, passed = checks["total"], checks["passed"]
    if type(total) is not int or type(passed) is not int or not 0 <= passed <= total or total <= 0:
        raise ValueError("Invalid check count")
    for flag in ("compiled", "selftest", "startup_fatal"):
        if type(checks.get(flag, False)) is not bool:
            raise ValueError(f"Invalid grade flag: {flag}")
    grades = {
        "first": {index: index < passed for index in range(total)},
        "compiled": checks["compiled"],
        "selftest": checks["selftest"],
        "startup_fatal": checks.get("startup_fatal", False),
    }
    return scoring.score(grades, review)


def _validate_row(row, total):
    checks = row["checks"]
    if type(checks["total"]) is not int or checks["total"] != total:
        raise ValueError("External check count differs from the manifest")
    passed = checks["passed"]
    if type(passed) is not int or not 0 <= passed <= total:
        raise ValueError("Invalid external pass count")
    if type(checks["compiled"]) is not bool or type(checks["selftest"]) is not bool:
        raise ValueError("Missing build or own test result")
    if not checks["compiled"] and (passed or checks["selftest"] or row["total"]):
        raise ValueError("Unbuilt submission has a passing result")
    if "failures" in checks:
        failures = checks["failures"]
        if not isinstance(failures, list) or len(set(failures)) != len(failures) or passed + len(failures) != total:
            raise ValueError("Failure list disagrees with externally checked cases")
    for field in METRICS:
        value = row[field]
        if type(value) not in (int, float) or not 0 <= value <= 100:
            raise ValueError(f"Invalid score: {field}")
    correctness = 100 * passed / total
    if not isclose(row["correctness"], correctness, abs_tol=1e-8):
        raise ValueError("Correctness differs from the external pass ratio")
    if not checks["selftest"] and row["tests"] != 0:
        raise ValueError("Failed own tests received test score")
    startup_fatal = checks.get("startup_fatal", False)
    if type(startup_fatal) is not bool:
        raise ValueError("Invalid startup outcome")
    metrics = {field: row[field] for field in METRICS if field != "total"}
    metrics["correctness"] = correctness
    expected = scoring.total(metrics, compiled=checks["compiled"], startup_fatal=startup_fatal)
    if not isclose(row["total"], expected, abs_tol=1e-8):
        raise ValueError("Total differs from the weighted score")
    if "review" in row:
        recalculated = score(checks, row["review"])
        if any(not isclose(row[field], recalculated[field], abs_tol=1e-8) for field in METRICS):
            raise ValueError("Published scores differ from the recorded grade and review")
    if row["mode"] == "timmy":
        if "votes" in row or "verdict" in row:
            raise ValueError("Unexpected baseline ballot")
    else:
        _validate_pair(row)


def _records(rows, cases):
    expected = set(product(cases, PROFILES, ATTEMPTS))
    accepted = {}
    for row in rows:
        key = (row["task"], row["mode"], row["attempt"])
        if key not in expected or key in accepted:
            raise ValueError(f"Extra or duplicate result: {key}")
        _validate_row(row, cases[row["task"]])
        accepted[key] = row
    if accepted.keys() != expected:
        raise ValueError(f"Missing results: {sorted(expected - accepted.keys())}")
    return accepted


def _summary(rows):
    checks = [row["checks"] for row in rows]
    full = [entry for entry in checks if entry["passed"] == entry["total"]]
    return {
        **{field: mean(row[field] for row in rows) for field in METRICS},
        "compiled": sum(entry["compiled"] for entry in checks),
        "passed": sum(entry["passed"] for entry in checks),
        "own": sum(entry["selftest"] for entry in checks),
        "external": len(full),
        "both": sum(entry["selftest"] for entry in full),
        **{verdict: sum(row.get("verdict") == verdict for row in rows) for verdict in VERDICTS},
    }


def bootstrap95(deltas):
    rng = random.Random(SEED)
    sample_means = sorted(mean(rng.choices(deltas, k=len(deltas))) for _ in range(SAMPLES))
    tail = SAMPLES // 40
    return [sample_means[tail - 1], sample_means[SAMPLES - tail - 1]]


def _change(before, after, aggregate, *, estimate=False):
    deltas = [new - old for old, new in zip(before, after, strict=True)]
    improved = sum(value > 1e-8 for value in deltas)
    regressed = sum(value < -1e-8 for value in deltas)
    result = {
        "before": aggregate(before),
        "after": aggregate(after),
        "delta": aggregate(deltas),
        "improved": improved,
        "regressed": regressed,
        "unchanged": len(deltas) - improved - regressed,
    }
    if estimate:
        result["bootstrap95"] = bootstrap95(deltas)
    return result


def compare(before, after, cases):
    """Pair rows by task, participant and attempt before calculating any change."""
    if not cases or any(type(total) is not int or total <= 0 for total in cases.values()):
        raise ValueError("Manifest must contain positive denominators for its tasks")
    tasks = sorted(cases)
    summaries = []
    for run in (before, after):
        rows = _records(run, cases)
        summaries.append({
            (mode, task): _summary([rows[task, mode, attempt] for attempt in ATTEMPTS])
            for mode, task in product(PROFILES, tasks)
        })
    earlier, later = summaries
    participants = {}
    for mode in PROFILES:
        results = {}
        for field in (*METRICS, *CHECKS, *VERDICTS):
            if field in VERDICTS and mode == "timmy":
                continue
            results[field] = _change(
                [earlier[mode, task][field] for task in tasks],
                [later[mode, task][field] for task in tasks],
                mean if field in METRICS else sum,
                estimate=field == "total",
            )
        participants[mode] = results
    gaps = {
        mode: _change(
            [earlier["timmy", task]["total"] - earlier[mode, task]["total"] for task in tasks],
            [later["timmy", task]["total"] - later[mode, task]["total"] for task in tasks],
            mean,
            estimate=True,
        )
        for mode in PROFILES[1:]
    }
    return {
        "tasks": len(tasks),
        "bootstrap": {"seed": SEED, "samples": SAMPLES, "unit": "task"},
        "participants": participants,
        "gaps": gaps,
        "timmy": {
            task: {
                metric: _change(
                    [earlier["timmy", task][metric]], [later["timmy", task][metric]], sum
                )
                for metric in ("total", *CHECKS)
            }
            for task in tasks
        },
    }


def _markdown(result):
    lines = [
        f"# Сравнение прогонов на {result['tasks']} задачах",
        "",
        "| Профиль | Было | Стало | Разница |",
        "|---|---:|---:|---:|",
    ]
    for mode, metrics in result["participants"].items():
        total = metrics["total"]
        lines.append(
            f"| {mode} | {total['before']:.2f} | {total['after']:.2f} | {total['delta']:+.2f} |"
        )
    return "\n".join(lines) + "\n"


def write_comparison(old, new, manifest):
    if old.samefile(new):
        raise ValueError("Compare two different run directories")
    result = compare(
        json.loads((old / "evidence.json").read_text(encoding="utf-8")),
        json.loads((new / "evidence.json").read_text(encoding="utf-8")),
        json.loads(manifest.read_text(encoding="utf-8")),
    )
    data = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
    markdown = _markdown(result)
    with tempfile.TemporaryDirectory(dir=new) as directory:
        staged = Path(directory)
        summary = staged / "comparison.md"
        report = staged / "comparison.json"
        summary.write_text(markdown, encoding="utf-8")
        report.write_text(data + "\n", encoding="utf-8")
        for artifact in (summary, report):
            destination = new / artifact.name
            try:
                mode = destination.lstat().st_mode
            except FileNotFoundError:
                mode = None
            if mode is not None:
                if not S_ISREG(mode):
                    raise ValueError(f"{destination.name}: expected a regular output file")
                if not mode & 0o222:
                    raise PermissionError(f"{destination.name}: report is read-only")
                # Verify write access without truncating the accepted report.
                os.close(os.open(destination, os.O_WRONLY))
                artifact.chmod(S_IMODE(mode))
            staged_mode = S_IMODE(artifact.stat().st_mode)
            if mode is not None and staged_mode != S_IMODE(mode):
                raise PermissionError(f"{destination.name}: could not preserve report permissions")
            # The replacement owner needs to read the report and update it on retry.
            owner_access = S_IRUSR | S_IWUSR
            if (staged_mode & owner_access) != owner_access:
                raise PermissionError(f"{destination.name}: replacement owner needs read and write access")
            os.close(os.open(artifact, os.O_RDWR))
        summary.replace(new / summary.name)
        # Publish the canonical report after the derived Markdown summary.
        report.replace(new / report.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("manifest", type=Path, help="Frozen JSON object mapping task to case count")
    args = parser.parse_args()
    write_comparison(args.old, args.new, args.manifest)
