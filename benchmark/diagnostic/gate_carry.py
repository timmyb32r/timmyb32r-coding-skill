"""Register cumulative public obligations before observing any draft."""

from copy import deepcopy


_ACTIONS = ("add", "retain", "replace", "retire")
_UNCERTAIN = ("timeout", "unrunnable", "inconclusive", "infrastructure_error",
              "unstable", "not_run", "unknown")


def _text(record, field):
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {field}: {record.get('id')}")
    return value


def _decisions(changes):
    decisions = {}
    for change in changes:
        identity = _text(change, "id")
        _text(change, "fingerprint")
        _text(change, "reason")
        if identity in decisions:
            raise ValueError(f"Duplicate obligation decision: {identity}")
        if change.get("action") not in _ACTIONS:
            raise ValueError(f"Unknown action: {identity}")
        if change["action"] != "retire" and type(change.get("compatible")) is not bool:
            raise ValueError(f"Missing public client/input compatibility decision: {identity}")
        if "current" in change and (change["action"] != "retain" or type(change["current"]) is not bool):
            raise ValueError(f"Invalid current-stage registration: {identity}")
        decisions[identity] = change
    return decisions


def _introduce(change, stage, contract):
    identity = change["id"]
    scenario = change.get("scenario")
    if not isinstance(scenario, dict):
        raise ValueError(f"Missing scenario: {identity}")
    labels = change.get("required_labels")
    if (not isinstance(labels, list) or not labels
            or not all(isinstance(label, str) and label.strip() for label in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError(f"Invalid required labels: {identity}")
    return {"id": identity, "fingerprint": change["fingerprint"],
            "scenario": deepcopy(scenario), "required_labels": sorted(labels),
            "origin_stage": stage, "origin_contract_sha256": contract,
            "origin_reason": change["reason"], "stage": stage,
            "contract_sha256": contract, "carried": False,
            "compatible": change["compatible"], "reason": change["reason"]}


def _retain(check, change, stage, contract):
    if change is not None:
        if "scenario" in change or "required_labels" in change:
            raise ValueError(f"Retention cannot change a scenario: {check['id']}")
        compatible = change["compatible"]
        reason = change["reason"]
        carried = not change.get("current", False)
    elif contract == check["contract_sha256"]:
        compatible = check["compatible"]
        reason = check["reason"]
        carried = True
    else:
        compatible = None
        reason = "Current public contract requires a client/input compatibility review"
        carried = True
    retained = deepcopy(check)
    retained.update(stage=stage, contract_sha256=contract, compatible=compatible,
                    reason=reason, carried=carried)
    return retained


def plan_stages(stages):
    """Return a JSON-serializable registry for one complete public task history.

    1. Supply consecutive stage records starting at one, with `contract_sha256`
       and `changes`. Each decision has an ID, executable fingerprint, action
       and public reason. Add/replace additionally supply the scenario payload
       and nonempty required comparison label list.
    2. Add/replace/retain explicitly attest whether the public client and
       input still satisfy the current API (`compatible`, a boolean). On
       retain, `current=True` marks an independently registered current-stage
       scenario with the same executable identity. Otherwise it is carried.
    3. Absent decisions retain obligations. Reuse an earlier compatibility
       decision only for the identical public contract. On contract changes,
       compatibility is unknown until explicitly reviewed. An incompatible
       or unreviewed check stays visible but cannot be executed as applicable.
       Retire obsolete obligations explicitly, or replace with a new executable
       identity. Replacement starts a new property history.
    4. Each returned stage contains effective decisions and all active checks,
       including those not currently executable. Origin stage, origin contract,
       current contract and the `carried` flag travel with every check. No
       observed results are needed to register this plan.
    """
    active = {}
    result = []
    for expected, item in enumerate(stages, 1):
        stage = item.get("stage")
        if type(stage) is not int or stage != expected:
            raise ValueError("Expected consecutive public stages starting at one")
        contract = _text(item, "contract_sha256")
        decisions = _decisions(item["changes"])
        effective = []
        next_active = {}
        for identity in sorted(active.keys() | decisions.keys()):
            check = active.get(identity)
            change = decisions.get(identity)
            if change is None:
                current = _retain(check, None, stage, contract)
                next_active[identity] = current
                effective.append({"id": identity, "fingerprint": check["fingerprint"],
                                  "action": "retain", "compatible": current["compatible"],
                                  "reason": current["reason"], "implicit": True})
                continue

            action = change["action"]
            if action == "add":
                if check is not None:
                    raise ValueError(f"Cannot add an active obligation: {identity}")
                next_active[identity] = _introduce(change, stage, contract)
            else:
                if check is None:
                    raise ValueError(f"Decision requires an active obligation: {identity}")
                same = change["fingerprint"] == check["fingerprint"]
                if action == "replace":
                    if same:
                        raise ValueError(f"Replacement must change the fingerprint: {identity}")
                    next_active[identity] = _introduce(change, stage, contract)
                elif not same:
                    raise ValueError(f"Obligation fingerprint mismatch: {identity}")
                elif action == "retain":
                    next_active[identity] = _retain(check, change, stage, contract)
            effective.append(deepcopy(change))
        active = next_active
        result.append({"stage": stage, "contract_sha256": contract,
                       "changes": effective, "checks": list(active.values())})
    return result


def _property_key(row):
    stage = row.get("stage")
    if type(stage) is not int or stage < 1:
        raise ValueError(f"Invalid property stage: {stage}")
    return stage, _text(row, "id"), _text(row, "label")


def _indexed_observations(observed):
    indexed = {}
    for row in observed:
        key = _property_key(row)
        if key in indexed:
            raise ValueError(f"Duplicate property observation: {key}")
        if row.get("status") not in ("ok", "caught", *_UNCERTAIN):
            raise ValueError(f"Unknown property status: {key}")
        indexed[key] = row
    return indexed


def _transition(status, previous):
    if status == "unknown":
        return "uncompared"
    if previous is None:
        return "initial_success" if status == "ok" else "initial_failure"
    if status == "ok":
        return "retained_success" if previous == "ok" else "recovered"
    return "new_loss" if previous == "ok" else "repeated_failure"


def compare_stages(planned, observed):
    """Compare required properties of a single chain using a registered plan.

    Observations name their stage, ID, executable fingerprint, public contract
    fingerprint, label and status. Only a compared `ok` or `caught` property
    establishes an outcome. Missing or uncertain comparisons are `unknown`.
    The next comparison relates to the last conclusive stage of the same
    obligation and label, making gaps explicit through `previous_stage`.
    Replacement and re-addition start a new history even for the same ID.
    """
    outcomes = _indexed_observations(observed)
    previous = {}
    rows = []
    for stage, item in enumerate(planned, 1):
        if item["stage"] != stage:
            raise ValueError("Invalid public stage order")
        seen = set()
        for check in item["checks"]:
            if (check["stage"] != stage or check["contract_sha256"] != item["contract_sha256"]):
                raise ValueError(f"Planned check belongs to another public stage: {check['id']}")
            for label in check["required_labels"]:
                row = {field: check[field] for field in
                       ("id", "fingerprint", "stage", "contract_sha256", "origin_stage", "carried", "compatible")}
                row["label"] = label
                key = _property_key(row)
                if key in seen:
                    raise ValueError(f"Duplicate planned property: {key}")
                seen.add(key)
                outcome = outcomes.pop(key, None)
                if outcome is not None:
                    if (outcome.get("fingerprint") != check["fingerprint"]
                            or outcome.get("contract_sha256") != check["contract_sha256"]):
                        raise ValueError(f"Observation fingerprint mismatch: {key}")
                    if not check["compatible"] and outcome["status"] in ("ok", "caught"):
                        raise ValueError(f"Comparison of an unverified client/input: {key}")
                observed_status = outcome["status"] if outcome is not None else None
                status = observed_status if observed_status in ("ok", "caught") else "unknown"
                history_key = check["id"], check["origin_stage"], label
                previous_stage, previous_status = previous.get(history_key, (None, None))
                row.update(status=status, observed_status=observed_status,
                           previous_stage=previous_stage, previous_status=previous_status,
                           transition=_transition(status, previous_status))
                rows.append(row)
                if status != "unknown":
                    previous[history_key] = check["stage"], status
    if outcomes:
        raise ValueError(f"Observations outside active properties: {sorted(outcomes)}")
    return rows
