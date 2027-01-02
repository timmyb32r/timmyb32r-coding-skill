"""Run the project checks against a private snapshot, outside the hook."""
import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import re
from pathlib import Path

from gate import cases, project, snapshot
from gate.contracts import accepted, canonical, check_key, decode, digest, environment_hash
from gate.contracts import baseline_identity, baseline_observation, measured, remember_baseline
from gate.session import ROLES
from gate.store import Conflict, Store


_BANK = "timmy_regressions.json"


def profile_for(directory, root):
    from gate.hook import _profile
    profile = _profile(directory, root)
    if not profile or profile["root"] != str(root) or not profile["required_tests"]:
        raise ValueError("project or mandatory tests not configured")
    project.validate_profile(profile)
    if project.enabled(profile) and not project.pinned_image(profile.get("image")):
        raise ValueError("image must be pinned by digest")
    return profile


def validate_requirements(requirements, profile=None):
    if not requirements or len({c["id"] for c in requirements}) != len(requirements):
        raise ValueError("empty or duplicate commitments")
    for item in requirements:
        if not all(item[field].strip() for field in ("id", "source", "when")):
            raise ValueError("incomplete requirement")
        if item["kind"] not in ("add", "keep", "change", "retire"):
            raise ValueError("unknown kind")
        if item["kind"] in ("change", "retire"):
            if not item.get("basis", "").strip() or not isinstance(item.get("replaces"), list) or not item["replaces"]:
                raise ValueError("missing change authority or previous cases")
            if item["kind"] == "retire":
                if (item.keys() != {"id", "source", "kind", "when", "basis", "stage", "replaces"}
                        or item["stage"] != "now"):
                    raise ValueError("retire only removes prior cases, use change for new behavior")
                continue
            if item["proof"] != "process":
                raise ValueError("replacing a process case requires an executable process case")
        if not item["expect"].strip():
            raise ValueError("missing expected behavior")
        if item["proof"] not in ("project", "process", "inspection"):
            raise ValueError("unsupported proof")
        if item.get("bugfix") and (item["proof"] != "process" or
                                  ("failure" not in item and not project.enabled(profile))):
            raise ValueError("a bug fix needs an independent process case and baseline evidence")
        if item["stage"] != "now" and item["proof"] != "project":
            raise ValueError("only project checks can be deferred")
        if (item["stage"] == "now" and item["proof"] == "project"
                and (item["kind"] in ("add", "change") or item.get("bugfix"))):
            raise ValueError("new behavior needs an independent process case")
        if item["proof"] == "inspection":
            if item["role"] not in ROLES:
                raise ValueError("unknown inspection role")
            approved = (profile or {}).get("inspections", [])
            if not any(canonical(item) == canonical(question) for question in approved):
                raise ValueError("unapproved inspection")


def project_requirements(request, profile):
    """Use the same project contract at registration, freeze and continuation."""
    requirements = list(request)
    for question in profile.get("inspections", []):
        if question.get("proof") != "inspection":
            raise ValueError("invalid project inspection")
        existing = next((item for item in requirements if item["id"] == question["id"]), None)
        if existing is None:
            requirements.append(question)
        elif canonical(existing) != canonical(question):
            raise ValueError("unapproved inspection")
    validate_requirements(requirements, profile)
    if profile.get("transport") == "mcp":
        # MCP binds cases by source, so no later covers argument can disambiguate them.
        process = process_requirements(requirements)
        if project.enabled(profile) and not process:
            raise ValueError("project changes require independent process cases")
        planned_regressions(requirements, profile)
    return requirements


def _check_packet_interface(state, data):
    if "interface" in data and data["interface"] != state.get("tester_interface"):
        raise ValueError("The tester already accepted the interface")


def _verified_baseline(state) -> Path:
    baseline = Path(state["base_path"])
    try:
        actual = snapshot.copy_digest(baseline)
    except (OSError, ValueError) as cause:
        raise ValueError("baseline snapshot unavailable") from cause
    if actual != state["base_copy"]:
        raise Conflict("baseline snapshot changed")
    return baseline


def _correct_missing_calls(store, state, root, profile, requirements):
    """Only reclassify a failed keep probe for a public call absent on B."""
    previous = state.get("replaced", [])
    if (not project.enabled(profile) or not previous or state.get("continue_from")
            or state.get("frozen") or state.get("packet_hash") or state.get("tester_packet")):
        raise ValueError("requirements already registered")
    allowed = previous[-1].get("missing_calls", [])
    updated = {item["id"]: item for item in requirements}
    if len(updated) != len(state["requirements"]):
        raise ValueError("requirements already registered")
    for item in state["requirements"]:
        revised = updated.get(item["id"])
        if revised == item:
            continue
        if item["id"] not in allowed or revised != dict(item, kind="add"):
            raise ValueError("requirements already registered")
    if snapshot.fingerprint(root, profile=profile) != state["baseline"]:
        raise Conflict("new independent cases after edits require isolation")
    store.update(state["run"], state["revision"], {"requirements": requirements})


def begin(store, state, root, data):
    profile = profile_for(store.database.parent, root)
    requirements = project_requirements(data["requirements"], profile)
    run = state["run"]
    previous = data.get("continue_from")
    store.require_continuation(state, previous)
    if state.get("pending_bank"):
        raise Conflict("Finish saving the approved bank through freeze first")
    if state.get("ticket"):
        replacements(_verified_baseline(state), requirements)
        if data.get("replace_ticket"):
            return replace_assignment(store, state, root, data, requirements, profile)
        if state.get("failed_ticket") == state["ticket"]:
            raise ValueError("tester ticket failed, use replace_ticket and reason from status")
        if previous != state["continue_from"]:
            raise ValueError("requirements already registered")
        clarification = state.get("clarification") or {}
        needs_interface = clarification.get("questions") or clarification.get("gaps")
        if state.get("packet_hash") or (project.enabled(profile) and state.get("replaced") and not needs_interface):
            _check_packet_interface(state, data)
        if canonical(state["requirements"]) != canonical(requirements):
            _correct_missing_calls(store, state, root, profile, requirements)
        return {"ticket": state["ticket"], "reuse_packet": bool(state.get("packet_hash"))}
    ticket = secrets.token_hex(16)
    if previous:
        parent = store.read(previous)
        base = _verified_baseline(parent)
        base_copy = parent["base_copy"]
        if parent["environment"] != state["environment"]:
            raise Conflict("profile changed before continuation")
    else:
        base = store.database.parent / f"base-{run}-{ticket}"
        if snapshot.capture(root, base, profile=profile) != state["baseline"]:
            shutil.rmtree(base)
            raise Conflict("baseline changed before begin")
        base_copy = snapshot.copy_digest(base)
    replacements(base, requirements)
    fields = {"requirements": requirements, "ticket": ticket, "base_path": str(base),
              "base_copy": base_copy, "start_tree": snapshot.fingerprint(root, profile=profile)}
    if fields["start_tree"] != (parent["pause"]["tree"] if previous else state["baseline"]):
        raise Conflict("tree changed during begin")
    prior = (parent.get("frozen") or parent.get("previous_frozen")) if previous else None
    if previous:
        retained_sources = set()
        for item in parent.get("requirements", []):
            if canonical(item) not in [canonical(c) for c in requirements]:
                revised = next((c for c in requirements if c["id"] == item["id"]), None)
                if not revised or revised["kind"] not in ("change", "retire"):
                    raise ValueError("initial requirement missing after pause")
            elif item.get("proof") == "process":
                retained_sources.add(item["source"])
        fields["retained_cases"] = [case for case in parent.get("retained_cases", [])
                                    if case["source"] in retained_sources]
    original = parent["baseline"] if previous else state["baseline"]
    if previous and fields["start_tree"] != original and (not prior or canonical(prior["requirements"]) != canonical(requirements)):
        raise ValueError("BLOCKED: new tests after editing require an isolated tester with access only to B")
    if previous and parent.get("tester_packet"):
        # MCP accepts the packet at begin. A pause can precede its first freeze.
        prior = {"packet": parent["tester_packet"], "requirements": parent["requirements"]}
    if prior and canonical(prior["requirements"]) == canonical(requirements):
        _check_packet_interface(parent, data)
        packet = prior["packet"]
        fields.update(ticket=packet["assignment"], packet_hash=digest(packet))
        if parent.get("tester_packet"):
            fields["tester_packet"] = packet
            fields["tester_interface"] = parent.get("tester_interface")
    if previous:
        store.continue_from(previous, state["session"], root, fields["start_tree"], run=run, fields=fields)
    else:
        try:
            store.update(run, state["revision"], fields)
        except Conflict:
            # Only a rejected publication is known not to own the copy.
            shutil.rmtree(base, ignore_errors=True)
            raise
    return {"ticket": fields["ticket"], "reuse_packet": "packet_hash" in fields}


def replace_assignment(store, state, root, data, requirements, profile, *, missing_calls=(), rejected_cases=(),
                       retained_cases=()):
    if (data["replace_ticket"] != state["ticket"] or not (state.get("packet_hash") or state.get("failed_ticket") == state["ticket"])
            or not data["reason"].strip() or data.get("continue_from") != state["continue_from"]):
        raise ValueError("expected current ticket, response and reason")
    if snapshot.fingerprint(root, profile=profile) != state["baseline"]:
        raise Conflict("new independent cases after edits require isolation")
    if any(canonical(item) not in [canonical(c) for c in requirements] for item in state["requirements"]):
        raise ValueError("cannot drop established requirements")
    replacement = {"packet": state.get("packet_hash"), "reason": data["reason"]}
    if project.enabled(profile):
        replacement["rejected_cases"] = rejected_cases
    if missing_calls:
        replacement["missing_calls"] = missing_calls
    previous = state.get("replaced", []) + [replacement]
    retained = {case["case"]: case for case in state.get("retained_cases", [])}
    for case in retained_cases:
        retained.setdefault(case["case"], case)
    ticket = secrets.token_hex(16)
    store.update(state["run"], state["revision"], dict(ticket=ticket, packet_hash=None, tester_packet=None,
                 packet_agent=None, requirements=requirements, replaced=previous, retained_cases=list(retained.values()),
                 frozen=None, failed_ticket=None))
    return {"ticket": ticket, "reuse_packet": False}


def process_requirements(requirements, links=None):
    process = [c for c in requirements if c.get("proof") == "process"]
    if links is None and len({c["source"] for c in process}) != len(process):
        raise ValueError("ambiguous sources: use a distinct source for each process requirement or supply explicit covers")
    return process


def coverage(requirements, checks, links):
    process = process_requirements(requirements, links)
    if links is None:
        links = {c["id"]: [case["case"] for case in checks if case["source"] == c["source"]]
                 for c in process}
    if set(links) != {item["id"] for item in process}:
        raise ValueError("incomplete coverage")
    used = set()
    for item in process:
        names = links[item["id"]]
        eligible = {c["case"] for c in checks if c["source"] == item["source"]}
        if not isinstance(names, list) or not names or not set(names) <= eligible or used.intersection(names):
            raise ValueError("invalid or shared case binding")
        used.update(names)
    if used != {c["case"] for c in checks}:
        raise ValueError("unbound case")
    return links


def _bug_reproduced(item, ids, observed):
    failures = {name: observed[name]["evidence"] for name in ids if observed[name]["status"] == "FAIL"}
    if any("observed" not in evidence or evidence.get("absent_symbols") or evidence.get("client_call_error")
           for evidence in failures.values()):
        return False
    if "failure" not in item:
        return bool(failures)
    failure = item["failure"]
    evidence = failures.get(failure["case"])
    return evidence is not None and canonical(evidence["observed"]) == canonical(failure["observed"])


def _public_rejections(checks, rejected, rows):
    """Return only the tester's own probes and bounded public observations."""
    feedback = []
    for case in checks:
        name = case["case"]
        if name not in rejected:
            continue
        row = rows[name]
        evidence = row["evidence"]
        detail = {"case": name, "source": case["source"], "status": row["status"]}
        for field in ("reason", "missing_symbols", "absent_symbols", "client_call_error", "observed"):
            if field in evidence:
                detail[field] = evidence[field]
        probe = dict(detail, args=case["args"], expect=case["expect"])
        if len(canonical([*feedback, probe])) <= cases.MAX_PACKET_BYTES:
            feedback.append(probe)
        elif len(canonical([*feedback, detail])) <= cases.MAX_PACKET_BYTES:
            feedback.append(detail)
    return feedback


def _distinguishes_baseline(evidence):
    return bool(evidence.get("missing_symbols") or
                ("observed" in evidence and not evidence.get("client_call_error")))


def _project_rejection(frozen, history, observed):
    """Only a measured disagreement or a known client error warrants a new probe."""
    covers = frozen["covers"]
    invalid = sorted(name for name, row in history.items()
                     if name not in ("build", "tests") and row["status"] == "FAIL"
                     and not _distinguishes_baseline(row["evidence"]))
    if invalid:
        return "independent case failed before observing the baseline: " + ", ".join(invalid), invalid

    unchanged = sorted(
        item["id"] for item in frozen["requirements"]
        if (item["kind"] in ("add", "change") or item.get("bugfix"))
        and item.get("proof") == "process" and item["stage"] == "now"
        and all(history.get(name, {}).get("status") == "PASS" for name in covers[item["id"]])
    )
    if unchanged:
        return ("independent cases did not distinguish the baseline: " + ", ".join(unchanged),
                [name for item_id in unchanged for name in covers[item_id]])

    for item in frozen["requirements"]:
        if not item.get("bugfix"):
            continue
        ids = covers[item["id"]]
        if all(name in history for name in ids) and not _bug_reproduced(item, ids, history):
            return "bug not reproduced on original baseline: " + ", ".join(ids), ids

    for case in frozen["packet"]["cases"]:
        name = case["case"]
        row = observed[name]
        if row["status"] != "BLOCKED":
            continue
        evidence = row["evidence"]
        reason = evidence.get("reason")
        if reason == "client does not import the project package" or evidence.get("output_limit_exceeded"):
            return f"{name}: {reason}", [name]
    return None, []


def _retained_clients(frozen, observed, rejected):
    retained = set()
    for item in process_requirements(frozen["requirements"], frozen["covers"]):
        ids = frozen["covers"][item["id"]]
        retained.update(name for name in ids if observed[name]["status"] == "PASS")
        failures = [name for name in ids if observed[name]["status"] == "FAIL"]
        if item.get("bugfix"):
            if _bug_reproduced(item, ids, observed):
                retained.update(failures)
        elif item["kind"] in ("add", "change"):
            retained.update(name for name in failures if _distinguishes_baseline(observed[name]["evidence"]))
    return [case for case in frozen["packet"]["cases"] if case["case"] in retained and case["case"] not in rejected]


def _replace_rejected_packet(store, state, profile, frozen, history, observed):
    # Decide on the whole packet before reporting any individual blocked check.
    requirements = frozen["requirements"]
    covers = frozen["covers"]
    failed = sorted(
        name
        for item in requirements
        if item["kind"] == "keep" and item["stage"] == "now" and item["proof"] == "process" and not item.get("bugfix")
        for name in covers[item["id"]]
        if history.get(name, {}).get("status") == "FAIL"
    )
    if failed:
        reason = "retained guarantee not established on baseline: " + ", ".join(failed)
        rejected = failed
    elif project.enabled(profile):
        reason, rejected = _project_rejection(frozen, history, observed)
    else:
        return
    if not reason:
        return

    missing = []
    feedback = []
    if project.enabled(profile):
        if failed and not state["continue_from"]:
            missing = [
                item["id"] for item in requirements if item["kind"] == "keep" and not item.get("bugfix")
                and covers.get(item["id"]) and all(
                    name in failed and history[name]["evidence"].get("absent_symbols")
                    for name in covers[item["id"]])
            ]
            if missing:
                reason = ("Missing public call on baseline. For " + ", ".join(missing)
                          + " change only kind from keep to add, preserving all other fields")
        feedback = _public_rejections(frozen["packet"]["cases"], rejected, {**observed, **history})
    retained = _retained_clients(frozen, observed, rejected)
    _retry_packet(store, state, profile, requirements, reason, missing_calls=missing,
                  rejected_cases=feedback, retained_cases=retained)


def _retry_packet(store, state, profile, requirements, reason, *, missing_calls=(), rejected_cases=(),
                  retained_cases=()):
    replacement = {"replace_ticket": state["ticket"], "reason": reason, "continue_from": state["continue_from"]}
    replace_assignment(store, state, Path(state["root"]), replacement, requirements, profile,
                       missing_calls=missing_calls, rejected_cases=rejected_cases, retained_cases=retained_cases)
    raise ValueError(reason + ". Repeat begin for a fresh packet.")


def check_baseline(state, profile, frozen, store=None):
    from gate.runner import run

    requirements = frozen["requirements"]
    checks = frozen["packet"]["cases"]
    retained = [c["regression"] for c in requirements if c["kind"] == "keep"
                and c["proof"] == "project" and c["stage"] == "now" and not c.get("bugfix")]
    frozen["baseline_tests"] = retained
    before = run(Path(state["base_path"]), dict(profile, required_tests=retained), checks)
    revision = state.get("revision")
    if store is not None:
        _verified_baseline(state)
        key = digest([state["baseline"], state["environment"], checks, retained])
        history = state.get("freeze_history", {})
        compare_baseline(before, [], history.get(key, {}).values())
        remember_baseline(history.setdefault(key, {}), before)
        revision = store.update(state["run"], state["revision"], {"freeze_history": history})["revision"]
        if any("first_observation" in row for row in before):
            raise ValueError("baseline observations disagree")
    observed = {row["id"]: row for row in before}
    if store is not None and state.get("tester_packet") and not state.get("frozen"):
        _replace_rejected_packet(store, {**state, "revision": revision}, profile, frozen, history[key], observed)
    if observed["build"]["status"] != "PASS":
        raise ValueError("baseline build unavailable")
    if project.enabled(profile):
        if observed["tests"]["status"] != "PASS":
            proof = observed["tests"]["evidence"]
            details = [proof["reason"], *proof.get("skipped", [])]
            raise ValueError("baseline tests unavailable: " + ", ".join(details))
        for case in checks:
            row = observed[case["case"]]
            if row["status"] == "BLOCKED":
                reason = row.get("cleanup_error") or row["evidence"].get("reason", "unavailable")
                raise ValueError(f'independent case unavailable on baseline: {row["id"]}: {reason}')
    for item in requirements:
        ids = frozen["covers"].get(item["id"], [])
        if item.get("bugfix"):
            if "failure" in item and item["failure"]["case"] not in ids:
                raise ValueError("bug case not linked")
            if not _bug_reproduced(item, ids, observed):
                raise ValueError("bug not reproduced on original baseline")
        elif item["kind"] == "keep" and item["stage"] == "now":
            if item["proof"] == "project" and item["regression"] not in observed["tests"]["evidence"].get("passed", []):
                raise ValueError("required project test did not pass on B")
            if any(observed[name]["status"] != "PASS" for name in ids):
                raise ValueError("retained guarantee not established on baseline")
    return before, revision


def planned_regressions(requirements, profile):
    deferred = []
    for item in requirements:
        if item["stage"] != "now":
            transfer = profile.get("deferred", {}).get(item.get("regression"))
            if not transfer or transfer["stage"] != item["stage"] or transfer["delay_ms"] <= 0:
                raise ValueError("unapproved deferred test")
            deferred.append({"test": item["regression"], **transfer})
        elif item["kind"] != "retire" and item["proof"] != "inspection":
            if item.get("regression") not in profile["required_tests"]:
                names = ", ".join(profile["required_tests"])
                raise ValueError(f"missing permanent regression in profile. Use the exact name from "
                                 f"contract.required_tests for {item['id']}: {names}")
    return deferred


def freeze(store, state, root, profile, data, *, save_cases=False):
    packet = data["packet"]
    if digest(packet) != state["packet_hash"]:
        raise ValueError("tester response differs from recorded response")
    requirements = project_requirements(data["requirements"], profile)
    pending = state.get("pending_bank")
    if pending:
        if not save_cases or canonical(requirements) != canonical(pending["frozen"]["requirements"]):
            raise Conflict("Repeat freeze with the same requirements and save_cases=true")
        return _publish_bank(store, state, root, profile)
    if snapshot.fingerprint(root, profile=profile) != state["start_tree"]:
        raise Conflict("freeze before editing the project")
    prior, active = replacements(_verified_baseline(state), requirements)
    checks = cases.validate(packet, state["ticket"], requirements, profile)
    deferred = planned_regressions(requirements, profile)
    covers = coverage(requirements, checks, data.get("covers"))
    frozen = {"requirements": requirements, "packet": packet, "covers": covers, "deferred": deferred}
    old = state.get("frozen") or state.get("previous_frozen")
    if old:
        current = {item["id"]: item for item in requirements}
        for item in old["requirements"]:
            revised = current.get(item["id"])
            if canonical(item) != canonical(revised) and not (state["continue_from"] and revised
                    and revised["kind"] in ("change", "retire") and revised.get("basis")):
                raise ValueError("previous requirement missing or changed")
            if canonical(revised) == canonical(item) and item["id"] in old["covers"]:
                previous = [c for c in old["packet"]["cases"] if c["case"] in old["covers"][item["id"]]]
                if any(canonical(c) not in [canonical(check) for check in checks]
                       or c["case"] not in covers[item["id"]] for c in previous):
                    raise ValueError("previous test missing, reassigned or changed")
    if project.enabled(profile):
        approved, _, conflicts = _bank_plan(prior, active, checks, profile)
        if conflicts:
            reason = "reserved historical case name: " + ", ".join(conflicts)
            if state.get("tester_packet") and not state.get("frozen"):
                _retry_packet(store, state, profile, requirements, reason)
            raise ValueError(reason)
    current = state.get("frozen")
    reusable = current and all(canonical(current[k]) == canonical(v) for k, v in frozen.items())
    revision = state["revision"]
    if reusable:
        frozen = current
    else:
        if any(canonical(item) not in [canonical(c) for c in requirements] for item in state["requirements"]):
            raise ValueError("initial requirement missing or changed")
        if project.enabled(profile) or any(c.get("bugfix") or c["kind"] == "keep" for c in requirements):
            frozen["baseline_results"], revision = check_baseline(state, profile, frozen, store)
    if save_cases:
        if not project.enabled(profile):
            raise ValueError("Expected a project profile for saving the bank")
        content = canonical(list(approved.values()))
        expected = snapshot.replacement_fingerprint(root, _BANK, content, profile=profile,
                                                    baseline=state["start_tree"])
        if state["start_tree"] != state["baseline"] and expected != state["start_tree"]:
            raise Conflict("The bank changed before the pause. Restore the approved cases before continuing.")
        pending = {"tree": expected, "frozen": frozen}
        # Only one publication state can authorize edits. This also covers a previous manual freeze.
        state = store.update(state["run"], revision, {"pending_bank": pending, "frozen": None})
        return _publish_bank(store, state, root, profile, content)
    if not reusable:
        store.update(state["run"], revision, {"frozen": frozen})
    return {"tests": digest(frozen), "confirmed_declarations": _confirmed_declarations(frozen)}


def _regression_bank(raw):
    old = decode(raw) if raw is not None else []
    if not isinstance(old, list):
        raise ValueError("invalid regression bank")
    return {digest(item): item for item in old}


def _previous_cases(root, profile, baseline):
    raw = snapshot.project_file(root, _BANK, profile=profile, baseline=baseline)
    return [dict(key=key, case=item["case"], source=item["source"], expect=item["expect"], reason=item["reason"])
            for key, item in _regression_bank(raw).items()]


def replacements(baseline, requirements):
    previous = baseline / _BANK
    prior = _regression_bank(previous.read_bytes() if previous.exists() else None)
    retired = set()
    for item in requirements:
        if item["kind"] not in ("change", "retire"):
            continue
        for key in item["replaces"]:
            if key not in prior or key in retired or not item["basis"].strip():
                raise ValueError("unapproved removal of permanent scenario")
            retired.add(key)
    return prior, set(prior) - retired


def _bank_plan(prior, active, checks, profile):
    """Use the same approved set and replay names at freeze and check."""
    fresh = {digest(item): item for item in checks}
    approved = {key: item for key, item in prior.items() if key in active}
    approved.update(fresh)
    if len(approved) > 256:
        raise ValueError("invalid regression bank")
    names = {case["case"] for case in checks}
    extra = []
    conflicts = []
    for index, (key, case) in enumerate(prior.items()):
        if key not in active or key in fresh:
            continue
        name = f"previous-{index}"
        if name in names:
            conflicts.append(name)
        cases.authorize(case, profile)
        extra.append(dict(case, case=name))
    return approved, extra, conflicts


def _publish_bank(store, state, root, profile, content=None):
    """Retry only the original tree or its exact approved successor, including HEAD and index."""
    from gate.client import require_client

    require_client(store.database.parent, state["session"], root, required=profile.get("managed", False))
    pending = state["pending_bank"]
    frozen = pending["frozen"]
    baseline = _verified_baseline(state)
    current = snapshot.fingerprint(root, profile=profile)
    if current == state["start_tree"] and current != pending["tree"]:
        if content is None:
            prior, active = replacements(baseline, frozen["requirements"])
            approved, _, _ = _bank_plan(prior, active, frozen["packet"]["cases"], profile)
            content = canonical(list(approved.values()))
        with tempfile.TemporaryDirectory(dir=root.parent) as work:
            staged = Path(work) / _BANK
            staged.write_bytes(content)
            if snapshot.fingerprint(root, profile=profile) != current:
                raise Conflict("Project changed before saving regression cases")
            os.replace(staged, root / _BANK)
        current = snapshot.fingerprint(root, profile=profile)
    if current != pending["tree"]:
        raise Conflict("Project changed during bank publication")
    store.update(state["run"], state["revision"], {"frozen": frozen, "pending_bank": None})
    return {"tests": digest(frozen), "saved_cases": _BANK, "confirmed_declarations": _confirmed_declarations(frozen)}


def permanent_cases(baseline, tree, checks, profile, requirements=()):
    """Keep the original observations as executable regression data across sessions."""
    prior, active = replacements(baseline, requirements)
    approved, extra, conflicts = _bank_plan(prior, active, checks, profile)
    if conflicts:
        raise ValueError("reserved historical case name")
    current = tree / _BANK
    saved = decode(current.read_bytes()) if current.exists() else []
    if not isinstance(saved, list) or len(saved) > 256:
        raise ValueError("invalid regression bank")
    actual = {digest(item) for item in saved}
    if approved.keys() - actual:
        raise ValueError("missing permanent cases in timmy_regressions.json")
    if actual - approved.keys() or len(actual) != len(saved):
        raise ValueError("unapproved permanent case")
    return extra


def compare_baseline(before, results, original, protected=()):
    """Preserve the first observations and reject changes on identical inputs."""
    initial = {r["id"]: r for r in before}
    if original:
        for first in original:
            if first["id"] not in initial:
                raise ValueError("incomplete check results on baseline")
            repeated = initial[first["id"]]
            if "first_observation" in first:
                initial[first["id"]] = first
                before[before.index(repeated)] = first
                continue
            current = baseline_observation(repeated)
            if not measured(first) or not measured(current):
                continue
            if baseline_identity(first) != baseline_identity(repeated):
                repeated["first_observation"] = first
                repeated["status"] = "BLOCKED"
                repeated["reason"] = "baseline observations disagree"
    for result in results:
        old = initial.get(result["id"])
        if not old:
            continue
        if old["status"] == "BLOCKED" and not old.get("first_observation"):
            result.setdefault("candidate_status", result["status"])
            result["status"] = "BLOCKED"
            result["baseline_unavailable"] = True
            continue
        if old.get("first_observation"):
            result.setdefault("candidate_status", result["status"])
            result["status"] = "BLOCKED"
            result["baseline_conflict"] = True
        if result["id"] == "tests" and isinstance(result["evidence"], dict):
            _compare_go_tests(old["evidence"], result["evidence"])
        if old["status"] == result["status"] == "FAIL" and baseline_identity(old) == baseline_identity(result):
            if result["id"] == "tests" and isinstance(result["evidence"], dict):
                diagnostics = result["evidence"].get("diagnostics")
                if diagnostics is not None and not diagnostics:
                    continue
            result["also_failed_on_baseline"] = True
        if result["id"] == "tests" and result["status"] == "PASS":
            if "discovered" not in old["evidence"] or "discovered" not in result["evidence"]:
                result["status"] = "BLOCKED"
                result["baseline_unavailable"] = True
                continue
            names = set(old["evidence"]["discovered"]) | set(protected)
            missing = names - set(result["evidence"]["discovered"])
            if missing:
                result["status"] = "BLOCKED"
                result["missing_tests"] = sorted(missing)


def _compare_go_tests(original, candidate):
    from gate import go_cli

    if "diagnostics" not in candidate or not isinstance(original, dict):
        return
    comparisons = candidate.setdefault("test_comparison", {})
    for package in original.get("package_dirs", {}):
        comparisons.update(go_cli.compare_tests(candidate, original, package))


def _confirmed_declarations(frozen, before=None, *, field="missing_symbols"):
    """Report the same public declarations at registration and during baseline replay."""
    if before is None:
        before = frozen.get("baseline_results")
        if before is None:
            return {}
    original = {row["id"]: row for row in before}
    confirmed = {}
    for item in frozen["requirements"]:
        if item["kind"] not in ("add", "change") or item.get("bugfix") or item["proof"] != "process":
            continue
        symbols = confirmed.setdefault(item["regression"], set())
        for case in frozen["covers"][item["id"]]:
            row = original[case]
            if row["status"] == "FAIL":
                symbols.update(row["evidence"].get(field, ()))
    return {name: sorted(symbols) for name, symbols in confirmed.items()}


def _confirm_declarations(frozen, before, results, profile):
    """A missing API must be visible to the independent caller and to the named test."""
    tests = next(row for row in results if row["id"] == "tests")
    if tests["status"] != "PASS":
        return
    replay = tests["evidence"].get("baseline_regression", {}).get("evidence", {})
    missing = replay.get("missing_declarations")
    if not missing:
        return
    go = profile.get("language") == "go"
    confirmed = _confirmed_declarations(frozen, before, field="declaration_keys" if go else "missing_symbols")
    unconfirmed = {}
    for name, symbols in missing.items():
        # A Go name alone cannot identify an import or a member of a particular type.
        keys = replay.get("declaration_keys", {}).get(name, []) if go else symbols
        extra = set(keys).difference(confirmed.get(name, ())) if len(keys) == len(symbols) else set(symbols)
        if extra:
            unconfirmed[name] = sorted(extra)
    if unconfirmed:
        tests["status"] = "BLOCKED"
        tests["evidence"].update(reason="missing API not confirmed by an independent case",
                                 unconfirmed_declarations=unconfirmed)


def _candidate_tests(state, profile, baseline, tree):
    from gate import go_cli, python_cli

    pattern = {"go": go_cli.TEST_FILES, "python": python_cli.TEST_FILES}[profile["language"]]
    protected = snapshot.test_files(baseline, pattern)
    protected.update(state.get("protected_files", {}))
    files = snapshot.test_files(tree, pattern)
    for name, fingerprint in protected.items():
        if files.get(name) != fingerprint:
            raise ValueError(f"existing test changed ({name}), review and approve the new baseline")
    return files


def _regression_names(frozen):
    return [item["regression"] for item in frozen["requirements"]
            if (item["kind"] in ("add", "change") or item.get("bugfix"))
            and item["stage"] == "now" and item["proof"] != "inspection"]


def _run_project_tests(tree, profile, baseline, state, files, cases):
    from gate import runner

    regressions = _regression_names(state["frozen"])
    replay_files = files
    options = {}
    if profile["language"] == "go":
        options["baseline_history"] = state.get("baseline_history", {})
        if regressions and state.get("replay_paths"):
            replay_files = {path: files[path] for path in state["replay_paths"]}
            options["replay_paths"] = replay_files.keys()
    results = runner.run(tree, profile, cases, baseline=baseline, regressions=regressions, **options)
    replay_key = digest([state["baseline"], environment_hash(profile), replay_files, regressions])
    replay_paths = sorted(replay_files) if profile["language"] == "go" and regressions else []
    return results, replay_key, replay_paths


def preview(directory, state, root, profile, *, go_test=None):
    """Run draft tests on a private copy without committing a check or a review snapshot."""
    from gate import runner

    if not project.enabled(profile) or not state.get("frozen") or state["pause"]:
        raise ValueError("preview requires a frozen project")
    if state["attempt"] and profile["language"] != "go":
        raise ValueError("draft preview is only available before the first check")
    with tempfile.TemporaryDirectory(dir=directory) as work:
        tree = Path(work) / "draft"
        candidate = snapshot.capture(root, tree, profile=profile)
        baseline = _verified_baseline(state)
        files = _candidate_tests(state, profile, baseline, tree)
        frozen = state["frozen"]
        if go_test is None:
            results, _, _ = _run_project_tests(tree, profile, baseline, state, files, [])
            _confirm_declarations(frozen, frozen["baseline_results"], results, profile)
        else:
            results = [runner.preview_go_test(tree, profile, baseline, go_test)]
        if (snapshot.fingerprint(root, profile=profile) != candidate
                or environment_hash(profile_for(directory, root)) != state["environment"]
                or Store(directory, create=False).read(state["run"])["revision"] != state["revision"]):
            raise Conflict("preview inputs changed during execution")
    expected = ["build", "tests"] if go_test is None else ["tests"]
    if [row["id"] for row in results] != expected:
        raise ValueError("incomplete preview")
    statuses = {row["status"] for row in results}
    status = "BLOCKED" if "BLOCKED" in statuses else "FAIL" if "FAIL" in statuses else "PASS"
    scope = "packages" if go_test is None else "selected"
    return {"status": status, "preview": True, "scope": scope, "results": results, "next": "check"}


def check(store, state, root, profile):
    from gate.runner import run

    if not state.get("frozen"):
        raise ValueError("freeze before check")
    frozen = state["frozen"]
    environment = environment_hash(profile)
    candidate = snapshot.fingerprint(root, profile=profile)
    key = check_key(state, candidate, environment)
    baseline = _verified_baseline(state)
    if accepted(state, candidate, environment):
        result = state["result"]
        if store.review_current(state):
            return result
    attempt = store.begin(state["run"], state["revision"], key)
    checks = frozen["packet"]["cases"]
    required = ["build", "tests"] + [case["case"] for case in checks]
    tree = store.database.parent / f"review-{state['run']}-{attempt['attempt']}"
    if snapshot.capture(root, tree, profile=profile) != candidate:
        raise Conflict("candidate changed before execution")
    copy = snapshot.copy_digest(tree)
    paths = snapshot.changed_paths(baseline, tree)
    files = _candidate_tests(state, profile, baseline, tree)
    extra = permanent_cases(baseline, tree, checks, profile, frozen["requirements"])
    required.extend(c["case"] for c in extra)
    results, replay_key, replay_paths = _run_project_tests(tree, profile, baseline, state, files, checks + extra)
    for row in results:
        if row["id"] != "tests" or not isinstance(row["evidence"], dict):
            continue
        replay = row["evidence"].get("baseline_regression")
        if replay:
            prior = state.get("baseline_history", {}).get(replay_key, {}).values()
            observations = [replay]
            compare_baseline(observations, [], prior)
            row["evidence"]["baseline_regression"] = observations[0]
            if "first_observation" in observations[0]:
                row["status"] = "BLOCKED"
                row["baseline_conflict"] = True
    before = frozen.get("baseline_results")
    if before is None or extra or any(row["status"] == "BLOCKED" for row in before):
        baseline_profile = dict(profile, required_tests=frozen.get("baseline_tests", []))
        before = run(baseline, baseline_profile, checks + extra)
    baseline_key = digest([state["baseline"], environment, checks + extra, frozen.get("baseline_tests", [])])
    previous = state.get("baseline_history", {}).get(baseline_key, {}).values()
    if not previous:
        previous = frozen.get("baseline_results")
    compare_baseline(before, results, previous, state.get("protected_tests", ()))
    if project.enabled(profile):
        _confirm_declarations(frozen, before, results, profile)
    if snapshot.copy_digest(tree) != copy:
        raise Conflict("review snapshot changed during execution")
    if (snapshot.fingerprint(root, profile=profile) != candidate
            or environment_hash(profile_for(store.database.parent, root)) != environment):
        raise Conflict("inputs changed during execution")
    if sorted(r["id"] for r in results) != sorted(required):
        raise ValueError("incomplete check results")
    if any(r["status"] not in ("PASS", "FAIL", "BLOCKED") or not r["evidence"] for r in results):
        raise ValueError("invalid results")
    statuses = {r["status"] for r in results}
    status = "BLOCKED" if "BLOCKED" in statuses else "FAIL" if "FAIL" in statuses else "PASS"
    covers = frozen["covers"]
    obligations = {item["id"]: {"proof": item["proof"], "stage": item["stage"],
                                 "regression": item.get("regression"), "cases": covers.get(item["id"], [])}
                   for item in frozen["requirements"] if item["kind"] != "retire"}
    result = dict(status=status, run=state["run"], key=key, attempt=attempt["attempt"], test_files=files,
                  obligations=obligations,
                  covers=covers, baseline_key=baseline_key, baseline_results=before, replay_key=replay_key,
                  historical=[c["case"] for c in extra],
                  baseline_path=state["base_path"], candidate_path=str(tree), candidate_copy=copy,
                  inputs=dict(candidate=candidate, environment=environment, base=state["baseline"],
                              requirements=digest(frozen["requirements"]), tests=digest(checks)),
                  required=required, results=results, paths=paths, stage="now", deferred=frozen["deferred"],
                  inspection=[c for c in frozen["requirements"] if c.get("proof") == "inspection"])
    if replay_paths:
        result["replay_paths"] = replay_paths
    _verified_baseline(state)
    completed = store.finish(state["run"], attempt["revision"], attempt["attempt"], key, result)
    return completed["result"]


def cli_registration_step(state):
    """Return only the inputs for the next CLI operation on this assignment."""
    ticket = state.get("ticket")
    if not ticket:
        return {"next": "begin"}
    # A fresh tester leaves only a hash. A continuation can reuse a frozen packet.
    packet_hash = state.get("packet_hash")
    if packet_hash and not state.get("packet_agent"):
        previous = state.get("previous_frozen")
        if (not state["continue_from"] or not previous or digest(previous["packet"]) != packet_hash
                or previous["packet"]["assignment"] != ticket
                or canonical(previous["requirements"]) != canonical(state["requirements"])):
            return {"reason": "Previous packet does not match the current registration"}
        return {"next": "freeze", "data": {key: previous[key] for key in ("packet", "requirements", "covers")}}

    inputs = {"requirements": state["requirements"]}
    if state["continue_from"]:
        inputs["continue_from"] = state["continue_from"]
    if state.get("failed_ticket") == ticket:
        inputs.update(replace_ticket=ticket, reason="Тестировщик не вернул пакет по выданному билету.")
        return {"next": "replace_ticket", "data": inputs}
    return {"next": "freeze" if packet_hash else "spawn_tester", "ticket": ticket, **inputs}


def execute(directory, root, action, run_id, data, *, save_cases=False):
    profile = profile_for(directory, root)
    if action == "doctor":
        import yaml
        from gate.client import verify_files
        Store.check_existing(directory)
        manifest = directory / "installation.json"
        if manifest.is_file():
            verify_files(decode(manifest.read_bytes()))
        docker = shutil.which("docker")
        if not docker:
            raise ValueError("Docker CLI unavailable")
        try:
            server = subprocess.run([docker, "version", "--format", "{{.Server.Version}}"],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError("Docker server unavailable") from error
        if server.returncode or not server.stdout.strip():
            raise ValueError("Docker server unavailable")
        return {"status": "PASS", "profile": digest(profile), "yaml": yaml.__version__,
                "docker": docker, "scope": "local configuration only",
                "unverified": ["events", "agent isolation", "image availability"]}
    if not re.fullmatch("[0-9a-f]{32}", run_id or ""):
        raise ValueError("invalid run identifier")
    if action == "receipt":
        from gate.persistence import receipt
        return receipt(directory, root, run_id)
    store = Store(directory, create=False)
    state = store.read(run_id)
    if state["root"] != str(root) or state["environment"] != environment_hash(profile):
        raise Conflict("wrong project or profile")
    if action == "status":
        if state["pause"]:
            return state["pause"]
        if state["result"]:
            if (state["result"]["inputs"]["candidate"] != snapshot.fingerprint(root, profile=profile)
                    or not store.review_current(state)):
                raise Conflict("candidate or review material changed")
            return state["result"]
        if state.get("frozen"):
            frozen = state["frozen"]
            return {"status": "BLOCKED", "next": "check", "cases": frozen["packet"]["cases"],
                    "confirmed_declarations": _confirmed_declarations(frozen)}
        # Show only this run's public inputs. Other registry entries and local
        # configuration are not part of the task given to the author.
        fields = ("language", "adapter", "fixture", "public_interface", "allowed_args",
                  "required_tests", "deferred", "inspections", "client_entries")
        contract = {name: profile[name] for name in fields if name in profile}
        if project.enabled(profile):
            contract["entry"] = profile["entry"]
            contract["max_client_bytes"] = project.MAX_CLIENT_BYTES
            if not state.get("ticket"):
                previous = _previous_cases(root, profile, state["baseline"])
                if previous:
                    contract["previous_cases"] = previous
        if profile.get("transport") == "mcp":
            step = {"next": "freeze" if state.get("packet_hash") else "begin"}
            if state.get("pending_bank"):
                step["data"] = {"save_cases": True}
            if state.get("clarification"):
                step.update(state["clarification"])
        else:
            step = cli_registration_step(state)
        return {"status": "BLOCKED", "contract": contract, **step}
    if action == "begin":
        return {"status": "PASS", **begin(store, state, root, data)}
    if action == "freeze":
        return {"status": "PASS", **freeze(store, state, root, profile, data, save_cases=save_cases)}
    if action == "pause":
        if state.get("pending_bank"):
            raise Conflict("Finish saving the approved bank through freeze first")
        if not state.get("base_path"):
            raise ValueError("begin before pause")
        requirements = (state.get("frozen") or state)["requirements"]
        if data["requirement"] not in {item["id"] for item in requirements}:
            raise ValueError("unknown requirement for pause")
        tree = snapshot.fingerprint(root, profile=profile)
        paused = store.pause(run_id, state["revision"], data["requirement"], data["question"], tree)
        return paused["pause"]
    return check(store, state, root, profile)


def run_status(directory, root, run):
    """Report the check and its review together in both the CLI and MCP."""
    from gate.persistence import review_status

    store = Store(directory, create=False)
    state = store.read(run)
    if state["root"] != str(root):
        raise Conflict("wrong project")
    review = review_status(directory, state["session"], run)
    if review["completion"] == "READY" and state["result"]:
        # READY already verified the live inputs for this exact revision.
        result = state["result"]
    else:
        try:
            result = execute(directory, root, "status", run, {})
        except Conflict as error:
            result = {"status": "STALE", "reason": str(error)[:240], "next": "check"}
    if state["revision"] != store.read(run)["revision"]:
        raise Conflict("attempt changed while reading status")
    blocked = review["completion"] in {"BLOCKED", "DISPUTED"}
    if blocked or review["busy"] or review["completion"] == "PENDING":
        if "contract" in result:
            # Withhold the entire registration step until the caller can act on it.
            result = {"status": result["status"], "contract": result["contract"]}
        result.pop("next", None)
        if not blocked:
            result["next"] = "wait"
    return {**result, "review": review}


def answer_question(question):
    with open("/dev/tty", "r+") as terminal:
        print(question, file=terminal, flush=True)
        return terminal.readline(65537)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["client", "doctor", "begin", "freeze", "check", "pause", "status", "receipt"])
    parser.add_argument("--run")
    parser.add_argument("--codex")
    parser.add_argument("--interactive", action="store_true")
    args = parser.parse_args()
    if args.interactive and args.action != "client":
        parser.error("--interactive requires client")
    try:
        if args.action == "client":
            from gate.client import run_session
            prompt = sys.stdin.buffer.read(65537)
            if len(prompt) > 65536 or not args.codex or args.run:
                raise ValueError("Expected --codex and a bounded request")
            result = run_session(Path.home() / ".cache/timmy-review", Path.cwd(), args.codex, prompt.decode(),
                                 answer=answer_question if args.interactive else None)
            print(canonical(result).decode())
            return {"PASS": 0, "ANSWER": 0, "REVIEWED": 0, "PAUSED": 5}.get(result["status"], 2)
        raw = sys.stdin.buffer.read(65537) if args.action in ("begin", "freeze", "pause") else b"{}"
        if len(raw) > 65536:
            raise ValueError("input too large")
        data = decode(raw)
        directory = Path.home() / ".cache/timmy-review"
        root = Path.cwd()
        if args.action not in ("doctor", "status", "receipt") and profile_for(directory, root).get("transport") == "mcp":
            raise ValueError("This profile requires the Quality Gate MCP tool")
        if args.action == "status":
            result = run_status(directory, root, args.run)
        else:
            result = execute(directory, root, args.action, args.run, data)
    except Conflict as error:
        result = {"status": "STALE", "reason": str(error)}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, ImportError, RecursionError) as error:
        result = {"status": "BLOCKED", "reason": str(error)[:240]}
    print(canonical(result).decode())
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2, "STALE": 3, "DISPUTED": 4, "PAUSED": 5}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
