"""Reconstruct the exact pre-experiment profiles from the historical base and V2 delta."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tomllib

SOURCE = Path(__file__).resolve().parent
REPO = SOURCE.parents[1]
BASE = "29e04dcf0b8351154d07439e44bd5af3401d9623"
GUIDANCE_PATHS = (
    "skills/timmy-code-style/SKILL.md",
    "skills/timmy-posd/SKILL.md",
    "skills/timmy-code-style/references/python.md",
    "skills/timmy-posd/references/other.md",
)


def historical_text(path):
    return subprocess.check_output(
        ["git", "-C", str(REPO), "show", f"{BASE}:{path}"], encoding="utf-8"
    )


def packet(guidance, rules):
    return {
        "guidance": guidance,
        "rules": rules,
        "guidance_sha256": hashlib.sha256(guidance.encode()).hexdigest(),
    }


def build_profiles():
    previous = "\n\n".join(historical_text(path) for path in GUIDANCE_PATHS)
    rules = {
        key: {"A": rule["A"]}
        for key, rule in tomllib.loads(historical_text("tools/rules.toml")).items()
        if isinstance(rule, dict) and isinstance(rule.get("A"), str)
    }
    delta = json.loads((SOURCE / "v2_delta.json").read_text())
    cues = json.loads((SOURCE / "cues.json").read_text())
    marker = "## Index\n"
    v2 = delta["core_before_index"] + marker + previous.split(marker, 1)[1]
    current_rules = {**rules, **delta["rules"]}

    def add_cue(guidance, cue):
        return guidance.replace("\n## Index\n", "\n" + cue + "\n\n## Index\n", 1)

    return {
        "previous": packet(previous, rules),
        "v2": packet(v2, current_rules),
        "contract": packet(add_cue(previous, cues["contract"]), current_rules),
        "checklist": packet(add_cue(v2, cues["checklist"]), current_rules),
    }


def frozen_profiles():
    profiles = build_profiles()
    data = json.dumps(profiles, ensure_ascii=False, indent=2).encode("utf-8")
    expected = json.loads((SOURCE / "frozen_inputs.json").read_text())
    if hashlib.sha256(data).hexdigest() != expected["profiles_file_sha256"]:
        raise ValueError("Reconstructed profiles differ from experiment input")
    return data


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_bytes(frozen_profiles())


if __name__ == "__main__":
    main()
