"""Publish complete benchmark records and freeze volatile stage inputs."""

import hashlib
import json
import os
import tempfile


def write_json_exclusive(path, value, *, indent=None):
    """Publish a complete file without replacing an accepted record."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}."
    ) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=indent)
        stream.flush()
        # Linking is atomic and refuses to replace an already published record.
        os.link(stream.name, path)


def resume_stage(path, inputs, compute):
    """Reuse a completed stage with the same JSON inputs, or finish a missing stage.

    Run one worker per stage. Concurrent publishers preserve the first complete
    record, but computation on an empty stage can happen more than once.
    """
    canonical = json.dumps(inputs, sort_keys=True, separators=(",", ":"), allow_nan=False)
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()

    def completed_value():
        record = json.loads(path.read_text(encoding="utf-8"))
        if record["inputs_sha256"] != fingerprint:
            raise ValueError(f"{path.name}: stage inputs changed, use a fresh output directory")
        return record["value"]

    try:
        return completed_value()
    except FileNotFoundError:
        pass

    value = compute()
    try:
        write_json_exclusive(path, {"inputs_sha256": fingerprint, "value": value})
    except FileExistsError:
        return completed_value()
    return value
