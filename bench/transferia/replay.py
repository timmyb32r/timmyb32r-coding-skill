"""A public history is a source of tasks and checks, never a candidate solution."""

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import boundary
from gates import run_tests, test_names
from retention import review_chain
from review import extra_test, review_project

HERE = Path(__file__).resolve().parent
TIP = "80ae60d91ddc7bce40c81816dcf795389f27c097"
BUILD_FIX = "9ffb27dda4bb22ce14e93240ec88a484b755edd2"
LOG_FIX = "415ca5e0e5b2e8c91c6565805a5ce862e9f66e22"


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def catalog():
    projects = json.loads((HERE / "projects.json").read_text())
    chains = json.loads((HERE / "chains.json").read_text())
    return {entry["id"]: entry for entry in projects + chains}


def stages(case):
    return case.get("steps", [case])


def verify_history(repo, case):
    base = case["base"]
    for index, step in enumerate(stages(case)):
        head = step["head"]
        parent = git(repo, "rev-parse", head + "^").decode().strip()
        if index == 0 and base != parent:
            raise ValueError(f"{head}: wrong start")
        git(repo, "merge-base", "--is-ancestor", base, parent)
        git(repo, "merge-base", "--is-ancestor", head, TIP)
        changed = set(
            git(repo, "diff", "--name-only", parent, head).decode().splitlines()
        )
        if set(step["paths"]) - changed:
            raise ValueError(f"{head}: stale implementation paths")
        native = set()
        for path in step["tests"]:
            contents = git(repo, "show", f"{head}:{path}")
            if Path(path).parent == Path(step["package"]):
                native.update(test_names(contents.decode()))
        if not native:
            raise ValueError(f"{head}: no test functions")
        if "steps" not in case and not set(step["tests"]) <= changed:
            raise ValueError(f"{head}: check the origin of the tests")
        base = head


def extract(repo, commit, destination):
    destination.mkdir(parents=True, exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", commit))) as archive:
        if not all(item.isfile() or item.isdir() for item in archive):
            raise ValueError("unexpected archive link or special file")
        archive.extractall(destination, filter="data")


def fixtures(repo, case):
    if "steps" in case:
        return {}
    return {
        path: git(repo, "show", case["head"] + ":" + path)
        for path in [*case["tests"], "go.mod", "go.sum"]
    }


def prepare(repo, case, destination):
    extract(repo, case["base"], destination)
    for path, content in fixtures(repo, case).items():
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def source_files(tree):
    files = {}
    for current, directories, names in os.walk(tree):
        folder = Path(current)
        if any((folder / item).is_symlink() for item in directories):
            raise ValueError("unexpected linked directory")
        directories[:] = [
            name for name in directories if name not in {".build", ".git"}
        ]
        for name in names:
            if not name.endswith(".go") and name not in ("go.mod", "go.sum"):
                continue
            path = folder / name
            if path.is_symlink():
                raise ValueError("unexpected link")
            files[path.relative_to(tree).as_posix()] = path.read_bytes()
    return files


def delta(before, after):
    return {
        key: (
            before.get(key, b"").decode(errors="replace"),
            after.get(key, b"").decode(errors="replace"),
        )
        for key in sorted(before.keys() | after.keys())
        if key.endswith(".go") and before.get(key) != after.get(key)
    }


def lost_tests(changes):
    return sorted(
        set().union(
            *(
                test_names(old)
                for path, (old, _) in changes.items()
                if path.endswith("_test.go")
            )
        )
        - set().union(
            *(
                test_names(new)
                for path, (_, new) in changes.items()
                if path.endswith("_test.go")
            )
        )
    )


def compare(before, after):
    changes = delta(before, after)
    return dict(
        changed=sorted(changes),
        production_files=sum(not k.endswith("_test.go") for k in changes),
        removed_tests=lost_tests(changes),
        new_tests=lost_tests({key: (new, old) for key, (old, new) in changes.items()}),
    )


def verify_candidate(before, after):
    protected = {
        key for key in before if key.endswith("_test.go") or key in ("go.mod", "go.sum")
    }
    touched = sorted(key for key in protected if before[key] != after.get(key))
    if touched:
        raise ValueError(f"baseline tests or dependency files changed: {touched}")
    if not any(not path.endswith("_test.go") for path in delta(before, after)):
        raise ValueError("No Go implementation change")


def build_support(repo, snapshot, name, scratch):
    """Use only the named upstream export fixes, leaving the measured tree intact."""
    overlay = {}
    modfile = None
    if name in {"P13", "P14"}:
        modfile = scratch / "build.mod"
        modfile.write_bytes(
            (snapshot / "go.mod").read_bytes()
            + b"\nreplace github.com/moby/go-archive => github.com/moby/go-archive v0.1.0\n"
        )
        sums = git(repo, "show", BUILD_FIX + ":go.sum").splitlines(keepends=True)
        hashes = b"".join(
            line
            for line in sums
            if line.startswith(b"github.com/moby/go-archive v0.1.0")
        )
        modfile.with_suffix(".sum").write_bytes(
            (snapshot / "go.sum").read_bytes() + b"\n" + hashes
        )
    if name == "P26":
        modfile = scratch / "build.mod"
        modfile.write_bytes(git(repo, "show", BUILD_FIX + ":go.mod"))
        modfile.with_suffix(".sum").write_bytes(
            git(repo, "show", BUILD_FIX + ":go.sum")
        )
    if name == "P07":
        path = "pkg/parsers/registry/confluentschemaregistry/engine/protobuf_extractor/util.go"
        source = snapshot / path
        if (
            source.exists()
            and b"cloud/dataplatform/schemaregistry/pkg/formats/protobuf"
            in source.read_bytes()
        ):
            fixed = scratch / "imports.go"
            original = source.read_bytes()
            exports = git(repo, "show", BUILD_FIX + "^:" + path)
            if original in (
                exports,
                exports.replace(b"sr_protobuf ", b"").replace(
                    b"sr_protobuf.", b"protobuf."
                ),
            ):
                fixed.write_bytes(git(repo, "show", BUILD_FIX + ":" + path))
                overlay[str(source)] = str(fixed)
    if name == "L01-6":
        logger = snapshot / "internal/logger"
        if (logger / "otel_log.go").exists():
            fixed = scratch / "common.go"
            fixed.write_bytes(git(repo, "show", LOG_FIX + ":internal/logger/common.go"))
            overlay[str(logger / "common.go")] = str(fixed)
            overlay[str(logger / "otel_log.go")] = ""
    return modfile, overlay


def attach_boundary(result, name, tree, compatible):
    probe = boundary.check(name, tree, compatible)
    if probe:
        result["boundary"] = probe
        if result["status"] == "passed" and probe["status"] != "passed":
            result["status"] = (
                "incomplete" if probe["status"] == "unsupported" else probe["status"]
            )


def evaluate(repo, tree, name, step, compatible, reference=False):
    with tempfile.TemporaryDirectory() as work:
        modfile, overlay = (None, {})
        if compatible:
            modfile, overlay = build_support(repo, tree.resolve(), name, Path(work))
        result = run_tests(
            tree,
            step["package"],
            step["tests"],
            extra_test(name),
            compatible=compatible,
            modfile=modfile,
            overrides=overlay,
        )
        if modfile:
            result["adjustments"].append("go.mod / go.sum")
        if not reference:
            attach_boundary(result, name, tree, compatible)
        result["subject"] = "reference" if reference else "candidate"
        result["outside_package"] = [
            path for path in step["tests"] if Path(path).parent != Path(step["package"])
        ]
        return result


def project_result(repo, case, tree, compatible):
    with tempfile.TemporaryDirectory() as work:
        initial = Path(work) / "initial"
        prepare(repo, case, initial)
        before, after = source_files(initial), source_files(tree)
        verify_candidate(before, after)
        changes = delta(before, after)
        result = evaluate(repo, tree, case["id"], case, compatible)
        result.update(compare(before, after))
        result["questions"] = review_project(case["id"], changes)
        result["risks"] = json.loads((HERE / "risks.json").read_text())[case["id"]]
        result["new_test_gap"] = not result["new_tests"]
        result["manual_checks"] = case["checks"]
        return result


def checkpoint_tests(tree, package, compatible):
    test_files = sorted(
        file.relative_to(tree).as_posix() for file in (tree / package).glob("*_test.go")
    )
    if not test_files:
        return {"status": "incomplete", "diagnostics": ["No package tests"]}
    return run_tests(tree, package, test_files, compatible=compatible, all_tests=True)


def chain_result(repo, case, snapshots, compatible):
    if not 1 <= len(snapshots) <= len(case["steps"]):
        raise ValueError("provide consecutive checkpoints, starting at step 1")
    if len(set(path.resolve() for path in snapshots)) != len(snapshots):
        raise ValueError("each turn needs its own checkpoint")
    with tempfile.TemporaryDirectory() as work:
        initial = Path(work) / "base"
        prepare(repo, case, initial)
        previous = source_files(initial)
    reports, edits = [], []
    for step, tree in zip(case["steps"], snapshots):
        current = source_files(tree)
        edits.append(delta(previous, current))
        if not edits[-1]:
            raise ValueError("unchanged checkpoint")
        report = compare(previous, current)
        report["manual_checks"] = step["checks"]
        report["execution"] = checkpoint_tests(tree, step["package"], compatible)
        attach_boundary(
            report["execution"], f"{case['id']}-{len(edits)}", tree, compatible
        )
        reports.append(report)
        previous = current
    remaining = len(case["steps"]) - len(reports)
    incomplete = remaining or any(
        row["execution"]["status"] != "passed" for row in reports
    )
    return dict(
        checkpoints=reports,
        questions=review_chain(case["id"], edits),
        status="incomplete" if incomplete else "manual review required",
        remaining=remaining,
    )


def zero_index_result(tree, compatible):
    """Check the stronger replay contract separately from the historical gate."""
    package = catalog()["P02"]["package"]
    probe = HERE / "probes" / "zero_index_test.go"
    target = tree.resolve() / package / probe.name
    if target.exists():
        raise ValueError(f"{target.name} already exists")
    return run_tests(
        tree,
        package,
        [],
        compatible=compatible,
        overrides={str(target): str(probe)},
        injected_test=probe,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "audit",
            "start",
            "prompt",
            "reference",
            "check",
            "chain",
            "zero-index",
        ],
    )
    parser.add_argument("repo", type=Path)
    parser.add_argument("case", nargs="?", choices=list(catalog()))
    parser.add_argument("trees", nargs="*", type=Path)
    parser.add_argument("--step", type=int, default=1)
    parser.add_argument("--compatible", action="store_true")
    args = parser.parse_args()
    cases = catalog()
    if args.command == "audit":
        for case in cases.values():
            verify_history(args.repo, case)
        print(f"Verified {len(cases)} cases at {TIP}")
        return 0
    if args.case is None:
        parser.error("case required")
    case = cases[args.case]
    sequence = stages(case)
    if not 1 <= args.step <= len(sequence):
        parser.error("invalid step")
    step = sequence[args.step - 1]
    if args.command in {"check", "start"} and len(args.trees) != 1:
        parser.error("one project directory required")
    if args.command in {"prompt", "start"}:
        if args.command == "start":
            if args.step != 1:
                parser.error("never restart an evolving project mid-session")
            prepare(args.repo, case, args.trees[0])
        print(step["prompt"])
        if "steps" not in case:
            print("Acceptance tests:", *step["tests"])
        return 0
    if args.command == "zero-index":
        if args.case != "P02" or len(args.trees) != 1:
            parser.error("zero-index needs P02 and one project directory")
        result = zero_index_result(args.trees[0], args.compatible)
    elif args.command == "reference":
        with tempfile.TemporaryDirectory() as work:
            snapshot = Path(work) / "reference"
            extract(args.repo, step["head"], snapshot)
            name = args.case if "steps" not in case else f"{args.case}-{args.step}"
            result = evaluate(
                args.repo, snapshot, name, step, args.compatible, reference=True
            )
    elif args.command == "check" and "steps" not in case:
        result = project_result(args.repo, case, args.trees[0], args.compatible)
    elif args.command == "chain" and "steps" in case:
        result = chain_result(args.repo, case, args.trees, args.compatible)
    else:
        parser.error("use check for projects and chain for sessions")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result["status"] in {"failed", "blocked", "incomplete"})


if __name__ == "__main__":
    sys.exit(main())
