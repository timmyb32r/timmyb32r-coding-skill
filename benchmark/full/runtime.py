"""Use the existing Codex login with one isolated profile per participant and project."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tomllib

from integrations.codex.gate import client, contracts

from . import artifacts


MODEL = "gpt-6.2-sol"
EFFORT = "medium"
PERMISSIONS = "benchmark"
RUN_SECONDS = client.MAX_TURN_SECONDS
REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Runtime:
    binary: Path
    python: Path
    account: Path
    tester: Path
    ca: Path
    docker: str
    storage: Path

    @classmethod
    def local(cls, storage):
        account = Path.home() / ".codex"
        config = tomllib.loads((account / "config.toml").read_text())
        mcp = config["mcp_servers"]["timmy"]
        settings = mcp["env"]
        binary = Path(settings["TIMMY_TESTER_CODEX"])
        tester = Path(settings["TIMMY_TESTER_CODEX_HOME"])
        ca = Path(settings["CODEX_CA_CERTIFICATE"])
        python = Path(mcp["command"])
        for path in (binary, python, ca, account / "auth.json", tester / "auth.json"):
            if not path.is_absolute() or not path.is_file():
                raise ValueError(f"Недоступен компонент Codex {path.name}")
        if (account / "auth.json").stat().st_uid != os.getuid() or tester.samefile(account):
            raise ValueError("Нужны отдельные профили автора и тестировщика")
        docker = os.environ.get("DOCKER_HOST") or settings["DOCKER_HOST"]
        if not docker.startswith("unix:///"):
            raise ValueError("Нужен локальный Docker")
        return cls(binary, python, account, tester, ca, docker, storage)

    def identity(self):
        with self.binary.open("rb") as stream:
            binary = hashlib.file_digest(stream, "sha256").hexdigest()
        return {
            "model": MODEL, "effort": EFFORT,
            "cli": subprocess.check_output([self.binary, "--version"], text=True).strip(),
            "binary": binary,
            "hooks": hashlib.sha256((self.account / "hooks.json").read_bytes()).hexdigest(),
            "timeout_seconds": RUN_SECONDS,
        }

    def environment(self, home):
        scratch = home / "tmp"
        scratch.mkdir(mode=0o700, exist_ok=True)
        return {
            "HOME": str(home), "CODEX_HOME": str(home / ".codex"), "TMPDIR": str(scratch),
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "LANG": "en_US.UTF-8", "CODEX_CA_CERTIFICATE": str(self.ca),
            "GOWORK": "off", "CGO_ENABLED": "0", "GOTOOLCHAIN": "local", "GOPROXY": "off",
            "GOCACHE": str(scratch / "go-cache"), "PYTHONDONTWRITEBYTECODE": "1",
            "XDG_CACHE_HOME": str(scratch / "cache"),
        }


def _verified_hooks(runtime, home):
    """Reuse only existing approvals for the user's exact hook definitions."""
    origin = runtime.account / "hooks.json"
    target = home / ".codex/hooks.json"
    registered = artifacts.read_json(origin)
    if registered != artifacts.read_json(target):
        raise ValueError("Настроенные хуки отличаются от проверенной установки Codex")
    config = tomllib.loads((runtime.account / "config.toml").read_text())
    state = config["hooks"]["state"]
    lines = []
    for event in client.expected_hooks(registered):
        key = "".join("_" + c.lower() if c.isupper() else c for c in event)
        suffix = f":{key}:0:0"
        value = state[str(origin) + suffix]["trusted_hash"]
        lines.append(f"[hooks.state.{json.dumps(str(target) + suffix)}]\ntrusted_hash = {json.dumps(value)}")
    return "\n".join(lines)


def _install_gate(runtime, frozen, home, project, profile):
    source = frozen / "integrations/codex"
    config = home / "project.json"
    artifacts.write_json(config, {**profile, "root": str(project), "transport": "mcp"})
    command = [runtime.python, "-I", "-B", source / "install_gate.py", "--live", "--profile", config]
    subprocess.run(command, cwd=home, env=runtime.environment(home), check=True, timeout=60)
    _check_client_environment(runtime, home)
    return _verified_hooks(runtime, home)


def _check_client_environment(runtime, home):
    """The driver confirms Stop in its own interpreter. Compare it to the installed gate before billing."""
    directory = home / ".cache/timmy-review"
    installed = home / ".local/share/timmy-review/live"
    path = directory / "profile.json"
    profile, = artifacts.read_json(path)
    command = [
        runtime.python, "-I", "-B", "-c",
        "import sys; sys.path.insert(0,sys.argv[1]); from gate import contracts; "
        "print(contracts.environment_hash(contracts.decode(open(sys.argv[2],'rb').read())[0]))",
        installed, path,
    ]
    actual = subprocess.check_output(command, cwd=home, env=runtime.environment(home), text=True, timeout=15)
    if actual.strip() != contracts.environment_hash(profile):
        raise ValueError("Клиент и установленный Quality Gate используют разные версии кода или Python")


def _toml(items):
    return "\n".join(f"{json.dumps(k)} = {json.dumps(v, ensure_ascii=False)}" for k, v in items.items())


def _mcp(runtime, home, project):
    server = home / ".local/share/timmy-review/live/gate_mcp.py"
    settings = {
        **runtime.environment(home), "DOCKER_HOST": runtime.docker,
        "TIMMY_TESTER_CODEX": str(runtime.binary), "TIMMY_TESTER_CODEX_HOME": str(runtime.tester),
    }
    return f"""
[mcp_servers.timmy]
command = {json.dumps(str(runtime.python))}
args = {json.dumps(["-I", "-B", str(server)])}
cwd = {json.dumps(str(project))}
default_tools_approval_mode = "approve"
tool_timeout_sec = 600
startup_timeout_sec = 30

[mcp_servers.timmy.env]
{_toml(settings)}
"""


def _config(runtime, home, project, arm, participant, instructions, approval):
    # The author must not see the evaluator, other attempts or credentials.
    if (project.is_relative_to(runtime.storage) or project.is_relative_to(runtime.account.parent)
            or project.is_relative_to(home) or home.is_relative_to(project)):
        raise ValueError("Рабочая копия должна лежать отдельно от хранилища и профиля пользователя")
    permissions = {
        ":root": "deny", ":minimal": "read", ":tmpdir": "deny", ":slash_tmp": "deny",
        "/opt/homebrew": "read", str(home / ".agents/skills"): "read", str(home / "tmp"): "write",
    }
    if arm == "timmy":
        permissions[str(home / ".cache/timmy-review")] = "read"
        for name in ("review.sqlite3", "profile.json", "installation.json", "tester"):
            permissions[str(home / ".cache/timmy-review" / name)] = "deny"
    extra = _mcp(runtime, home, project) if arm == "timmy" else participant.get("config", "")
    return f"""model = {json.dumps(MODEL)}
model_reasoning_effort = {json.dumps(EFFORT)}
approval_policy = "never"
web_search = "disabled"
default_permissions = "{PERMISSIONS}"
developer_instructions = {json.dumps(instructions, ensure_ascii=False)}

[features]
hooks = {str(arm == "timmy").lower()}
multi_agent_v2 = true
memories = false
apps = false
plugins = false
js_repl = false

[agents]
max_threads = 6
max_depth = 1

[projects.{json.dumps(str(project))}]
trust_level = "trusted"

[permissions.{PERMISSIONS}]
extends = ":workspace"
[permissions.{PERMISSIONS}.filesystem]
{_toml(permissions)}

{extra}
{approval}
"""


def _timmy_instructions(profile):
    instructions = (
        "Use $timmy-code-style and $timmy-posd for every task. Follow the strict Quality Gate and both "
        "review pairs. Omit data.request in begin. The managed gate uses the original user prompt. "
        "Register the public behavior under test, "
        "one requirement per distinct source quotation. Group cases sharing a quotation. Name the requested "
        "regression test for each new behavior. Preservation of existing files, running the tests and the "
        "review process are verified by the gate itself, outside the tester's client contract. "
        "For each process requirement, name a published call, its inputs and an observable result in "
        "when and expect. In data.interface give the tester the package, signatures and output conventions. "
        "Use kind=keep only for a call available on the original project. When a new public call exposes "
        "existing behavior, register that call as add and state which behavior must be preserved. "
        "Before begin, predict each observation on the original. For keep without bugfix, use only "
        "invariants already true there. Check changed ordering separately from completion or membership. "
        "If freeze reports a missing public call on the baseline, repeat begin with only the requested "
        "kind correction and preserve every other field. "
        "Show how to construct a valid input, implement any required callback or test double, and read "
        "the result. Look up existing public fields and methods before sending them. For external "
        "types, give the verified constructor and accessor, including imports. The tester cannot "
        "read the project. If it asks for clarification, repeat begin with "
        "unchanged requirements, updating only data.interface. "
        "For a bug fix on an existing public call, set bugfix=true on the affected item in data.requirements. "
        "If no original observation is supplied, let the gate bind "
        "the tester's actual failed case. Do not invent a case identifier or observed result. "
        "Use a verbatim passage from the public contract for each process requirement. When a "
        "behavior requires an unavailable service, test the observable part offline and trace "
        "the full production path in both reviews. "
        "Before editing, compare two designs on one real call and a likely next change. "
        "Trace the input before its first conversion. Distinguish the promised boundary from optional callers. "
        "If a new setting is exposed to an existing caller, test that path with distinct inputs. "
        "For a state transition give only necessary preconditions. Observe the first response after the event "
        "without extra calls. Waiting for the event alone must not end the sequence unless the contract "
        "says so. Test that wait separately from sustained traffic and a deliberate idle period. "
        "For slow consumers, bound queued work and define overflow. Check totals after recovery. "
        "For a multi-step effect, trace what is durable, what can repeat and who reports a failure. "
        "Test failure inside one operation and in the next independent operation after recovery. "
        "When switching modes, write state through one and resume through the other. Check the first "
        "visible result in both directions. Exercise cancellation from the owner while a dependency waits. "
        "For background work, follow the last item with no further input. Verify the promised effect at "
        "the destination. Test the public shutdown path with a stalled dependency and a blocked producer. "
        "When introducing a new path, keep existing modes and defaults. Compare a narrow change with "
        "a wider one before changing a neighbor. Identify the observable violation that requires it. "
        "For disputed formats, compare the result against a versioned sample from an independent producer. "
        "Find every production caller of the changed behavior. Trace the production caller through "
        "the new decision to the published result. Keep the decision in one place across entry points. "
        "Keep the caller's dependencies, options and error handling. Check which state survives a failure "
        "and whether retry repeats a visible effect. Verify the risky boundary with a test that uses "
        "the actual types and entry point. Inspect the result of a second call when state is shared. "
        "State who owns mutable input and results. Check that later operations preserve earlier "
        "results where the contract requires it. "
        "For a new entry point, register add, even when it exposes an old bug. Use bugfix only for "
        "a reproducible wrong result on the original public call. "
        "For freeze send data with only save_cases=true. The gate writes timmy_regressions.json. "
        "Do not copy or edit it. If freeze asks for a fresh packet, repeat begin with the same data. "
        "Use status for the current action. After freeze the client and the interface are fixed. "
        "If an approved case fails, read its evidence and rerun check after fixing the implementation. "
        "For an ordered JSON mismatch, follow json_mismatch_path into the expected result. "
        "Inspect the project before retrying an edit. "
        "Before the first check, trace your test fixtures through production validation and verify "
        "all required fields, defaults and prerequisites against a working example. For a new fixture "
        "with uncertain setup or new types, use action=preview after freeze to run the draft tests "
        "and replay the regression on the original. If preview reports unconfirmed_declarations, "
        "match the published types used by the independent client. Fix any "
        "fixture errors before the first check. Preview never authorizes review. The gate pins "
        "observed tests even on failure. Keep tests already observed by the gate intact. "
        "Add new examples in a separate test file. "
        "Before review, trace one call through the real integration and check that all affected "
        "entry points use the same rule. "
        "Use pause only for a decision that needs the user. "
        "Use a single read-only command at a time for inspection and apply_patch for edits. "
        "Send one literal patch per call using text(await tools.apply_patch(...)) without variables, "
        "interpolation or other calls. This lets the hook verify a refusal before any write. "
        "Re-read the exact context before each patch and use one operation per file. Run the "
        "checks through MCP. Launch each reviewer in its own tool call with a unique task_name. "
        "Use only agent_type, task_name, fork_turns and message for each reviewer. "
        "Start the second reviewer as soon as the first launch returns and before waiting for either "
        "verdict. Pass the approved paths, check results, and instructions to the reviewers. "
        "Include the whole request in the review handoff."
    )
    if profile["language"] == "go":
        instructions += (
            " Read each affected go.mod before editing. Use the go directive for language features "
            "and APIs in production and test files. For cancellation, trace each wait through shutdown. "
            "Who releases a blocked send after the consumer exits? Signal cancellation before joining "
            "workers. Test cancellation during work with a bounded wait for both return and cleanup. "
            "Keep failures reproducible. Report stable fields and error classes, never addresses, "
            "timestamps or whole objects with process-specific data. "
            "Run preview without data before check pins a new test package, including after review. "
            "Inspect all packages and any skipped tests against the baseline. Named preview covers only the selection. "
            "Inspect existing tests before adding a test. Check the whole directory for t.Skip, "
            "t.SkipNow and external prerequisites, even in a package ending in _test. If an optional "
            "service is unavailable, exercise the public API from its real consumer package with "
            "local inputs. Keep required integration coverage. For a private path, exercise its "
            "observable effect at the public boundary where possible. "
            " To diagnose specific tests in a changed package, call preview with data.go_test set "
            "to the project-relative package and exact test names, e.g. caller:TestQuote. "
            "Group up to 16 tests from the same package in one build, e.g. caller:TestQuote,TestTax. This works "
            "after freeze and after check. Report the result separately from the required check. "
            " For new Go declarations call the new API inside the named test itself. Match the names "
            "in freeze.confirmed_declarations for each regression. Additional tests may call the "
            "same new function directly, using the same import path in external tests. "
            "For the first check, keep other integration tests compatible with the baseline. "
            "After check passes, add tests for new APIs in separate files. The gate replays the original "
            "regression suite on the baseline and runs every test on the candidate. "
            "If build reports build_locations, inspect the imports there. Check whether a changed "
            "package depends on unavailable code before extending the change. "
            "Put cases that must fail on the baseline in the required named regression "
            "before the first check. Avoid aliases for new types in test fixtures. "
            "A call in a separate helper or a reference to a different new declaration can prevent "
            "the gate from attributing a baseline build failure."
        )
    return instructions


def _skill_hashes(frozen, home):
    """Give the author the installed hashes without requiring shell tools in the sandbox."""
    lines = []
    for name in ("timmy-code-style", "timmy-posd"):
        path = Path(name) / "SKILL.md"
        content = (home / ".agents/skills" / path).read_bytes()
        if content != (frozen / "skills" / path).read_bytes():
            raise ValueError(f"Установленный скилл {name} отличается от снимка")
        lines.append(f"using {name} sha256={hashlib.sha256(content).hexdigest()[:12]}")
    return "\n".join(lines)


def provision(runtime, frozen, home, project, arm, participant, profile):
    """Install one participant into a fresh environment outside the measured project."""
    from . import profiles

    home.mkdir(mode=0o700, parents=True)
    codex = home / ".codex"
    codex.mkdir(mode=0o700)
    instructions = profiles.install(arm, frozen, home)
    approval = ""
    if arm == "timmy":
        approval = _install_gate(runtime, frozen, home, project, profile)
        hashes = _skill_hashes(frozen, home)
        instructions = participant["developer_instructions"]
        if instructions:
            if profile["language"] != "go" or not instructions.endswith("\n" + hashes):
                raise ValueError("Инструкции пилота не соответствуют установленным навыкам")
            profiles.verify_timmy_installation(frozen, home, runtime.python)
        else:
            instructions = _timmy_instructions(profile)
            instructions += ("\nAfter reading both skills, report these verified hashes and include them in "
                             "the review handoff. No shell command is needed.\n" + hashes)
    artifacts.write_text(codex / "config.toml",
                         _config(runtime, home, project, arm, participant, instructions, approval))
    # The login stays in its original store, inaccessible to author tools.
    (codex / "auth.json").symlink_to(runtime.account / "auth.json")
    return runtime.environment(home)


@contextmanager
def server(runtime, root, env, *, observe=None):
    process = subprocess.Popen([runtime.binary, "app-server", "--stdio"], cwd=root, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        yield client.Client(process, observe=observe)
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def verify_session(runtime, project, home, arm, env):
    """Prove the author can read the project but cannot see neighbouring data."""
    with server(runtime, project, env) as connection:
        thread, session = connection.start(project, permissions=PERMISSIONS)
        params = dict(threadId=thread)
        listing = connection.request("hooks/list", params)["data"]
        tools = connection.request("mcpServerStatus/list", {})["data"]
        servers = {item["name"]: set(item.get("tools", {})) for item in tools}
        if arm == "timmy":
            directory = home / ".cache/timmy-review"
            manifest = artifacts.read_json(directory / "installation.json")
            client.verify_files(manifest)
            connection.bind(directory, client.digest(session), thread, project, manifest)
            if servers != {"timmy": {"gate"}}:
                raise ValueError("Нет изолированного инструмента Quality Gate")
        elif len(listing) != 1 or listing[0]["hooks"] or listing[0]["warnings"] or listing[0]["errors"] or servers:
            raise ValueError("В профиль конкурента попали сторонние хуки или MCP")
        markers = [project / "public.probe", home / ".codex/private.probe",
                   project.parent / "neighbour.probe", runtime.storage / "evaluator.probe"]
        created = []
        try:
            for marker in markers:
                marker.touch(exist_ok=False)
                created.append(marker)
            for n, marker in enumerate(markers):
                result = connection.request("command/exec", {
                    "command": ["/bin/cat", str(marker)], "cwd": str(project),
                    "permissionProfile": PERMISSIONS, "timeoutMs": 4000,
                })
                if (result["exitCode"] == 0) != (n == 0):
                    raise ValueError(f"Изоляция проекта не подтверждена для {marker.name}")
        finally:
            for marker in created:
                marker.unlink(missing_ok=True)
        return {"arm": arm, "hooks": len(listing[0]["hooks"]), "servers": sorted(servers), "isolated": True}
