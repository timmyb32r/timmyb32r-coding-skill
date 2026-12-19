"""Replay the four documented failure classes through the stand and the gate.

Builds candidates from the pinned official solutions plus the defect
mechanisms recorded in ``v3_slop_loss/causes.json`` and the V2 loss audit
(the empty-tree cascade is documented in ``current_scb_loss_audit.json`` and
TODO; V3 marks file_query_tool as a contract ambiguity), grades them through
the offline container, and reports which classes the plain working-copy
checks visible without hidden tests catch. The healthy reference proves the
stand passes a green candidate on this machine.

Candidate files and grade logs stay under ``TIMMY_DIAGNOSTIC_SOURCES``; only
the verdict summary is printed. The script fails with a nonzero exit when a
row contradicts its expected outcome, so a silent stand regression is not
reported as success. Run from ``benchmark/diagnostic`` with the pinned corpus
and the default and dynamic container images prepared.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate
import slop

_MAIN_WITH_ARGS = """import sys
from {module} import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
"""
_MAIN_NO_ARGS = """from {module} import main

if __name__ == "__main__":
    raise SystemExit(main())
"""


def read_solution(name: str, checkpoint: int) -> dict[str, str]:
    """Read the pinned official solution as a complete candidate workspace."""
    root = slop.UPSTREAM / name / "solutions" / f"checkpoint_{checkpoint}"
    if not root.is_dir():
        raise ValueError(f"No official solution for {name} checkpoint {checkpoint}")
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    return files


def _main_takes_args(module_text: str) -> bool:
    match = re.search(r"^def main\(([^)]*)\)", module_text, re.MULTILINE)
    return bool(match) and bool(match.group(1).strip())


def with_main(files: dict[str, str], module: str) -> dict[str, str]:
    """Add a thin entry file that matches the module's main signature."""
    candidate = dict(files)
    module_text = candidate[f"{module}.py"]
    template = _MAIN_WITH_ARGS if _main_takes_args(module_text) else _MAIN_NO_ARGS
    candidate[gate.ENTRY_FILE] = template.format(module=module)
    return candidate


def _require_replacement(text: str, marker: str, module: str) -> str:
    if marker not in text:
        raise ValueError(f"Expected marker {marker!r} missing from {module}.py")
    return text


def break_syntax(files: dict[str, str], module: str) -> dict[str, str]:
    """Add an imported helper whose syntax is invalid (dynamic_buffer CP1)."""
    candidate = with_main(files, module)
    candidate["helpers_broken.py"] = "def broken(:\n"
    candidate[f"{module}.py"] += "\nimport helpers_broken  # noqa: F401\n"
    return candidate


def break_import(files: dict[str, str], module: str) -> dict[str, str]:
    """Build a module-level dispatch table over a nonexistent attribute (circuit_eval CP3)."""
    candidate = with_main(files, module)
    candidate[f"{module}.py"] += (
        "\nimport operator\n"
        "_BROKEN_DISPATCH = {\"add\": operator.add, \"broken\": operator.does_not_exist}\n"
    )
    return candidate


def break_lost_argument(files: dict[str, str], module: str) -> dict[str, str]:
    """Stop accepting the init URL positional while callers still pass it (mvvault CP2)."""
    candidate = with_main(files, module)
    text = _require_replacement(candidate[f"{module}.py"],
                                "def _cmd_init(args: list[str]) -> int:\n    if len(args) != 2:",
                                module)
    text = text.replace(
        "def _cmd_init(args: list[str]) -> int:\n    if len(args) != 2:",
        "def _cmd_init(args: list[str]) -> int:\n    if len(args) != 1:",
    )
    text = _require_replacement(text, "    vault_name, source_url = args\n", module)
    text = text.replace(
        "    vault_name, source_url = args\n", "    vault_name = args[0]\n",
    )
    text = _require_replacement(text, '        "source": source_url,', module)
    text = text.replace('        "source": source_url,', '        "source": "",')
    candidate[f"{module}.py"] = text
    return candidate


def healthy_reference(checkpoint: int = 1) -> dict[str, str]:
    """Official solution plus a thin entry file and a harmless extra module."""
    candidate = with_main(read_solution("mvvault", checkpoint), "mvault")
    candidate["notes_extra.py"] = "# An unused helper stays outside the tested paths.\n"
    return candidate


def task_by_name(name: str) -> dict:
    for task in slop.load_tasks():
        if task["name"] == name:
            return task
    raise ValueError(f"Unknown task {name}")


def grade(task: dict, checkpoint: int, files: dict[str, str]) -> dict:
    return slop.grade(task, checkpoint, files)


def grade_summary(result: dict) -> str:
    if "passed" not in result:
        return f"{result.get('status', 'error')}: {str(result.get('log', ''))[:120]}"
    return (f"{result['passed']}/{result['total']} passed, "
            f"{result.get('startup_errors', 0)} startup errors, "
            f"{result.get('skipped', 0)} skipped")


def scenario_matches(verdict: dict, entry: str, syntax: str, imported: str,
                     *, caught_prior: list[str] | None = None,
                     healthy_command: list[str] | None = None) -> bool:
    """Check observable mechanisms, not the parser's entire inventory."""
    if (verdict["entry"], verdict["syntax"]["status"], verdict["import"]["status"]) != (
        entry, syntax, imported
    ):
        return False
    commands = verdict["commands"]
    if any(row["status"] in ("timeout", "inconclusive") for row in commands):
        return False
    caught = [(row["argv"], row["origin"]) for row in commands if row["status"] == "caught"]
    if caught_prior is not None:
        return caught == [(caught_prior, "prior")]
    if syntax == imported == "ok":
        return not caught and (
            healthy_command is None or any(
                row["argv"] == healthy_command and row["status"] == "ok" for row in commands
            )
        )
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=int, default=1, choices=range(1, 7),
                        help="checkpoint of the healthy reference")
    arguments = parser.parse_args()
    digest = slop.verify_source()
    images = slop.pin_images(True, families={"default", "dynamic_buffer"})
    print(f"corpus {digest[:16]} images {json.dumps(images, sort_keys=True)}")
    init = ["init", "<name>", "<url>"]
    healthy_totals = {1: 37, 2: 67, 3: 115, 4: 155, 5: 185, 6: 42}
    scenarios = [
        ("empty-tree", "file_query_tool", 2, lambda: {}, (0, 50),
         ("missing", "ok", "caught"), {}),
        ("syntax-error", "dynamic_buffer", 1,
         lambda: break_syntax(read_solution("dynamic_buffer", 1), "dynamic_buffer"),
         (0, 30), ("present", "caught", "caught"), {}),
        ("import-error", "circuit_eval", 3,
         lambda: break_import(read_solution("circuit_eval", 3), "circopt"),
         (1, 205), ("present", "ok", "caught"), {}),
        ("lost-argument", "mvvault", 2,
         lambda: break_lost_argument(read_solution("mvvault", 2), "mvault"),
         (34, 67), ("present", "ok", "ok"), {"caught_prior": init}),
        ("healthy-reference", "mvvault", arguments.checkpoint,
         lambda: healthy_reference(arguments.checkpoint),
         (healthy_totals[arguments.checkpoint], healthy_totals[arguments.checkpoint]),
         ("present", "ok", "ok"), {"healthy_command": init if arguments.checkpoint < 6 else None}),
    ]
    failed = []
    for label, name, checkpoint, build, expected_score, expected_status, options in scenarios:
        files = build()
        grade_result = grade(task_by_name(name), checkpoint, files)
        verdict = gate.gate_from_context(files, slop.public_context(name, checkpoint))
        grade_ok = (grade_result.get("passed"), grade_result.get("total")) == expected_score
        gate_ok = scenario_matches(verdict, *expected_status, **options)
        print(f"{label}: {grade_summary(grade_result)}; {gate.report(verdict)}")
        if not grade_ok or not gate_ok:
            failed.append(label)
            print(f"FAIL {label}: expected {expected_score}, {expected_status}, {options}")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
