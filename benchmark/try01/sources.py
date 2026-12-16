"""Read-only, pinned instruction bundles. Nothing from upstream is executed."""

import hashlib
import json
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENTRANTS = json.loads((HERE / "entrants.json").read_text())
DIGESTS = json.loads((HERE / "instructions.lock.json").read_text())
EXTRA = [
    "skills/timmy-posd/SKILL.md",
    "skills/timmy-code-style/references/python.md",
    "skills/timmy-posd/references/other.md",
    "skills/timmy-code-style/references/go.md",
    "skills/timmy-posd/references/go.md",
]


def verified(rev, path, data):
    if hashlib.sha256(data).hexdigest() != DIGESTS[rev + "/" + path]:
        raise ValueError(f"Unexpected instruction digest for {path}")
    return data


def prepare(cache: Path):
    for key, (_, repo, rev, filename) in ENTRANTS.items():
        if not filename:
            continue
        for path in [filename] + (EXTRA if key == "timmy" else []):
            dest = cache / rev / path
            if dest.is_file():
                verified(rev, path, dest.read_bytes())
                continue
            url = f"https://raw.githubusercontent.com/{repo}/{rev}/{path}"
            data = subprocess.check_output(
                ["curl", "-fsSL", "--retry", "2", url], timeout=60
            )
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(verified(rev, path, data))


def bundle(cache, entrant, task):
    _, _, rev, filename = ENTRANTS[entrant]
    if not filename:
        return ""
    paths = [filename]
    if entrant == "timmy":
        paths.extend([EXTRA[0], *(EXTRA[3:] if task == "C" else EXTRA[1:3])])
    return "\n\n".join(
        verified(rev, path, (cache / rev / path).read_bytes()).decode()
        for path in paths
    )
