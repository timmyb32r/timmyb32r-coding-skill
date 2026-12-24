"""Compare previously passing independent checks across public contract changes."""


def _index(rows, name):
    indexed = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"Invalid {name} check record")
        identity = row.get("id")
        fingerprint = row.get("fingerprint")
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError(f"Missing {name} check ID")
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            raise ValueError(f"Missing {name} fingerprint: {identity}")
        if identity in indexed:
            raise ValueError(f"Duplicate {name} check ID: {identity}")
        indexed[identity] = row
    return indexed


def compare_history(protected, changes, observed):
    """Return the transition and the obligations to carry to the next snapshot.

    All three inputs are sequences of records with ``id`` (unique within each
    input) and ``fingerprint`` (the identity of the executable check).

    1. ``protected`` contains every previously passing, still protected check,
       including currently failing or unverified checks.
    2. ``changes`` additionally supplies ``action`` (retain, retire, replace or
       add), a positive integer ``stage`` and a nonempty public ``reason``.
       Replacement supplies the new fingerprint. Unmentioned obligations stay
       protected. Only explicit additions or replacements admit new identities.
    3. ``observed`` supplies ``status`` for each executed active check. A
       missing observation, timeout, unrunnable or inconclusive result leaves
       a prior obligation unverified. A caught result leaves it lost.
    4. Return sorted lists of IDs and ``next_protected``, a sorted unique list
       of ID/fingerprint records ready for JSON persistence and the next call.
       Explicit replacement retires the old executable check and protects the
       replacement once it passes. Thus the ID may be both retired and added.

    The caller retains individual transitions to preserve the event history.
    Invalid or contradictory input raises ValueError without mutating inputs.
    """
    prior = _index(protected, "protected")
    decisions = _index(changes, "change")
    outcomes = _index(observed, "observed")

    active = {identity: row["fingerprint"] for identity, row in prior.items()}
    retired = set()
    for identity, change in decisions.items():
        stage, reason = change.get("stage"), change.get("reason")
        if type(stage) is not int or stage < 1:
            raise ValueError(f"Invalid change stage: {identity}")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Missing public reason: {identity}")
        action, fingerprint = change.get("action"), change["fingerprint"]
        if action == "add":
            if identity in prior:
                raise ValueError(f"Cannot add a protected check: {identity}")
            active[identity] = fingerprint
            continue
        if identity not in prior:
            raise ValueError(f"Change requires a protected check: {identity}")
        if action == "replace":
            if active[identity] == fingerprint:
                raise ValueError(f"Replacement must change the fingerprint: {identity}")
            retired.add(identity)
            active[identity] = fingerprint
        elif action in ("retain", "retire"):
            if active[identity] != fingerprint:
                raise ValueError(f"Change fingerprint mismatch: {identity}")
            if action == "retire":
                retired.add(identity)
                del active[identity]
        else:
            raise ValueError(f"Unknown change action: {identity}")

    for identity, outcome in outcomes.items():
        if identity not in active:
            raise ValueError(f"Observation of inactive check: {identity}")
        if outcome["fingerprint"] != active[identity]:
            raise ValueError(f"Observation fingerprint mismatch: {identity}")
        if outcome.get("status") not in ("ok", "caught", "timeout", "unrunnable", "inconclusive"):
            raise ValueError(f"Unknown observation status: {identity}")

    continuing = prior.keys() - retired
    passing = {identity for identity, outcome in outcomes.items() if outcome["status"] == "ok"}
    failing = {identity for identity, outcome in outcomes.items() if outcome["status"] == "caught"}
    added = passing - continuing
    return {
        "retained": sorted(continuing & passing),
        "lost": sorted(continuing & failing),
        "unverified": sorted(continuing - passing - failing),
        "retired": sorted(retired),
        "added": sorted(added),
        "next_protected": [
            {"id": identity, "fingerprint": active[identity]}
            for identity in sorted(continuing | added)
        ],
    }
