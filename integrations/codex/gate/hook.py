"""Task binding for the local turn guard. The guard owns all review votes."""

import hashlib
import os
import stat
from pathlib import Path

from . import contracts, snapshot, client
from .session import digest
from .store import MissingRun
from .tools import patch_paths
from .turn import Turn

TESTER = "timmy_tester"
CLIENT_ERROR = "Не подтверждена конфигурация Codex. Проверь hooks/list и timmy-gate client."


def registry(directory):
    path = directory / "profile.json"
    manifest = directory / "installation.json"
    expected = None
    if manifest.exists():
        expected = contracts.decode(manifest.read_bytes())["files"].get(str(path))
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if expected:
            raise ValueError("Отсутствует реестр проектов")
        return []
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Нужен приватный profile.json.")
        raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Слишком большой профиль.")
        if expected and hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Изменился реестр проектов")
        return contracts.decode(raw)


def _profile(directory, cwd):
    profiles = registry(directory)
    return select_project(profiles, cwd) if profiles else None


def _contains(root, target):
    # resolve() follows links but preserves spelling on case-insensitive volumes.
    # Check the directory itself even when the file to be created does not exist.
    if target.is_relative_to(root):
        return True
    try:
        return root.samefile(Path(*target.parts[:len(root.parts)]))
    except (FileNotFoundError, NotADirectoryError):
        return False


def _projects(profiles):
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("Нужен непустой список проектов.")
    projects = {}
    for profile in profiles:
        root = Path(profile["root"])
        if not root.is_absolute() or root.resolve() != root:
            raise ValueError("Нужен абсолютный путь к проекту.")
        if any(_contains(other, root) or _contains(root, other) for other in projects):
            raise ValueError("Пересекающиеся проекты в профиле.")
        projects[root] = profile
    return projects


def select_project(profiles, cwd):
    target = Path(cwd).resolve()
    return next((profile for root, profile in _projects(profiles).items() if _contains(root, target)), None)


def review_binding(state):
    return [state["revision"], state["attempt"], state["key"], contracts.digest(state["result"])]


class Hook:
    """Read the selected run, verify the live tree, then recheck its revision."""

    def __init__(self, directory, session, store):
        self.store = store
        self.directory = directory
        self.session = session

    def requires_client(self, cwd, tool, args):
        """Check explicit write targets. The Codex sandbox confines shell commands."""
        profiles = registry(self.directory)
        if not profiles:
            return False
        roots = _projects(profiles)
        workdir = (Path(cwd) / (args.get("workdir") or ".")).resolve()
        if tool == "apply_patch":
            patch = args.get("command", args.get("patch", ""))
            if not isinstance(patch, str) or patch != args.get("patch", patch):
                return True
            paths = patch_paths(patch, workdir)
        elif tool in {"Edit", "Write"}:
            path = args.get("file_path")
            paths = [(workdir / path).resolve()] if path else []
        else:
            return any(_contains(root, workdir) or _contains(workdir, root) for root in roots)
        return not paths or any(_contains(root, path) for path in paths for root in roots)

    def open(self, cwd, prompt):
        profile = _profile(self.directory, cwd)
        if not profile:
            return None
        store = self.store
        root = profile["root"]
        run = store.create(self.session, root)
        prompt_hash = contracts.digest(prompt) if profile.get("transport") == "mcp" else ""
        fields = {"environment": contracts.environment_hash(profile)}
        if prompt_hash and profile.get("managed"):
            fields["original_request"] = prompt
        store.update(run, 0, fields)
        return Turn(run, root, prompt_hash=prompt_hash, managed=profile.get("managed", False))

    def instruction(self, turn):
        paused = self.store.paused(self.session, turn.root)
        resume = f" Для продолжения добавь в JSON поле continue_from={paused[0]}." if len(paused) == 1 else ""
        if turn.prompt_hash:
            request = "без request" if turn.managed else "с буквальным request"
            return (f"Quality Gate R={turn.run}. Для правок вызови mcp__timmy__gate с action=status, run=R. "
                    f"Сверь contract и next. Для action=begin передай run=R и data с массивом requirements {request}. "
                    "Для проекта передай сигнатуры в data.interface. "
                    "При вопросах тестировщика уточни interface и повтори begin с прежними требованиями. Исполнитель сам "
                    "запустит независимого тестировщика. Для проекта вызови freeze с тем же run и "
                    "data={\"save_cases\":true}. Гейт сохранит утверждённые сценарии. Правь через "
                    "apply_patch. Перед ревью вызови check и передай обеим парам снимки и сводку. "
                    "На каждый назначенный inspection ответь строкой «ID: основание»." + resume)
        return (f"Quality Gate R={turn.run}. Для правок выполни {turn.command('status')}. "
                f"Сверь contract и next. При next=begin выполни timmy-gate begin --run {turn.run} "
                f"с JSON requirements через stdin.{resume} При next=replace_ticket передай data из status "
                "через stdin в begin. При next=spawn_tester запусти timmy_tester с fork_turns=none "
                "и task_name=tester_<ticket>. Передай требования и ticket из status как assignment. "
                "При next=freeze передай через stdin в freeze объект data из status, "
                "а если его нет, то исходный packet и requirements. "
                "До ревью реализации выполни check. Передай обеим парам снимки и сводку. "
                "На каждый назначенный inspection ответь строкой «ID: основание».")

    def verify_client(self, owner, *, required=True):
        current = client.require_client(self.directory, self.session, owner.root, required=required)
        if owner.client and current != owner.client:
            raise ValueError("Изменились хуки текущего сеанса")
        return current

    def require_client(self, turn):
        try:
            turn.client = self.verify_client(turn, required=turn.managed)
        except (ValueError, KeyError, OSError) as cause:
            turn.lose_events(CLIENT_ERROR)
            raise ValueError(turn.loss_reason) from cause

    def _state(self, turn):
        store = self.store
        state = store.read(turn.run)
        if state["session"] != self.session or state["root"] != turn.root:
            raise ValueError("Чужая задача.")
        if self._environment(turn) != state["environment"]:
            raise ValueError("Профиль изменён.")
        self.require_client(turn)
        return store, state

    def _environment(self, turn):
        profile = _profile(self.directory, turn.root)
        if not profile or profile["root"] != turn.root:
            raise ValueError("Профиль изменён.")
        return contracts.environment_hash(profile)

    def _current_tree(self, store, state):
        profile = _profile(self.directory, state["root"])
        candidate = snapshot.fingerprint(Path(state["root"]), profile=profile)
        profile = _profile(self.directory, state["root"])
        if (not profile or profile["root"] != state["root"] or contracts.environment_hash(profile) != state["environment"]
                or store.read(state["run"])["revision"] != state["revision"]):
            raise ValueError("Задача изменилась во время проверки.")
        return candidate

    def start_mcp(self, turn, call, args, parent):
        turn.require_events()
        if not isinstance(call, str) or not call or turn.busy():
            raise ValueError("Нужен уникальный ID и завершение предыдущих операций.")
        action = args["action"]
        if args.get("run") != turn.run or action not in ("begin", "freeze", "preview", "check", "pause"):
            raise ValueError("Нужен текущий R и действие begin, freeze, preview, check или pause.")
        store, state = self._state(turn)
        if state["pause"]:
            raise ValueError("Задача приостановлена.")
        if action == "begin":
            data = args["data"]
            original = state.get("original_request") if turn.managed else None
            if (contracts.digest(data.get("request", original)) != turn.prompt_hash
                    or (turn.managed and contracts.digest(original) != turn.prompt_hash)):
                raise ValueError("Передай исходный запрос дословно.")
            store.require_continuation(state, data.get("continue_from"))
        if not state["baseline"]:
            if action != "begin":
                raise ValueError("Сначала выполни begin.")
            state = store.bind_baseline(turn.run, state["revision"], self._current_tree(store, state))
        turn.mcp_call = {"id": call, "parent": parent, "action": action,
                         "arguments": contracts.digest(args), "revision": state["revision"]}

    def finish_mcp(self, turn, call, args, response):
        expected = {"id": call, "parent": turn.mcp_call.get("parent"), "action": args.get("action"),
                    "arguments": contracts.digest(args), "claimed": True, "revision": turn.mcp_call.get("revision")}
        result = response.get("structuredContent") if isinstance(response, dict) else None
        if (turn.mcp_call != expected or not isinstance(result, dict)
                or result.get("status") not in ("PASS", "FAIL", "BLOCKED", "STALE", "PAUSED")
                or response.get("isError")):
            turn.lose_events("Не подтверждено завершение вызова Quality Gate.")
            return
        if result["status"] in ("BLOCKED", "STALE"):
            turn.blocked_action = turn.blocked_action or args["action"]
        elif result["status"] in ("PASS", "PAUSED"):
            turn.blocked_action = ""
        turn.mcp_call.clear()

    def start_write(self, turn, call):
        turn.require_events()
        if not isinstance(call, str) or not call:
            raise ValueError("Нет уникального ID операции. Проверь события клиента.")
        if turn.tester_ticket:
            raise ValueError("Дождись завершения запуска агента.")
        store, state = self._state(turn)
        if state["pause"]:
            raise ValueError("Задача приостановлена.")
        if turn.prompt_hash and (turn.busy() or not state.get("frozen")):
            raise ValueError("Дождись завершения freeze до редактирования.")
        if not state["baseline"]:
            baseline = self._current_tree(store, state)
            store.bind_baseline(turn.run, state["revision"], baseline)

    def finish_write(self, turn, tool, result, *, failed=False):
        code = None
        if isinstance(result, dict):
            if result.get("session_id") or result.get("status") in ("running", "pending"):
                turn.lose_events()
            code = result.get("exit_code", result.get("exitCode"))
        # A shell response may contain only stdout, including a partial or empty stream.
        if tool == "Bash" and type(code) is not int:
            turn.lose_events("Клиент не передал код завершения Bash в PostToolUse. Допуск отозван.")
        if failed or tool_failed(result) or code not in (None, 0) or turn.loss_reason:
            self.require_client(turn)
            self.store.revoke_approval(turn.run, self.session, turn.root, self._environment(turn))

    def admit(self, turn):
        turn.require_events()
        if turn.busy():
            raise ValueError("Дождись завершения всех операций и проверь доставку событий.")
        store, state = self._state(turn)
        if state["pause"]:
            raise ValueError("Задача приостановлена.")
        store.require_continuation(state)
        if not state["result"]:
            raise ValueError(f"Выполни {turn.command('check')}.")
        candidate = self._current_tree(store, state)
        if not contracts.accepted(state, candidate, state["environment"]):
            raise ValueError(f"Проверка устарела или не прошла. Повтори {turn.command('check')}.")
        if not store.review_current(state):
            raise ValueError("Снимок ревью изменился.")
        binding = review_binding(state)
        if turn.admission and turn.admission != binding:
            raise ValueError("Новая попытка. Начни с [review].")
        inspection = {}
        questions = state["result"]["inspection"]
        if questions != [item for item in state["frozen"]["requirements"] if item.get("proof") == "inspection"]:
            raise ValueError("Список вопросов ревью не совпадает с требованиями.")
        for question in questions:
            inspection.setdefault(question["role"], []).append(question["id"])
        turn.inspection = inspection
        turn.admission = binding
        return state

    def pause(self, turn, message):
        store, state = self._state(turn)
        pause = state["pause"]
        if not pause:
            return False
        turn.require_events()
        if turn.busy() or state["continued_by"]:
            raise ValueError("Пауза не подтверждена.")
        if pause["tree"] != self._current_tree(store, state):
            raise ValueError("STALE. Дерево изменилось после паузы.")
        lines = [line.strip() for line in message.splitlines() if line.strip()]
        if not lines or lines[-1] != pause["question"]:
            raise ValueError("Заверши сообщение дословным вопросом из pause.")
        if not turn.client:
            store.confirm_pause(turn.run, state["revision"])
        return state["revision"]

    def continues(self, turn, previous):
        """Check the client's answer against the run claiming its pause."""
        return self.store.read(turn.run)["continue_from"] == previous

    def confirm_pause(self, turn, revision, obligations):
        store, state = self._state(turn)
        turn.require_events()
        if (state["revision"] != revision or not state["pause"] or turn.busy()
                or state["pause"]["tree"] != self._current_tree(store, state)):
            raise ValueError("Устаревшая пауза.")
        store.confirm_pause(turn.run, revision, obligations=obligations)

    def start_tester(self, turn, args, call, parent):
        turn.require_events()
        if not isinstance(call, str) or not call.strip():
            raise ValueError("Для запуска тестировщика нужен tool_use_id.")
        store, state = self._state(turn)
        ticket = state.get("ticket")
        if (not ticket or turn.busy() or state["pause"] or state.get("packet_hash")
                or state.get("failed_ticket") == ticket or args.get("task_name") != "tester_" + ticket
                or args.get("fork_turns") != "none" or "fork_context" in args):
            raise ValueError("Запусти timmy_tester без истории с действующим билетом из begin.")
        if state["baseline"] != self._current_tree(store, state):
            raise ValueError("Для тестировщика нужен исходный снимок без правок.")
        turn.tester_ticket = ticket
        turn.tester_call = digest(call)
        turn.tester_parent = parent
        turn.tester_expected = ""
        turn.tester_observed = ""

    def tester_launch_result(self, turn, parent, agent, *, failed):
        if parent != turn.tester_parent:
            return
        if failed and not (turn.tester_agent or turn.tester_expected):
            self._finish_assignment(turn, {"failed_ticket": turn.tester_ticket})
            return
        if not turn.client:
            return
        if failed:
            turn.lose_events("Противоречивый результат запуска тестировщика.")
        elif agent:
            turn.confirm_tester_launch(parent, agent, observation_only=True)
        if turn.loss_reason and not turn.tester_ticket:
            store, state = self._state(turn)
            if state.get("ticket") and state.get("packet_agent") == turn.tester_expected:
                store.update(turn.run, state["revision"], dict(
                    packet_hash=None, packet_agent=None, frozen=None, failed_ticket=state["ticket"]))

    def _finish_assignment(self, turn, fields):
        store, state = self._state(turn)
        if state.get("ticket") != turn.tester_ticket:
            raise ValueError("Билет тестировщика отозван.")
        if state.get("packet_hash") or state.get("failed_ticket"):
            if any(state.get(key) != value for key, value in fields.items()):
                raise ValueError("Билет тестировщика уже использован.")
        else:
            store.update(turn.run, state["revision"], fields)
        turn.tester_turn = ""
        turn.tester_agent = ""
        turn.tester_ticket = ""
        # A client-confirmed packet can still receive a contradictory PostToolUse.
        if not turn.tester_expected:
            turn.tester_call = ""
            turn.tester_parent = ""

    def tester_event(self, turn, start, agent, child_turn, message):
        if start:
            if turn.client and (not turn.tester_ticket or turn.tester_agent or not turn.matches_tester(agent)):
                turn.lose_events("Нет соответствующего запуска тестировщика.")
                return
            if turn.tester_ticket and not turn.tester_agent and agent not in turn.tester_seen:
                turn.tester_turn = child_turn
                turn.tester_agent = agent
            turn.tester_seen.append(agent)
            return
        if not turn.tester_agent or agent != turn.tester_agent or not child_turn or child_turn != turn.tester_turn:
            return
        self.confirm_tester(turn, agent, child_turn, self.tester_result(turn, message))

    def tester_result(self, turn, message):
        if not turn.loss_reason:
            try:
                if len(message.encode()) <= 16384:
                    packet = contracts.decode(message)
                    if packet["assignment"] == turn.tester_ticket:
                        return contracts.digest(packet)
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
        return ""

    def confirm_tester(self, turn, agent, child_turn, packet):
        if agent != turn.tester_agent or not child_turn or child_turn != turn.tester_turn:
            raise ValueError("Нет подтверждения тестировщика.")
        if packet and not turn.loss_reason:
            self._finish_assignment(turn, {"packet_hash": packet, "packet_agent": agent})
        else:
            self._finish_assignment(turn, {"failed_ticket": turn.tester_ticket})

    def close(self, turn):
        store = self.store
        try:
            state = store.read(turn.run)
            if not state["pause"]:
                store.discard(turn.run, state["revision"])
        except MissingRun:
            return

def tool_failed(response):
    if isinstance(response, dict):
        return (response.get("error") or response.get("success") is False
                or response.get("status") in ("failed", "error", "denied"))
    return isinstance(response, str) and response.lower().startswith(("error:", "failed to spawn"))
