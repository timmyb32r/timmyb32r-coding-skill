"""An assignment owns a launch and the evidence of its participants' turns."""

from dataclasses import asdict, dataclass, field
from typing import Literal


@dataclass
class ReviewTurn:
    """A verdict counts only after this exact turn was observed starting."""

    state: Literal["pending", "observed", "running", "finished", "reopened"] = "pending"
    verdict: str = ""
    early: dict | None = None
    fixed: list[str] = field(default_factory=list)

    @property
    def started(self):
        return self.state in ("running", "finished", "reopened")

    def observe(self, kind):
        if kind == "resume" or not self.started:
            self.state = "running" if kind in ("start", "resume") else "observed"

    @property
    def pending_objection(self):
        return bool(self.early and self.early["verdict"] in ("CHANGES", "DISPUTED"))

    def remember(self, event):
        if not self.pending_objection or event.verdict == "DISPUTED":
            self.early = asdict(event)

    def finish(self, verdict):
        """Close a confirmed execution even when an earlier objection still wins."""
        fresh = self.state == "running"
        if fresh:
            self.state = "finished"
        if self.verdict == "DISPUTED":
            return False
        if self.verdict == "CHANGES" and verdict != "DISPUTED":
            # Only a confirmed resume can supply another finding under the same turn ID.
            return fresh and verdict == "CHANGES"
        self.verdict = verdict
        return True


@dataclass
class Activity:
    """A turn's verdict survives a change of the active turn, including objections."""

    current: str = ""
    turns: dict[str, ReviewTurn] = field(default_factory=dict)
    other_ticket: bool = False

    @classmethod
    def load(cls, data):
        turns = {key: ReviewTurn(**item) for key, item in data["turns"].items()}
        return cls(**dict(data, turns=turns))

    @property
    def started(self):
        return any(turn.started for turn in self.turns.values())

    @property
    def objected(self):
        return any(turn.verdict == "CHANGES" for turn in self.turns.values())

    @property
    def awaiting_start(self):
        # A stop alone can suspend a vote, but cannot establish turn order.
        # A proven earlier turn can still carry an objection.
        for key, turn in self.turns.items():
            if self.current and turn.state == "pending":
                return True
            if turn.early and (not self.current or key == self.current or turn.pending_objection):
                return True
        return False

    @property
    def verdict(self):
        if not self.current:
            return ""
        active = self.turns[self.current]
        if active.state != "finished":
            return ""
        if self.objected:
            return "CHANGES"
        return "" if self.awaiting_start else active.verdict

    def observe(self, turn, kind, origin):
        """Return whether this delivery affects the current turn."""
        # A progress message reveals a new turn without reopening a known one.
        if kind == "tool" and turn in self.turns:
            return False
        fact = self.turns.setdefault(turn, ReviewTurn())
        if kind == "resume":
            # Only the client can attest the order of more than two turns.
            self.current = turn
        elif fact.state == "pending":
            self.current = ""
        fact.observe(kind)
        self.resolve(origin)
        if self.current and turn != self.current:
            return False
        if fact.state == "finished":
            fact.state = "reopened"
        return True

    def resolve(self, origin):
        if origin and origin in self.turns:
            self.turns[origin].observe("receipt")
        known = {key for key, turn in self.turns.items() if turn.state != "pending"}
        if not self.started or "" in known:
            self.current = ""
        elif len(known) == 1:
            self.current, = known
        elif origin and len(known) == 2 and origin in known:
            self.current, = known - {origin}

    def receive_stop(self, event, origin, *, eligible):
        """Return the started turn that can accept this verdict, buffering early verdicts."""
        turn = self.turns.setdefault(event.turn, ReviewTurn())
        if turn.started:
            return turn if eligible else None
        self.resolve(origin)
        if eligible:
            turn.remember(event)

    def take_buffered(self, turn):
        fact = self.turns[turn]
        if fact.started:
            event, fact.early = fact.early, None
            return event


@dataclass
class Assignment:
    role: str
    phase: str
    parent: str
    deadline: float
    pair_id: str
    checks: dict = field(default_factory=dict)
    call: str = ""
    fingerprint: str = ""
    ticket: str = ""
    name_only: bool = False
    expected: str = ""
    observed: str = ""
    origin: str = ""
    child: str = ""
    shell: str = ""
    failed: bool = False
    closed_agent: str = ""
    assumed_origin: str = ""
    closed_turns: list[str] = field(default_factory=list)
    closing: dict[str, str] = field(default_factory=dict)
    closures: dict[str, list[str] | None] = field(default_factory=dict)
    scope: Literal["current", "superseded", "previous_request"] = "current"
    counts_toward_task: bool = True
    candidates: dict[str, Activity] = field(default_factory=dict)
    client: str = ""
    root: str = ""
    checked_key: str = ""

    @classmethod
    def load(cls, data):
        candidates = {key: Activity.load(item) for key, item in data["candidates"].items()}
        return cls(**dict(data, candidates=candidates))

    @property
    def retired(self):
        return self.scope != "current"

    def retire(self):
        if not self.retired:
            self.scope = "superseded"

    @property
    def participant(self):
        return self.candidates.get(self.child)

    @property
    def known_reader(self):
        # A marked retry may have a confirmed launch and start before the
        # verdict binds the participant. Only the verdict can count as a vote.
        agent = self.expected
        if not agent and not self.call:
            agent = self.child
        actor = self.candidates.get(agent)
        return bool(actor and actor.started and (not self.child or self.child == agent))

    @property
    def objected(self):
        return bool(self.participant and self.participant.objected)

    @property
    def confirmed(self):
        return not self.call or bool(self.expected and self.child == self.expected)

    @property
    def cancelled(self):
        # A confirmed launch can be closed even before SubagentStart.
        return self.failed or bool(self.closed_agent and (not self.call or self.expected == self.closed_agent))

    @property
    def competing(self):
        return self.ticket and any((c.started or c.awaiting_start) and not c.other_ticket
                                   for key, c in self.candidates.items() if key != self.child)

    @property
    def awaiting_close(self):
        return any(self.matches(agent) for agent in self.closing.values())

    @property
    def status(self):
        actor = self.participant
        if self.cancelled:
            closed = self.candidates.get(self.closed_agent)
            origin = self.origin or self.assumed_origin
            if closed and any((not origin or key != origin) and key not in self.closed_turns
                              and turn.state != "finished" for key, turn in closed.turns.items()):
                return "CHECKING"
            # Closing the resumed turn leaves an earlier objection in force.
            return "CHANGES" if self.objected else "CANCELLED"
        if self.awaiting_close:
            return "CHECKING"
        if not actor or not actor.started:
            return "RECOVERING" if self.ticket else "ARMED"
        if self.competing or not self.confirmed:
            return "CHECKING"
        return actor.verdict or "CHECKING"

    @property
    def running(self):
        return self.status in ("ARMED", "CHECKING", "RECOVERING")

    def expired(self, now):
        if now < self.deadline or self.scope == "previous_request":
            return False
        # An invalid reply can be corrected until this assignment is replaced.
        return self.running or (not self.retired and self.status == "OPEN")

    @property
    def missing(self):
        status = self.status
        if status == "CANCELLED":
            return "подтверждения повторного запуска с меткой"
        if status == "OPEN":
            return "корректного вердикта"
        if not self.running:
            return ""
        if self.closed_agent:
            return "SubagentStop" if self.cancelled else "подтверждения запуска ревьюера"
        if self.awaiting_close:
            return "PostToolUse закрытия ревьюера"
        if self.competing:
            return "однозначной метки повторного запуска"
        if self.participant and not self.participant.current:
            return "подтверждения порядка ходов SubagentStart"
        if self.participant and self.participant.awaiting_start:
            return "SubagentStart"
        if self.participant and self.participant.verdict and not self.confirmed:
            return "PostToolUse запуска"
        if self.participant and not self.participant.turns[self.participant.current].started:
            return "SubagentStart"
        if not any(actor.started for actor in self.candidates.values()):
            return "SubagentStart"
        return "SubagentStop с меткой" if self.ticket else "SubagentStop"

    @property
    def identities(self):
        """A launch or close can identify the reviewer before any candidate starts."""
        return {self.expected, self.observed, self.child, self.shell, self.closed_agent} - {""}

    def knows(self, agent):
        return agent in self.candidates or agent in self.identities

    def record_activity(self, agent):
        return self.candidates.setdefault(agent, Activity())

    @property
    def can_cancel(self):
        return self.running and not (self.participant and self.participant.verdict)

    def resolve_close(self):
        """Apply a confirmed cancellation only to its own outstanding turns."""
        if not self.closures:
            return False
        # Eligibility was fixed at authorization. A later turn's verdict
        # cannot rescind a close, just as a later start cannot extend it.
        agent = self.child or self.expected or self.observed
        if not agent:
            # A read alone does not identify a marked launch.
            started = [key for key, actor in self.candidates.items() if actor.started and not actor.other_ticket]
            if len(started) != 1:
                return False
            agent, = started
        if agent not in self.closures or not self.matches(agent):
            return False
        turns = self.closures[agent]
        self.closures.clear()
        if turns is None and not self.call and not self.expected and not self.closed_agent:
            # A launch receipt can still replace this inference. It must never
            # change the snapshot of turns known at the time of the request.
            actor = self.candidates.get(agent)
            if actor and actor.started and len(actor.turns) == 1:
                self.assumed_origin, = actor.turns
        self.closed_agent = agent
        self.closed_turns = sorted(set(self.closed_turns).union(turns or ()))
        return self.cancelled

    def matches(self, agent):
        return self.identities <= {agent}

    def bind(self, agent):
        if not self.matches(agent):
            return False
        self.child = agent
        self.participant.resolve(self.origin)
        return True

    def confirm(self, agent, origin, *, observation_only):
        if self.failed or not self.matches(agent) or self.origin and origin and self.origin != origin:
            return False
        if observation_only:
            self.observed = agent
        else:
            self.expected = agent
            self.origin = self.origin or origin
            if self.participant:
                self.participant.resolve(self.origin)
        return True
