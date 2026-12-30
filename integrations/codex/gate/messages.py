"""Render instructions and validate role and phase markers on the Codex boundary."""

import re
from .progress import CHECK_PREFIX
from .session import ARCHITECT, FINAL, INITIAL, REVIEWER

TASK_PREFIX = {INITIAL: "review_", FINAL: "final_review_"}
UI_SKILL = (
    "Только для задач по UI или фронтенду заново открой и примени timmy-ui/SKILL.md."
)
START = (
    "Если только отвечаешь, читаешь или ищешь, не запускай автоматическое ревью. "
    "Перед изменением кода открой timmy-code-style/SKILL.md и timmy-posd/SKILL.md. "
    "Начни Quality Gate по timmy-code-style/references/gate.md. "
    "После чтения сообщи об использовании скиллов и их хешах по SKILL.md. "
    "После правок обязательно выполни протокол ревью. "
    "Явную просьбу пользователя провести ревью выполни. "
    "Для готовой спецификации или кода в чате укажи первой строкой [spec] или [code] и проведи обе пары. "
    "Обсуждай идеи, планы и ход работы без автоматического ревью."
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
    "Сверь результат Quality Gate на этой версии по timmy-code-style/references/gate.md. "
    "Открой timmy-code-style/references/review.md. "
    "Запусти параллельно двух независимых ревьюеров. "
    f"Для корректности укажи agent_type={REVIEWER}, для архитектуры agent_type={ARCHITECT}. "
    "Для каждого вызови spawn_agent без истории "
    "с fork_turns=none. "
    "Всегда начинай новый task_name с review_ на первом этапе "
    "и с final_review_ на финальном. Например, review_correctness_1, "
    "review_architecture_1, final_review_correctness_1, final_review_architecture_1. "
    "Автору: заверши тесты и уборку артефактов до финальной пары. "
    "После финальных PASS заверши ход без команд, способных изменить файлы. "
    "До старта каждой пары заверши свои команды. Пока идёт раунд, "
    "дождись обоих ответов без обращений к оболочке. "
    "Ревьюерам разрешено и нужно читать инструкции и файлы через оболочку. "
    f"Начни каждое message строкой {INITIAL}. Передай задачу, ограничения, все изменения, "
    "имена тестов и итоги запуска либо причину блокировки. Дождись обоих ответов. "
    "Исправь подтверждённое, повтори тесты и проверь новой парой до двух PASS на одной версии. "
    "Отдельно рассмотри упрощение, сохрани поведение и повтори тесты после правок. "
    f"Даже без упрощения вызови новую пару с первой строкой {FINAL}. "
    "При замечаниях повтори цикл. При отсутствии безопасного решения сохрани проверенный результат и "
    "заверши ход первой строкой DISPUTED, затем назови спор и риск. "
    "Без agent_type сообщи, что хук не может подтвердить ревью."
)
FOLLOWUP = {
    INITIAL: REMINDER + f" Текущий этап — {INITIAL}.",
    FINAL: REMINDER + f" Текущий этап — {FINAL}. Нужны два свежих PASS.",
}


def review_budget(rejected_rounds):
    message = ""
    if rejected_rounds:
        message += f" Отклонённых пар в задаче — {rejected_rounds}."
    if rejected_rounds >= 2:
        message += " Сравни текущий дифф с минимальным решением."
    if rejected_rounds >= 3:
        message += " Не расширяй код. При блокере проверь более узкий вариант либо заверши с DISPUTED."
    return message


def followup(phase, rejected_rounds):
    return FOLLOWUP[phase] + review_budget(rejected_rounds)


REVIEW_INSTRUCTIONS = (
    "Проверяй только чтением. Заново открой timmy-code-style/SKILL.md, "
    "timmy-posd/SKILL.md и timmy-code-style/references/review.md. "
    f"{UI_SKILL} Не делегируй. Сверь доказательства Quality Gate с версией и требованиями. "
    "Избегай создания временных файлов (например, используй python3 -B). "
    "Первая строка ответа без разметки — PASS, CHANGES или DISPUTED."
)
CHECK_INSTRUCTIONS = (
    " При CHANGES сразу после строки с конкретным дефектом укажи отдельной строкой "
    "затронутые исходники от корня проекта через запятую и точную команду проверки дефекта. "
    "Для проекта в другом каталоге укажи абсолютные пути всех исходников. "
    f"Например, «{CHECK_PREFIX}app.py | python3 -B -m unittest test_export». "
    "Если такая проверка неизвестна, пропусти эту строку."
)
ROLE_INSTRUCTIONS = {
    REVIEWER: REVIEW_INSTRUCTIONS,
    ARCHITECT: REVIEW_INSTRUCTIONS
    + " Следуй timmy-code-style/references/architecture-review.md. "
    "Отдели дефекты от предложений по упрощению.",
}


def opaque_message(message: str) -> bool:
    return bool(re.fullmatch(r"gAAAA[A-Za-z0-9_-]{80,}={0,2}", message))


def matches_phase(args: dict, phase: str) -> bool:
    message = args.get("message")
    if not isinstance(message, str):
        return False
    # In some v2 clients the hook receives an opaque envelope instead of text.
    # The task name carries the stage. The role and verdict come from events.
    if args.get("fork_turns") == "none" and opaque_message(message):
        name = args.get("task_name")
        return isinstance(name, str) and name.startswith(TASK_PREFIX[phase])
    return message.partition("\n")[0].strip() == phase


def retry_marker(text: str) -> str:
    """Only the assignment and its verdict share this line, never SubagentStart."""
    line = text.partition("\n")[2].partition("\n")[0].strip()
    return line if re.fullmatch(r"review-id: [0-9a-f]{16}", line) else ""


def assignment_marker(args: dict, prefix: str) -> str:
    message = args["message"]
    task = args.get("task_name")
    if not isinstance(task, str) or not task.startswith(prefix):
        return ""
    # When v2 hides the assignment, SubagentStop still has to echo its ID.
    marker = "review-id: " + task.removeprefix(prefix)
    return marker if opaque_message(message) or retry_marker(message) == marker else ""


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
