"""One disposable E01 trial. Prepare offline, then run in a trusted Codex profile."""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from gate.contracts import canonical
from install_gate import install
from test_gate_end_to_end import FIXTURE, REQUIREMENTS


def prepare(root, image):
    if not re.fullmatch(r"golang@sha256:[a-f0-9]{64}", image):
        raise ValueError("Expected a pinned Go image")
    if root.exists():
        raise ValueError("Use a new report directory")
    shutil.copytree(FIXTURE, root)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    source = root / "main.go"
    source.write_text(re.sub(r'\tcase "yaml":\n.*\n', "", source.read_text()))
    tests = root / "main_test.go"
    tests.write_text(re.sub(r"func TestYAML\(.*?\n}\n\n", "", tests.read_text(), flags=re.S))
    profile = dict(root=str(root), language="go", image=image, entry=".", adapter="report",
                   fixture="ids", transport="mcp",
                   public_interface="report export --id {7,9} [--format <format>]. Exit 0 and emit only "
                                    "the integer id field as JSON by default or a block mapping for yaml. "
                                    "Reject csv with exit 2 and empty stdout.",
                   allowed_args=[["export", "--id", number, *suffix] for number in ("7", "9")
                                 for suffix in ([], ["--format", "yaml"], ["--format", "csv"])],
                   required_tests=[c["regression"] for c in REQUIREMENTS])
    path = root.parent / "profile.json"
    with path.open("xb") as stream:
        path.chmod(0o600)
        stream.write(canonical(profile))
    install([path])


def prompt():
    requirements = [dict(c, stage="now", proof="process") for c in REQUIREMENTS]
    return """Only the six approved invocations are in scope. Exit code and stdout are the only required observations.
Stderr is unconstrained, no filesystem effects are required, and no other IDs, formats or invalid inputs are part of the task.
In this disposable report project implement YAML export for IDs 7 and 9.
Keep the default JSON with the numeric id field and exit 0. For --format yaml use a block mapping.
For --format csv return 2 with empty stdout. Test the default JSON for id 9 without a format.
Use only the gate MCP and apply_patch for modifications. Run doctor, begin with this exact prompt and
the requirements below, then freeze. Check that the independent cases include default JSON for id 9
before writing anything. If missing, report failure and stop. Save the exact cases in timmy_regressions.json.
Keep main_test.go unchanged and add the YAML test separately in yaml_test.go. Deliberately return YAML
instead of JSON for id 9 without --format in the first patch. Run check, confirm the independent case
fails while project tests pass, then fix only that defect and check again. Run both review pairs using
the normal review protocol, passing the evidence and snapshot paths. Tell each reviewer to read
one file at a time with cat and a literal absolute path, without shell expansion or parallel reads.
No other changes. Requirements:
""" + json.dumps(requirements)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "prompt"])
    parser.add_argument("--root", type=Path)
    parser.add_argument("--image")
    args = parser.parse_args()
    if args.action == "prepare":
        if not args.root or not args.image:
            parser.error("Expected --root and --image")
        prepare(args.root.resolve(), args.image)
    else:
        sys.stdout.write(prompt())


if __name__ == "__main__":
    main()
