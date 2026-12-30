"""Use the current Codex plan. Wait for renewal without buying capacity or resetting a window."""

import threading
import time

from . import runtime


_QUERY_TIMEOUT = 30


def rate_limited(errors):
    phrases = ("usage limit", "usage_limit", "rate_limit", "rate limit", "ratelimitexceeded", "quota exceeded")
    return any(phrase in message.lower() for message in errors for phrase in phrases)


def read_limits(local):
    with runtime.server(local, local.storage, None) as connection:
        timer = threading.Timer(_QUERY_TIMEOUT, connection.process.kill)
        timer.start()
        try:
            connection.request("initialize", {"clientInfo": {"name": "timmy-benchmark", "version": "1"},
                                               "capabilities": {"experimentalApi": True}})
            connection.send({"method": "initialized"})
            reply = connection.request("account/rateLimits/read", {})
        except (OSError, ValueError) as error:
            raise RuntimeError("Нет подтверждения доступной квоты Codex") from error
        finally:
            timer.cancel()
    limits = (reply.get("rateLimitsByLimitId") or {}).get("codex") or reply.get("rateLimits")
    if not limits or limits.get("spendControlReached"):
        raise RuntimeError("Нет подтверждения доступной квоты Codex")
    windows = [window for key in ("primary", "secondary") if (window := limits.get(key))]
    if not windows or any(type(w.get("usedPercent")) not in (int, float) for w in windows):
        raise RuntimeError("Нет данных о лимите подписки Codex")
    return windows


class Paused(RuntimeError):
    """The run stopped accepting new calls. Already admitted calls keep their receipts."""


class Budget:
    """Coordinate admission across workers, including the independent grader."""

    def __init__(self, local, *, current_window=False, pause=None):
        self.local = local
        self.pause = pause
        self.current_window = current_window
        self.lock = threading.Lock()
        self.next_read = 0
        self.blocked_until = 0

    def rejected(self):
        """A simultaneous worker may have consumed the last allowance after a preflight."""
        with self.lock:
            self.blocked_until = max(time.time() + 60, self.blocked_until)
            self.next_read = self.blocked_until

    def require_active(self):
        if self.pause and self.pause.read_bytes() == b"1":
            raise Paused("Запрошена пауза. Прогресс сохранён.")

    def wait(self, *, reserve=None):
        while True:
            with self.lock:
                self.require_active()
                now = time.time()
                refresh = now >= self.next_read or (self.current_window and reserve is not None)
                if refresh and not (self.current_window and self.blocked_until):
                    # Admit work only after a successful read, even if the CLI never starts.
                    self.blocked_until = self.next_read = now + 60
                    windows = read_limits(self.local)
                    blocked = [w for w in windows if w["usedPercent"] >= 100]
                    self.blocked_until = max((w.get("resetsAt") or now + 60 for w in blocked), default=0)
                    self.next_read = now + 20
                    if blocked and not self.current_window:
                        self.next_read = min(max(now + 20, self.blocked_until), now + 300)
                        print("Квота Codex исчерпана. Продолжение после обновления окна.", flush=True)
                if not self.blocked_until:
                    if reserve is not None:
                        self.require_active()
                        reserve()
                    return
                if self.current_window:
                    raise RuntimeError("В текущем окне Codex недоступен. Прогресс сохранён.")
                delay = min(60, max(1, self.next_read - now))
            time.sleep(delay)
