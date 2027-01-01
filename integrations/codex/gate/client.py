"""Validate the effective hook set reported by the running Codex client."""
from contextlib import contextmanager, ExitStack
import hashlib
import os
import re
import signal
import subprocess
import threading
import time
import tempfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .contracts import canonical, decode, digest
from .tools import observed_tool

STOPS = ("stop", "subagentStop")
TOOL_HOOKS = ("preToolUse", "postToolUse")
MAX_TURN_SECONDS = 5400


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
    remaining = saved["expires_monotonic"] - time.monotonic()
    if (saved["root"] != str(root) or not 0 < remaining <= MAX_TURN_SECONDS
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


class TurnDeadlineExceeded(ValueError):
    """The local deadline terminated the app-server during a request."""


class UnpairedHook(ValueError):
    """The trusted hook sequence cannot be paired before confirming the turn."""


class _Disconnected(ValueError):
    """The app-server closed its output before the next response."""


@contextmanager
def turn_deadline(process, seconds):
    """Distinguish our kill from a lost connection or an unrelated server exit."""
    expired = threading.Event()

    def terminate():
        if process.poll() is None:
            process.kill()
            expired.set()

    timer = threading.Timer(seconds, terminate)
    timer.start()
    try:
        try:
            yield
        finally:
            timer.cancel()
            timer.join()
    except (_Disconnected, BrokenPipeError) as error:
        if expired.is_set() and process.wait(timeout=5) == -signal.SIGKILL:
            raise TurnDeadlineExceeded(f"Истёк лимит {seconds} с на этап") from error
        raise


class _MissingParentStopMarker(ValueError):
    """A terminal gate refusal can leave the parent Stop without a marker."""


@dataclass(frozen=True)
class _Launch:
    call: str
    parent_turn: str


@dataclass
class _Turn:
    id: str
    marker: str | None = None
    blocked_marker: str | None = None
    turn_changes: list[tuple[str, str, str]] = field(default_factory=list)
    completed: bool = False


class Client:
    """One reader for the app-server stream, with a pinned hook set for all threads."""

    def __init__(self, process, *, observe=None):
        self.process = process
        self.observe = observe
        self.sequence = 0
        self.requests = 0
        self.pending = deque()
        self.tool = None
        self.handlers = {}
        self.active_hooks = {}
        self.delayed_starts = {}
        self.seen_tool_hooks = {}
        self.markers = set()
        self.turns = {}
        self.children = {}
        self.started_children = set()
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
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise _Disconnected("Разрыв соединения с Codex до подтверждения")
            message = decode(line)
            if self.observe is not None:
                self.observe(message)
            # The server is retrying this stream. Keep waiting for the original
            # reply or Stop, without sending a second request.
            if message.get("method") == "error" and "id" not in message and "error" not in message:
                params = message.get("params") or {}
                info = (params.get("error") or {}).get("codexErrorInfo")
                if (params.get("willRetry") is True and isinstance(info, dict) and len(info) == 1
                        and isinstance(info.get("responseStreamDisconnected"), dict)):
                    continue
            if self.tool is None or message.get("method") != "item/tool/call" or "id" not in message:
                break
            self.send({"id": message["id"], "result": self.tool(message["params"])})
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

    def start(self, root, *, permissions=None, tool=None):
        self.request("initialize", {"clientInfo": {"name": "timmy_gate", "version": "1"},
                                    "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized"})
        request = dict(cwd=str(root), approvalPolicy="never", ephemeral=False)
        if tool is not None:
            request["dynamicTools"] = [tool.spec]
            self.tool = tool
        if permissions:
            request.update(permissions=permissions, runtimeWorkspaceRoots=[str(root)])
        else:
            request["sandbox"] = "workspace-write"
        reply = self.request("thread/start", request)
        if reply["cwd"] != str(root) or reply["sandbox"]["type"] != "workspaceWrite":
            raise ValueError("Не подтверждена рабочая область Codex")
        if permissions and ((reply.get("activePermissionProfile") or {}).get("id") != permissions
                            or reply.get("runtimeWorkspaceRoots") != [str(root)]
                            or reply["sandbox"].get("networkAccess") is not False
                            or reply["sandbox"].get("excludeSlashTmp") is not True):
            raise ValueError("Не подтверждена изоляция проекта Codex")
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
            failure = _Disconnected if isinstance(error, _Disconnected) else ValueError
            raise failure(f"hooks/list ({owner}): {error}. Полностью перезагрузи беседу.") from error

    def _record(self, **event):
        from review_hook import record_client_event
        if require_client(self.directory, self.session, self.root, required=True) != self.hooks:
            raise ValueError("Изменилась привязка клиента")
        record_client_event(self.directory, self.session, self.hooks, event)

    def _check_parent_hooks(self):
        self._check_hooks()
        self._check_hooks(self.thread)

    def _drain_pending(self):
        while self.pending:
            self._receive()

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
            self._check_parent_hooks()
            self._check_hooks(owner)
        self._record(agent=owner, parent=parent, **event)

    def _activity(self, owner, turn, *, prompt=False, turn_started=False):
        if owner in self.closed or owner in self.cancelled:
            raise ValueError("Поток возобновился после закрытия. Перезагрузи беседу.")
        if any(key[0] == owner and name in STOPS for key, name in self.active_hooks.items()):
            raise ValueError("Новая операция во время остановки")
        current = self.turns.get(owner)
        if turn_started or current and current.id != turn:
            self._require_hook_starts(owner)
        if current and current.completed:
            self._record_turn(owner, kind="resume", turn=turn)
            if owner != self.thread and not turn_started:
                raise ValueError("Для продолжения дочернего потока нужен turn/started")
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

    def _require_hook_starts(self, owner=None):
        for key, name in self.delayed_starts.items():
            if owner is None or key[0] == owner:
                raise UnpairedHook(f"Нет соответствующего начала обработчика {name}")

    def _hook(self, method, params):
        run = params["run"]
        name = run["eventName"]
        owner = _identifier(params["threadId"])
        turn = params["turnId"]
        if (name not in self.handlers or _origin(self.handlers[name]) != _origin(run)
                or type(run["displayOrder"]) is not int or type(run["startedAt"]) is not int
                or run["handlerType"] != "command" or run["executionMode"] != "sync"):
            raise ValueError(f"Событие от незарегистрированного обработчика {name}")
        if name == "subagentStart" or name in STOPS:
            # Codex scopes startup to the thread but reports the active child turn on both notifications.
            scope = "thread" if name == "subagentStart" else "turn"
            if run["scope"] != scope:
                raise ValueError(f"Неверный scope обработчика {name}, ожидается {scope}")
            if (name == "stop") != (owner == self.thread):
                raise ValueError(f"Неверный поток обработчика {name}")
            _identifier(turn)
        if name in TOOL_HOOKS:
            _identifier(turn)
            if owner in self.turns and self.turns[owner].completed:
                raise ValueError("Событие обработчика после завершения хода")
        else:
            self._require_hook_starts(owner)
        key = owner, turn, _identifier(run["id"]), run["scope"]
        stamp = run["startedAt"]
        if name not in TOOL_HOOKS:
            key += (stamp,)
        elif key in self.seen_tool_hooks:
            # Codex can report the same tool run on opposite sides of a second boundary.
            first = self.seen_tool_hooks[key]
            delta = stamp - first if method == "hook/completed" else first - stamp
            if delta not in (0, 1):
                raise UnpairedHook(f"Разное время начала обработчика {name}")
        if method == "hook/started":
            if run["status"] != "running" or key in self.active_hooks:
                raise ValueError("Неверное начало обработчика")
            if self.delayed_starts.get(key) == name:
                del self.delayed_starts[key]
                return
            if key in self.seen_tool_hooks:
                raise ValueError("Неверное начало обработчика")
            if name in STOPS:
                unfinished = [hook for key, hook in self.active_hooks.items() if key[0] == owner]
                if unfinished:
                    raise UnpairedHook(f"Неоднозначный порядок остановок. Получен hook/started для {name}, "
                                       f"пока нет hook/completed для {', '.join(unfinished)}")
            if turn is not None:
                self._activity(owner, _identifier(turn), prompt=name == "userPromptSubmit")
            if name in TOOL_HOOKS:
                self.seen_tool_hooks[key] = stamp
            self.active_hooks[key] = name
            return
        if run["status"] not in ("completed", "blocked"):
            raise ValueError("Ошибка выполнения хука " + name)
        if name in TOOL_HOOKS and key not in self.seen_tool_hooks and key not in self.active_hooks:
            # Count activity at first delivery. A late start only confirms the same run.
            self._activity(owner, turn)
            self.seen_tool_hooks[key] = stamp
            self.delayed_starts[key] = name
            return
        if self.active_hooks.pop(key, None) != name:
            raise UnpairedHook(f"Нет соответствующего начала обработчика {name}")
        if name == "subagentStart":
            if owner in self.started_children or run["status"] != "completed":
                raise ValueError("Повторный или неподтверждённый subagentStart")
            self.started_children.add(owner)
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
        self._require_hook_starts(None if owner == self.thread else owner)
        turn = self.turns.get(owner)
        result = params["turn"]
        if (not turn or turn.completed or result["id"] != turn.id or result["status"] != "completed"
                or result.get("error") is not None or any(key[0] == owner for key in self.active_hooks)):
            raise ValueError("Ход Codex не завершён")
        if not turn.marker or (owner != self.thread and owner not in self.started_children):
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
            self._activity(_identifier(params["threadId"]), _identifier(params["turn"]["id"]), turn_started=True)
        elif method in ("item/started", "item/completed"):
            self._item(method, params)
        elif method in ("thread/closed", "thread/status/changed"):
            unloaded = method == "thread/closed" or params["status"]["type"] == "notLoaded"
            self._thread_status(_identifier(params["threadId"]), unloaded)
        elif method == "thread/started":
            self._loaded(params["thread"])
        elif method in ("thread/settings/updated", "thread/environment/connected", "thread/environment/disconnected"):
            self._check_hooks()
            self._check_hooks(params["threadId"])

    def _thread_status(self, owner, unloaded):
        # Codex can evict a finished child to start the next one without sending thread/closed.
        if not unloaded:
            if owner in self.closed:
                raise ValueError("Поток возобновился после закрытия. Перезагрузи беседу.")
            return
        self._require_hook_starts(owner)
        turn = self.turns.get(owner)
        if owner not in self.children or turn and not turn.completed:
            raise ValueError("Поток выгружен до подтверждения")
        self.closed.add(owner)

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
        self.seen_tool_hooks.clear()
        self.messages.clear()
        self.observed_tools.clear()
        params = dict(threadId=thread, input=[dict(type="text", text=prompt)])
        turn = _identifier(self.request("turn/start", params)["turn"]["id"])
        parent = self.turns[thread] = _Turn(turn)
        while not parent.completed:
            self._receive()

        # Publish only after checking all still-loaded threads. RPCs can race more
        # notifications, including a resumption of the very same turn.
        self._check_parent_hooks()
        self._drain_pending()
        for child in sorted(self.children):
            if child not in self.closed:
                self._check_hooks(child)
                self._drain_pending()
        participants = self.children.keys() | {thread}
        if (self.turns[thread] is not parent or self.active_hooks or self.delayed_starts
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
    """Run a single request, including approved clarifications."""
    with checked_session(directory, root, binary) as submit:
        return submit(prompt, answer=answer)


def _stop_server(process):
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def checked_session(directory, root, binary, *, env=None, permissions=None, observe=None, timeout_seconds=1800):
    """One project and one conversation. Every request must earn its own receipt."""
    from .hook import _profile
    from .session import digest as session_key

    if type(timeout_seconds) is not int or not 0 < timeout_seconds <= MAX_TURN_SECONDS:
        raise ValueError("Недопустимый лимит времени хода")
    if not Path(binary).is_absolute():
        raise ValueError("Укажи абсолютный путь к Codex")
    config = decode((directory / "installation.json").read_bytes())
    verify_files(config)
    profile = _profile(directory, root)
    if not profile or not profile["required_tests"]:
        raise ValueError("Не подключённый проект")
    root = Path(profile["root"])
    process = subprocess.Popen([binary, "app-server", "--stdio"], cwd=root, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    with ExitStack() as lifetime:
        lifetime.callback(_stop_server, process)
        client = Client(process, observe=observe)
        thread, session_id = client.start(root, permissions=permissions)
        session = session_key(session_id)
        hooks = client.bind(directory, session, thread, root, config)
        path = binding(directory, session)

        previous = None

        def submit(prompt, *, answer=None, next_profile=None, before_send=None):
            nonlocal config, previous
            if not prompt.strip():
                raise ValueError("Укажи задачу")
            verify_files(config)
            if client._check_hooks() != hooks:
                raise ValueError("Изменились хуки текущего сеанса")
            if next_profile is not None:
                config = _next_stage(directory, root, config, previous, next_profile)
            with path.open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(canonical(dict(root=str(root), hooks=hooks, installation=digest(config),
                                            expires_monotonic=time.monotonic() + timeout_seconds)))
            try:
                with turn_deadline(process, timeout_seconds):
                    if before_send is not None:
                        before_send()
                    previous = _submit(client, directory, root, session, prompt, answer)
                    return previous
            except UnpairedHook:
                # The caller can snapshot the interrupted work before leaving the session.
                lifetime.close()
                raise
            finally:
                path.unlink(missing_ok=True)

        yield submit


def _next_stage(directory, root, config, previous, profile):
    """Only the external driver may advance the public contract between completed turns."""
    from .persistence import receipt
    from .project import enabled, validate_profile

    if not previous or previous["status"] != "PASS":
        raise ValueError("Предыдущий этап не подтверждён")
    confirmed = receipt(directory, root, previous["run"])
    if confirmed["status"] != "PASS" or confirmed["candidate"] != previous["candidate"]:
        raise ValueError("Изменился результат предыдущего этапа")
    path = directory / "profile.json"
    old, = decode(path.read_bytes())
    new = {**profile, "root": str(root), "managed": True, "transport": "mcp"}
    validate_profile(new)
    if (not enabled(old) or old["root"] != str(root) or old["image"] != new["image"]
            or old["language"] != new["language"]
            or not set(old["required_tests"]) < set(new["required_tests"])):
        raise ValueError("Изменился проект или потеряны обязательные тесты")
    content = canonical([new])
    updated = {**config, "files": {**config["files"], str(path): hashlib.sha256(content).hexdigest()}}
    # A crash between replacements is detectable by verify_files before any approval.
    with tempfile.TemporaryDirectory(dir=directory) as work:
        registry = Path(work) / path.name
        installation = Path(work) / "installation.json"
        registry.write_bytes(content)
        installation.write_bytes(canonical(updated))
        registry.chmod(0o600)
        installation.chmod(0o600)
        registry.replace(path)
        installation.replace(directory / installation.name)
    verify_files(updated)
    return updated


def _submit(client, directory, root, session, prompt, answer):
    from .store import Store
    from .persistence import receipt, review_status

    messages = []
    previous = None
    while True:
        try:
            messages.extend(client.run(client.thread, prompt, continue_from=previous))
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
