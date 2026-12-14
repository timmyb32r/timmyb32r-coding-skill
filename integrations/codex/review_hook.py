"""Optional local Codex turn guard. Read one event from stdin. Never parse transcripts."""

import hashlib
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path

ROLE = "timmy_reviewer"
MAX_RETRIES = 2
UI_SKILL = (
    "Только для задач по UI или фронтенду заново открой и примени timmy-ui/SKILL.md."
)
REMINDER = (
    "Для кода заново открой и примени timmy-code-style/SKILL.md и timmy-posd/SKILL.md. "
    f"{UI_SKILL} Заверши правки и дождись исполнителей. "
    "Для каждой фичи нужны автотест на результат (D51) и успешный прогон на итоговой версии. "
    "По умолчанию — green trunk. Выполни недостающие проверки сразу. "
    "При быстром прекоммите не повторяй на старте релиза обязательные проверки, "
    "уже прошедшие на той же версии в тех же значимых условиях. "
    "При смене версии, кода после слияния или значимых условий перепроверь затронутое. "
    "Переноси дорогие тесты только при измеримом замедлении обратной связи и "
    "по явному плану проекта на обязательный этап до выпуска (D52). "
    "Выполни проверки текущего этапа. Назови ревьюеру и пользователю "
    "отложенный тест и этап запуска. "
    "Устрани причину сбоя, не ослабляя тест. "
    "Вызови spawn_agent с agent_type=timmy_reviewer "
    "(v2 — новый task_name и fork_turns=none, v1 — fork_context=false). "
    "В message передай задачу, ограничения, точную область правки, имена тестов и итоги запуска "
    "либо причину блокировки. Для локальной правки укажи затронутый вызов и какие контракты сохранены. "
    "Без agent_type сообщи, что хук не может подтвердить ревью. "
    "Дождись ответа. После правок повтори проверки и ревью. "
    "При споре назови риск. Не объявляй непроверенное готовым."
)
FOLLOWUP = "Нет актуального независимого ревью. " + REMINDER
UNVERIFIED = "Ревью не подтверждено. Автоповторы остановлены. Нужна ручная проверка."
REVIEWER = (
    "Проверяй только чтением. Заново открой timmy-code-style/SKILL.md, "
    "timmy-posd/SKILL.md и timmy-code-style/references/review.md. "
    f"{UI_SKILL} Не делегируй. "
    "Первая строка ответа без разметки — PASS, CHANGES или DISPUTED."
)


def digest(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Missing id")
    return hashlib.sha256(value.encode()).hexdigest()


def context(event: str, message: str) -> dict:
    return {
        "hookSpecificOutput": {"hookEventName": event, "additionalContext": message}
    }


def deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


@dataclass
class Review:
    turn: str = ""
    prompt_cwd: str = ""
    status: str = "OPEN"
    reviewer: str = ""
    retries: int = 0

    def submit(self, event: dict, turn: str) -> dict:
        if event.get("agent_id") or event.get("agent_type"):
            return {}
        prompt = event.get("prompt") or ""
        self.turn = turn
        self.prompt_cwd = digest(event["cwd"])
        if prompt != FOLLOWUP:
            self.retries = 0
        self.reviewer = ""
        if prompt.partition("\n")[0].strip() == "[no-changes]":
            self.status = "SKIP"
            return context(
                "UserPromptSubmit",
                "Режим без правок. При работе инструментами потребуется ревью.",
            )
        self.status = "OPEN"
        return context("UserPromptSubmit", REMINDER)

    def before_tool(self, event: dict, turn: str, tool: str) -> dict:
        if event.get("agent_type") == ROLE and tool in {
            "spawn_agent",
            "Agent",
            "apply_patch",
            "Edit",
            "Write",
        }:
            return deny(REVIEWER)
        # A long-running command can change files before PostToolUse arrives.
        if tool in {"Bash", "apply_patch", "Edit", "Write"}:
            return self.record_tool_use(event, tool)
        if tool not in {"spawn_agent", "Agent"}:
            return {}
        args = event.get("tool_input")
        if not isinstance(args, dict) or args.get("agent_type") != ROLE:
            return {}
        if event.get("agent_id") or event.get("agent_type") or self.turn != turn:
            return deny("Ревью запрашивает основной агент текущего хода.")
        # v1 and v2 have different defaults. Accept only an explicit fresh context.
        clean = (args.get("fork_turns") == "none" and "fork_context" not in args) or (
            args.get("fork_context") is False and "fork_turns" not in args
        )
        self.status = "OPEN"
        self.reviewer = ""
        if not clean:
            return deny(
                "Запусти без истории. Задай fork_turns=none или fork_context=false."
            )
        self.status = "ARMED"
        return {}

    def record_tool_use(self, event: dict, tool: str) -> dict:
        if tool in {
            "spawn_agent",
            "Agent",
            "wait",
            "wait_agent",
            "close_agent",
            "list_agents",
            # Codex concatenates the v1 namespace and tool name in hook payloads.
            "multi_agent_v1wait_agent",
            "multi_agent_v1close_agent",
            "update_plan",
        }:
            return {}
        if event.get("agent_type") == ROLE and tool == "Bash" and event.get("agent_id"):
            if self.status == "CHECKING" and self.reviewer == digest(event["agent_id"]):
                return {}
        # A shell command can write through an arbitrary executable. Recheck even after tests.
        self.status = "OPEN"
        self.reviewer = ""
        return {}

    def child(self, event: dict, name: str) -> dict:
        if event.get("agent_type") != ROLE:
            return {}
        agent = digest(event["agent_id"])
        if name == "SubagentStart":
            self.reviewer = agent if self.status == "ARMED" else ""
            self.status = "CHECKING" if self.reviewer else "OPEN"
            return context(name, REVIEWER)
        if self.reviewer != agent:
            return {}
        line = (event.get("last_assistant_message") or "").partition("\n")[0].strip()
        self.status = line if line in {"PASS", "CHANGES", "DISPUTED"} else "OPEN"
        # Another SubagentStop hook can continue this reviewer and revoke its PASS.
        if self.status != "PASS":
            self.reviewer = ""
        return {}

    def stop(self, event: dict, turn: str) -> dict:
        if event.get("agent_id") or event.get("agent_type"):
            return {}
        if self.turn != turn or self.prompt_cwd != digest(event["cwd"]):
            return {"systemMessage": UNVERIFIED}
        if self.status in {"PASS", "SKIP"}:
            return {}
        if self.status == "DISPUTED":
            return {
                "systemMessage": "Ревьювер указал на нерешённый спор. Сверь доводы перед принятием правки."
            }
        if self.retries >= MAX_RETRIES or (
            event.get("stop_hook_active") and not self.retries
        ):
            return {"systemMessage": UNVERIFIED}
        self.retries += 1
        return {"decision": "block", "reason": FOLLOWUP}

    def handle(self, event: dict) -> dict:
        name = event["hook_event_name"]
        turn = digest(event["turn_id"])
        if name == "UserPromptSubmit":
            return self.submit(event, turn)
        if name in {"SubagentStart", "SubagentStop"}:
            return self.child(event, name)
        if name == "Stop":
            return self.stop(event, turn)
        tool = re.split(r"[.:/]", event["tool_name"])[-1]
        if name == "PreToolUse":
            return self.before_tool(event, turn, tool)
        if name == "PostToolUse":
            return self.record_tool_use(event, tool)
        return {}


def handle_event(event: dict, directory: Path) -> dict:
    name = event["hook_event_name"]
    if name == "SessionStart":
        return context(name, REMINDER) if event.get("source") == "compact" else {}
    # Tool events can report the command's cwd instead of the prompt's cwd.
    key = digest(event["session_id"])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_mode & 0o077:
        raise ValueError("Private directory required")
    database = directory / "turns.sqlite3"
    if database.is_symlink():
        raise ValueError("Unexpected link")
    with closing(sqlite3.connect(database, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS reviews (key TEXT PRIMARY KEY, data TEXT)"
        )
        if name in {"SessionEnd", "Interrupt"}:
            db.execute("DELETE FROM reviews WHERE key=?", (key,))
            return {}
        row = db.execute("SELECT data FROM reviews WHERE key=?", (key,)).fetchone()
        review = Review(**json.loads(row[0])) if row else Review()
        result = review.handle(event)
        db.execute(
            "REPLACE INTO reviews VALUES (?, ?)", (key, json.dumps(asdict(review)))
        )
        return result


def main():
    os.umask(0o077)
    try:
        event = json.load(sys.stdin)
        result = handle_event(event, Path.home() / ".cache" / "timmy-review")
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
        # A broken hook cannot reliably count automatic continuations.
        result = {"systemMessage": UNVERIFIED}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
