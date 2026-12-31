"""Commit a review event, its task changes and any Stop receipt together."""

import time
from pathlib import Path

from . import client, contracts, snapshot
from .hook import Hook, _profile, review_binding
from .session import DISPUTE_MESSAGE, ReviewSession, digest
from .store import SESSION_WAIT_SECONDS, Conflict, MissingRun, Store, StoreError


def update_session(directory, key, apply, *, end=False, wait_seconds=SESSION_WAIT_SECONDS):
    """Run apply(session, store) once. Return its answer only after commit.

    All task changes must use the supplied store. A concurrent CLI mutation
    invalidates decisions that relied on the earlier attempt. Session facts
    independent of that attempt still commit without replaying external work.
    SessionEnd drops the active session and its runs, keeping its receipt.
    """
    if end:
        try:
            store = Store(directory, create=False)
        except MissingRun:
            return {}
        store.cleanup(key)
        return {}
    return _apply(Store(directory), key, apply, wait_seconds=wait_seconds)


def _apply(store, key, apply, *, wait_seconds=SESSION_WAIT_SECONDS):
    with store.prepare(key, wait_seconds=wait_seconds) as draft:
        session = ReviewSession.load(draft.review) if draft.review is not None else ReviewSession()
        previous = session.gate.run if session.gate else None
        previous_stop = session.final.get("stop")
        result = apply(session, draft)
        session.settle()
        data = session.dump()
        verdict = _verdict(session, draft) if session.gate else None
        with draft.commit(data) as db:
            if previous in draft.original and (not session.gate or previous != session.gate.run):
                store.supersede(db, previous)
            if session.gate:
                store.publish(db, key, session.gate.run, verdict, previous_stop)
    return result


def _verdict(session, draft):
    if session.closed or session.disputed:
        return {"status": "BLOCKED", "reason": session.closed or DISPUTE_MESSAGE}
    if session.skip or not session.final:
        return None
    turn = session.gate
    data = session.final
    state = draft.read(turn.run)
    if (state["root"] != turn.root or data.get("status") not in {"PASS", "PENDING"} or not data.get("stop")
            or data["client"] != turn.client or data["root"] != digest(turn.root)
            or data["revision"] != state["revision"] or data["attempt"] != state["attempt"]
            or data["key"] != state["key"] or data["environment"] != state["environment"]
            or not state["result"] or state["result"]["status"] != "PASS"
            or data["candidate"] != state["result"]["inputs"]["candidate"]
            or data["checks"] != contracts.digest(state["result"])):
        raise Conflict("Попытка изменилась до фиксации результата")
    return data


def claim_mcp_call(directory, state, arguments):
    """Consume only the parent's matching authorization, before executing the tool."""
    def claim(session, store):
        turn = session.gate
        if (not turn or turn.run != state["run"] or not turn.prompt_hash or turn.loss_reason
                or session.closed or session.disputed or turn.mcp_call.get("claimed")
                or turn.mcp_call.get("arguments") != contracts.digest(arguments)):
            raise ValueError("No matching MCP authorization")
        if (turn.mcp_call["revision"] != state["revision"]
                or store.read(turn.run)["revision"] != state["revision"]):
            raise Conflict("Попытка изменилась до вызова MCP")
        turn.mcp_call["claimed"] = True

    _apply(Store(directory, create=False), state["session"], claim)


def review_status(directory, session, run=None):
    """Inspect one consistent session and receipt without changing a vote."""
    store = Store(directory, create=False)
    with store._transaction() as db:
        data = store.read_review(db, session)
        if data is None:
            raise StoreError("Нет активного ревью")
        review = ReviewSession.load(data)
        if run and (not review.gate or review.gate.run != run):
            raise StoreError("Нет активного ревью для этого запуска")
        status = review.status(time.time())
        if run and status["findings"]:
            status["finding_details"] = {name: review.findings[name][1] for name in status["findings"]}
        if not review.gate or review.skip:
            return status
        if status["completion"] == "READY":
            if review.gate.admission != review_binding(store._read(db, review.gate.run)):
                status.update(historical="READY", completion="STALE", reason="Попытка изменилась после ревью.")
                return status
        elif status["completion"] in {"PENDING", "PASS"}:
            row = store.read_receipt(db, review.gate.run)
        else:
            return status
    if status["completion"] == "READY":
        # Recheck the same inputs as Stop, outside the transaction and on a private copy.
        try:
            Hook(directory, session, store).admit(review.gate)
        except (ValueError, OSError) as error:
            status.update(historical="READY", completion="STALE", reason=str(error))
        return status
    if not row:
        verdict = {"status": "BLOCKED", "reason": "Нет действующего подтверждения Stop"}
    elif row[1]["status"] in {"PASS", "PENDING"} and row[1] != review.final:
        verdict = {"status": "BLOCKED", "reason": "Подтверждение относится к другой остановке"}
    elif row[1]["status"] == "PASS":
        verdict = _check_receipt(store, Path(review.gate.root), review.gate.run, row)
    else:
        verdict = row[1]
    if verdict["status"] != status["completion"]:
        status.update(historical=status["completion"], completion=verdict["status"], reason=verdict["reason"])
    return status


def receipt(directory, root, run):
    """Recheck a specific Stop against live inputs, including after SessionEnd."""
    try:
        store = Store(directory, create=False)
    except MissingRun:
        return {"status": "BLOCKED", "reason": "Нет записи о завершении"}
    with store._transaction() as db:
        row = store.read_receipt(db, run)
    if not row:
        return {"status": "BLOCKED", "reason": "Нет действующего подтверждения Stop"}
    if row[1]["status"] == "PENDING":
        return {"status": "BLOCKED", "reason": "Клиент ещё не подтвердил Stop"}
    if row[1]["status"] != "PASS":
        return row[1]
    return _check_receipt(store, root, run, row)


def _check_receipt(store, root, run, row):
    directory = store.database.parent
    data = row[1]
    if data["client"]:
        config = contracts.decode((directory / "installation.json").read_bytes())
        if contracts.digest(config) != data["installation"]:
            return {"status": "STALE", "reason": "Изменился установленный комплект"}
        client.verify_files(config)
    profile = _profile(directory, root)
    if (not profile or profile["root"] != str(root) or digest(str(root)) != data["root"]
            or contracts.environment_hash(profile) != data["environment"]
            or snapshot.fingerprint(root, profile=profile) != data["candidate"]):
        return {"status": "STALE", "reason": "Изменились проект или окружение"}
    if not store.receipt_copies_match(run, data):
        return {"status": "STALE", "reason": "Снимок ревью изменился."}
    with store._transaction() as db:
        if store.read_receipt(db, run) != row:
            return {"status": "STALE", "reason": "Результат изменён"}
    return data
