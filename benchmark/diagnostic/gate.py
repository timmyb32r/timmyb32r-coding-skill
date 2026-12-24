"""Public checks for the SCB author, independent of hidden test results."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import tempfile
import time
import uuid

import slop

ENTRY_FILE = slop.ENTRY_FILE
ENTRY_COMMAND = slop.ENTRY_COMMAND
_ENTRY_ARGS = shlex.split(ENTRY_COMMAND)
_RUN_TIMEOUT = 120
_DRIVER = Path(__file__).with_name("gate_runner.py")

# Values for documented usage placeholders. A placeholder stands for the
# caller's own local fixture: a path the gate substitutes with a disposable
# name so the command can start without external services, or an input the
# candidate must already have. Input fixtures are left unresolved and mark
# the invocation unrunnable.
_PLACEHOLDER_VALUES = {
    "<name>": "gatevault",
    "<path>": "gate-fixture.tmp",
    "<file>": "gate-fixture.tmp",
    "<url>": "http://localhost:1/",
    "<module_name>": "dyna",
    "<string or path to SQL like file>": "gate-query.sql",
    "<path to output file>": "gate-out.csv",
    "<output_dir>": "gate-gen",
}
_INPUT_PATH_FLAGS = {
    "--data", "--sample", "--sql", "--input", "--file", "--path", "--sde", "--dir",
    "--schema", "--config", "-f", "--mount",
}
_OUTPUT_PATH_FLAGS = {
    "-o", "--out", "--output", "--report", "--report-file", "--meta-out",
}
_ANY_PLACEHOLDER = re.compile(r"<[^<>]*>")
_MULTIWORD = re.compile(r"<[^<>]* [^<>]*>")
_FIXTURE_SUFFIX = re.compile(r"^[\w./-]+\.(?:circ|csv|tsv|sql|json|jsonl|yaml|yml|txt|parquet|tmp)$")
_STATUSES = ("ok", "caught", "unrunnable", "inconclusive", "timeout")


def _substitute(token: str) -> str:
    for placeholder, value in _PLACEHOLDER_VALUES.items():
        if placeholder in token:
            token = token.replace(placeholder, value)
    return token


def _unescape(specification: str) -> str:
    text = specification.replace(slop.ENTRY_PLACEHOLDER, ENTRY_COMMAND)
    return text.replace("&lt;", "<").replace("&gt;", ">")


def _strip_entry(argv: list[str]) -> list[str] | None:
    """Command arguments without the entry prefix, or None when not an entry call."""
    if argv[:len(_ENTRY_ARGS)] == _ENTRY_ARGS:
        return argv[len(_ENTRY_ARGS):]
    return None


def _join_continuations(lines: list[str]) -> list[tuple[int, str]]:
    r"""Join ``\``-continued lines, remembering each group's start line."""
    joined: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if joined and joined[-1][1].endswith("\\"):
            start, text = joined[-1]
            joined[-1] = (start, text[:-1] + " " + line)
        else:
            joined.append((index, line))
    return joined


def _split_command(command: str) -> list[str]:
    """Split a command line, keeping multiword placeholders as single tokens.

    Markers replace the placeholders before splitting and are restored inside
    every token afterwards, so punctuation glued to a placeholder survives.
    """
    protected: list[str] = []

    def stash(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"__GATE_PLACEHOLDER_{len(protected) - 1}__"

    guarded = _MULTIWORD.sub(stash, command)
    try:
        tokens = shlex.split(guarded)
    except ValueError:
        return None
    for index, token in enumerate(tokens):
        for number, placeholder in enumerate(protected):
            token = token.replace(f"__GATE_PLACEHOLDER_{number}__", placeholder)
        tokens[index] = token
    return tokens


def _table_rows(text: str) -> list[dict]:
    found: list[dict] = []
    for number, row in enumerate(text.splitlines()):
        row = row.lstrip()
        if not row.startswith("|"):
            continue
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        argv = None
        for cell in cells:
            match = re.fullmatch(r"`" + re.escape(ENTRY_COMMAND) + r"(?: ([^`]+))?`", cell)
            if match:
                argv = _split_command(match.group(1)) if match.group(1) else []
                break
        if argv is None:
            continue
        expect: int | str | None = None
        if "non-zero" in row or "nonzero" in row:
            expect = "nonzero"
        for cell in cells:
            match = re.fullmatch(r"`(\d+)`", cell)
            if match:
                expect = int(match.group(1))
        found.append({"argv": argv, "expect": expect, "source": "table",
                      "line": number})
    return found


def _example_lines(text: str) -> list[dict]:
    """`$ `-prefixed entry calls anywhere in the spec, with their exit codes.

    The scan is global, not fence-bound: an ``Exit code: N`` paragraph right
    after the block belongs to the example, and a nested fence cannot hide a
    prompt line. The scan for the expectation stops at the next prompt line,
    the next fence opener, or the next heading. A prompt that does not start
    with the exact entry command is not an example.
    """
    joined = _join_continuations(text.splitlines())
    found: list[dict] = []
    for position, (start, line) in enumerate(joined):
        stripped = line.lstrip()
        if not stripped.startswith("$ "):
            continue
        argv = _split_command(stripped[2:])
        remaining = _strip_entry(argv) if argv else None
        if remaining is None:
            continue
        expect = None
        for _, following in joined[position + 1 :]:
            fs = following.lstrip()
            if fs.startswith("$ "):
                break
            if fs.startswith("```") and fs.strip() != "```":
                break
            for pattern in (r"# exit (\d+)", r"(?:Exit code):?\s*(\d+)",
                            r"#.*?\bexit\s+(\d+)"):
                match = re.search(pattern, following, re.IGNORECASE)
                if match:
                    expect = int(match.group(1))
                    break
            if expect is not None:
                break
            if re.match(r"^#{1,6}\s", fs):
                break
        found.append({"argv": remaining, "expect": expect, "source": "example",
                      "line": start})
    return found


def _usage_lines(text: str) -> list[dict]:
    """Standalone lines that are exactly the entry command, anywhere in the spec.

    Catches usage shapes outside fences, including blocks nested inside list
    items. Prose mentions inside a sentence do not start the line and are
    ignored.
    """
    found: list[dict] = []
    for start, line in _join_continuations(text.splitlines()):
        stripped = line.lstrip()
        if stripped != ENTRY_COMMAND and not stripped.startswith(ENTRY_COMMAND + " "):
            continue
        argv = _split_command(stripped)
        remaining = _strip_entry(argv) if argv else None
        if remaining is None:
            continue
        found.append({"argv": remaining, "expect": None, "source": "usage",
                      "line": start})
    return found


def extract_invocations(specification: str) -> list[dict]:
    """Collect documented example commands and their expected exit codes.

    Recognizes `$ `-prefixed entry commands in fences with a following
    `# exit N` comment, table rows whose cell is exactly the entry command
    (``Syntax`` rows document the shape, stdout/stderr rows document the
    exit), and standalone entry-command lines anywhere in the spec.
    Placeholders are kept verbatim for the caller to resolve against local
    fixtures; prose mentions of the command are ignored.
    """
    text = _unescape(specification)
    found = sorted(_table_rows(text) + _example_lines(text) + _usage_lines(text),
                   key=lambda entry: entry["line"])
    unique: list[dict] = []
    for entry in found:
        existing = next((item for item in unique if item["argv"] == entry["argv"]), None)
        if existing is None:
            unique.append(entry)
        else:
            _merge_details(existing, entry)
    return unique


def _path_available(token: str, available: dict[str, str]) -> bool:
    """A file or a directory root present in the staged workspace."""
    normalized = token.rstrip("/").removeprefix("./")
    return token in available or any(
        key == normalized or key.startswith(normalized + "/") for key in available
    )


def _resolvable(argv: list[str], files: dict[str, str], assets: dict[str, bytes] | None = None) -> bool:
    """Whether the substituted command can run without unprovided fixtures."""
    available = dict(files)
    available.update({name: "" for name in (assets or {})})
    for index, token in enumerate(argv):
        if _ANY_PLACEHOLDER.search(token):
            return False
        if any(char in token for char in "[]{}*?"):
            return False
        if index > 0 and argv[index - 1] in _OUTPUT_PATH_FLAGS:
            continue
        if _FIXTURE_SUFFIX.match(token) and not _path_available(token, available):
            return False
        if "/" in token and not token.startswith("http") and not _path_available(token, available):
            return False
        if index > 0 and argv[index - 1] in _INPUT_PATH_FLAGS and not _path_available(token, available):
            return False
    return True


def _asset_roots_from(assets: dict[str, bytes] | None) -> list[str]:
    """Directory roots of staged assets: the paths a candidate may not replace."""
    return sorted({key.split("/", 1)[0] for key in (assets or {})})


def _prepare_payload(
    files: dict[str, str], assets: dict[str, bytes] | None = None,
    asset_roots: list[str] | None = None,
) -> tuple[Path, tempfile.TemporaryDirectory]:
    """Stage the candidate and pinned assets. The caller keeps it alive.

    Assets arrive as bytes and may expand directories, mirroring the archive
    the hidden grader builds. A candidate path replacing a pinned asset root
    is a grading-time ``invalid_submission``; the gate reports it as a verdict.
    """
    slop.validate_asset_paths(files, asset_roots or _asset_roots_from(assets))
    directory = tempfile.TemporaryDirectory(prefix="timmy-gate-")
    try:
        root = Path(directory.name)
        (root / "submission").mkdir(parents=True)
        slop._write_files(root / "submission", files)
        for name, contents in (assets or {}).items():
            slop._write_files(root / "submission", {name: ""})
            (root / "submission" / name).write_bytes(contents)
        payload = root / "input.tar"
        with tarfile.open(payload, "w", dereference=True) as archive:
            archive.add(root / "submission", "submission")
        return payload, directory
    except BaseException:
        directory.cleanup()
        raise


def _merge_invocation(invocations: list[dict], entry: dict, origin: str,
                      rank: int = 0) -> None:
    """Add one invocation, deduplicating by argv with a fixed priority.

    The first occurrence keeps its place; a missing documented expectation is
    filled from any later occurrence. A conflict between two documented
    expectations is resolved by rank: older prior < newer prior < current.
    """
    entry["origin"] = origin
    entry["rank"] = rank
    entry["origin_rank"] = rank
    entry["source_rank"] = rank
    existing = next((item for item in invocations
                     if item["argv"] == entry["argv"]), None)
    if existing is None:
        invocations.append(entry)
        return
    _merge_details(existing, entry)


def _merge_details(existing: dict, entry: dict) -> None:
    """Keep the first position, executable evidence and newest explicit expectation."""
    if existing["source"] == "usage" and entry["source"] != "usage":
        existing["source"] = entry["source"]
        if "source_rank" in entry:
            existing["source_rank"] = entry["source_rank"]
    if entry["expect"] is None:
        return
    if existing["expect"] is None or entry.get("rank", 0) > existing.get("rank", 0):
        if existing["expect"] is not None and existing["expect"] != entry["expect"]:
            existing["origin"] = entry["origin"]
            if "origin_rank" in entry:
                existing["origin_rank"] = entry["origin_rank"]
        existing["expect"] = entry["expect"]
        if "rank" in entry:
            existing["rank"] = entry["rank"]


def _inconclusive(reason: str) -> dict:
    return {"status": "inconclusive", "evidence": reason}


def _execute(payload: Path, image: str, env: dict, commands: list[list[str]], *, independent=False) -> list[dict]:
    """Run public checks in the grading image, with no hidden inputs."""
    if not commands:
        return []
    container = f"timmy-gate-{uuid.uuid4().hex}"
    command = [
        *slop.sandbox_flags(container, extra_env=sorted(env.items())),
        image, "sh", "-c",
        slop.container_prepare() + 'exec "$@"', "sh",
        slop.ENTRY_INTERPRETER, "-I", "-B", "-c", _DRIVER.read_text(),
        json.dumps(commands), str(slop.SCRATCH / slop.SUBMISSION_DIR),
        "independent" if independent else "sequence",
    ]
    try:
        with payload.open("rb") as stream:
            result = subprocess.run(command, stdin=stream, capture_output=True,
                                    text=True, errors="replace", timeout=_RUN_TIMEOUT)
        if result.returncode == 0:
            checks = json.loads(result.stdout)
            if isinstance(checks, list) and len(checks) == len(commands) and all(
                isinstance(check, dict)
                and check.get("status") in ("ok", "timeout", "inconclusive")
                and (check["status"] != "ok" or type(check.get("exit")) is int)
                for check in checks
            ):
                return checks
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    finally:
        try:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    return [_inconclusive("Gate container did not return a complete result") for _ in commands]


def command_verdict(run: dict, argv: list[str], expect: int | str | None) -> dict:
    """Normal exits, signals and timeouts come from subprocess, never shell heuristics."""
    status = run.get("status")
    if status != "ok":
        return {"status": status or "inconclusive", "caught": status == "timeout"}
    exit_code = run["exit"]
    caught = exit_code < 0
    if exit_code != 0 and run.get("traceback"):
        caught |= any(
            line.startswith(("NameError:", "UnboundLocalError:", "ModuleNotFoundError:", "ImportError:"))
            for line in run.get("evidence", "").splitlines()
        )
    if expect is not None:
        caught |= (exit_code == 0 if expect == "nonzero" else exit_code != expect)
    elif exit_code != 0:
        # Without an explicit exit contract, a crash or a rejected usage shape
        # is useful evidence. Other domain errors are not diagnosed here.
        caught |= bool(run.get("traceback") or (
            argv and exit_code in (1, 2) and run.get("usage")
        ))
    return {"status": "caught" if caught else "ok", "caught": caught}


def _failed_gate(verdict: dict, status: str, reason: str) -> dict:
    invalid = status == "invalid"
    verdict["submission"] = {"valid": not invalid}
    if invalid:
        verdict["submission"]["reason"] = reason
    verdict["syntax"] = {"status": "inconclusive", "evidence": [reason]}
    verdict["import"] = _inconclusive(reason)
    verdict["commands"] = []
    return verdict


def gate_from_context(files: dict[str, str], context: dict) -> dict:
    return gate(files, context["requirement"], context["prior_specs"],
                image=context["image"], assets=context["assets"],
                asset_roots=context["asset_roots"], task_name=context["task_name"],
                env=context.get("env", {}))


def _plan_commands(current_spec: str, prior_specs: list[str], files: dict, assets: dict):
    invocations = []
    for rank, (spec, origin) in enumerate(
        [(prior, "prior") for prior in prior_specs] + [(current_spec, "current")]
    ):
        for entry in extract_invocations(spec):
            _merge_invocation(invocations, entry, origin, rank)
    results, runnable = [], []
    for entry in invocations:
        result = {key: entry[key] for key in ("argv", "origin", "expect")}
        argv = [_substitute(token) for token in entry["argv"]]
        usage_template = entry["source"] == "usage" and any(
            _ANY_PLACEHOLDER.search(token) for token in entry["argv"]
        )
        if usage_template or not _resolvable(argv, files, assets):
            result["status"] = "unrunnable"
        else:
            runnable.append((result, argv))
        results.append(result)
    return results, runnable


def _dynamic_namespace(source: str) -> bool:
    """Explicit dynamic bindings make the undefined-global judgment uncertain."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return False
    return any(
        isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Name) and node.func.id in {"globals", "exec"}
            or isinstance(node.func, ast.Attribute) and node.func.attr == "exec_module"
        )
        for node in ast.walk(tree)
    )


def _source_templates(files: dict[str, str]) -> tuple[set[str], dict[str, set[str]]]:
    """Sources explicitly read as text by a generator have a different contract."""
    referenced = set()
    imported = set()
    bindings = {}
    for name, source in files.items():
        if not name.endswith(".py"):
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        calls = {node.func.attr for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        if calls & {"read_text", "read_bytes"} and calls & {"write_text", "write_bytes"}:
            literals = {node.value for node in ast.walk(tree)
                        if isinstance(node, ast.Constant) and isinstance(node.value, str)}
            referenced.update(literals)
            assigned = {match.group(1) for literal in literals
                        for match in re.finditer(r"(?m)^\s*([A-Za-z_]\w*)\s*=", literal)}
            for path in files:
                if path in literals or Path(path).name in literals:
                    bindings.setdefault(path, set()).update(assigned)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.rsplit(".", 1)[-1] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.rsplit(".", 1)[-1])
                imported.update(alias.name for alias in node.names)
    templates = {name for name in files if name != ENTRY_FILE and
                 Path(name).stem not in imported and (name in referenced or Path(name).name in referenced)}
    return templates, bindings


def static_checks(files: dict[str, str]) -> list[dict]:
    """Parse Python source with Ruff on stdin; never load candidate configuration."""
    checks = []
    templates, bindings = _source_templates(files)
    deadline = time.monotonic() + 15
    for name in sorted(files):
        if not name.endswith(".py"):
            continue
        remaining = deadline - time.monotonic()
        result = {"file": name, "tool": "ruff F821,F823"}
        if remaining <= 0:
            checks.append({**result, "status": "inconclusive", "evidence": "Static check budget exhausted"})
            continue
        try:
            run = subprocess.run(
                ["ruff", "check", "--isolated", "--no-cache", "--select", "F821,F823",
                 "--output-format", "json", "--stdin-filename", "candidate.py", "-"],
                input=files[name], text=True, capture_output=True, timeout=min(5, remaining),
            )
            findings = json.loads(run.stdout)
            if (run.returncode not in (0, 1) or not isinstance(findings, list)
                    or any(not isinstance(item, dict) or "code" not in item
                           or not isinstance(item.get("location"), dict)
                           or "row" not in item["location"] or "message" not in item
                           for item in findings)):
                raise ValueError("Incomplete Ruff result")
        except (OSError, ValueError, subprocess.SubprocessError):
            checks.append({**result, "status": "inconclusive", "evidence": "Static checker unavailable or incomplete"})
            continue

        dynamic = name in templates or _dynamic_namespace(files[name])
        definite = []
        uncertain = []
        for finding in findings:
            if finding["code"] not in {"F821", "F823"}:
                continue  # Python syntax is checked separately in its target image.
            message = f"line {finding['location']['row']}: {finding['message']}"
            # A generator can prepend a binding even when some helpers from the
            # template are also imported directly. Verify its emitted program.
            generated_binding = any(finding["message"] == f"Undefined name `{binding}`"
                                    for binding in bindings.get(name, ()))
            if finding["code"] == "F821" and (dynamic or generated_binding):
                uncertain.append(message)
            else:
                definite.append(message)
        status = "caught" if definite else "inconclusive" if uncertain else "ok"
        details = "\n".join(definite + uncertain)
        if uncertain:
            details += "\nCheck runtime or emitted source to resolve dynamic bindings"
        checks.append({**result, "status": status, "evidence": details[-1500:]})
    return checks


def _build_commands(files: dict[str, str]) -> list[tuple[tuple[str, ...], list[str]]]:
    """Recognize standalone sources; project builds need their own flags and dependencies."""
    commands = []
    project_files = {"Makefile", "CMakeLists.txt", "meson.build", "Cargo.toml",
                     "go.mod", "go.work", "pom.xml", "build.gradle", "build.gradle.kts"}
    project_build = any(Path(name).name in project_files for name in files)
    sources = sorted(files)
    for name in sources:
        suffix = Path(name).suffix
        path = "./" + name
        if suffix in {".js", ".cjs", ".mjs"}:
            commands.append(((name,), ["node", "--check", path]))
        elif suffix in {".sh", ".bash"}:
            shell = "bash" if suffix == ".bash" or "bash" in files[name].split("\n", 1)[0] else "sh"
            commands.append(((name,), [shell, "-n", path]))
        elif suffix in {".c", ".cc", ".cpp", ".cxx"} and not project_build:
            compiler = "cc" if suffix == ".c" else "c++"
            flags = [] if suffix == ".c" else ["-std=c++20"]
            commands.append(((name,), [compiler, *flags, "-fsyntax-only", path]))
    if project_build:
        return commands

    rust = [name for name in sources if name.endswith(".rs")]
    if len(rust) == 1:
        commands.append((tuple(rust), ["rustc", "--edition=2021", "--crate-type=lib",
                                  "--emit=metadata", "-o", str(Path("/tmp") / "gate-rust.rmeta"), "./" + rust[0]]))
    go = [name for name in sources if name.endswith(".go") and not name.endswith("_test.go")]
    if go and len({Path(name).parent for name in go}) == 1:
        package = "./" + Path(go[0]).parent.as_posix()
        # A list of .go files bypasses build constraints; compile the package
        # in the current target environment, without fetching modules.
        commands.append((tuple(go), ["env", "GO111MODULE=off", "GOPROXY=off", "GOSUMDB=off", "GOTOOLCHAIN=local",
                                      "go", "build", "-o", str(Path("/tmp") / "gate-go"), package]))
    typescript = [name for name in sources if Path(name).suffix in {".ts", ".mts", ".cts"}]
    if typescript:
        if "tsconfig.json" in files:
            commands.append((tuple(typescript),
                             ["tsc", "--project", "./tsconfig.json", "--noEmit", "--pretty", "false"]))
        else:
            commands.append((tuple(typescript),
                             ["tsc", "--noEmit", "--target", "es2022", "--module", "nodenext",
                              "--pretty", "false", *["./" + name for name in typescript]]))
    java = [name for name in sources if name.endswith(".java")]
    if java:
        commands.append((tuple(java), ["javac", "-proc:none", "-d", "/tmp",
                                             *["./" + name for name in java]]))
    return commands


def _literal_invocation_paths(node: ast.AST):
    """Only a literal argument is evidence of direct invocation of a raw path."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, (ast.List, ast.Tuple)):
        for item in node.elts:
            yield from _literal_invocation_paths(item)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"str", "Path"}:
        for item in node.args:
            yield from _literal_invocation_paths(item)


def _unexpanded_templates(files: dict[str, str]) -> set[str]:
    """Find text templates with explicit substitutions, excluding known runtime consumers."""
    templates, _ = _source_templates(files)
    expanded = set()
    runtime_literals = set()
    for name, source in files.items():
        if not name.endswith(".py"):
            if name not in templates:
                runtime_literals.update(path for path in templates
                                        if Path(path).name in source)
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        replacements = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr == "replace" and node.args:
                marker = node.args[0]
                if isinstance(marker, ast.Constant) and isinstance(marker.value, str):
                    if re.fullmatch(r"@[\w.-]+@|\{\{[^{}]+\}\}|\$\{[^{}]+\}", marker.value):
                        replacements.add(marker.value)
            elif node.func.attr in {"run", "Popen", "call", "check_call", "check_output",
                                    "spec_from_file_location", "run_path"}:
                invocation_args = [*node.args, *(keyword.value for keyword in node.keywords
                                                  if keyword.arg in {"args", "location", "path_name"})]
                for arg in invocation_args:
                    runtime_literals.update(_literal_invocation_paths(arg))
        literals = {node.value for node in ast.walk(tree)
                    if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        expanded.update(path for path in templates
                        if (path in literals or Path(path).name in literals)
                        and any(marker in files[path] for marker in replacements))
    return {path for path in expanded
            if not any(literal == path or literal == Path(path).name
                        or literal.endswith("/" + path) for literal in runtime_literals)}


def _build_verdict(name: str, argv: list[str], run: dict) -> dict:
    observation = command_verdict(run, argv, 0)
    evidence = run.get("evidence", "")
    # A missing SDK, dependency or compiler is a limitation of this check, not
    # proof that the submitted program cannot build in its intended environment.
    unavailable = (
        "no such file or directory", "file not found", "cannot find crate",
        "cannot find module", "no required module provides package", "module lookup disabled",
        "cannot find package", "package does not exist", "unrecognized command-line option", "not in std",
        "command not found", "executable file not found", "failed to initialize build cache",
        "build constraints exclude all go files",
    )
    status = observation["status"]
    if argv[0] in {"sh", "bash"} and "unexpected EOF while looking for matching" in evidence:
        status = "caught"
    if status in {"caught", "timeout"} and any(marker in evidence.lower() for marker in unavailable):
        status = "inconclusive"
    return {"file": name, "tool": " ".join(argv[:2]), "status": status, "evidence": evidence[-1500:]}


def gate(files: dict[str, str], current_spec: str, prior_specs: list[str] | None = None,
         image: str | None = None, assets: dict[str, bytes] | None = None,
         asset_roots: list[str] | None = None, task_name: str | None = None,
         env: dict[str, str] | None = None) -> dict:
    """Check a public workspace, with separate import and command-sequence state."""
    resolved_image = image or slop.resolve_image(task_name)
    verdict = {"files": len(files), "image": resolved_image,
               "entry": "present" if ENTRY_FILE in files else "missing"}
    try:
        payload, directory = _prepare_payload(files, assets, asset_roots)
    except slop.InvalidSubmission as error:
        return _failed_gate(verdict, "invalid", str(error))
    except OSError:
        return _failed_gate(verdict, "inconclusive", "Could not stage the public workspace")

    python = [slop.ENTRY_INTERPRETER, "-I", "-B"]
    templates = _unexpanded_templates(files)
    modules = {name for name in files if name.endswith(".py")}
    compile_prefix = [*python, "-c",
        "import pathlib,sys; [compile(pathlib.Path(f).read_bytes(), f, 'exec') for f in sys.argv[1:]]"]
    compile_command = [*compile_prefix, *sorted(modules - templates)]
    import_command = [*python, "-c",
        "import sys\nfrom pathlib import Path\n"
        "assert Path('main.py').is_file(), 'Entry file missing'\n"
        "sys.path.insert(0, '.')\ntry:\n import main\nexcept SystemExit:\n pass"]
    with directory:
        verdict["static"] = static_checks(files)
        build_commands = _build_commands(files)
        build_commands.extend(((name,), [*compile_prefix, name])
                              for name in sorted(modules & templates))
        # Separate resource budgets: a slow compiler must not suppress the Python
        # import and the existing documented public invocations.
        checks = _execute(payload, resolved_image, env or {}, [compile_command, import_command])
        syntax, imported = checks
        builds = (_execute(payload, resolved_image, env or {},
                           [argv for _, argv in build_commands], independent=True)
                  if build_commands else [])
        verdict["build"] = []
        for (sources, argv), run in zip(build_commands, builds, strict=True):
            observation = _build_verdict(", ".join(sources), argv, run)
            if set(sources) <= templates:
                observation["status"] = "inconclusive"
                observation["evidence"] += "\nCheck the emitted source after the generator substitutes its template values."
            verdict["build"].append(observation)
        planned_sources = {name for sources, _ in build_commands for name in sources}
        for name in sorted(files):
            if (Path(name).suffix in {".c", ".cc", ".cpp", ".cxx", ".rs", ".go", ".java", ".ts", ".mts", ".cts"}
                    and name not in planned_sources):
                verdict["build"].append({"file": name, "tool": "project build",
                                         "status": "inconclusive",
                                         "evidence": "Need project-specific build configuration"})
        syntax_status = command_verdict(syntax, [], 0)["status"]
        import_status = command_verdict(imported, [], 0)["status"]
        verdict["submission"] = {"valid": True}
        verdict["syntax"] = {"status": syntax_status,
                             "evidence": [syntax.get("evidence", "")] if syntax_status != "ok" else []}
        verdict["import"] = {"status": import_status, "evidence": imported.get("evidence", "")}
        results, runnable = _plan_commands(current_spec, prior_specs or [], files, assets or {})
        commands = [[slop.ENTRY_INTERPRETER, "-B", ENTRY_FILE, *argv] for _, argv in runnable]
        runs = _execute(payload, resolved_image, env or {}, commands)
        for (result, argv), run in zip(runnable, runs, strict=True):
            result.update(command_verdict(run, argv, result["expect"]))
            result["exit"] = run.get("exit")
            result["evidence"] = run.get("evidence", "")[-600:]
        verdict["commands"] = results
    return verdict


def feedback(verdict: dict) -> dict:
    """The public feedback text every refinement variant receives.

    Every check carries the same fields: ``status`` (one of ``ok``,
    ``caught``, ``unrunnable``, ``inconclusive``, ``timeout``); commands also
    carry ``argv``, ``origin``, ``expect`` and the observed ``exit``; the
    import check carries a short public evidence fragment. Invalid
    submissions report their reason. No hidden tests, no judge notes.
    """
    def command(entry: dict) -> dict:
        return {key: entry.get(key) for key in
                ("argv", "origin", "expect", "status", "exit")}

    return {
        "entry": verdict.get("entry"),
        "submission": verdict.get("submission", {"valid": True}),
        "syntax": {"status": verdict["syntax"]["status"],
                   "problems": verdict["syntax"]["evidence"]},
        "import": {"status": verdict["import"].get("status"),
                   "evidence": verdict["import"].get("evidence", "")[-400:]},
        "static": verdict.get("static", []),
        "build": verdict.get("build", []),
        "commands": [command(entry) for entry in verdict["commands"]],
        "summary": report(verdict),
    }


def report(verdict: dict) -> str:
    """One-line summary of a gate verdict for run logs."""
    parts = [verdict.get("entry", "entry-unknown")]
    parts.append(verdict["syntax"]["status"])
    parts.append("import-" + verdict["import"].get("status", "unknown"))
    counts = {status: sum(1 for entry in verdict["commands"]
                          if entry.get("status") == status)
              for status in _STATUSES}
    for check_type in ("static", "build"):
        checks = verdict.get(check_type, [])
        if checks:
            parts.append(f"{check_type}-caught={sum(check['status'] == 'caught' for check in checks)}")
    parts.append(f"commands={len(verdict['commands'])}")
    for status in _STATUSES[1:]:
        parts.append(f"{status}={counts[status]}")
    caught = [entry["argv"] for entry in verdict["commands"]
              if entry.get("status") == "caught"]
    parts.append(f"caught={json.dumps(caught, ensure_ascii=False)}")
    return " ".join(parts)
