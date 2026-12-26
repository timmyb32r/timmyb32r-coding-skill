"""State of a single logical request. No files, subprocesses or client protocol."""

import hashlib
import json
from dataclasses import asdict, dataclass, field

from .assignment import Assignment
from .contracts import canonical
from .progress import FixEvidence
from .turn import Turn
from .workers import Workers

INITIAL, FINAL = "[review]", "[final-review]"
REVIEWER = "timmy_reviewer"
ARCHITECT = "timmy_architect"
ROLES = (REVIEWER, ARCHITECT)
REVIEW_SECONDS = 900
MAX_IDLE_REMINDERS = 2
UNVERIFIED = "Ревью не подтверждено. Автоповторы остановлены. Нужна ручная проверка."
DISPUTE_MESSAGE = (
    "Ревью не завершено. Сообщи пользователю предмет спора или помеху "
    "и что осталось непроверенным."
)


def digest(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Missing id")
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Observation:
    kind: str
    role: str
    agent: str
    turn: str
    verdict: str = ""
    ticket: str = ""
    shell: bool = False
    finding: tuple[str, ...] = ()
    checks: dict = field(default_factory=dict)


@dataclass(frozen=True)
class StopDecision:
    """A logical Stop result. Its transport confirmation is single-use."""

    reminder: str = ""
    approval: str = ""
    pause: int | None = None


@dataclass
class Operation:
    """One tool authorization, including any process it leaves behind."""

    owner: str
    run: str
    phase: str = "PENDING"
    process: str = ""

    def report(self, running, process, exited):
        if self.phase == "FINISHED":
            return
        self.process = self.process or process
        if self.process or running:
            self.phase = "RUNNING"
        elif self.phase == "PENDING" or exited:
            self.phase = "FINISHED"

    def finish_process(self, process):
        if self.phase == "RUNNING" and self.process == process:
            self.phase = "FINISHED"


@dataclass
class CloseRequest:
    owner: str
    agent: str
    call: str
    # None denotes a bare receipt. An authorized request has a snapshot, even when empty.
    turns: list[str] | None


@dataclass
class ReviewSession:
    requests: int = 0
    turn: str = ""
    prompt_cwd: str = ""
    gate: Turn | None = None
    skip: bool = True
    requested: bool = False
    closed: str = ""
    disputed: bool = False
    assignments: list[Assignment] = field(default_factory=list)
    retired_agents: list[str] = field(default_factory=list)
    waits: list[str] = field(default_factory=list)
    retry_offers: dict[str, str] = field(default_factory=dict)
    recoveries: list[str] = field(default_factory=list)
    operations: dict[str, Operation] = field(default_factory=dict)
    issued: list[str] = field(default_factory=list)
    workers: Workers = field(default_factory=Workers)
    seen: dict[str, str] = field(default_factory=dict)
    unassigned: list[str] = field(default_factory=list)
    deliveries: dict[str, str | dict[str, str]] = field(default_factory=dict)
    close_requests: dict[str, CloseRequest] = field(default_factory=dict)
    stops: dict[str, StopDecision] = field(default_factory=dict)
    # Live offers expire at successful Stop. A consumed token stays spent for the whole request.
    continuations: dict[str, bool] = field(default_factory=dict)
    consumed_reminders: dict[str, str] = field(default_factory=dict)
    milestones: list[str] = field(default_factory=list)
    idle_reminders: int = 0
    rejected_pairs: list[str] = field(default_factory=list)
    findings: dict[str, str] = field(default_factory=dict)
    stalled_rounds: int = 0
    fix: FixEvidence = field(default_factory=FixEvidence)
    # Pending client confirmations consume a specific observation exactly once.
    pending: dict[str, dict[str, dict]] = field(default_factory=dict)
    parent_confirmed: bool = False
    outcome: dict = field(default_factory=dict)

    @classmethod
    def load(cls, data):
        saved = json.loads(data)
        saved["stops"] = {key: StopDecision(**item) for key, item in saved["stops"].items()}
        saved["fix"] = FixEvidence(**saved["fix"])
        saved["workers"] = Workers.load(saved["workers"])
        saved["close_requests"] = {key: CloseRequest(**item) for key, item in saved["close_requests"].items()}
        saved["operations"] = {key: Operation(**item) for key, item in saved["operations"].items()}
        saved["assignments"] = [Assignment.load(v) for v in saved["assignments"]]
        if saved["gate"]:
            saved["gate"] = Turn(**saved["gate"])
        return cls(**saved)

    def dump(self):
        return canonical(asdict(self)).decode()

    def pair(self, phase):
        return {a.role: a for a in self.assignments if a.phase == phase and not a.retired}

    def votes(self, phase):
        return [a for a in self.pair(phase).values() if a.status == "PASS"]

    @property
    def phase(self):
        return FINAL if len(self.votes(INITIAL)) == 2 else INITIAL

    def unconfirmed_children(self):
        # A close does not acknowledge the client's stop. A child with no
        # start at all is reconciled by the parent at its own confirmation.
        for agent in self.pending:
            if not agent:
                continue
            if agent not in self.seen and agent not in self.retired_agents:
                worker = self.workers.agents.get(agent)
                entry = self._owner(agent)
                if (worker and worker.closed) or (entry and entry.cancelled):
                    continue
            yield agent

    @property
    def awaiting_client(self):
        return any(self.unconfirmed_children())

    @property
    def awaiting_read_only_peer(self):
        return self.skip and bool(self.findings) and not self.rejected_rounds

    @property
    def reviewing(self):
        return self.awaiting_client or self.awaiting_read_only_peer or any(a.running for a in self.assignments)

    @property
    def writing(self):
        return any(item.phase != "FINISHED" for item in self.operations.values())

    @property
    def busy(self):
        return self.reviewing or self.writing or bool(self.workers.missing)

    @property
    def ready(self):
        return (not self.closed and not self.disputed and not self.busy
                and self.phase == FINAL and len(self.votes(FINAL)) == 2
                and len({a.child for a in self.votes(INITIAL) + self.votes(FINAL)}) == 4
                and not (self.gate and (self.gate.loss_reason or self.gate.busy())))

    @property
    def final(self):
        return self.outcome if self.ready else {}

    def pause_obligations(self):
        """Only objections and the request's retry budget survive a clarification."""
        return dict(findings=self.findings.copy(), rejected_pairs=self.rejected_pairs.copy(),
                    stalled_rounds=self.stalled_rounds, idle_reminders=self.idle_reminders,
                    milestones=self.milestones.copy(), recoveries=self.recoveries.copy())

    def resume_obligations(self, saved):
        self.revoke()
        self.findings = saved["findings"]
        self.rejected_pairs = saved["rejected_pairs"]
        self.stalled_rounds = saved["stalled_rounds"]
        self.idle_reminders = saved["idle_reminders"]
        self.milestones = saved["milestones"]
        self.recoveries = saved["recoveries"]

    def reset(self):
        """Workers can resume in a new request. Keep their turns, never carry over votes."""
        retired = set(self.retired_agents) | self.seen.keys() | set(self.unassigned)
        pending = []
        for entry in self.assignments:
            retired.update(entry.candidates)
            if entry.running or any(entry.knows(agent) for agent in self.pending if agent):
                entry.scope = "previous_request"
                pending.append(entry)
            else:
                retired.update(entry.identities)
        if self.gate:
            retired.update(self.gate.tester_seen)
        offers = {role: "" for role in self.retry_offers}
        self.workers.reset()
        operations = {key: item for key, item in self.operations.items() if item.phase != "FINISHED"}
        issued = [item.call for item in self.workers.launches if item.call]
        confirmations = {
            agent: stops for agent, stops in self.pending.items()
            if agent and (agent in self.workers.agents or any(a.knows(agent) for a in pending))
        }
        self.__init__(requests=self.requests, deliveries=self.deliveries, close_requests=self.close_requests,
                      retired_agents=sorted(retired), assignments=pending, retry_offers=offers,
                      operations=operations, issued=issued, workers=self.workers, pending=confirmations)

    def refusal(self, now):
        if self.closed:
            return self.closed
        if self.skip and self.rejected_rounds:
            return f"{UNVERIFIED} Ревью завершилось с замечаниями."
        return self.expire(now)

    def expire(self, now):
        for a in self.assignments:
            if a.expired(now):
                return f"{UNVERIFIED} Срок ожидания {a.role} истёк. Нет {a.missing}."
        return ""

    def fail(self, reason):
        self.parent_confirmed = False
        self.closed = self.closed or f"{UNVERIFIED} {reason}"
        self.outcome.clear()

    def wait(self, call):
        pair = self.pair(self.phase)
        if len(pair) == 2 and all(a.status == "RECOVERING" and not any(
                c.started for c in a.candidates.values()) for a in pair.values()):
            if call not in self.waits:
                self.waits.append(call)
            if len(self.waits) >= 2:
                self.fail("Нет SubagentStart после повторного запуска.")

    def progress(self, milestone):
        if milestone in self.milestones:
            return False
        self.milestones.append(milestone)
        self.idle_reminders = 0
        # A late prompt can still resume this request, but cannot spend a previous budget.
        self.continuations = dict.fromkeys(self.continuations, False)
        return True

    def correction(self, proof):
        """Credit an ordinary red/green version or a jointly answered finding once."""
        if self.progress("verified/" + proof):
            self.stalled_rounds = 0

    def used(self, call):
        return call and (call in self.operations or call in self.issued or any(a.call == call for a in self.assignments))

    def start_operation(self, call, owner):
        if call:
            self.operations[call] = Operation(owner, self.gate.run if self.gate else "")

    def command_result(self, call, owner, *, running, process, polled, exited):
        """Only the calling turn may hand off a command to a live process."""
        operation = self.operations.get(call)
        # A poll may report only 'running'. Its input still names the live process.
        if running and not process:
            process = polled
        if operation:
            if operation.owner != owner or operation.phase == "FINISHED":
                return
            operation.report(running, process, exited)
        elif process:
            self.operations[process] = Operation(owner, "", "RUNNING", process)
        elif running:
            self.fail("Не удалось установить владельца работающей команды.")
        if polled and exited:
            for item in self.operations.values():
                item.finish_process(polled)

    def launch_worker(self, role, owner, call, turn):
        if call:
            self.issued.append(call)
        self.workers.reserve(role, owner, call, turn, self.gate)
        self.revoke()

    def worker_event(self, role, agent, turn, start):
        if start:
            self.revoke()
            self.seen[agent] = role
        return self.workers.observe(role, agent, turn, start)

    @property
    def rejected_rounds(self):
        return len(self.rejected_pairs)

    def record_objection(self, entry, event):
        if not self.gate:
            entry.checks.update(event.checks)
        elif self.gate.client:
            for finding in event.finding:
                self.findings.setdefault(finding, entry.pair_id)

    def review_questions(self):
        # The other participant can finish its original brief until the pair closes.
        return [name for name, pair in self.findings.items() if pair in self.rejected_pairs]

    def _reject(self, entry):
        if entry.pair_id not in self.rejected_pairs:
            self.rejected_pairs.append(entry.pair_id)
            self.stalled_rounds += 1
            self.fix = FixEvidence()
        if entry.pair_id == self.rejected_pairs[-1]:
            self.fix.record(entry.checks)
        entry.checks.clear()

    def retire(self, phase=None, *, objection=None):
        """A late objection always revokes newer votes, even if its pair already counted."""
        closing = [a for a in self.assignments if not a.retired or a is objection]
        if phase and not any(a.phase == phase and a.objected for a in closing):
            closing = [a for a in closing if a.phase == phase]
        self.outcome.clear()
        self.parent_confirmed = False
        for entry in closing:
            if entry.objected:
                self._reject(entry)
            entry.retire()

    def revoke(self):
        self.retire()
        if self.gate:
            self.gate.invalidate()

    def _owner(self, agent):
        return next((a for a in reversed(self.assignments) if a.knows(agent)), None)

    def assignment(self, role, agent):
        owner = self._owner(agent)
        return owner if owner and owner.role == role else None

    def participant(self, agent, *, call="", role=""):
        """Resolve the launch even if the request that admitted it has ended."""
        if call:
            return self.workers.by_call(call) or next((a for a in self.assignments if a.call == call), None)
        # An established identity takes precedence over the incoming role,
        # before any pending Stop can be replaced by an unrelated delivery.
        if reviewer := self._owner(agent):
            return reviewer
        if role and role not in ROLES:
            return self.workers.candidate(role, agent)
        return self.workers.assignment(agent) or (self._candidate(role, agent) if role else None)

    def take_stop(self, agent, turn):
        stops = self.pending.get(agent, {})
        stop = stops.pop(turn, None)
        if not stops:
            self.pending.pop(agent, None)
        return stop

    def closed_before_start(self, call, agent):
        """A missing turn is safe only when this launch was cancelled without any turn evidence."""
        if agent in self.pending or agent in self.seen:
            return False
        if entry := self._owner(agent):
            return bool(entry.call == call and entry.client and entry.closed_agent == agent and entry.cancelled
                        and not entry.candidates and not entry.closed_turns)
        return self.workers.closed_before_start(call, agent)

    def _replacement(self, role):
        # Revoking votes does not turn a failed launch into a new allowance.
        for entry in reversed(self.assignments):
            if entry.phase == self.phase and entry.role == role and entry.scope != "previous_request":
                return entry if entry.status in ("OPEN", "CANCELLED") else None
        return None

    @property
    def retry_limit(self):
        if self.stalled_rounds > MAX_IDLE_REMINDERS:
            return "Повторные замечания без исправления. Заверши с DISPUTED."
        return ""

    def can_launch(self, role):
        if self.disputed:
            return DISPUTE_MESSAGE
        if missing := self.workers.missing:
            return f"Дождись завершения исполнителя. Нет {missing}."
        if any(agent in self.workers.agents for agent in self.unconfirmed_children()):
            return "Дождись подтверждения SubagentStop исполнителя от клиента."
        if self.writing:
            return "Дождись завершения ранее разрешённой команды (PostToolUse)."
        if self.retry_limit:
            return self.retry_limit
        if any(a.role == role and a.running for a in self.assignments):
            return "Эта роль уже участвует в раунде. Дождись завершения или подтверди отмену."
        current = self.pair(self.phase).get(role)
        if current and current.status not in {"OPEN", "CANCELLED"}:
            return "Эта роль уже участвует в раунде. Дождись обоих ответов."
        if self.phase + role in self.recoveries and self._replacement(role):
            return "Повтор уже использован."
        return ""

    def launch(self, role, call, ticket, now, *, fingerprint=""):
        self.waits.clear()
        self.requested = True
        phase = self.phase
        # A replacement shares its pair. A clarification starts a new run with the old budget.
        pair = self.pair(phase)
        run = self.gate.run if self.gate else self.turn
        pair_id = next((a.pair_id for a in pair.values()), f"{run}/{len(self.assignments)}")
        if old := self._replacement(role):
            old.retire()
            self.recoveries.append(phase + role)
        if fingerprint:
            # An anonymous response cannot distinguish identical inputs, even after a reset.
            self.deliveries[fingerprint] = "ambiguous" if fingerprint in self.deliveries else "launch"
        entry = Assignment(role, phase, self.turn, now + REVIEW_SECONDS, pair_id, call=call,
                           fingerprint=fingerprint, ticket=ticket)
        if self.gate and self.gate.client:
            entry.client = self.gate.client
            entry.root = self.gate.root
        self.assignments.append(entry)
        self.outcome.clear()

    def response(self, call, parent, role, agent, *, failed=False, origin="", observation_only=False, fingerprint=""):
        if call:
            entry = next((a for a in self.assignments if a.call == call), None)
        elif fingerprint and (agent or failed):
            entry = next((a for a in self.assignments if a.fingerprint == fingerprint), None)
            if entry and self.deliveries[fingerprint] == "ambiguous":
                self.fail("Неоднозначный ответ запуска без ID. Указывай разные task_name.")
                return
        else:
            return
        if not entry or entry.parent != parent or (role and entry.role != role):
            return
        if self.closed:
            entry.retire()
        if failed:
            if entry.failed:
                return
            if entry.expected or entry.observed or entry.child or any(c.started for c in entry.candidates.values()):
                self.fail("Противоречивый результат запуска.")
            else:
                entry.failed = True
                self.cancel(entry)
        elif agent:
            owner = self._owner(agent)
            reused = not owner and self._known_agent(agent)
            if reused or owner and owner is not entry:
                self.fail("Агент уже получил другое назначение.")
                return False
            was_cancelled = entry.cancelled
            if not entry.confirm(agent, origin, observation_only=observation_only and bool(entry.client)):
                self.fail("Агент запуска не совпадает с ревьюером.")
                return
            if entry.cancelled and not was_cancelled:
                self.cancel(entry)
        return True

    def close_targets(self, agent):
        """A close can precede both the start and the launch receipt, never the request to launch."""
        known = self.participant(agent)
        if known and (isinstance(known, Assignment) or known.agent or known.expected):
            return [known]
        workers = self.workers.unbound_launches(agent)
        if agent in self.workers.agents:
            return workers
        if self._known_agent(agent):
            return []
        reviewers = [a for a in self.assignments if a.running and a.matches(agent)]
        return reviewers + workers

    def request_close(self, request, owner, agent, call, *, standalone):
        """Only a genuinely new request can take a snapshot of the active turns."""
        for pending in self.close_requests.values():
            if pending.owner == owner and pending.agent == agent:
                if standalone or not (call and pending.call):
                    return False
        turns = set(self.pending.get(agent, {}))
        for launch in self.close_targets(agent):
            if isinstance(launch, Assignment):
                if not launch.matches(agent) or not launch.can_cancel:
                    continue
                actor = launch.candidates.get(agent)
            else:
                actor = self.workers.agents.get(agent)
                if launch.phase(actor) in ("FINISHED", "CLOSED"):
                    continue
            if actor:
                turns.update(actor.turns)
            launch.closing[request] = agent
        snapshot = None if standalone and not turns else sorted(turns)
        self.close_requests[request] = CloseRequest(owner, agent, call, snapshot)
        return True

    def closing_launches(self, request):
        return [launch for launch in (*self.assignments, *self.workers.launches) if request in launch.closing]

    def confirm_close(self, request, agent):
        """Consume every reply. Only a verified receipt can release the frozen turns."""
        targets = self.closing_launches(request)
        pending = self.close_requests.pop(request)
        for launch in targets:
            del launch.closing[request]
            if pending.agent == agent:
                if pending.turns is None:
                    launch.closures.setdefault(agent, None)
                else:
                    launch.closures[agent] = sorted(set(launch.closures.get(agent) or ()).union(pending.turns))

    def settle(self):
        """Derive progress once per event, only after matching all cancellation evidence."""
        for entry in self.assignments:
            was_cancelled = entry.cancelled
            if entry.resolve_close():
                self.cancel(entry, repeated=was_cancelled)
        self.workers.resolve_closures()
        if not self.closed and not self.disputed:
            self._advance(INITIAL)
            self._advance(FINAL)

    def cancel(self, entry, *, repeated=False):
        entry.closures.clear()
        if repeated:
            return
        self.retry_offers[entry.role] = ""
        if entry.scope == "previous_request":
            return
        # A failed launch leaves the shell reader unaccounted for. A verified
        # cancellation already matched the reader, even if its start is late.
        if entry.failed and entry.shell:
            self.retire(entry.phase)
        if entry.phase + entry.role in self.recoveries:
            self.fail(f"Повтор для {entry.role} уже использован.")

    def _known_agent(self, agent):
        return (agent in self.seen or agent in self.retired_agents or agent in self.unassigned
                or agent in self.workers.agents)

    def _candidate(self, role, agent, *, lifecycle=False):
        if self._known_agent(agent):
            return None
        running = [a for a in self.assignments if a.role == role and a.running and not a.cancelled]
        if running:
            return next((a for a in running if not a.child), running[0])
        current = next((a for a in reversed(self.assignments) if a.role == role and not a.retired), None)
        if not current or current.call or current.cancelled:
            return None
        # A verdict can precede its start, even across a phase change. A mere read
        # between phases cannot claim either the completed pair or the next launch.
        if current.ticket or (current.status == "PASS" and (lifecycle or current.phase == self.phase)):
            return current

    def apply(self, event):
        """Merge an observation with its launch before deriving votes or activity."""
        role, agent = event.role, event.agent
        entry = self._owner(agent)
        if entry and entry.role != role:
            return
        if role not in ROLES:
            worker = self.workers.record_identity(agent, role)
            if worker.observe_tool(role, event.turn):
                self.revoke()
            return
        if not entry:
            entry = self._candidate(role, agent, lifecycle=event.kind in {"start", "finish"})
        if not entry:
            # First evidence rules out future launches. Only a start can revoke a ready pair.
            if agent in self.seen or agent in self.retired_agents or agent in self.workers.agents:
                return
            if event.kind == "start":
                self.seen[agent] = ""
                if self.outcome or self.ready:
                    self.revoke()
            elif agent not in self.unassigned:
                self.unassigned.append(agent)
            if event.shell:
                self.revoke()
            return
        if self.closed:
            entry.retire()
        if event.kind == "finish":
            self._finish(entry, event)
        else:
            self._observe(entry, event)

    def _observe(self, entry, event):
        agent = event.agent
        actor = entry.record_activity(agent)
        if event.kind == "tool" and not event.turn:
            return
        start = event.kind == "start"
        if event.shell:
            if entry.shell and entry.shell != agent or entry.child and entry.child != agent:
                self.fail("Чтение выполнял другой агент.")
                return
            entry.shell = agent
        if start:
            # A marked retry must distinguish obsolete candidates by their verdict first.
            self.seen[agent] = entry.role
            if not entry.ticket and not entry.bind(agent):
                self.fail("Несколько агентов претендуют на один запуск.")
                return
        if actor.observe(event.turn, event.kind, entry.origin):
            if event.kind != "resume":
                self.take_stop(agent, event.turn)
            self._reopen(entry)
        # A buffered PASS can restore this vote, never the dependent pair.
        if early := actor.take_buffered(event.turn):
            self._finish(entry, Observation(**early))

    def _reopen(self, entry):
        self.outcome.clear()
        self.parent_confirmed = False
        if not entry.retired and entry.phase == INITIAL and entry.status != "PASS":
            self.retire(FINAL)

    def _finish(self, entry, event):
        if not event.turn:
            return
        actor = entry.record_activity(event.agent)
        eligible = (not entry.ticket or event.ticket == entry.ticket
                    or entry.child == event.agent and event.verdict != "PASS")
        if not eligible and event.ticket and entry.child != event.agent and any(
            a.retired and a.role == entry.role and a.ticket == event.ticket for a in self.assignments
        ):
            actor.other_ticket = True
        turn = actor.receive_stop(event, entry.origin, eligible=eligible)
        if not turn:
            if entry.child == event.agent and not actor.verdict or entry.competing:
                self._reopen(entry)
            return
        if entry.ticket and entry.child != event.agent:
            if actor.other_ticket or not entry.bind(event.agent):
                self.fail("Метка не соответствует исполнителю.")
                return
        if entry.child != event.agent or not turn.finish(event.verdict):
            return
        if self.closed or entry.scope == "previous_request":
            # A late finish releases the role but has no say over another user's request.
            return
        if event.verdict == "CHANGES":
            self.record_objection(entry, event)
        if event.verdict == "DISPUTED":
            self.disputed = True
            self.outcome.clear()
        elif event.verdict == "CHANGES" and (entry.retired or actor.current != event.turn
                                             or entry.cancelled or entry.phase != self.phase):
            self.retire(objection=entry)
        elif event.verdict != "PASS" and actor.current == event.turn and not entry.retired:
            self._reopen(entry)

    def _advance(self, phase):
        pair = self.pair(phase)
        for entry in pair.values():
            if entry.status == "PASS":
                self.progress(phase + entry.role)
        if len(pair) != len(ROLES):
            return
        statuses = {a.status for a in pair.values()}
        if "CHANGES" in statuses and statuses <= {"PASS", "CHANGES", "CANCELLED"}:
            self.retire()
        elif phase == INITIAL and statuses == {"PASS"}:
            # Strict PASS requires an answer to every question in this pair's brief.
            for finding in self.review_questions():
                self.correction(finding)

    def status(self, now):
        phase = self.phase
        pair = self.pair(phase)
        roles = {role: pair[role].status if role in pair else "OPEN" for role in ROLES}
        closed = self.refusal(now)
        reason = closed or self.missing()
        completion = "BLOCKED" if closed else "WAITING"
        if self.gate and self.gate.loss_reason:
            completion, reason = "BLOCKED", self.gate.loss_reason
        if self.disputed:
            completion, reason = "DISPUTED", DISPUTE_MESSAGE
        elif self.retry_limit and not closed:
            completion, reason = "BLOCKED", self.retry_limit
        elif self.ready and not closed:
            completion = self.final.get("status", "READY")
            if completion == "PENDING":
                reason = "Нет подтверждения Stop родителя от клиента."
        return dict(scope="gate" if self.gate else "review", run=self.gate.run if self.gate else None,
                    completion=completion, parent_confirmed=self.parent_confirmed,
                    read_only_review=self.final.get("reviewer_turns") if self.skip and completion == "PASS" else None,
                    stage="question" if self.skip and not self.requested else phase,
                    initial=len(self.votes(INITIAL)), final=len(self.votes(FINAL)), roles=roles,
                    findings=self.review_questions(), busy=self.busy or bool(self.gate and self.gate.busy()),
                    reason=reason, closed=bool(closed or self.disputed), reminders=self.idle_reminders)

    def missing(self):
        if self.awaiting_client:
            return "Нет подтверждения SubagentStop от клиента."
        if self.awaiting_read_only_peer:
            return "Дождись второй роли в ревью без правок."
        if self.gate and (missing := self.gate.missing()):
            return missing
        if missing := self.workers.missing:
            return f"Нет {missing}."
        if self.writing:
            return "Нет PostToolUse ранее разрешённой команды."
        return ". ".join(f"{a.role} — нет {a.missing}" for a in self.assignments
                         if a.missing and (not a.retired or a.running))

    @property
    def question(self):
        return self.skip and not self.requested and not self.busy

    def replay_stop(self, key):
        previous = self.stops.get(key)
        if previous:
            if previous.reminder and digest(previous.reminder) in self.consumed_reminders:
                return None
            if previous.reminder or previous.pause is not None:
                return previous
            if previous.approval:
                if previous.approval == self.final.get("stop"):
                    return previous
            elif self.question:
                return previous
        return None

    def stop(self, evidence, problem, marker):
        if self.ready and not problem:
            votes = self.votes(INITIAL) + self.votes(FINAL)
            self.outcome = dict(evidence, reviewers=[a.child for a in votes],
                                reviewer_turns=[[a.child, a.participant.current] for a in votes],
                                stop=marker, status="PENDING" if self.gate and self.gate.client else "PASS")
            return ""
        self.outcome.clear()
        return self.missing() or problem

    def offer_reminder(self, text, problem, *, stale):
        # A delivery from a different request only costs a reminder if the client follows it.
        if not self._reserve_reminder(problem, defer=stale):
            return StopDecision()
        self.continuations[digest(text)] = not stale
        return StopDecision(reminder=text)

    def record_stop(self, key, decision):
        if key:
            self.stops[key] = decision
        if self.disputed or self.closed:
            self.parent_confirmed = False
            self.outcome.clear()
        elif decision.reminder:
            # Replaying an unspent offer after success can restore it, never its old credit.
            self.continuations.setdefault(digest(decision.reminder), False)
        else:
            self.continuations.clear()

    def resume_prompt(self, cwd, turn, reminder):
        """Return False only for a new request. An exhausted continuation keeps the refusal."""
        if self.prompt_cwd != cwd or reminder not in self.continuations:
            return False
        if self.disputed or self.closed:
            return True
        if reminder in self.consumed_reminders:
            return self.consumed_reminders[reminder] == turn
        if not self.continuations[reminder] and not self._reserve_reminder():
            return True
        self.consumed_reminders[reminder] = turn
        previous = self.turn
        self.turn = turn
        if self.gate and self.gate.client:
            stop = self.take_stop("", previous)
            if not stop or stop["reminder"] != reminder:
                self.fail("Для продолжения нужно последнее напоминание Stop.")
            else:
                self.gate.turn_changes.append([previous, stop["marker"], turn])
        return True

    def _reserve_reminder(self, problem="", *, defer=False):
        if self.retry_limit:
            self.fail(self.retry_limit)
        elif self.idle_reminders >= MAX_IDLE_REMINDERS:
            self.fail(problem or self.missing() or "Не получены все вердикты ревью.")
        elif not defer:
            self.idle_reminders += 1
        return not self.closed
