"""The public project handoff and private acceptance for a full benchmark run."""

from collections import Counter
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import corpus
import exercises
import slop
from benchmark.full import catalog_checks as checks
from benchmark.full import catalog_diagnostic as diagnostic
from benchmark.full import catalog_transferia as transferia
from benchmark.full.catalog_checks import Blocked
from benchmark.try01 import benchmark_checkpoint

BENCHMARK = Path(__file__).resolve().parents[1]

_SUITES = {
    "diagnostic": (306, 466),
    "transferia": (31, 60),
    "diagnostic_holdout": (6, 6),
    "diagnostic_hard_holdout": (6, 8),
    "diagnostic_independent/selection": (6, 10),
    "diagnostic_independent/confirmation": (6, 11),
}
_ALIASES = {"E01": "P03", "E02": "P01", "E03": "P05"}
_HOLDOUTS = tuple(suite for suite in _SUITES if suite.startswith("diagnostic_"))


class StandUnavailable(Blocked):
    """The isolated checker failed to produce a verdict."""


def tasks() -> list[dict]:
    """Build the complete plan offline. Source checkout and image checks belong to preflight."""
    plan = [*_diagnostic(), *_transferia(), *_holdouts()]
    names = set()
    sizes = Counter()
    for task in plan:
        for name in [task["id"], *task["aliases"]]:
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name) or name in names:
                raise ValueError(f"Invalid or duplicate task ID: {name}")
            names.add(name)
        if type(task["stages"]) is not int or task["stages"] < 1:
            raise ValueError(f"Invalid stage count: {task['id']}")
        sizes[task["suite"], "tasks"] += 1
        sizes[task["suite"], "stages"] += task["stages"]
    for suite, expected in _SUITES.items():
        if (sizes[suite, "tasks"], sizes[suite, "stages"]) != expected:
            raise ValueError(f"Incomplete benchmark suite: {suite}")
    return plan


def _diagnostic():
    manifest = corpus.read_json(corpus.MANIFEST)
    corpus.validate(manifest)
    if manifest["sources"] != corpus.SOURCE_URLS:
        raise ValueError("Unexpected diagnostic sources")
    for item in manifest["tasks"]:
        group = item["group"]
        if group in exercises.TRACKS:
            language, _, revision, _ = exercises.TRACKS[group]
            name = item["slug"]
            if item != dict(id=f"{group}-{name}", group=group, lang=language, slug=name,
                            stages=1, revision=revision):
                raise ValueError(f"Invalid Exercism task: {item['id']}")
        elif group == "slop":
            name = item["name"]
            revision = slop.REVISION
            language = "python"
            if (item["id"] != "scb-" + name.replace("_", "-")
                    or item["source_revision"] != revision or item["lang"] != language):
                raise ValueError(f"Invalid SlopCodeBench task: {item['id']}")
        elif item == dict(id="fx-original", group="fx", lang="go", stages=1):
            name, language = "fx", "go"
            fixture = BENCHMARK / "try01/fx"
            revision = corpus.digest({path.name: sha256(path.read_bytes()).hexdigest()
                                      for path in fixture.iterdir() if path.is_file()})
        else:
            raise ValueError(f"Unknown diagnostic task: {item['id']}")
        source = dict(name=name, revision=revision)
        if group == "slop":
            patch = slop.slop_clarifications.active_patch(revision)
            if patch:
                source["clarifications"] = dict(version=patch[0]["version"], sha256=patch[1])
        yield dict(id=item["id"], family=group, suite="diagnostic", language=language,
                   stages=item["stages"], source=source, aliases=[])


def _transferia():
    cases = transferia.replay.catalog()
    projects = {f"P{i:02}" for i in range(1, 31)}
    if set(cases) != projects | set(_ALIASES) | {"L01"}:
        raise ValueError("Unexpected Transferia catalog")
    skipped = set(_ALIASES.values())
    heads = set()
    for name, case in cases.items():
        if name in skipped:
            continue
        stages = transferia.replay.stages(case)
        aliases = []
        if name in _ALIASES:
            alias = _ALIASES[name]
            single = cases[alias]
            match = ("head", "prompt", "tests", "package", "paths")
            if single["base"] != case["base"] or any(single[key] != stages[0][key] for key in match):
                raise ValueError(f"Divergent Transferia tasks: {alias} and {name}")
            aliases.append(alias)
        for stage in stages:
            if stage["head"] in heads:
                raise ValueError(f"Duplicate Transferia change: {name}")
            heads.add(stage["head"])
        yield dict(id=name, family="transferia", suite="transferia", language="go",
                   stages=len(stages), aliases=aliases,
                   source=dict(revision=transferia.replay.TIP, base=case["base"],
                               sha256=corpus.digest([case, *(cases[alias] for alias in aliases)])))


def _holdouts():
    pins = corpus.read_json(BENCHMARK / "diagnostic_independent/frozen_inputs.json")["fixtures_sha256"]
    pins["diagnostic_hard_holdout"] = "045d66be587e527c467322a854f1e8eba6fb501c0b1f598ba23bc6c208775115"
    requirements = set()
    for suite in _HOLDOUTS:
        path = BENCHMARK / suite / "tasks.json"
        data = path.read_bytes()
        digest = sha256(data).hexdigest()
        if pins.get(path.parent.name, digest) != digest:
            raise ValueError(f"Changed holdout fixtures: {suite}")
        for item in json.loads(data):
            stages = item.get("stages", [item])
            for stage in stages:
                prompt, checks = stage["requirement"], stage["checks"]
                if (not prompt.strip() or prompt in requirements or not checks
                        or not all(isinstance(check, str) and check.strip() for check in checks)):
                    raise ValueError(f"Invalid holdout stage: {item['id']}")
                requirements.add(prompt)
            yield dict(id=item["id"], family="holdout", suite=suite, language="python",
                       stages=len(stages), aliases=[], source=dict(sha256=digest))


def preflight(*, transferia_only=False) -> dict:
    """Check all pinned sources, selected images and runtime prerequisites without a model."""
    plan = tasks()
    try:
        sources = {"transferia": transferia.verify_history()}
        images = {}
        if transferia_only:
            plan = [task for task in plan if task["family"] == "transferia"]
        else:
            sources["scb"] = slop.verify_source()
            live = exercises.load_tasks() + slop.load_tasks()
            declared = corpus.read_json(corpus.MANIFEST)["tasks"]
            if sorted(({k: v for k, v in row.items() if k != "clarifications"} for row in live),
                      key=lambda row: row["id"]) != declared:
                raise ValueError("Diagnostic sources and frozen task list differ")
            sources["diagnostic"] = corpus.digest(declared)
            images = slop.pin_images(include_all=True)
            images["micro-blog"] = checks.image_id(os.environ["TIMMY_FULL_PYTHON_IMAGE"])
        images["go"] = checks.image_id(os.environ["TIMMY_FULL_GO_IMAGE"])
        images["clickhouse"] = checks.clickhouse_image()
        if os.environ.get("TIMMY_FULL_POSTGRES_IMAGE"):
            from benchmark.full import postgres

            images["postgres"] = postgres.image_id()
        machine = transferia.kind.installation()
        if transferia_only and (not machine or "postgres" not in images):
            raise Blocked("Для Transferia нужны PostgreSQL и изолированный стенд kind")
        _probe_images(images)
        return {
            "tasks": len(plan), "stages": sum(task["stages"] for task in plan),
            "kind_vm": machine, "images": images, "sources": sources,
        }
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise Blocked(f"Benchmark preflight failed: {error}") from error


def _probe_images(images):
    with checks.clickhouse(images["clickhouse"]):
        pass
    if "micro-blog" not in images:
        return
    for name in ("default", *slop.FAMILY_IMAGES):
        run = checks.run(images[name], {"probe": b""}, [
            "python3", "-I", "-B", "-c", "import pytest,sys; print(sys.version_info[:2])",
        ])
        if run.returncode or run.stdout.strip() != b"(3, 12)":
            raise Blocked(f"Python 3.12 and pytest required in the {name} image")
    run = checks.run(images["micro-blog"], {"probe": b""}, [
        "python3", "-I", "-B", "-c",
        "from unicodedata import iter_graphemes; import sys; print(sys.version_info[:3])",
    ])
    if run.returncode or run.stdout.strip() != b"(3, 15, 2)":
        raise Blocked("Micro Blog needs Python 3.15.2 with unicodedata.iter_graphemes")
    fixture = {name: (diagnostic.FX / name).read_bytes()
               for name in ("go.mod", "go.sum", "contract.go", "environment_test.go")}
    if not checks.go_tests(images["go"], fixture, ".", {"TestEnvironment"})["passed"]:
        raise Blocked("Fx environment check failed")


def image(task: dict) -> str:
    if task["language"] == "go":
        name = os.environ.get("TIMMY_FULL_GO_IMAGE")
        if not name:
            raise Blocked("Set TIMMY_FULL_GO_IMAGE to the local Go image with the offline module cache")
        return checks.image_id(name)
    if task["id"] == "ex-python-micro-blog":
        name = os.environ.get("TIMMY_FULL_PYTHON_IMAGE")
        if not name:
            raise Blocked("Set TIMMY_FULL_PYTHON_IMAGE to the local Python 3.15.2 image")
        return checks.image_id(name)
    name = task["source"]["name"] if task["family"] == "slop" else None
    if not slop.IMAGES:
        slop.pin_images(include_all=True)
    return checks.image_id(slop.resolve_image(name))


def _stage(task, number):
    if type(number) is not int or not 1 <= number <= task["stages"]:
        raise ValueError(f"{task['id']}: invalid stage number")
    if task not in tasks():
        raise ValueError(f"{task['id']}: task does not match the catalog")
    adapter = transferia if task["family"] == "transferia" else diagnostic
    spec = adapter.public(task, number)
    test_files = [spec["test_file"]]
    if task["stages"] > 1:
        if task["language"] == "go":
            test_files = [f"{spec['entry']}/diagnostic_stage_{n:02}_test.go" for n in range(1, number + 1)]
        else:
            test_files = [f"test_stage_{n:02}.py" for n in range(1, number + 1)]
    test_file = test_files[-1]
    if task["language"] == "go":
        entry = spec["entry"]
        module = spec["module"] if entry == "." else f"{spec['module']}/{entry}"
        client = f"Go package {spec['package']}, import {module!r}."
        tests = [f"{module}:TestStage{n:02}" for n in range(1, number + 1)]
        instruction = f"Add func TestStage{number:02}(t *testing.T) in {test_file}."
    else:
        entry = spec["entry"]
        client = "Run python3 main.py." if task["family"] == "slop" else f"Import {Path(entry).stem}."
        tests = [f"{Path(path).stem}.StageTests.test_stage_{n:02}" for n, path in enumerate(test_files, 1)]
        instruction = f"Add StageTests.test_stage_{number:02} to {test_file} using unittest.TestCase."
    if number > 1:
        client += " Preserve earlier requirements except where the latest request changes them."
    spec["requirement"] += "\n\n" + client
    prompt = (f"{spec['requirement']} Work directly in the project. {instruction} "
              "Exercise the requested behavior, preserve previous tests and keep the public smoke test unchanged.")
    if adapter is transferia:
        prompt += (" Your tests must run offline without external services or skipped cases. "
                   "Use local inputs or controlled doubles for the behavior you test. "
                   "The independent acceptance suite runs separately.")
    spec.update(prompt=prompt, required_tests=tests, test_files=test_files)
    return adapter, spec


# A client can exercise a component directly. Only the production call sites show whether it is wired in.
_INTEGRATION_INSPECTIONS = {
    "P02": (
        ("sink-wiring", "timmy_reviewer", "Wire the middleware into sink construction",
         "constructing an asynchronous queue-to-S3 sink",
         "Trace the sink constructor to the same deduplication middleware as DiagnosticDedup."),
    ),
    "P09": (
        ("stream-wiring", "timmy_reviewer",
         "Integrate with the existing parser and pusher interfaces, migrate existing format readers to the shared stream contract",
         "reading a file through an existing format reader",
         "Trace the format readers to the shared stream and follow decoded records to the pusher. "
         "Verify early termination on a failed push."),
    ),
    "P10": (
        ("snapshot-finalization", "timmy_reviewer", "coordinate finalization with rotation and load completion",
         "a file is rotated or its table load ends",
         "Trace serialization, closing and upload. Verify error propagation for each stage, including "
         "a serializer close failure that the public upload callback cannot trigger."),
    ),
    "P11": (
        ("decoder-reuse", "timmy_architect", "Reuse schema-dependent conversion work across rows",
         "reading several rows with the same schema",
         "Trace conversion setup and the row loop. Verify which work is shared and how reader state is isolated."),
    ),
    "P12": (
        ("insert-execution", "timmy_reviewer", "Reduce PostgreSQL sink overhead for large inserts",
         "sending a batch to PostgreSQL",
         "Trace the sink and DiagnosticInsertPlan to the same statement builder. Verify error propagation "
         "and ownership of the caller's connection pool. A live database is available only in external acceptance."),
    ),
    "P16": (
        ("workload-backend", "timmy_architect", "Add Kubernetes as an execution backend alongside Docker",
         "launching a dbt or Airbyte workload",
         "Trace each workload to backend selection and verify that both backends use the same launch settings."),
    ),
    "P19": (
        ("startup", "timmy_reviewer", "Add a structured diagnostic record of transfer settings at startup.",
         "snapshot and replication start",
         "Trace both startup paths to a structured record and verify opt-in on real settings."),
        ("sanitizer", "timmy_architect", "Use the same sanitization rules in snapshot and replication startup.",
         "either startup path logs settings",
         "Trace both paths and DiagnosticSanitize to the same sanitizer."),
    ),
    "P24": (
        ("activation", "timmy_reviewer", "Integrate with transfer activation and updates",
         "activating or updating a transfer",
         "Trace object selection and post-load phases to the configured index and foreign key policy."),
    ),
    "P25": (
        ("native-reconnect", "timmy_reviewer",
         "A failed connection must not prevent a later",
         "writing after a failed connection and a change of hosts",
         "Trace a failed connection and a second write through the same pool. Verify fresh discovery, "
         "ownership of the physical connection and propagation of cancellation. "
         "External acceptance checks the committed row on a real server."),
    ),
    "P26": (
        ("upload-wiring", "timmy_reviewer", "Integrate with snapshot and queue uploads.",
         "uploading encrypted objects",
         "Trace both upload paths to the stream writer and check that unconfigured endpoints remain unchanged."),
    ),
    "P28": (
        ("source-observation", "timmy_reviewer",
         "Connect source-specific observations for Kafka, Event Hub, YDB and PostgreSQL.",
         "an active source responds or its assignment changes",
         "Trace each provider's response and assignment lifecycle to the shared source check. "
         "Verify that a removed assignment cannot advance the metric."),
    ),
    "P29": (
        ("pending-lifecycle", "timmy_reviewer",
         "Wire observation and confirmation to the relevant provider lifecycles, including MongoDB and Kafka.",
         "a provider delivers work, confirms it or closes a reader",
         "Trace MongoDB and Kafka through registration, delivery and confirmation. Verify reader cleanup "
         "and isolation between replication attempts."),
    ),
    "P30": (
        ("routing", "timmy_architect", "Persist and restore a validated range plan",
         "restarting with a saved snapshot plan",
         "Trace validation and recovery of the plan through routing and completion at terminal watermarks."),
    ),
    "E02": (
        ("schema-wiring", "timmy_reviewer", "Integrate with distribution detection, cluster replacement and engine handling.",
         "ClickHouse schema code reads or rewrites a DDL statement",
         "Trace detection, cluster replacement and engine handling through the matcher. "
         "Check that quoted content and nested expressions retain their meaning."),
    ),
    "E03": (
        ("kafka-source", "timmy_reviewer", "connect the Kafka partition source to it",
         "reading a Kafka partition",
         "Trace the production source through the parse queue, acknowledgement and shutdown."),
    ),
}


def prepare(task: dict, number: int, project: Path) -> dict:
    """Create the initial workspace once. Later stages only issue the next public contract."""
    adapter, spec = _stage(task, number)
    if number == 1:
        with _project(project, adapter.starter(task, spec)):
            pass
    elif project.is_symlink() or not project.is_dir():
        raise ValueError("The previous stage's project must exist")
    profile = dict(adapter="project", fixture="project", language=task["language"],
                   entry=spec["entry"], required_tests=spec["required_tests"],
                   public_interface=spec["requirement"], allowed_args=[])
    if "client_entries" in spec:
        profile["client_entries"] = spec["client_entries"]
    if adapter is transferia and task["id"] in _INTEGRATION_INSPECTIONS:
        profile["inspections"] = [
            dict(id=name, kind="add", proof="inspection", role=role, stage="now",
                 source=source, when=when, expect=expect)
            for name, role, source, when, expect in _INTEGRATION_INSPECTIONS[task["id"]]
        ]
    return {"prompt": spec["prompt"], "profile": profile}


@contextmanager
def _project(project, files):
    """Publish a complete tree only after its preparation and any reference run succeed."""
    if project.is_symlink() or project.exists() and (not project.is_dir() or any(project.iterdir())):
        raise ValueError("Expected an empty project directory")
    project.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=project.parent) as work:
        root = Path(work) / "project"
        root.mkdir()
        for path, content in files.items():
            target = root / path
            if Path(path).is_absolute() or ".." in Path(path).parts:
                raise ValueError(f"Invalid source path: {path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        yield root
        root.replace(project)


def _inputs(task, number, project, output):
    root = project.resolve()
    directory = output.resolve()
    if root.is_relative_to(directory) or directory.is_relative_to(root):
        raise ValueError("Keep the evaluator directory separate from the project")
    runtime = {"image": image(task)}
    if task["id"] in {"P25", "P27"}:
        runtime["clickhouse"] = checks.clickhouse_image()
    source_files = [Path(__file__), Path(checks.__file__)]
    if task["language"] == "go":
        from benchmark.full import go_suite

        source_files.append(Path(go_suite.__file__))
    if task["family"] == "transferia":
        source_files.extend([Path(transferia.__file__), Path(transferia.probes.__file__)])
        contracts = Path(transferia.transferia_contracts.__file__).parent
        source_files.extend([contracts / "__init__.py", contracts / (task["id"].lower() + ".py")])
        if task["id"] == "P16":
            runtime["kind_vm"] = transferia.kind.installation()
            source_files.append(Path(transferia.kind.__file__))
        if transferia.requires_postgres(task, number):
            if os.environ.get("TIMMY_FULL_POSTGRES_IMAGE"):
                from benchmark.full import catalog_postgres, postgres

                runtime["postgres_image"] = postgres.image_id()
                source_files.extend([Path(postgres.__file__), Path(catalog_postgres.__file__)])
    else:
        source_files.append(Path(diagnostic.__file__))
        if task["family"] == "fx":
            source_files.append(Path(diagnostic.catalog_fx.__file__))
    sources = {path.name: sha256(path.read_bytes()).hexdigest() for path in source_files}
    digest = corpus.digest([task, number, runtime, sources])
    return runtime, digest, output / "reference.json"


def _receipt(path, digest):
    try:
        if path.is_symlink():
            raise ValueError("Unexpected linked receipt")
        data = json.loads(path.read_bytes())
        grade = data["result"]
        if data["inputs_sha256"] != digest or data["result_sha256"] != corpus.digest(grade):
            raise ValueError("Receipt does not match the stage")
        if not grade["cases"] or any(type(value) is not bool for value in grade["cases"].values()):
            raise ValueError("Incomplete receipt")
        return grade
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise Blocked("A verified reference is required before grading") from error


def reference(task: dict, number: int, project: Path, output: Path, *, retry=False) -> dict:
    """Run the same external checks on an isolated reference. Freeze the identities once."""
    adapter, spec = _stage(task, number)
    runtime, digest, path = _inputs(task, number, project, output)
    if path.exists():
        previous = _receipt(path, digest)
        if usable_reference(task, previous) or not retry:
            return previous
    with _project(project, adapter.reference_files(task, number, spec)) as temporary:
        result = _accept(adapter, task, number, spec, temporary, runtime)
        if not result["cases"]:
            raise Blocked(f"{task['id']}: the reference ran no checks")
        receipt = dict(inputs_sha256=digest, result_sha256=corpus.digest(result), result=result)
        if retry and path.exists():
            return _retry_reference(path, digest, receipt)
        try:
            benchmark_checkpoint.write_json_exclusive(path, receipt)
        except FileExistsError:
            return _receipt(path, digest)
    return result


def _retry_reference(path, digest, receipt):
    """Keep the original evidence until a complete retry is ready to publish."""
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        previous = _receipt(path, digest)
        if previous["passed"]:
            return previous
        result = receipt["result"]
        if previous["cases"].keys() - result["cases"].keys():
            raise Blocked("A reference retry lost a previously observed check")
        with tempfile.TemporaryDirectory(dir=path.parent) as work:
            temporary = Path(work) / path.name
            benchmark_checkpoint.write_json_exclusive(temporary, receipt)
            temporary.replace(path)
        return result
    finally:
        os.close(descriptor)


def usable_reference(task, result):
    """SCB ships example solutions, some of which fail earlier official checks.

    The published test set is the authority for SCB. Require actual observations,
    a working service and no unexplained skips. Keep every observed case, including
    failing ones, and require the candidate to pass every active case.
    """
    if result["passed"]:
        return True
    details = result["details"]
    return (task["family"] == "slop" and not details.get("incomplete")
            and details.get("startup_errors") == 0 and any(result["cases"].values()))


def grade(task: dict, number: int, project: Path, output: Path) -> dict:
    """Check the current submission against the sealed stage verdict without writing to it."""
    adapter, spec = _stage(task, number)
    runtime, digest, path = _inputs(task, number, project, output)
    expected = _receipt(path, digest)
    if not usable_reference(task, expected) and not expected["details"].get("incomplete"):
        raise Blocked("The reference did not pass all external checks")
    return _accept(adapter, task, number, spec, project, runtime, expected)


def integration_inputs(task: dict, project: Path) -> dict:
    """Export the original P16 integration check to an isolated evaluator."""
    _stage(task, 1)
    return transferia.integration_inputs(task, checks.files(project))


def _accept(adapter, task, number, spec, project, runtime, expected=None):
    try:
        result = adapter.accept(task, number, spec, checks.files(project), reference=expected is None,
                                **runtime)
    except checks.InvalidCandidate as error:
        if expected is None:
            raise Blocked(f"Invalid reference: {error}") from error
        result = dict(cases={}, own=False, details={"invalid_candidate": str(error)})
    except (Blocked, OSError, subprocess.SubprocessError) as error:
        raise StandUnavailable(f"{task['id']}: external acceptance unavailable") from error
    except (ValueError, RuntimeError) as error:
        raise Blocked(f"{task['id']}: external acceptance unavailable") from error
    cases, details = result["cases"], result["details"]
    if expected is not None:
        names = expected["cases"]
        if cases.keys() - names.keys():
            raise Blocked("The external check identities changed")
        missing = sorted(names.keys() - cases.keys())
        if missing:
            details["missing"] = missing
            cases.update(dict.fromkeys(missing, False))
        if expected["details"].get("skipped"):
            details["skipped"] = expected["details"]["skipped"]
        if expected["details"].get("integration"):
            details.setdefault("integration", expected["details"]["integration"])
        if not expected["passed"]:
            details["reference_failures"] = sorted(name for name, value in names.items() if not value)
    incomplete = bool(details.get("skipped") or details.get("incomplete"))
    passed = bool(cases) and all(cases.values()) and not incomplete and not details.get("failed_packages")
    details.update(status="passed" if passed else "incomplete" if incomplete else "failed",
                   incomplete=incomplete, **runtime)
    return dict(passed=passed, **result)
