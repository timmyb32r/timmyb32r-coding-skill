"""Run named Go tests and refuse empty, interrupted or skipped evidence."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path


def test_names(source):
    return set(re.findall(r"(?m)^func\s+(Test[A-Z0-9_]\w*)\s*\(", source))


def assess(output, returncode, required):
    passed = set()
    skipped = set()
    failed = set()
    finished = False
    errors = []
    failures = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            errors.append(line)
            continue
        name = event.get("Test")
        action = event.get("Action")
        if action in ("build-output", "output"):
            message = event["Output"].rstrip()
            errors.append(message)
            if name and (
                "Error:" in message or "FAIL:" in message or "panic:" in message
            ):
                failures.append(message)
        if action == "pass":
            if name:
                passed.add(name)
            else:
                finished = True
        if action == "skip":
            skipped.add(name or "(package)")
        if action == "fail":
            failed.add(name or "(package)")
    missing = required - passed
    if returncode or failed or not finished:
        status = "failed" if failed - {"(package)"} else "blocked"
    elif missing or skipped or not required:
        status = "incomplete"
    else:
        status = "passed"
    return dict(
        status=status,
        passed=sorted(passed & required),
        missing=sorted(missing),
        skipped=sorted(skipped),
        failed=sorted(failed),
        diagnostics=[] if status == "passed" else failures[:8] + errors[-16:],
    )


def repair_export(snapshot, scratch):
    """Apply narrow historical upstream build fixes to a disposable overlay only."""
    overlay = {}
    runtime = snapshot / "pkg/abstract/runtime.go"
    removed = """func RuntimesParamsEqual(runtime, anotherRuntime Runtime) bool {
\treturn RuntimesEqual(RuntimeCopyWithDefaults(runtime), RuntimeCopyWithDefaults(anotherRuntime))
}

"""
    if runtime.exists() and removed in runtime.read_text():
        replacement = scratch / runtime.name
        replacement.write_text(runtime.read_text().replace(removed, ""))
        overlay[str(runtime)] = str(replacement)
    k8s = snapshot / "pkg/abstract/k8s_runtime.go"
    if k8s.exists() and "return K8sRuntimeType" in k8s.read_text():
        overlay[str(k8s)] = ""
    return overlay


def synchronize_fixture(source):
    """P15 used a goroutine and an unsynchronized bytes.Buffer as a fake pipe."""
    launch = "\n\t\t\tgo func() {\n\t\t\t\t_, _ = wout.Write("
    if source.count(launch) != 1:
        raise ValueError("unexpected Docker fixture")
    # Keep the mock payload, framing, errors and all assertions unchanged.
    return source.replace(launch, launch.replace("go func()", "func()"))


def run_tests(
    snapshot,
    package,
    fixtures,
    extra="",
    compatible=False,
    timeout=180,
    all_tests=False,
    modfile=None,
    overrides=None,
    injected_test=None,
):
    snapshot = snapshot.resolve()
    sources = [
        snapshot / name for name in fixtures if Path(name).parent == Path(package)
    ]
    if injected_test:
        sources.append(injected_test)
    if not sources:
        raise ValueError(f"No fixture in {package}")
    required = set().union(*(test_names(source.read_text()) for source in sources))
    if not required:
        raise ValueError("No Go test entry points")
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder)
        overlay = repair_export(snapshot, scratch) if compatible else {}
        overlay.update(overrides or {})
        changes = [Path(name).relative_to(snapshot).as_posix() for name in overlay]
        fixture = sources[0].read_text()
        synchronize = (
            compatible
            and package == "pkg/docker"
            and "TestDockerWrapper_Run_Success" in required
        )
        if synchronize:
            fixture = synchronize_fixture(fixture)
            changes.append("synchronous Docker test producer")
        if extra:
            extra_names = test_names(extra)
            if not extra_names or extra_names & required:
                raise ValueError("Invalid probe names")
            required.update(extra_names)
        if extra or synchronize:
            target = scratch / sources[0].name
            target.write_text(fixture + "\n" + extra)
            overlay[str(sources[0])] = str(target)
        arguments = [
            "go",
            "test",
            "-json",
            "-short",
            "-count=1",
            "-mod=readonly",
            "-p=3",
            f"-timeout={timeout}s",
        ]
        if modfile:
            arguments += ["-modfile", str(modfile)]
        if not all_tests:
            arguments += ["-run", "^(" + "|".join(sorted(required)) + ")$"]
        if overlay:
            spec = scratch / "overlay.json"
            spec.write_text(json.dumps({"Replace": overlay}))
            arguments += ["-overlay", str(spec)]
        env = dict(os.environ, GOWORK="off", GOPROXY="off", CGO_ENABLED="0", GOFLAGS="")
        try:
            result = subprocess.run(
                [*arguments, "./" + package],
                cwd=snapshot,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout + 90,
                text=True,
                errors="replace",
            )
        except subprocess.TimeoutExpired:
            return dict(status="blocked", diagnostics=["timeout"], adjustments=changes)
        return dict(
            assess(result.stdout, result.returncode, required), adjustments=changes
        )
