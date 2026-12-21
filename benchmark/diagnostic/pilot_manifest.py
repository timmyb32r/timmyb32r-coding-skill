"""Emit the pilot manifest before the first paid generation.

Freezes the full stand fingerprint — ``gate.py``, ``slop.py``, the pinned
corpus digest, the resolved image IDs and the gate driver —
together with the decision rules in ``pilot12.md`` and TODO.md. Run once before
generation and keep the file outside the repository; later runs verify that
the fingerprint did not change between the variants of a comparison.
This file fingerprints only the stand; the run manifest records the client,
its endpoint, the model and the CLI version.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gate
import slop

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "try01"))
import model  # noqa: E402

def digest_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest_tree(root: Path, prefix: str, runner: dict) -> None:
    """Hash every regular file under ``root`` with a stable relative key.

    Service files (``__pycache__``, ``.DS_Store``, editor backups) are
    excluded so a manifest taken on one machine verifies on a clean checkout.
    """
    if not root.is_dir():
        raise RuntimeError(f"Runner fixture directory missing: {root}")
    excluded_parts = {"__pycache__", ".DS_Store"}
    for path in sorted(root.rglob("*")):
        if (path.is_file() and not (set(path.parts) & excluded_parts)
                and not path.name.endswith(("~", ".tmp"))):
            runner[f"{prefix}{path.relative_to(root).as_posix()}"] = digest_file(path)


def tool_versions() -> dict[str, str]:
    """Host tools the author pipeline uses; missing tools are recorded too."""
    versions: dict[str, str] = {"python": sys.version.split()[0]}
    version_tool, *version_args = model.version_command()
    for tool, arguments in [("go", ["version"]), ("ruff", ["--version"]), (version_tool, version_args)]:
        try:
            output = subprocess.check_output(
                [tool, *arguments], stderr=subprocess.STDOUT, text=True, timeout=30,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            versions[tool] = "unavailable"
        else:
            lines = output.splitlines()
            versions[tool] = lines[0][:200] if lines else "(empty output)"
    return versions


def digest_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def plan_rules_slice(todo: Path) -> str:
    """The frozen decision-rules section of TODO.md.

    The slice runs from the ``## 8.`` heading to the next ``## `` heading.
    Checkbox states are normalized (``[x]`` counts as ``[ ]``), so marking a
    rule done does not invalidate the preregistered text; editing the rules
    themselves does. Sections after 8 are not part of the preregistration.
    """
    lines = todo.read_text(encoding="utf-8").splitlines()
    start = None
    for index, line in enumerate(lines):
        if re.fullmatch(r"## 8\..*", line):
            start = index
            break
    if start is None:
        raise ValueError("TODO.md has no decision-rules section 8")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    return "\n".join(
        re.sub(r"^- \[x\] ", "- [ ] ", line) for line in lines[start:end]
    )


def emit() -> dict:
    """Compute the current fingerprint; callers write it to the run directory.

    The host tool versions (python, go, ruff, and the client CLI: codex or claude)
    and the ``schema`` field are
    part of the fingerprint and are verified: the author pipeline must not
    silently change between variants. The runner
    digests cover the author pipeline of the first comparison; the plan
    digest pins the preregistered rules text itself.
    """
    directory = Path(__file__).resolve().parent
    corpus = slop.verify_source()
    images = slop.pin_images(True, families=None)
    # The runner set mirrors diagnostic.provenance: every module whose change
    # alters the author protocol, the grading path or the comparison inputs.
    runner = {}
    for name in ("diagnostic.py", "preflight.py", "retry_delta.py", "exercises.py",
                 "go_compile.py", "compare_full.py", "grade_result.py",
                 "feedback_inputs.py", "feedback_run.py", "feedback_report.py", "feedback_spec.md",
                 "public_witness.py", "public_witness_driver.py", "public_witness_bank.py",
                 "witness_methods_bank.py", "witness_methods_driver.py", "witness_methods_scenario.py",
                 "witness_methods_execution.py", "witness_methods_statistics.py",
                 "public_feedback_metrics.py", "slop_clarifications.py"):
        runner[name] = digest_file(directory / name)
    try01 = directory.parent / "try01"
    for name in ("model.py", "judging.py", "benchmark_checkpoint.py", "fx.py",
                 "isolation.py", "scb.py"):
        runner[f"try01_{name}"] = digest_file(try01 / name)
    digest_tree(try01 / "fx", "try01_fx_", runner)
    runner["try05_python_grade.py"] = digest_file(directory.parent / "try05" / "python_grade.py")
    digest_tree(directory.parent.parent / "bench" / "transferia",
                "transferia_", runner)
    runner["try01_quota.py"] = digest_file(try01 / "quota.py")
    return {
        "schema": 1,
        "stand": {
            "gate_sha256": digest_file(directory / "gate.py"),
            "gate_runner_sha256": digest_file(directory / "gate_runner.py"),
            "manifest_sha256": digest_file(directory / "pilot_manifest.py"),
            "slop_sha256": digest_file(directory / "slop.py"),
            "slop_clarifications": slop.clarification_provenance(),
            "stand_check_sha256": digest_file(directory / "stand_check.py"),
            "corpus_sha256": corpus,
            "image_ids": images,
            "tool_versions": tool_versions(),
        },
        "runner": runner,
        "plan_pilot12_sha256": digest_file(directory / "pilot12.md"),
        "plan_rules_sha256": digest_text(plan_rules_slice(
            Path(__file__).resolve().parent.parent.parent / "TODO.md")),
    }


def verify(manifest: dict) -> list[str]:
    """Recompute the fingerprint and list the fields that diverged."""
    current = emit()
    if not isinstance(manifest, dict):
        return ["manifest shape differs"]
    return [f"{key} differs" for key in sorted(manifest.keys() | current.keys())
            if key not in manifest or key not in current or manifest[key] != current[key]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["emit", "verify"])
    parser.add_argument("manifest", type=Path,
                        help="manifest file outside the repository")
    arguments = parser.parse_args()
    if arguments.command == "emit":
        manifest = emit()
        target = arguments.manifest.resolve()
        repository = Path(__file__).resolve().parent.parent.parent
        if target.is_relative_to(repository):
            print("Keep the manifest outside the repository", file=sys.stderr)
            return 2
        if target.exists():
            print(f"Manifest already exists: {target}; a fingerprint is never rebased",
                  file=sys.stderr)
            return 2
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if oct(target.parent.stat().st_mode & 0o777) != "0o700":
            print(f"Manifest directory must be private (0700): {target.parent}",
                  file=sys.stderr)
            return 2
        payload = json.dumps(manifest, indent=1, sort_keys=True) + "\n"
        temporary = target.with_name(target.name + f".tmp-{os.getpid()}")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, 0o600)
            try:
                os.link(temporary, target)
            except FileExistsError:
                print(f"Manifest already exists: {target}; a fingerprint is never rebased",
                      file=sys.stderr)
                return 2
        finally:
            temporary.unlink(missing_ok=True)
        print(f"Manifest written to {target}")
        return 0
    recorded = json.loads(arguments.manifest.read_text(encoding="utf-8"))
    problems = verify(recorded)
    if problems:
        for problem in problems:
            print(f"MANIFEST DIVERGED: {problem}")
        return 1
    print("Manifest fingerprint matches the current stand.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
