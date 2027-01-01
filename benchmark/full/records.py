"""Private experiment state. An accepted author or judge response is used only once."""

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

from benchmark.try01.benchmark_checkpoint import write_json_exclusive

from . import artifacts


_ATTEMPT = re.compile(r"(author|judge)(?:-[1-9][0-9]*)?\.(?:json|intent|partial)")


class Interrupted(RuntimeError):
    """A model call may have been billed before its receipt reached the caller."""


@contextmanager
def locked(root: Path, *, pausable=False):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Для отчёта нужен приватный каталог с правами 0700")
    with (root / ".lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("Уже выполняется полный прогон") from error
        if not pausable:
            yield
            return
        control = root / ".pause"
        artifacts.write_text(control, "0")
        try:
            yield
        finally:
            control.unlink(missing_ok=True)


def request_pause(root: Path):
    """Set one byte on the current invocation. Never create a request for a future run."""
    inactive = "Нет активного прогона с поддержкой паузы"
    try:
        with (root / ".pause").open("r+b") as control, (root / ".lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise RuntimeError(inactive)
            control.write(b"1")
    except FileNotFoundError as error:
        raise RuntimeError(inactive) from error


def current(root: Path):
    """An incomplete run is resumed. Only a completed run starts a new comparison."""
    marker = root / "active.json"
    if marker.is_file():
        name = artifacts.read_json(marker)["run"]
        if not isinstance(name, str) or Path(name).name != name or name in (".", ".."):
            raise ValueError("Недопустимый идентификатор прогона")
        path = root / name
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Отсутствует активный прогон")
        if not (path / "complete.json").is_file():
            return path
    name = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    path = root / name
    path.mkdir(mode=0o700)
    artifacts.write_json(marker, {"run": name})
    return path


def accept(path, inputs, value):
    write_json_exclusive(path, {"inputs": artifacts.digest(inputs), "sha256": artifacts.digest(value),
                                "result": value})
    return value


def retrieve(path, inputs):
    record = artifacts.read_json(path)
    if record["inputs"] != artifacts.digest(inputs) or record["sha256"] != artifacts.digest(record["result"]):
        raise ValueError(f"Данные изменились после фиксации {path.name}")
    return record["result"]


def once(path, inputs, operation):
    if path.exists():
        return retrieve(path, inputs)
    result = operation()
    return accept(path, inputs, result)


def _intent(path, inputs_digest):
    # The last four components identify the task, participant, stage and attempt.
    return {"operation": list(path.parts[-4:]), "inputs": inputs_digest}


def reserve(path, inputs):
    """A billable call needs an intent before submission. An uncertain reply is never replayed."""
    intent = path.with_suffix(".intent")
    if intent.exists():
        raise Interrupted(f"Нет подтверждённого ответа для {path}")
    write_json_exclusive(intent, _intent(path, artifacts.digest(inputs)))


def accept_submission(path, inputs, value):
    """Only the live client may seal a full reply for its reserved operation."""
    intent = _intent(path, artifacts.digest(inputs))
    if artifacts.read_json(path.with_suffix(".intent")) != intent:
        raise Interrupted(f"Изменилась запись о вызове {path}")
    return accept(path, intent, value)


def submissions(folder, name, inputs=None):
    """Verify the entire attempt sequence, including orphaned replies and gaps."""
    attempts = set()
    for path in folder.glob(f"{name}*"):
        if (match := _ATTEMPT.fullmatch(path.name)) and match[1] == name:
            if path.suffix == ".partial":
                raise Interrupted(f"Вызов остался без подтверждения {path}")
            attempts.add(path.with_suffix(".json"))
    replies = []
    expected = artifacts.digest(inputs) if inputs is not None else None
    for number in range(len(attempts)):
        path = folder / (f"{name}-{number}.json" if number else f"{name}.json")
        try:
            if path not in attempts or (replies and replies[-1].get("quota") != "rejected"):
                raise ValueError("Нарушена последовательность попыток")
            intent = artifacts.read_json(path.with_suffix(".intent"))
            if expected is None:
                expected = intent["inputs"]
            if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise ValueError("Недопустимый отпечаток входов")
            if intent != _intent(path, expected):
                raise ValueError("Изменилась запись о вызове")
            value = retrieve(path, intent)
            if not isinstance(value, dict) or value.get("quota") not in (None, "rejected"):
                raise ValueError("Вызов прерван")
            replies.append(value)
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise Interrupted(f"Нет подтверждённого ответа для {path}") from error
    if name == "author" and (folder / "grade.json").exists() and (
            not replies or replies[-1].get("quota") == "rejected"):
        raise Interrupted(f"Нет подтверждённой сдачи для оценки {folder}")
    return replies


def verify_submissions(output):
    """Resolve the whole previous run before admitting any new paid work."""
    calls = set()
    for path in (output / "runs").rglob("*"):
        if match := _ATTEMPT.fullmatch(path.name):
            calls.add((path.parent, match[1]))
        elif path.name == "grade.json":
            calls.add((path.parent, "author"))
    for folder, name in sorted(calls):
        submissions(folder, name)
    return {folder for folder, _ in calls}


def snapshot(path: Path, files: dict[str, bytes]):
    """Capture a project as a content-addressed index. Common sources are stored once."""
    blobs = path / "blobs"
    blobs.mkdir(mode=0o700, parents=True, exist_ok=True)
    index = {}
    for name, content in sorted(files.items()):
        key = hashlib.sha256(content).hexdigest()
        index[name] = key
        target = blobs / key
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=blobs) as stream:
                stream.write(content)
                stream.flush()
                try:
                    os.link(stream.name, target)
                except FileExistsError:
                    pass
    return index


def load_snapshot(path: Path, index):
    result = {}
    for name, key in index.items():
        if not isinstance(key, str) or len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
            raise ValueError("Недопустимый ключ снимка")
        data = (path / "blobs" / key).read_bytes()
        if hashlib.sha256(data).hexdigest() != key:
            raise ValueError(f"Изменилась копия {name}")
        result[name] = data
    return result
