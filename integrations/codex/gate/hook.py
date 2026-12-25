"""Task binding for the local turn guard. The guard owns all review votes."""

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from . import contracts, snapshot
from .store import MissingRun, Store

TESTER = "timmy_tester"
MCP = "mcp__timmy__gate"


def _profile(directory):
    try:
        descriptor = os.open(directory / "profile.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Нужен приватный profile.json.")
        raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Слишком большой профиль.")
        profile = contracts.decode(raw)
    root = Path(profile["root"])
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError("Нужен абсолютный путь к проекту.")
    return profile


@dataclass
class Turn:
    """Only identifiers and pending operations persist with the votes."""

    run: str
    root: str
    prompt_hash: str = ""
    mcp_call: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    loss_reason: str = ""
    admission: list = field(default_factory=list)
    inspection: dict = field(default_factory=dict)
    tester_ticket: str = ""
    tester_call: str = ""
    tester_agent: str = ""
    tester_seen: list = field(default_factory=list)
    worker_start: str = ""
    worker_call: str = ""
    workers: dict = field(default_factory=dict)
    reviewers: dict = field(default_factory=dict)
    reviewer_turns: dict = field(default_factory=dict)

    def start_reviewer(self, agent, role, turn):
        # A repeated start needs a fresh turn. An ambiguous launch stays
        # active, but no old response can close it or restore its vote.
        history = self.reviewer_turns.setdefault(agent, [])
        if not turn or turn in history:
            turn = ""
        else:
            history.append(turn)
        self.reviewers[agent] = [role, turn]

    def resume_read(self, agent, role, turn):
        """Bind resumed work to a fresh turn. An old Stop cannot approve it."""
        if self.reviewers.get(agent) == [role, turn] and turn:
            return True
        if not turn or turn in self.reviewer_turns.get(agent, []):
            return False
        self.start_reviewer(agent, role, turn)
        return True

    def finish_reviewer(self, agent, role, turn):
        if not turn or self.reviewer_turns.get(agent, [])[-1:] != [turn]:
            return False
        if agent not in self.reviewers:
            # A reviewer may update a verdict after reading without a new start.
            return True
        if self.reviewers[agent] != [role, turn]:
            return False
        del self.reviewers[agent]
        return True

    def invalidate(self):
        self.admission.clear()
        self.inspection.clear()

    def lose_events(self, reason="Проверь завершение всех операций и доставку событий."):
        self.loss_reason = self.loss_reason or reason

    def command(self, action):
        if self.prompt_hash:
            return f"{MCP} с action={action} и run={self.run}"
        return f"timmy-gate {action} --run {self.run}"

    def require_events(self):
        if self.loss_reason:
            raise ValueError(self.loss_reason)

    def busy(self):
        return self.pending or self.mcp_call or self.workers or self.worker_start or self.tester_ticket

    def answers(self, role, message):
        lines = message.splitlines()[1:]
        if lines and lines[0].startswith("review-id: "):
            lines = lines[1:]
        answers = set()
        for line in lines:
            name, _, reason = line.partition(":")
            if reason.strip():
                answers.add(name.strip())
        return all(name in answers for name in self.inspection.get(role, []))


class Hook:
    """Read the selected run, verify the live tree, then recheck its revision."""

    def __init__(self, directory, session):
        self.directory = directory
        self.session = session

    def open(self, cwd, prompt):
        profile = _profile(self.directory)
        if not profile or str(Path(cwd).resolve()) != profile["root"]:
            return None
        store = Store(self.directory)
        root = profile["root"]
        run = store.create(self.session, root)
        store.update(run, 0, {"environment": contracts.environment_hash(profile)})
        prompt_hash = contracts.digest(prompt) if profile.get("transport") == "mcp" else ""
        return Turn(run, root, prompt_hash=prompt_hash)

    def instruction(self, turn):
        if turn.prompt_hash:
            return (f"Quality Gate R={turn.run}. До правок вызови mcp__timmy__gate с action=begin, run=R "
                    "и data с буквальным запросом request и массивом requirements. Исполнитель сам "
                    "запустит независимого тестировщика. Вызови freeze с тем же run. Правь через "
                    "apply_patch. Перед ревью вызови check и передай обеим парам снимки и сводку. "
                    "На каждый назначенный inspection ответь строкой «ID: основание».")
        paused = Store(self.directory).paused(self.session, turn.root)
        resume = f" Для продолжения добавь в JSON поле continue_from={paused[0]}." if len(paused) == 1 else ""
        return (f"Quality Gate R={turn.run}. До правок выполни timmy-gate begin --run {turn.run} "
                f"с JSON requirements через stdin.{resume} Для нового пакета запусти timmy_tester "
                "с fork_turns=none и task_name=tester_<ticket> из begin. Передай ему требования "
                "и билет assignment. Передай пакет и requirements через stdin в freeze. "
                "До ревью реализации выполни check. Передай обеим парам снимки и сводку. "
                "На каждый назначенный inspection ответь строкой «ID: основание».")

    def _state(self, turn):
        store = Store(self.directory)
        state = store.read(turn.run)
        if state["session"] != self.session or state["root"] != turn.root:
            raise ValueError("Чужая задача.")
        profile = _profile(self.directory)
        if not profile or contracts.environment_hash(profile) != state["environment"]:
            raise ValueError("Профиль изменён.")
        return store, state

    def _current_tree(self, store, state):
        candidate = snapshot.fingerprint(Path(state["root"]))
        profile = _profile(self.directory)
        if (not profile or contracts.environment_hash(profile) != state["environment"]
                or store.read(state["run"])["revision"] != state["revision"]):
            raise ValueError("Задача изменилась во время проверки.")
        return candidate

    def start_mcp(self, turn, call, args):
        turn.require_events()
        if not isinstance(call, str) or not call or turn.busy() or turn.reviewers:
            raise ValueError("Нужен уникальный ID и завершение предыдущих операций.")
        action = args["action"]
        if args.get("run") != turn.run or action not in ("begin", "freeze", "check"):
            raise ValueError("Нужен текущий R и действие begin, freeze или check.")
        if action == "begin" and contracts.digest(args["data"]["request"]) != turn.prompt_hash:
            raise ValueError("Передай исходный запрос дословно.")
        store, state = self._state(turn)
        if state["pause"]:
            raise ValueError("Задача приостановлена.")
        if not state["baseline"]:
            if action != "begin":
                raise ValueError("Сначала выполни begin.")
            store.bind_baseline(turn.run, state["revision"], snapshot.fingerprint(Path(turn.root)))
        turn.mcp_call = {"id": call, "arguments": contracts.digest(args)}

    def finish_mcp(self, turn, call, args, response):
        expected = {"id": call, "arguments": contracts.digest(args), "claimed": True}
        result = response.get("structuredContent") if isinstance(response, dict) else None
        if (turn.mcp_call != expected or not isinstance(result, dict)
                or result.get("status") not in ("PASS", "FAIL", "BLOCKED", "STALE")
                or response.get("isError")):
            turn.lose_events("Не подтверждено завершение вызова Quality Gate.")
            return
        turn.mcp_call.clear()

    def start_write(self, turn, call, actor, tool, worker=""):
        turn.require_events()
        if not isinstance(call, str) or not call or call in turn.pending:
            raise ValueError("Нет уникального ID операции. Проверь события клиента.")
        if turn.tester_ticket or (worker and turn.worker_start):
            raise ValueError("Дождись завершения запуска агента.")
        store, state = self._state(turn)
        if state["pause"]:
            raise ValueError("Задача приостановлена.")
        if turn.prompt_hash and (turn.busy() or not state.get("frozen")):
            raise ValueError("Дождись завершения freeze до редактирования.")
        if not state["baseline"]:
            baseline = snapshot.fingerprint(Path(turn.root))
            store.bind_baseline(turn.run, state["revision"], baseline)
        turn.pending[call] = [actor, tool]
        if worker:
            turn.worker_start = worker
            turn.worker_call = call

    def finish_write(self, turn, call, actor, tool, result):
        if not call or turn.pending.get(call) != [actor, tool]:
            turn.lose_events()
            return

        del turn.pending[call]
        if turn.worker_call == call and tool_failed(result):
            turn.worker_start = ""
            turn.worker_call = ""
        code = None
        if isinstance(result, dict):
            if result.get("session_id") or result.get("status") in ("running", "pending"):
                turn.lose_events()
            code = result.get("exit_code", result.get("exitCode"))
        failed = tool_failed(result) or code not in (None, 0)
        # A shell response may contain only stdout, including a partial or empty stream.
        if tool == "Bash" and type(code) is not int:
            turn.lose_events("Клиент не передал код завершения Bash в PostToolUse. Допуск отозван.")
        if failed or turn.loss_reason:
            store, state = self._state(turn)
            if state["result"] and state["result"]["status"] == "PASS":
                store.revoke(turn.run, state["revision"])

    def admit(self, turn):
        turn.require_events()
        if turn.busy():
            raise ValueError("Дождись завершения всех операций и проверь доставку событий.")
        store, state = self._state(turn)
        if state["pause"]:
            raise ValueError("Задача приостановлена.")
        if not state["result"]:
            raise ValueError(f"Выполни {turn.command('check')}.")
        candidate = self._current_tree(store, state)
        if not contracts.accepted(state, candidate, state["environment"]):
            raise ValueError(f"Проверка устарела или не прошла. Повтори {turn.command('check')}.")
        if not store.review_current(state):
            raise ValueError("Снимок ревью изменился.")
        binding = [state["attempt"], state["key"]]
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

    def pause(self, turn, message):
        store, state = self._state(turn)
        pause = state["pause"]
        if not pause:
            return False
        turn.require_events()
        if turn.busy() or turn.reviewers or state["continued_by"]:
            raise ValueError("Пауза не подтверждена.")
        if pause["tree"] != self._current_tree(store, state):
            raise ValueError("STALE. Дерево изменилось после паузы.")
        lines = [line.strip() for line in message.splitlines() if line.strip()]
        if not lines or lines[-1] != pause["question"]:
            raise ValueError("Заверши сообщение дословным вопросом из pause.")
        store.confirm_pause(turn.run, state["revision"])
        return True

    def start_tester(self, turn, args, call):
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
        turn.tester_call = contracts.digest(call)

    def tester_launch_result(self, turn, call, response):
        if not call or contracts.digest(call) != turn.tester_call or turn.tester_agent:
            return
        if not tool_failed(response):
            return
        self._finish_assignment(turn, {"failed_ticket": turn.tester_ticket})

    def _finish_assignment(self, turn, fields):
        store, state = self._state(turn)
        if state.get("ticket") != turn.tester_ticket:
            raise ValueError("Билет тестировщика отозван.")
        if state.get("packet_hash") or state.get("failed_ticket"):
            if any(state.get(key) != value for key, value in fields.items()):
                raise ValueError("Билет тестировщика уже использован.")
        else:
            store.update(turn.run, state["revision"], fields)
        turn.tester_agent = ""
        turn.tester_ticket = ""
        turn.tester_call = ""

    def tester_event(self, turn, start, agent, message):
        if start:
            if turn.tester_ticket and not turn.tester_agent and agent not in turn.tester_seen:
                turn.tester_agent = agent
            turn.tester_seen.append(agent)
            return
        if not turn.tester_agent or agent != turn.tester_agent:
            return
        if turn.loss_reason:
            self._finish_assignment(turn, {"failed_ticket": turn.tester_ticket})
            return
        try:
            if len(message.encode()) > 16384:
                raise ValueError("Слишком большой пакет тестировщика.")
            packet = contracts.decode(message)
            if packet["assignment"] != turn.tester_ticket:
                raise ValueError("Чужой билет тестировщика.")
        except (ValueError, KeyError, TypeError, RecursionError):
            self._finish_assignment(turn, {"failed_ticket": turn.tester_ticket})
            return
        self._finish_assignment(turn, {"packet_hash": contracts.digest(packet), "packet_agent": agent})

    def close(self, turn):
        store = Store(self.directory)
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
