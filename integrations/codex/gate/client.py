"""Validate the effective hook set reported by the running Codex client."""
import hashlib
import os
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .contracts import canonical, decode, digest
from .tools import observed_tool

STOPS = ("stop", "subagentStop")


def check_hooks(response, root, expected, source):
    entries = response["data"]
    if len(entries) != 1 or entries[0]["cwd"] != str(root):
        raise ValueError("Не подтверждён корень сессии")
    entry = entries[0]
    if entry["warnings"] != [] or entry["errors"] != []:
        raise ValueError("Клиент сообщил о проблеме загрузки хуков")
    if not {"userPromptSubmit", "preToolUse", "postToolUse", "subagentStart", "subagentStop",
            "stop", "sessionStart", "sessionEnd", "interrupt"} <= expected.keys():
        raise ValueError("Неполный комплект хуков в манифесте")
    observed = {}
    for handler in entry["hooks"]:
        event = handler["eventName"]
        if event not in expected or event in observed:
            raise ValueError(f"Лишний обработчик {event}")
        if handler["trustStatus"] == "untrusted":
            raise ValueError(f"Нет доверия к {event}. Проверь команду в /hooks или в настройках Hooks приложения")
        if (handler["handlerType"] != "command" or handler["enabled"] is not True
                or handler["async"] is not False or handler["trustStatus"] != "trusted"
                or handler["source"] != "user" or handler["sourcePath"] != str(source)
                or type(handler["displayOrder"]) is not int or handler["displayOrder"] < 0
                or not re.fullmatch("sha256:[0-9a-f]{64}", handler["currentHash"])
                or any(handler[key] != value for key, value in expected[event].items())):
            raise ValueError(f"Не подтверждён обработчик {event}")
        observed[event] = handler
    if missing := expected.keys() - observed.keys():
        raise ValueError("Отсутствуют обработчики " + ", ".join(sorted(missing)))
    return digest(observed)


def expected_hooks(registration):
    expected = {}
    for name, groups in registration["hooks"].items():
        group, = groups
        handler, = group["hooks"]
        key = name[0].lower() + name[1:]
        expected[key] = dict(command=handler["command"], matcher=group.get("matcher"),
                             timeoutSec=handler["timeout"])
    return expected


def binding(directory, session):
    return directory / ("client-" + session)


def require_client(directory, session, root, *, required=False):
    """Only an active, checked app-server session can close an installed pilot."""
    config = directory / "installation.json"
    if not config.exists():
        if required:
            raise ValueError("Отсутствует манифест установки")
        return ""
    path = binding(directory, session)
    if not path.is_file() or path.is_symlink():
        raise ValueError("Нет подтверждения hooks/list. Запусти timmy-gate client.")
    saved = decode(path.read_bytes())
    manifest = decode(config.read_bytes())
    if (saved["root"] != str(root) or saved["expires"] < time.time()
            or saved["installation"] != digest(manifest)):
        raise ValueError("Изменились профиль или срок сессии")
    verify_files(manifest)
    return saved["hooks"]


def verify_files(config):
    for name, fingerprint in config["files"].items():
        path = Path(name)
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != fingerprint:
            raise ValueError("Изменён установленный комплект Quality Gate")


def _identifier(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Нет идентификатора события Codex")
    return value


def _origin(handler):
    return handler["source"], handler["sourcePath"], handler["displayOrder"]


class _MissingParentStopMarker(ValueError):
    """A terminal gate refusal can leave the parent Stop without a marker."""


@dataclass(frozen=True)
class _Launch:
    call: str
    parent_turn: str


@dataclass
class _Turn:
    id: str
    subagent_started: bool = False
    marker: str | None = None
    blocked_marker: str | None = None
    turn_changes: list[tuple[str, str, str]] = field(default_factory=list)
    completed: bool = False


class Client:
    """One reader for the app-server stream, with a pinned hook set for all threads."""

    def __init__(self, process):
        self.process = process
        self.sequence = 0
        self.requests = 0
        self.pending = deque()
        self.handlers = {}
        self.active_hooks = {}
        self.markers = set()
        self.turns = {}
        self.children = {}
        self.before_launch = {}
        self.loaded = set()
        self.closed = set()
        self.cancelled = set()
        self.messages = []
        self.observed_tools = {}

    def send(self, message):
        self.process.stdin.write(canonical(message) + b"\n")
        self.process.stdin.flush()

    def _read(self):
        line = self.process.stdout.readline()
        if not line:
            raise ValueError("Разрыв соединения с Codex до подтверждения")
        message = decode(line)
        if ("error" in message or message.get("method") == "error"
                or ("method" in message and "id" in message)):
            raise ValueError("Клиент отклонил запрос или требует отдельного подтверждения")
        return message

    def request(self, method, params):
        self.sequence += 1
        self.send(dict(id=self.sequence, method=method, params=params))
        # Never dispatch a notification recursively. It may start another hooks/list.
        while True:
            message = self._read()
            if "method" in message:
                self.pending.append(message)
            elif type(message.get("id")) is int and message["id"] == self.sequence:
                return message["result"]
            else:
                raise ValueError("Нарушен порядок ответов Codex")

    def start(self, root):
        self.request("initialize", {"clientInfo": {"name": "timmy_gate", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized"})
        reply = self.request("thread/start", dict(cwd=str(root), sandbox="workspace-write",
                                                   approvalPolicy="never", ephemeral=False))
        if reply["cwd"] != str(root) or reply["sandbox"]["type"] != "workspaceWrite":
            raise ValueError("Не подтверждена рабочая область Codex")
        return _identifier(reply["thread"]["id"]), _identifier(reply["thread"]["sessionId"])

    def bind(self, directory, session, thread, root, config):
        """Pin the directory listing and check the parent's loaded copy before the first turn."""
        self.directory = directory
        self.session = session
        self.thread = thread
        self.root = root
        self.expected = config["hooks"]
        sources = [Path(name) for name in config["files"] if Path(name).name == "hooks.json"]
        if len(sources) != 1 or not sources[0].is_absolute():
            raise ValueError("Не подтверждён путь установки hooks.json")
        self.source = sources[0]
        if expected_hooks(decode(self.source.read_bytes())) != self.expected:
            raise ValueError("Манифест не соответствует hooks.json")
        self.hooks = self._check_hooks()
        self._check_hooks(thread)
        return self.hooks

    def _check_hooks(self, thread=None):
        params = dict(threadId=thread) if thread else dict(cwds=[str(self.root)])
        try:
            listing = self.request("hooks/list", params)
            key = check_hooks(listing, self.root, self.expected, self.source)
            handlers = {item["eventName"]: item for item in listing["data"][0]["hooks"]}
            if not self.handlers:
                self.handlers = handlers
            elif key != self.hooks:
                changed = next((name for name in handlers if handlers[name] != self.handlers[name]), "комплект")
                raise ValueError("Изменился обработчик " + changed)
            return key
        except (ValueError, KeyError, TypeError) as error:
            owner = "поток " + digest(thread)[:8] if thread else "каталог"
            raise ValueError(f"hooks/list ({owner}): {error}. Полностью перезагрузи беседу.") from error

    def _record(self, **event):
        from review_hook import record_client_event
        if require_client(self.directory, self.session, self.root, required=True) != self.hooks:
            raise ValueError("Изменилась привязка клиента")
        record_client_event(self.directory, self.session, self.hooks, event)

    def _recheck(self, children):
        self._check_hooks()
        self._check_hooks(self.thread)
        for child in children:
            self._check_hooks(child)

    def _loaded(self, thread):
        from .session import digest as session_key
        owner = _identifier(thread["id"])
        parent = None if owner == self.thread else self.thread
        if owner in self.loaded or owner in self.closed:
            raise ValueError("Повторная загрузка потока. Перезагрузи беседу.")
        if thread["parentThreadId"] != parent or session_key(thread["sessionId"]) != self.session:
            raise ValueError("Загружен поток другой сессии или родителя")
        self.loaded.add(owner)

    def _launch(self, item, turn):
        child = _identifier(item["agentThreadId"])
        launch = _Launch(_identifier(item["id"]), turn)
        if child in self.closed or child == self.thread:
            raise ValueError("Неверный поток запуска")
        if self.children.get(child) == launch:
            return
        if child in self.children or any(other.call == launch.call for other in self.children.values()):
            raise ValueError("Противоречивое подтверждение запуска")
        self._check_hooks(child)
        self._record(kind="launch", call=launch.call, agent=child, parent_turn=turn)
        self.children[child] = launch
        for event in self.before_launch.pop(child, ()):
            self._record_turn(child, **event)

    def _record_turn(self, owner, **event):
        # A child can finish and resume before the parent sees subAgentActivity.
        parent = owner == self.thread
        if not parent and owner not in self.children:
            self.before_launch.setdefault(owner, []).append(event)
            return
        if not parent and event["kind"] == "stop":
            self._recheck([owner])
        self._record(agent=owner, parent=parent, **event)

    def _activity(self, owner, turn, *, prompt=False):
        if owner in self.closed or owner in self.cancelled:
            raise ValueError("Поток возобновился после закрытия. Перезагрузи беседу.")
        if any(key[0] == owner and name in STOPS for key, name in self.active_hooks.items()):
            raise ValueError("Новая операция во время остановки")
        current = self.turns.get(owner)
        if current and current.completed:
            self._record_turn(owner, kind="resume", turn=turn)
            current = None
        if current is None:
            current = self.turns[owner] = _Turn(turn)
        # A synthetic prompt may start a new turn or reuse the current ID.
        # Its turn/started and UserPromptSubmit spend a single blocked Stop.
        if current.id != turn or (prompt and current.blocked_marker):
            if owner != self.thread or not current.blocked_marker:
                raise ValueError("Событие другого хода Codex")
            current.turn_changes.append((current.id, current.blocked_marker, turn))
            current.id = turn
            current.blocked_marker = None
        current.marker = None

    def _hook(self, method, params):
        run = params["run"]
        name = run["eventName"]
        owner = _identifier(params["threadId"])
        turn = params["turnId"]
        if (name not in self.handlers or _origin(self.handlers[name]) != _origin(run)
                or type(run["displayOrder"]) is not int or type(run["startedAt"]) is not int
                or run["handlerType"] != "command" or run["executionMode"] != "sync"):
            raise ValueError(f"Событие от незарегистрированного обработчика {name}")
        if name in ("stop", "subagentStop", "subagentStart"):
            if run["scope"] != "turn" or (name == "stop") != (owner == self.thread):
                raise ValueError(f"Неверный поток обработчика {name}")
            _identifier(turn)
        key = owner, turn, _identifier(run["id"]), run["startedAt"]
        if method == "hook/started":
            if key in self.active_hooks or run["status"] != "running":
                raise ValueError("Неверное начало обработчика")
            if name in STOPS and any(key[0] == owner for key in self.active_hooks):
                raise ValueError("Неоднозначный порядок остановок")
            if turn is not None:
                self._activity(owner, _identifier(turn), prompt=name == "userPromptSubmit")
            self.active_hooks[key] = name
            return
        if self.active_hooks.pop(key, None) != name:
            raise ValueError("Нет соответствующего начала обработчика")
        if run["status"] not in ("completed", "blocked"):
            raise ValueError("Ошибка выполнения хука " + name)
        if name == "subagentStart":
            self.turns[owner].subagent_started = run["status"] == "completed"
        if name in STOPS:
            self._stop(owner, run)

    def _stop(self, owner, run):
        tokens = [match[1] for entry in run["entries"] if entry["kind"] == "warning"
                  if (match := re.fullmatch("timmy-stop/1 ([0-9a-f]{32})", entry["text"]))]
        if len(tokens) != 1 or tokens[0] in self.markers:
            reason = "Нет однозначной новой метки " + run["eventName"]
            if not tokens and owner == self.thread:
                raise _MissingParentStopMarker(reason)
            raise ValueError(reason)
        marker = tokens[0]
        self.markers.add(marker)
        if run["status"] == "completed":
            self.turns[owner].blocked_marker = None
            self.turns[owner].marker = marker
        elif owner == self.thread:
            self.turns[owner].blocked_marker = marker

    def _complete(self, params):
        owner = _identifier(params["threadId"])
        turn = self.turns.get(owner)
        result = params["turn"]
        if (not turn or turn.completed or result["id"] != turn.id or result["status"] != "completed"
                or result.get("error") is not None or any(key[0] == owner for key in self.active_hooks)):
            raise ValueError("Ход Codex не завершён")
        if not turn.marker or (owner != self.thread and not turn.subagent_started):
            raise ValueError("Клиент не подтвердил последнюю остановку")
        turn.completed = True
        if owner != self.thread:
            self._record_turn(owner, kind="stop", turn=turn.id, marker=turn.marker)

    def _receive(self):
        message = self.pending.popleft() if self.pending else self._read()
        method = message["method"]
        params = message.get("params", {})
        if method in ("hook/started", "hook/completed"):
            self._hook(method, params)
        elif method == "turn/completed":
            self._complete(params)
        elif method == "turn/started":
            self._activity(_identifier(params["threadId"]), _identifier(params["turn"]["id"]))
        elif method in ("item/started", "item/completed"):
            self._item(method, params)
        elif method == "thread/closed":
            owner = params["threadId"]
            turn = self.turns.get(owner)
            if owner not in self.children or turn and not turn.completed:
                raise ValueError("Поток выгружен до подтверждения")
            self.closed.add(owner)
        elif method == "thread/started":
            self._loaded(params["thread"])
        elif method in ("thread/settings/updated", "thread/environment/connected", "thread/environment/disconnected"):
            self._check_hooks()
            self._check_hooks(params["threadId"])

    def _item(self, method, params):
        item = params["item"]
        owner = _identifier(params["threadId"])
        if item["type"] == "subAgentActivity" and owner != self.thread:
            return
        turn = _identifier(params["turnId"])
        if method == "item/completed" and item["type"] == "subAgentActivity" and item["kind"] == "started":
            # The session checks the original launch turn. Delivery may straddle
            # a blocked Stop and must leave the parent's reminder intact.
            self._launch(item, turn)
            return
        self._activity(owner, turn)
        if tool := observed_tool(item):
            key = (None if owner == self.thread else owner, turn, _identifier(item["id"]))
            if self.observed_tools.setdefault(key, tool) != tool:
                raise ValueError("Разные инструменты для одного вызова Codex")
        if method == "item/completed" and item["type"] == "agentMessage" and owner == self.thread:
            self.messages.append(item["text"])

    def run(self, thread, prompt, *, continue_from=None):
        if thread != self.thread:
            raise ValueError("Другой поток Codex")
        # A fresh app-server session runs exactly one logical prompt per turn/start.
        # Neither the parent turn ID nor the text alone identifies a request.
        self.requests += 1
        self.messages.clear()
        self.observed_tools.clear()
        params = dict(threadId=thread, input=[dict(type="text", text=prompt)])
        turn = _identifier(self.request("turn/start", params)["turn"]["id"])
        parent = self.turns[thread] = _Turn(turn)
        while not parent.completed:
            self._receive()

        # Publish only after checking all still-loaded threads. RPCs can race more
        # notifications, including a resumption of the very same turn.
        self._recheck(sorted(self.children.keys() - self.closed))
        while self.pending:
            self._receive()
        participants = self.children.keys() | {thread}
        if (self.turns[thread] is not parent or self.active_hooks
                or (self.turns.keys() | self.loaded) - participants
                or not all(current.completed for current in self.turns.values())):
            raise ValueError("Клиент не подтвердил завершение всех участников")
        stop = dict(kind="stop", request=self.requests, turn=parent.id, marker=parent.marker)
        if self.observed_tools:
            stop["operations"] = [(*key, tool) for key, tool in self.observed_tools.items()]
        if parent.turn_changes:
            stop["turn_changes"] = parent.turn_changes
        if continue_from:
            stop["continue_from"] = continue_from
        # thread/closed can precede the parent's close_agent receipt. The session
        # must verify each missing turn in the transaction confirming this Stop.
        unstarted = self.children.keys() - self.turns.keys() - self.cancelled
        if unstarted:
            stop["unstarted"] = {child: self.children[child].call for child in unstarted}
        self._record_turn(thread, **stop)
        self.cancelled.update(unstarted)
        return list(self.messages)


def _gate_refusal(directory, session, marker_error):
    """Only a stored terminal refusal can explain an absent parent marker."""
    from .persistence import review_status
    from .store import StoreError

    try:
        info = review_status(directory, session)
    except StoreError as cause:
        raise marker_error from cause
    if info["scope"] != "gate" or not info["closed"] or info["completion"] != "BLOCKED":
        raise marker_error
    return info


def run_session(directory, root, binary, prompt, *, answer=None):
    """Check the effective configuration before and after the same thread."""
    from .hook import _profile
    from .store import Store
    from .persistence import receipt, review_status
    from .session import digest as session_key

    if not Path(binary).is_absolute() or not prompt.strip():
        raise ValueError("Укажи абсолютный путь к Codex и задачу")
    config = decode((directory / "installation.json").read_bytes())
    verify_files(config)
    profile = _profile(directory, root)
    if not profile:
        raise ValueError("Не подключённый проект")
    root = Path(profile["root"])
    if not profile["required_tests"]:
        raise ValueError("Не подключённый проект")
    process = subprocess.Popen([binary, "app-server", "--stdio"], cwd=root,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    timeout = threading.Timer(1800, process.kill)
    timeout.start()
    try:
        client = Client(process)
        thread, session_id = client.start(root)
        session = session_key(session_id)
        hooks = client.bind(directory, session, thread, root, config)
        path = binding(directory, session)
        with path.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(canonical(dict(root=str(root), hooks=hooks, installation=digest(config),
                                        expires=time.time() + 1800)))
        try:
            messages = []
            previous = None
            while True:
                try:
                    messages.extend(client.run(thread, prompt, continue_from=previous))
                except _MissingParentStopMarker as error:
                    info = _gate_refusal(directory, session, error)
                else:
                    info = review_status(directory, session)
                if info["scope"] != "gate":
                    raise ValueError("Нет привязки к гейту")
                if info["closed"] or info.get("parent_confirmed") is not True:
                    return dict(status="BLOCKED", reason=info["reason"] or "Клиент не подтвердил Stop",
                                messages=messages, run=info["run"])
                state = Store(directory, create=False).read(info["run"])
                if not state["pause_confirmed"]:
                    break
                question = state["pause"]["question"]
                if answer is None:
                    return dict(status="PAUSED", question=question, messages=messages, run=info["run"])
                previous = info["run"]
                prompt = answer(question)
                if not prompt.strip() or len(prompt.encode()) > 65536:
                    raise ValueError("Нужен ответ пользователя")
            if info["stage"] == "question":
                return dict(status="ANSWER", messages=messages)
            if info.get("read_only_review"):
                return dict(status="REVIEWED", messages=messages)
            result = receipt(directory, root, info["run"])
            return dict(result, messages=messages, run=info["run"])
        finally:
            path.unlink(missing_ok=True)
    finally:
        timeout.cancel()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
