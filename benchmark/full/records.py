"""Private experiment state. An accepted author or judge response is used only once."""

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile
import time
import uuid

from benchmark.try01.benchmark_checkpoint import write_json_exclusive

from . import artifacts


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


def reserve(path, inputs):
    """A billable call needs an intent before submission. An uncertain reply is never replayed."""
    intent = path.with_suffix(".intent")
    if intent.exists():
        raise Interrupted(f"Нет подтверждённого ответа для {path}")
    write_json_exclusive(intent, {"inputs": artifacts.digest(inputs)})


def verify_submissions(output):
    """Resolve the whole previous run before admitting any new paid work."""
    for intent in (output / "runs").rglob("*.intent"):
        path = intent.with_suffix(".json")
        if not path.is_file():
            raise Interrupted(f"Нет подтверждённого ответа для {path}")
        receipt = artifacts.read_json(path)
        value = receipt["result"]
        if (receipt["inputs"] != artifacts.read_json(intent)["inputs"]
                or receipt["sha256"] != artifacts.digest(value) or value.get("quota") == "interrupted"):
            raise Interrupted(f"Не подтверждён результат вызова {path}")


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
