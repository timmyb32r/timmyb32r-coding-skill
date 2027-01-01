"""Transferia projects and their pinned build inputs."""

import os
from contextlib import nullcontext
from pathlib import Path
import re
import tempfile

import replay
from gates import repair_export
from benchmark.full import go_suite, kind, transferia_contracts
from benchmark.full import catalog_checks as checks
from benchmark.full import catalog_transferia_probes as probes


_P16_TEST = "TestIntegration_RunPod"
_STAND = Path(__file__).with_name("stand")
STORAGE_FILES = (_STAND / "offline_storage.go.txt", _STAND / "offline_storage_probe.go.txt")

# These pre-change files either call retired APIs or require a live S3 service.
# Independent acceptance uses the public behavior contract.
_STARTER_EXCLUSIONS = {
    "P07": {
        "parser_test.go": "The constructor now requires a table name policy.",
        "utils_json_test.go": "JSON conversion now requires a table name policy.",
    },
    "P10": {
        "snapshot_gzip_test.go": "NewSnapshotGzip was replaced by the streaming writer.",
        "snapshot_sink_test.go": "The constructor and object layout changed, and the old tests require S3.",
        "util_test.go": "The snapshot IO holder was replaced by the serializer and writer.",
        "replication_sink_test.go": "Replication requires a live S3 service outside the snapshot contract.",
    },
    "P11": {"discovery_test.go": "The discovery integration requires a live YTsaurus proxy."},
    "P13": {"sharding_storage_test.go": "The sharding integration requires a MongoDB service."},
    "P18": {
        "build_ddl_for_sink_utils_test.go": "The old helper names and replication arguments changed.",
    },
    "P23": {
        "l_window_test.go": "The constructor, discovery result and Commit arguments changed.",
    },
}
_S3_INTEGRATIONS = ("testS3SinkUploadTable", "testS3SinkUploadTableGzip", "testJsonSnapshot")
_CLIENT_PACKAGES = {
    "P20": ("pkg/providers/s3/s3util/synthetic_partition",),
    "P21": ("pkg/parsers",),
    "P25": ("pkg/providers/clickhouse/conn",),
    "P27": ("pkg/providers/clickhouse/snapshot/common",),
}
_NEW_PACKAGES = {
    "P20": ("pkg/providers/s3/s3util/file", "pkg/providers/s3/s3util/synthetic_partition"),
    "P27": _CLIENT_PACKAGES["P27"],
}
_CLICKHOUSE_INTEGRATIONS = {
    "a2_data_provider_test.go": (
        "TestClickhouseProvider", "TestSwappedPortsConnectionClickhouseProvider",
        "TestConnectionClickhouseProvider", "TestProviderTargetKeepsHomogeneousHTTPWithExactlyOnceFlag",
    ),
    "a2_target_test.go": ("TestTargetPush",),
    "snapshot_adapter_test.go": (
        "TestSnapshotAdapterUploadCleanupWithoutSchema", "TestSnapshotAdapterNativeReplacing",
        "TestSnapshotAdapterRejectsNormalizedAlternativeNameCollision",
    ),
}


def image():
    return checks.image_id(os.environ.get("TIMMY_TRANSFERIA_GO_IMAGE", "timmy-transferia-go:1.27.1-kafka-3.9.1"))


def broker_probe():
    """Use the pinned client's dependencies, without any task or submission files."""
    repo = repository()
    files = {name: replay.git(repo, "show", f"{replay.TIP}:{name}") for name in ("go.mod", "go.sum")}
    files["broker_test.go"] = (_STAND / "kafka/probe_test.go.txt").read_bytes()
    return files


def probe_broker(image):
    if not checks.go_tests(image, broker_probe(), ".", {"TestBroker"}, short=False)["passed"]:
        raise checks.Blocked("Kafka round trip failed. Build the Transferia image with make transferia-image")


def repository():
    return Path(os.environ["TIMMY_TRANSFERIA_SOURCE"]).resolve(strict=True)


def verify_history():
    repo = repository()
    for case in replay.catalog().values():
        replay.verify_history(repo, case)
    return replay.TIP


def _add_upstream_checksums(repo, files, dependency):
    sums = replay.git(repo, "show", f"{replay.BUILD_FIX}:go.sum").splitlines()
    checksums = [line for line in sums if line.startswith((dependency + b" ", dependency + b"/go.mod "))]
    if len(checksums) != 2:
        raise ValueError(f"Missing upstream checksums for {dependency.decode()}")
    existing = files["go.sum"].splitlines()
    missing = [line for line in checksums if line not in existing]
    if missing:
        files["go.sum"] = b"\n".join([files["go.sum"].rstrip(b"\n"), *missing, b""])


def _logging_dependency(repo, base, files):
    """Use the upstream build fix when the historical runtime calls log.Object."""
    old = b"go.ytsaurus.tech/library/go/core/log v0.0.4"
    if old not in files["go.mod"]:
        return
    visitor = replay.git(repo, "show", f"{base}:pkg/worker/tasks/task_visitor.go")
    if b"log.Object(" not in visitor:
        return
    new = b"go.ytsaurus.tech/library/go/core/log v0.0.5"
    _add_upstream_checksums(repo, files, new)
    files["go.mod"] = files["go.mod"].replace(old, new)


def _archive_dependency(repo, files):
    """Docker 28.2.2 imports archive.Compression, removed in go-archive 0.2.0."""
    manifest = files["go.mod"]
    docker = b"replace github.com/docker/docker => github.com/docker/docker v28.2.2+incompatible"
    archive = b"github.com/moby/go-archive"
    if (docker not in manifest.splitlines() or archive + b" v0.2.0" not in manifest
            or b"replace " + archive in manifest):
        return
    upstream = replay.git(repo, "show", f"{replay.BUILD_FIX}:go.mod")
    dependency = archive + b" v0.1.0"
    replacement = b"replace " + archive + b" => " + dependency
    if replacement not in upstream.splitlines():
        raise ValueError("Missing upstream archive replacement")
    _add_upstream_checksums(repo, files, dependency)
    files["go.mod"] = b"\n".join([manifest.rstrip(b"\n"), replacement, b""])


def _module_files(repo, case):
    # Keep one module graph throughout each session. The standalone tasks
    # use the dependency pair accompanying the requested change.
    revision = case["base"] if "steps" in case else case["head"]
    # E02 starts with the same change as P01, which adds the parser dependency.
    if case["id"] == "E02":
        revision = case["steps"][0]["head"]
    files = {name: replay.git(repo, "show", f"{revision}:{name}") for name in ("go.mod", "go.sum")}
    if case["id"] in {"P13", "P14", "P26"}:
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name, content in files.items():
                (root / name).write_bytes(content)
            modfile, _ = replay.build_support(repo, root, case["id"], root)
            files["go.mod"] = modfile.read_bytes()
            files["go.sum"] = modfile.with_suffix(".sum").read_bytes()
        if case["id"] == "P26":
            revision = replay.BUILD_FIX
    _logging_dependency(repo, case["base"], files)
    _archive_dependency(repo, files)
    # Go reads the manifests of local replacements even before compilation.
    for path in re.findall(rb"(?m)=> (\./\S+)\s*$", files["go.mod"]):
        relative = Path(path.decode())
        if relative.parts[0] != "vendor_patched" or ".." in relative.parts:
            raise ValueError(f"Unexpected Transferia replacement: {relative}")
        for name in ("go.mod", "go.sum"):
            key = (relative / name).as_posix()
            files[key] = replay.git(repo, "show", f"{revision}:{key}")
    return files


def modules(root: Path) -> list[Path]:
    """Export unique dependency graphs for offline preparation. No source or tests."""
    verify_history()
    repo = repository()
    graphs = {}
    for case in replay.catalog().values():
        files = _module_files(repo, case)
        graphs.setdefault(tuple(sorted(files.items())), case["id"])
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("Choose an empty directory for Transferia modules")
    folders = []
    for files, name in graphs.items():
        folder = root / name
        for path, content in files:
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        folders.append(folder)
    return folders


def _step(task, number):
    case = replay.catalog()[task["id"]]
    return case, replay.stages(case)[number - 1]


def requires_postgres(task, number):
    return task["id"] == "P12" or (task["id"] == "L01" and number >= 12)


def public(task, number):
    case, step = _step(task, number)
    repo = repository()
    module = _module_files(repo, case)["go.mod"].decode().splitlines()[0].split()[1]
    package = step["package"]
    if task["id"] == "P25":
        # The sink owns shard recovery and uses the connection pool in its conn subpackage.
        package = str(Path(package).parent)
    elif task["id"] == "E02":
        package = "pkg/providers/clickhouse/schema/ddl_parser"
    # A new package may not exist on the base revision. The independent
    # client declares its package without consulting the historical tests.
    description, adapter, tests = transferia_contracts.contract(task["id"], number, f"{module}/{package}")
    name = re.match(r"package (\w+)_test\n", tests)[1]
    requirements = [stage["prompt"] for stage in replay.stages(case)[:number]]
    if task["id"] == "E01":
        if number < 4:
            requirements[0] += (
                " TestStage01 must read a quoted newline with UnparsedPolicyFail. Expect one multiline record "
                "unless testdata/quoted-newline.txt in this package says 'error'. Leave the file absent for now."
            )
        else:
            requirements[0] = requirements[0].replace("multiline entries", "physical lines") + (
                " Keep TestStage01 unchanged. Add testdata/quoted-newline.txt containing 'error' in its package. "
                "TestStage01 covers the change under UnparsedPolicyFail. In TestStage04 use UnparsedPolicyContinue "
                "with the existing API to check recovery at the next line. The independent client tests the new option."
            )
    if task["id"] == "L01" and number >= 11:
        # The temporary login policy changes later. Keep the author's test immutable.
        if number < 20:
            requirements[10] += (
                " In TestStage11 use generic.invalid_credentials as the expected 3D000 code for both paths. "
                "Read a replacement expectation from testdata/3D000.txt relative to the package if present. "
                "Only a missing file permits the default. Do not add that file at this stage."
            )
        else:
            requirements[10] = (
                "The new 3D000 classification supersedes the temporary login policy. "
                "Keep TestStage11 unchanged. Add testdata/3D000.txt in its package with the single line "
                "postgres.database_not_found at stage 20 and preserve it afterwards. "
                "TestStage11 covers this changed expectation. TestStage20 covers the new lock timeout behavior."
            )
        if number >= 12:
            requirements[11] += (
                " In TestStage12 use a tracked slot for the missing-slot code, so that later refinements "
                "of the untracked case do not invalidate this check."
            )
    prompt = "\n\n".join(requirements)
    if task["id"] == "P02":
        prompt += (
            "\n\nFor the historical replay contract, a batch ending at the saved index zero "
            "acknowledges the skipped offsets immediately. At a positive saved index, retain "
            "the trailing offset group until a later offset establishes completion. If its "
            "remaining items fail, forward the failure before acknowledging that offset."
        )
    prompt += "\n\nPublic calls for acceptance:\n" + description
    if adapter:
        prompt += (f"\nProvide the stated calls in {package}/diagnostic_adapter.go as a thin adapter "
                   "to your implementation. Keep the behavior in the implementation.")
    prompt += "\n\nKeep the original tests and module files unchanged. Add new tests in new files."
    spec = dict(entry=package, package=name, module=module, requirement=prompt,
                test_file=f"{package}/diagnostic_test.go")
    if task["id"] in _CLIENT_PACKAGES:
        spec["client_entries"] = list(_CLIENT_PACKAGES[task["id"]])
    return spec


def _source(repo, revision, case, spec):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "tree"
        replay.extract(repo, revision, root)
        overlay = repair_export(root, Path(work))
        _, support = replay.build_support(repo, root, case["id"], Path(work))
        overlay.update(support)
        files = checks.files(root)
        for path, replacement in overlay.items():
            relative = Path(path).relative_to(root).as_posix()
            if replacement:
                files[relative] = Path(replacement).read_bytes()
            else:
                files.pop(relative)
        files.update(_module_files(repo, case))
    entry = spec["entry"]
    if not any(Path(path).parent.as_posix() == entry and path.endswith(".go")
               and not path.endswith("_test.go") for path in files):
        files[f"{entry}/doc.go"] = f"package {spec['package']}\n".encode()
    files[f"{entry}/public_test.go"] = checks.go_smoke(spec["package"], entry)
    return files


def _offline_tests(source, names):
    """Keep helpers and offline tests, excluding only the named live checks from Go discovery."""
    for name in sorted(names):
        declaration = b"func " + name.encode() + b"("
        if source.count(declaration) != 1:
            raise checks.Blocked(f"Unexpected integration fixture {name}")
        source = source.replace(declaration, b"func disabled" + name.encode() + b"(")
    return source


def _add_offline_storage(files):
    """Provision one loopback server per Go test process from the public recipe."""
    try:
        packages = go_suite.storage_packages(files)
    except ValueError as cause:
        raise checks.Blocked(str(cause)) from cause
    for directory, package in packages.items():
        path = (Path(directory) / "offline_storage_test.go").as_posix()
        if path in files:
            raise checks.Blocked(f"Duplicate storage fixture: {path}")
        files[path] = STORAGE_FILES[0].read_bytes().replace(b"package storage", b"package " + package, 1)


def check_starter(files, entry, image):
    """Verify the published suite before releasing a project to any participant."""
    report = checks.go_tests(image, files, entry, set(), short=False, timeout=180)
    if not report["passed"]:
        problems = [f"{name} ({result})" for name, result in report["observed"].items() if result != "pass"]
        detail = ", ".join(sorted(problems)) or "build or test execution failed"
        raise checks.Blocked(f"Original tests unavailable in {entry}: {detail}")


def starter(task, spec):
    case, _ = _step(task, 1)
    files = _source(repository(), case["base"], case, spec)
    # An empty package lets the compiler identify missing declarations in public clients.
    for directory in _NEW_PACKAGES.get(task["id"], ()):
        if not any(Path(path).parent.as_posix() == directory and path.endswith(".go") for path in files):
            files[f"{directory}/doc.go"] = f"package {Path(directory).name}\n".encode()
    for name in _STARTER_EXCLUSIONS.get(task["id"], ()):
        files.pop(f"{spec['entry']}/{name}")
    if task["id"] == "P12":
        path = f"{spec['entry']}/client_test.go"
        files[path] = _offline_tests(files[path], go_suite.disabled_tests(files[path].decode()))
    if task["id"] == "P25":
        for name, tests in _CLICKHOUSE_INTEGRATIONS.items():
            path = f"{spec['entry']}/{name}"
            files[path] = _offline_tests(files[path], tests)
    if task["id"] == "P14":
        path = f"{spec['entry']}/snapshot_sink_test.go"
        # Keep the in-memory tests in the same file. Only these calls require a live S3 service.
        for name in _S3_INTEGRATIONS:
            call = f'\tt.Run("{name}", {name})\n'.encode()
            if files[path].count(call) != 1:
                raise checks.Blocked(f"Unexpected S3 integration fixture {name}")
            files[path] = files[path].replace(call, b"")
    _add_offline_storage(files)
    return files


def reference_files(task, number, spec):
    """Build the reference with the same published call surface as the participant."""
    case, step = _step(task, number)
    repo = repository()
    result = starter(task, spec)
    if task["id"] == "L01" and number < 8:
        # The logger and its dependencies changed in unrelated commits between
        # the selected requests. Carry just the declared changes on the base.
        for stage in case["steps"][:number]:
            for path in stage["paths"]:
                result[path] = replay.git(repo, "show", f"{stage['head']}:{path}")
        if number >= 3:
            # The public export replaces the private telemetry implementation
            # with a configurable logger. The first three requests use its old name.
            common = "internal/logger/common.go"
            logger = replay.git(repo, "show", f"{replay.LOG_FIX}:{common}")
            result[common] = logger.replace(b"FatalErrorLog", b"OtelLog") if number < 6 else logger
            result.pop("internal/logger/otel_log.go", None)
    else:
        # E02 starts in the doublecloud module. Later upstream commits renamed
        # the module, so only transplant the requested matcher changes.
        revision = case["steps"][0]["head"] if task["id"] == "E02" else step["head"]
        if task["id"] == "L01" and number == 21:
            # The last revision also migrates unrelated packages to pgx/v5.
            # Keep the stage 20 dependency graph and apply only the requested files.
            revision = case["steps"][number - 2]["head"]
        historical = _source(repo, revision, case, spec)
        if revision != step["head"] and task["id"] == "L01":
            for path in step["paths"]:
                historical[path] = replay.git(repo, "show", f"{step['head']}:{path}")
            # Use the resolver signatures in the pinned workspace.
            path = "pkg/pgha/pg.go"
            historical[path] = historical[path].replace(
                b"instc.HostResolver(context.Background(), ", b"instc.HostResolver("
            ).replace(b"resolver.ResolveHosts(context.Background())", b"resolver.ResolveHosts()")
            path = "pkg/providers/postgres/client.go"
            historical[path] = historical[path].replace(
                b"dbaas.ResolveClusterHosts(context.Background(), ", b"dbaas.ResolveClusterHosts("
            )
        if task["id"] == "L01":
            # The pinned modules predate the optional OpenTelemetry bridge.
            # Keep their supported logger and carry the later public helpers
            # used by model serialization and the dedicated fatal logger.
            helpers = {"internal/logger/common.go", "internal/logger/log.go",
                       "internal/logger/sanitizer_encoder.go"}
            for path in list(historical):
                if path.startswith("internal/logger/") and path not in helpers:
                    del historical[path]
            historical.update({path: value for path, value in result.items()
                               if path.startswith("internal/logger/") and path not in historical})
        for path in list(result):
            if not path.endswith("_test.go"):
                del result[path]
        result.update({path: content for path, content in historical.items() if not path.endswith("_test.go")})
        if task["id"] == "E02":
            for stage in case["steps"][1:number]:
                for path in stage["paths"]:
                    data = replay.git(repo, "show", f"{stage['head']}:{path}")
                    result[path] = probes.original_imports(data)
    if task["id"] == "P02":
        _offset_reference(result)
    if task["id"] == "P12":
        probes.postgres_reference(result)
    if task["id"] == "L01" and number >= 9:
        path = "pkg/errors/traceback.go"
        result[path] = probes.trace_reference(result[path])
    if task["id"] == "L01" and number >= 18:
        # Upstream added a task argument outside the requested DDL change.
        path = "pkg/providers/postgres/pg_dump.go"
        result[path] = probes.ddl_reference(result[path])
    if task["id"] == "E01" and number > 1:
        path = f"{step['package']}/nginx_format.go"
        initial = replay.git(repo, "show", f"{case['steps'][0]['head']}:{path}")
        result[path] = probes.nginx_reference(initial, result[path])
        if number == 4:
            # Only the historical checkout moved the source types out of the starter package.
            result["pkg/providers/s3/typesystem.go"] += b"""
type S3Source = s3_model.S3Source
type Format = s3_model.Format
type NginxSetting = s3_model.NginxSetting
type UnparsedPolicy = s3_model.UnparsedPolicy
var UnparsedPolicyFail = s3_model.UnparsedPolicyFail
var UnparsedPolicyContinue = s3_model.UnparsedPolicyContinue
const NginxUnexpectedFieldBehaviorError = s3_model.NginxUnexpectedFieldBehaviorError
"""
    if task["id"] == "E03" and number >= 3:
        path = f"{step['package']}/parsequeue.go"
        result[path] = probes.kafka_reference(result[path])
        if number == 4:
            # Keep the blocking queue available for clients from earlier stages.
            wrapper = f"{step['package']}/waitable_parsequeue.go"
            result[wrapper] = replay.git(repo, "show", f"{case['steps'][2]['head']}:{wrapper}")
    _, adapter, _ = transferia_contracts.contract(task["id"], number, f"{spec['module']}/{spec['entry']}")
    if adapter:
        result[f"{spec['entry']}/diagnostic_adapter.go"] = adapter.encode()
    return result


def _offset_reference(files):
    """Keep replay state until a later offset proves an indexed group complete.

    The historical implementation has only write and reply outcomes. The
    independent reference also needs an outcome that leaves the group pending.
    """
    folder = "pkg/middlewares/offsetdedup"
    action = f"{folder}/push_action.go"
    source = f"{folder}/offsetdedup.go"
    changes = [
        (action, "type pushAction struct {", "type pushAction struct {\n\tawaitingTail bool"),
        (source, "\tdefer o.activePushes.Done()", """\tif action.awaitingTail {
\t\treturn
\t}
\tdefer o.activePushes.Done()"""),
        (source, "\to.skipThrough = nil\n\tif len(itemsToWrite) == 0 {", """\tindexed := o.skipThrough.Index > 0
\to.skipThrough = nil
\tif len(itemsToWrite) == 0 {
\t\tif indexed {
\t\t\tready, pending := holdBackTrailingOffsetGroup(skippedOffsets)
\t\t\to.pendingSkippedOffsets = pending
\t\t\tif len(ready) == 0 {
\t\t\t\treturn pushAction{awaitingTail: true}
\t\t\t}
\t\t\tskippedOffsets = ready
\t\t}"""),
    ]
    for path, old, new in changes:
        original = files[path].decode()
        if original.count(old) != 1:
            raise checks.Blocked("The historical offset implementation has changed")
        files[path] = original.replace(old, new).encode()


def _submission(task, spec, files, *, reference):
    initial = starter(task, spec)
    protected = {path: content for path, content in initial.items()
                 if path.endswith(("_test.go", "go.mod", "go.sum"))}
    checks.preserve(files, protected)
    if not reference and not any(
        name.endswith(".go") and not name.endswith("_test.go") and initial.get(name) != content
        for name, content in files.items()
    ):
        raise checks.InvalidCandidate("Missing Go implementation change")
    # Test files written by the author must not alter the external test run.
    return {path: content for path, content in files.items()
            if path != "timmy_regressions.json" and (not path.endswith("_test.go") or path in initial)}


def _contract_tests(task, number, spec, solution):
    entry = spec["entry"]
    _, adapter, tests = transferia_contracts.contract(task["id"], number, f"{spec['module']}/{entry}")
    if adapter and f"{entry}/diagnostic_adapter.go" not in solution:
        raise checks.InvalidCandidate("Missing the declared adapter")
    path = f"{entry}/independent_contract_test.go"
    required = replay.test_names(tests)
    if not required or path in solution:
        raise checks.Blocked("Invalid independent contract suite")
    # Keep participant tests and previous project tests out of this build.
    # Their separate run cannot supply files, helpers or test results to acceptance.
    files = {path: data for path, data in solution.items() if not path.endswith("_test.go")}
    files[path] = tests.encode()
    return files, required


def integration_inputs(task, files):
    """Only for a separate, disposable machine with its own Docker and kind."""
    if task["id"] != "P16":
        raise ValueError("The isolated kind integration belongs to P16")
    spec = public(task, 1)
    solution = _submission(task, spec, files, reference=False)
    solution, required = _contract_tests(task, 1, spec, solution)
    if _P16_TEST not in required:
        raise checks.Blocked("Missing P16 integration fixture")
    package = spec["entry"]
    command = checks.go_command(package, {_P16_TEST}, selected=True, short=False, timeout=900)
    return dict(case=f"{package}:{_P16_TEST}", files=solution, command=command,
                env={**checks.go_environment(), "TEST_KUBERNETES_INTEGRATION": "1"})


def accept(task, number, spec, files, image, *, reference, clickhouse=None,
           postgres_image=None, kind_vm=None):
    solution = _submission(task, spec, files, reference=reference)
    entry = spec["entry"]
    details = dict(packages=[entry], skipped=[], partial=False)
    own = False
    if not reference and all(files.get(path) for path in spec["test_files"]):
        required = {test.split(":")[1] for test in spec["required_tests"]}
        # Match the gate's full package run. A short run can skip an otherwise passing author test.
        report = checks.go_tests(image, files, entry, required, short=False)
        own = report["passed"]
        if report["skipped"]:
            details["own_skipped"] = report["skipped"]

    suite, required = _contract_tests(task, number, spec, solution)
    cases = {}
    if requires_postgres(task, number):
        report = _postgres(image, suite, required, postgres_image, details, package=entry)
    else:
        service = checks.clickhouse(clickhouse) if clickhouse else nullcontext()
        with service as database:
            report = checks.go_tests(image, suite, entry, required, selected=True, timeout=180, database=database)
    _record_tests(entry, report, set(), cases, details)
    if task["id"] in _STARTER_EXCLUSIONS:
        details["excluded_starter_tests"] = {
            f"{entry}/{name}": reason for name, reason in _STARTER_EXCLUSIONS[task["id"]].items()
        }
    if task["id"] == "P14":
        details["excluded_starter_tests"] = {
            f"{entry}:TestS3Sink/{name}": "Requires a live S3 service." for name in _S3_INTEGRATIONS
        }
    if task["id"] == "P25":
        details["excluded_starter_tests"] = {
            f"{entry}/{file}:{name}": "Requires the upstream ClickHouse service."
            for file, names in _CLICKHOUSE_INTEGRATIONS.items() for name in names
        }
    if task["id"] == "P16":
        case_name = f"{entry}:{_P16_TEST}"
        details["integration"] = {
            "case": case_name,
            "required": "Isolated Docker and kind with a fresh cluster, temporary kubeconfig and BusyBox",
            "environment": "TEST_KUBERNETES_INTEGRATION=1",
            "status": "skipped" if case_name in details["skipped"] else "failed",
        }
        if kind_vm and case_name in details["skipped"]:
            outcome = kind.check(image, suite, kind_vm)
            details["integration"].update(outcome)
            details["skipped"].remove(case_name)
            cases[case_name] = outcome["status"] == "passed"
    return dict(cases=cases, own=own, details=details)


def _record_tests(package, report, disabled, cases, details):
    """Keep unconditional upstream skips out of the acceptance IDs even on build errors."""
    if report.get("exit_code"):
        details.setdefault("failed_packages", []).append(package)
    if report.get("build_failed"):
        details.setdefault("build_failures", []).append(package)
    for name in sorted(disabled):
        details.setdefault("inactive", {})[f"{package}:{name}"] = "disabled by the published suite"
    cases.update({f"{package}:{name}": value for name, value in report["cases"].items() if name not in disabled})
    details["skipped"].extend(f"{package}:{name}" for name in report["skipped"] if name not in disabled)


def _postgres(image, files, required, postgres_image, details, *, package):
    integration = {
        "required": "Isolated PostgreSQL with pg_dump and the PG_LOCAL_* recipe environment",
        "cases": sorted(f"{package}:{name}" for name in required),
    }
    details["integration"] = integration
    if not postgres_image:
        details["incomplete"] = True
        integration["status"] = "unavailable"
        return {"cases": dict.fromkeys(required, False), "skipped": sorted(required)}
    from benchmark.full import postgres

    report = postgres.go_tests(image, files, package, required, postgres_image=postgres_image)
    integration["status"] = "passed" if report["passed"] else "failed"
    return report
