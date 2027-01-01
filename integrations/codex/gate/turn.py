"""Quality Gate facts attached to the current review session."""

from dataclasses import dataclass, field

MCP = "mcp__timmy__gate"


def review_line(line):
    """Unwrap a single Markdown list item or inline code span."""
    text = line.strip()
    if text.startswith(("- ", "* ", "+ ")):
        text = text[2:].lstrip()
    if text.startswith("`") and text.endswith("`"):
        return text[1:-1]
    return text


def review_answer(line):
    """Read an ID in plain text, inline code or a Markdown list item."""
    name, _, answer = line.partition(":")
    return review_line(name), answer.strip()


@dataclass
class Turn:
    """Only identifiers and pending operations persist with the votes."""

    run: str
    root: str
    prompt_hash: str = ""
    client: str = ""
    managed: bool = False
    blocked_action: str = ""
    # Each accepted parent turn change binds the old ID, blocked Stop and new ID.
    turn_changes: list[list[str]] = field(default_factory=list)
    mcp_call: dict = field(default_factory=dict)
    loss_reason: str = ""
    admission: list = field(default_factory=list)
    inspection: dict = field(default_factory=dict)
    tester_ticket: str = ""
    tester_call: str = ""
    tester_agent: str = ""
    tester_seen: list = field(default_factory=list)
    tester_parent: str = ""
    tester_expected: str = ""
    tester_observed: str = ""
    tester_turn: str = ""

    def matches_tester(self, agent):
        return {self.tester_observed, self.tester_expected, self.tester_agent} <= {"", agent}

    def confirm_tester_launch(self, parent, agent, *, observation_only=False):
        if self.tester_parent != parent or not self.matches_tester(agent):
            self.lose_events("Тестировщик не совпадает с запущенным агентом.")
        elif observation_only:
            self.tester_observed = agent
        else:
            self.tester_expected = agent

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
        return bool(self.missing())

    def missing(self):
        if self.mcp_call:
            return f"Нет PostToolUse вызова MCP {self.mcp_call['action']}. Не повторяй вызов."
        if self.tester_ticket:
            event = "SubagentStop" if self.tester_agent else "SubagentStart"
            return f"Нет {event} тестировщика."
        return ""

    def answers(self, role, message, findings=()):
        lines = message.splitlines()[1:]
        if lines and lines[0].startswith("review-id: "):
            lines = lines[1:]
        answers = set()
        for line in lines:
            name, reason = review_answer(line)
            if reason:
                answers.add(name)
        return answers.issuperset(self.inspection.get(role, [])) and answers.issuperset(findings)
