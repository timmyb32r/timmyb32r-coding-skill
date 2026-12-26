"""Worker launches, client confirmations and observed turns can arrive in any order."""

from dataclasses import dataclass, field


@dataclass
class Launch:
    role: str
    owner: str
    call: str
    agent: str = ""
    receipt: str = "PENDING"
    parent: str = ""
    run: str = ""
    client: str = ""
    root: str = ""
    expected: str = ""
    origin: str = ""
    closing: dict[str, str] = field(default_factory=dict)
    closures: dict[str, list[str] | None] = field(default_factory=dict)

    @property
    def rejected(self):
        return self.receipt in ("CONFLICT", "FAILED")

    def phase(self, worker):
        if self.rejected:
            return self.receipt
        if self.call and (self.receipt == "PENDING" or not self.run and not self.agent):
            return "PENDING"
        if self.client and (not self.expected or self.agent and self.expected != self.agent):
            return "UNCONFIRMED"
        if worker and worker.closed and not worker.running:
            return "CLOSED"
        if not worker or not worker.started:
            return "ARMED"
        return "RUNNING" if worker.running else "FINISHED"


@dataclass
class Worker:
    role: str
    launch_limit: int
    turns: dict[str, str] = field(default_factory=dict)
    closed: bool = False

    @property
    def started(self):
        return any(state in ("active", "finished") for state in self.turns.values())

    @property
    def awaiting_start(self):
        # Until the first start, an outstanding launch blocks review on its own.
        # A stray tool receipt alone does not establish a worker.
        return (self.started or self.closed) and any(
            state in ("observed", "observed_stop") for state in self.turns.values()
        )

    @property
    def running(self):
        return "active" in self.turns.values() or self.awaiting_start

    def observe_tool(self, role, turn):
        """A tool can reveal a resume, but cannot authorize writes before the start."""
        if self.role != role or not turn:
            return False
        state = self.turns.get(turn)
        if state not in (None, "early"):
            return False
        self.turns[turn] = "observed_stop" if state == "early" else "observed"
        return self.awaiting_start

    def close(self, turns, launch):
        self.closed = True
        closed = set(turns)
        if launch.origin:
            closed.add(launch.origin)
        elif launch.client and not turns and len(self.turns) == 1:
            # The managed client rejects worker resumes. Its single turn
            # may arrive between the close and the launch confirmation.
            closed.update(self.turns)
        self.turns.update(dict.fromkeys(closed, "finished"))

    def observe(self, turn, start, launch):
        state = self.turns.get(turn)
        if start:
            ended = state in ("early", "observed_stop", "finished") or (
                self.closed and not self.turns and launch and launch.client)
            self.turns[turn] = "finished" if ended else "active"
        elif state in ("observed", "observed_stop"):
            self.turns[turn] = "observed_stop"
        elif turn:
            self.turns[turn] = "finished" if state in ("active", "finished") else "early"


@dataclass
class Workers:
    launches: list[Launch] = field(default_factory=list)
    agents: dict[str, Worker] = field(default_factory=dict)

    @classmethod
    def load(cls, data):
        return cls([Launch(**item) for item in data["launches"]],
                   {agent: Worker(**item) for agent, item in data["agents"].items()})

    def _bindings(self):
        """Keep exact evidence. Recompute anonymous matches instead of persisting a guess.

        A worker can cover reservations of its role made before we saw it. The
        newest reservation has the fewest eligible starts, so cover it first.
        """
        bound = {item.agent or item.expected for item in self.launches}
        free = {name: worker for name, worker in self.agents.items() if name not in bound and worker.started}
        for index in reversed(range(len(self.launches))):
            item = self.launches[index]
            agent = item.agent or item.expected
            if not (agent or item.call or item.run or item.rejected):
                agent = next((name for name, w in free.items() if w.role == item.role and w.launch_limit > index), "")
                free.pop(agent, None)
            yield index, item, agent

    @property
    def missing(self):
        for _, launch, agent in self._bindings():
            phase = launch.phase(self.agents.get(agent))
            if phase == "CONFLICT":
                return "однозначной привязки запуска исполнителя"
            if phase == "PENDING":
                return "PostToolUse запуска исполнителя"
            if phase == "ARMED":
                return "SubagentStart исполнителя"
            if phase == "UNCONFIRMED":
                return "подтверждения запуска исполнителя"
        if any(worker.awaiting_start for worker in self.agents.values()):
            return "SubagentStart исполнителя"
        if any(worker.running for worker in self.agents.values()):
            return "SubagentStop исполнителя"
        return ""

    def reserve(self, role, owner, call, parent, gate):
        self.launches.append(Launch(role, owner, call, parent=parent, run=gate.run if gate else "",
                                    client=gate.client if gate else "", root=gate.root if gate and gate.client else ""))

    def reset(self):
        # A call id is local to the parent request. A worker can outlive it.
        for _, launch, agent in self._bindings():
            if launch.phase(self.agents.get(agent)) in ("FAILED", "CLOSED", "FINISHED"):
                launch.call = ""

    def by_call(self, call):
        return next((item for item in self.launches if call and item.call == call), None)

    def closed_before_start(self, call, agent):
        launch = self.by_call(call)
        worker = self.agents.get(agent)
        return bool(launch and launch.client and launch.expected == agent and worker and not worker.turns
                    and launch.phase(worker) == "CLOSED")

    def assignment(self, agent):
        return next((item for _, item, name in self._bindings() if agent == name), None)

    def record_identity(self, agent, role):
        """Freeze eligible launches on first evidence, even a tool call or a stop before start."""
        return self.agents.setdefault(agent, Worker(role, len(self.launches)))

    def _launch_limit(self, agent):
        worker = self.agents.get(agent)
        return worker.launch_limit if worker else len(self.launches)

    def unbound_launches(self, agent):
        """A tentative anonymous match can move when launch receipts arrive."""
        worker = self.agents.get(agent)
        return [item for item in self.launches[:self._launch_limit(agent)]
                if not (item.rejected or item.agent or item.expected) and (not worker or item.role == worker.role)]

    def candidate(self, role, agent):
        # A pending ordinary launch keeps its protocol across an interrupt.
        # Only serialized project starts can establish a binding in observe().
        limit = self._launch_limit(agent)
        available = None
        for index, item, bound in self._bindings():
            if bound == agent:
                return item
            if index < limit and not item.rejected and item.role == role and not bound:
                available = item
        return available

    def _bound_worker(self, agent, role, client, run=None):
        item = self.assignment(agent)
        if (item and not item.rejected and item.role == role and item.agent == agent and (run is None or item.run == run)
                and client == item.client and (not item.client or item.expected == agent)):
            return self.agents.get(agent)

    def authorized(self, agent, role, turn, client, *, run=None):
        worker = self._bound_worker(agent, role, client, run)
        return worker and not worker.closed and worker.turns.get(turn) == "active"

    def accepts_stop(self, agent, role, turn, client):
        """A cancelled turn may still owe the client an acknowledgement."""
        worker = self._bound_worker(agent, role, client)
        if not worker:
            return False
        state = worker.turns.get(turn)
        return state == "active" or (worker.closed and state == "finished")

    def awaiting_start(self):
        # A late ordinary start must not be mistaken for the new project's worker.
        return any(not item.rejected and not (item.agent if item.run else bound)
                   for _, item, bound in self._bindings())

    def _can_bind(self, launch, agent, *, unexpected=False):
        """Both client and tool evidence must name one eligible launch for this worker."""
        worker = self.agents.get(agent)
        if (worker and worker.role != launch.role or launch.agent not in ("", agent)
                or launch.expected not in ("", agent)):
            return False
        for index, item in enumerate(self.launches):
            if item is launch:
                # A receipt without PreToolUse records an existing worker, not a new authorization.
                if not unexpected and index >= self._launch_limit(agent):
                    return False
            elif agent in (item.agent, item.expected):
                return False
        return True

    def confirm(self, launch, client, parent, agent):
        if launch.rejected or client != launch.client or parent != launch.parent or not self._can_bind(launch, agent):
            return False
        self.record_identity(agent, launch.role)
        launch.expected = agent
        return True

    def response(self, launch, role, owner, call, agent, origin, failed):
        """Return whether the receipt reveals new or contradictory work."""
        if launch and launch.receipt != "PENDING":
            return False
        unexpected = launch is None
        if unexpected:
            if failed:
                return False
            # A missed PreToolUse still leaves a potential writer.
            launch = Launch(role, owner, call)
            self.launches.append(launch)
        if failed:
            launch.receipt = "CONFLICT" if launch.agent or launch.expected else "FAILED"
            return launch.receipt == "CONFLICT"
        if agent:
            if not self._can_bind(launch, agent, unexpected=unexpected):
                launch.receipt = "CONFLICT"
                return True
            worker = self.record_identity(agent, launch.role)
            launch.agent = agent
            launch.origin = origin
            # A tentative match may have closed this worker before its launch
            # identified the first turn. Apply only that new evidence.
            if worker.closed and origin:
                worker.close((), launch)
        # A receipt with neither a call nor an agent cannot bind anyone.
        if call or agent:
            launch.receipt = "ACCEPTED"
        return unexpected or bool(agent and not self.agents[agent].started)

    def reservation(self, owner, call, agent):
        if call:
            return self.by_call(call)
        # Prefer the newest compatible request. Earlier starts may have
        # only one eligible slot. An exact repeat always keeps its own slot.
        limit = self._launch_limit(agent)
        pending = None
        for index, item in enumerate(self.launches):
            if item.call or item.owner != owner:
                continue
            if agent and item.agent == agent:
                return item
            if item.receipt == "PENDING" and index < limit:
                pending = item
        return pending

    def ignores(self, role, agent, turn, start):
        worker = self.agents.get(agent)
        if not worker:
            return False
        state = worker.turns.get(turn)
        if start:
            return worker.role != role or state in ("finished", "active")
        return worker.role != role or state == "finished" and not worker.closed

    def observe(self, role, agent, turn, start):
        worker = self.record_identity(agent, role)
        if worker.role != role:
            return False
        launch = None
        if start and not worker.started:
            launch = self.candidate(role, agent)
            if launch and launch.run and launch.role == role:
                launch.agent = agent
        worker.observe(turn, start, launch)
        launch = self.assignment(agent)
        return bool(launch and launch.role == role)

    def resolve_closures(self):
        for _, launch, agent in self._bindings():
            if agent not in launch.closures:
                continue
            worker = self.agents.get(agent)
            phase = launch.phase(worker)
            if phase in ("ARMED", "RUNNING", "FINISHED", "CLOSED"):
                if launch.run:
                    launch.agent = agent
                worker = self.record_identity(agent, launch.role)
                worker.close(launch.closures[agent] or (), launch)
                # A later receipt can bind this anonymous launch to a different agent.
                del launch.closures[agent]
