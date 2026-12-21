"""Opt-in, versioned amendments to a pinned benchmark contract."""

import hashlib
import json
import os
from pathlib import Path


PATCH_FILES = {
    version: Path(__file__).with_name(f"slop_clarifications_{version}.json")
    for version in ("v1", "v2")
}
ENVIRONMENT_VARIABLE = "TIMMY_SCB_CLARIFICATIONS"


def active_patch(revision):
    choice = os.environ.get(ENVIRONMENT_VARIABLE, "")
    if not choice:
        return None
    if choice not in PATCH_FILES:
        raise ValueError(f"Unknown {ENVIRONMENT_VARIABLE} value: {choice!r}")
    raw = PATCH_FILES[choice].read_bytes()
    patch = json.loads(raw)
    if patch["version"] != choice or patch["upstream_revision"] != revision:
        raise ValueError("Clarification patch belongs to a different benchmark revision")
    return patch, hashlib.sha256(raw).hexdigest()


def checked_source(path, expected_digest):
    contents = path.read_bytes()
    if hashlib.sha256(contents).hexdigest() != expected_digest:
        raise ValueError(f"Clarification needs review against changed upstream file: {path}")
    return contents


def provenance(upstream, revision):
    active = active_patch(revision)
    if active is None:
        return None
    patch, digest = active
    for task, steps in patch["tasks"].items():
        for number, entry in steps.items():
            checked_source(upstream / task / f"checkpoint_{number}.md", entry["sha256"])
    correction = patch["superseded_test"]
    checked_source(upstream / correction["task"] / correction["path"], correction["sha256"])
    return {"version": patch["version"], "sha256": digest, "upstream_revision": revision}


def additions(upstream, revision, task, number):
    active = active_patch(revision)
    if active is None:
        return ""
    patch, _ = active
    steps = patch["tasks"].get(task)
    if steps is None:
        return ""
    lines = []
    for ordinal in range(1, number + 1):
        entry = steps[str(ordinal)]
        checked_source(upstream / task / f"checkpoint_{ordinal}.md", entry["sha256"])
        lines.extend(f"- Checkpoint {ordinal}: {note['addition']}" for note in entry["notes"])
    if not lines:
        return ""
    return (f"\n\n## Local contract clarification {patch['version']}\n\n"
            "These additions clarify or explicitly supersede earlier requirements. \n"
            + "\n".join(lines) + "\n")


def superseded_test(upstream, revision, task, checkpoint):
    """Return the one corrected module for tar staging, leaving upstream intact."""
    active = active_patch(revision)
    if active is None:
        return None
    patch, _ = active
    correction = patch["superseded_test"]
    if task != correction["task"] or int(checkpoint.removeprefix("checkpoint_")) < correction["from_checkpoint"]:
        return None
    path = correction["path"]
    original = checked_source(upstream / task / path, correction["sha256"])
    # The later checkpoint tests the same inputs with the new event semantics.
    # Keep all other functions in the old module and retain its original file.
    declaration = f"def {correction['function']}(".encode()
    if original.count(declaration) != 1:
        raise ValueError("Cannot find unique superseded test declaration")
    return path, original.replace(declaration, b"def superseded_" + declaration[4:])
