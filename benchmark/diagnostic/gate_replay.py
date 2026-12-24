"""Replay a registered public gate population once, without model generation."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

import diagnostic
import audit_assertions
import dynamic_v5
import feedback_inputs
import feedback_run
import gate
import gate_calibration
import gate_file_query
import gate_inputs
import gate_metrics
import gate_portfolio
import gate_resume
import public_witness
import public_witness_bank
import slop
import witness_methods_bank
import witness_methods_execution


ROOT = Path(__file__).resolve().parent
EXTRAS = {"Q4.count": ("scb-file-query-tool", gate_file_query.propose),
          "Q5.resume": ("scb-dynamic-buffer", gate_resume.propose)}


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    return diagnostic.record(path, value)


def _cached_receipt(path, registration, callback, *, bind_stand=True):
    """Bind the saved result and its content to the registered input."""
    scope = None
    for parent in path.parents:
        # The replay lock and registration belong to the same output root.
        if (parent / ".run.lock").is_file() and (parent / "registration.json").is_file():
            scope = {"run": feedback_run.fingerprint(diagnostic.read(parent / "registration.json"))}
            stand = parent / "preflight.json"
            if bind_stand and path != stand and stand.is_file():
                receipt = diagnostic.read(stand)
                if receipt["payload_sha256"] != feedback_run.fingerprint(receipt["payload"]):
                    raise ValueError("Stand receipt mismatch")
                scope["stand"] = receipt["payload_sha256"]
            break
    input_digest = feedback_run.fingerprint([scope, registration])

    def execute():
        payload = callback()
        return {"input_sha256": input_digest, "payload_sha256": feedback_run.fingerprint(payload),
                "payload": payload}

    receipt = diagnostic.read(path) if path.exists() else _save(path, execute())
    if (not isinstance(receipt, dict) or receipt.get("input_sha256") != input_digest
            or receipt.get("payload_sha256") != feedback_run.fingerprint(receipt.get("payload"))):
        raise ValueError("Result receipt mismatch")
    return receipt["payload"]


def _draft_receipt(identity, pair, value):
    result = {"row": list(gate_metrics.row_key(identity)),
              "input": feedback_run.fingerprint(pair), "check": feedback_run.fingerprint(value)}
    if "contract_fingerprint" in identity:
        result["registered_identity"] = feedback_run.fingerprint(identity)
    return result


def _reference_binding(files, context):
    assets = context.get("assets") or {}
    return {"files": feedback_run.fingerprint(files),
            "context": {key: value for key, value in context.items() if key != "assets"},
            "assets": {name: hashlib.sha256(value).hexdigest() for name, value in assets.items()}}


def _registration(plan):
    result = {"plan": plan, "python": sys.version,
            "runner": {path.name: _sha(path) for path in sorted(ROOT.glob("*.py"))},
            "clarifications": {path.name: _sha(path) for path in sorted(ROOT.glob("slop_clarifications_v*.json"))},
            "environment": {key: os.environ.get(key) for key in
                            ("TIMMY_SCB_SOURCE", "TIMMY_DIAGNOSTIC_SOURCES", "TIMMY_SCB_IMAGE",
                             "TIMMY_SCB_PILOT_NATIVE")}}
    if any(dataset.get("coverage_version") == gate_portfolio.VERSION for dataset in plan["datasets"]):
        result["coverage_documents"] = {name: _sha(ROOT / name) for name in
                                        ("quality_gate_coverage_plan.md", "quality_gate_coverage_tasks.md")}
        if any(dataset.get("coverage_seventh") for dataset in plan["datasets"]):
            result["coverage_documents"]["quality_gate_coverage_spec.md"] = _sha(ROOT / "quality_gate_coverage_spec.md")
    return result


@contextmanager
def _conditions(version):
    key = "TIMMY_SCB_CLARIFICATIONS"
    previous = os.environ.get(key)
    if version:
        os.environ[key] = version
    else:
        os.environ.pop(key, None)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def _families(plan):
    families = {"default", "dynamic_buffer"}
    if any(row["kind"] == "new" and "scb-test-translator" in row["tasks"]
           for row in plan["datasets"]):
        families.add("test_translator")
    return families


def _preflight(families):
    import gate_l_stand

    static = gate_l_stand.static_tool_receipt()
    with _conditions(None):
        source = slop.verify_source()
        images = slop.pin_images(True, families=families)
        result = subprocess.run([sys.executable, "-B", str(ROOT / "stand_check.py")],
                                cwd=ROOT, capture_output=True, text=True, timeout=600)
        if result.returncode:
            raise RuntimeError("Stand check failed")
    return {"source": source, "images": images, "stand": "passed", "static": static}


def _row(pair, source, component, check, applicable=True, reason=None):
    return {**{field: pair[field] for field in gate_metrics.D_FIELDS},
            "source": source, "component": component, "check": check,
            "applicable": applicable, "reason": reason}


def _signal(public, phase, stable):
    return {"id": gate_metrics.evidence_id(public, phase), "phase": phase,
            "stable": stable, "public": public}


def _command_fact(check):
    argv, expect, exit_code = (check.get(key) for key in ("argv", "expect", "exit"))
    if (not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv)
            or type(exit_code) is not int or (type(expect) is not int and expect != "nonzero")):
        return None
    if exit_code == expect or (expect == "nonzero" and exit_code != 0):
        return None
    return {"property": "command exit", "input": {"argv": argv},
            "expected": expect, "observed": exit_code}


def _base_signals(attempts):
    by_attempt = []
    for attempt in attempts:
        public = attempt["public"]
        facts = {}
        for field in ("syntax", "import", "static", "build", "commands"):
            checks = public.get(field, [])
            if isinstance(checks, dict):
                checks = [checks]
            for check in checks:
                if check.get("status") != "caught":
                    continue
                fact = _command_fact(check) if field == "commands" else None
                structured = fact is not None
                if not structured:
                    fact = {"property": field, "message": json.dumps(check, sort_keys=True)}
                signal = _signal(fact, "execution", False)
                facts[signal["id"]] = (signal, structured)
        by_attempt.append(facts)
    signals = {}
    for facts in by_attempt:
        for identity, (signal, structured) in facts.items():
            signal["stable"] = structured and len(by_attempt) == 2 and all(identity in row for row in by_attempt)
            signals[identity] = signal
    return list(signals.values())


def _capture_base(identity, pair, folder):
    def attempt(number):
        def execute():
            started = time.monotonic()
            public = feedback_inputs.public_feedback({**pair, "witnesses": []})
            return {"public": public, "seconds": time.monotonic() - started}
        return _cached_receipt(folder / f"attempt-{number}.json",
                               [_draft_receipt(identity, pair, None), number], execute)

    first = attempt(1)
    public = first["public"]
    caught = feedback_inputs.base_signal(public)
    attempts = [first]
    if caught and feedback_inputs.has_program(pair["input"]["draft_files"], pair["input"]["draft_invalid"]):
        attempts.append(attempt(2))
    if public.get("entry") == "missing" or public.get("submission", {}).get("valid") is False:
        fact = {"property": "submission", "expected": "valid entry point", "observed": "missing or invalid"}
        signals = [_signal(fact, "execution", True)]
    else:
        signals = _base_signals(attempts)
    statuses = []
    for attempt in attempts:
        feedback = attempt["public"]
        statuses.extend(feedback.get(field, {}).get("status") for field in ("syntax", "import"))
        statuses.extend(check["status"] for name in ("static", "build", "commands") for check in feedback.get(name, []))
    uncertainty = any(state in statuses for state in ("timeout", "inconclusive", "unrunnable"))
    status = "caught" if caught else next(
        (state for state in ("timeout", "inconclusive", "unrunnable") if state in statuses), "ok")
    return {**identity, "status": status, "observed": caught, "uncertain": uncertainty,
            "signals": signals, "seconds": sum(a["seconds"] for a in attempts),
            "executions": len(attempts), "attempts": attempts}


def _capture_witness(identity, pair, witness, labels, folder):
    files = pair["input"]["draft_files"]
    context = feedback_inputs.draft_context(pair)

    def attempt(number):
        def execute():
            started = time.monotonic()
            verdict, = public_witness.evaluate(files, context, [witness], required_labels=set(labels))
            return {"verdict": verdict, "seconds": time.monotonic() - started}
        return _cached_receipt(folder / f"attempt-{number}.json",
                               [_draft_receipt(identity, pair, (witness, sorted(labels))), number], execute)

    return gate_calibration.observe(identity, files, context, witness, set(labels), run_attempt=attempt)


def _capture_method(identity, pair, witness, folder, *, policy=None):
    files = pair["input"]["draft_files"]
    context = feedback_inputs.draft_context(pair)

    def attempt(number):
        if "contract_fingerprint" in identity:
            digest = feedback_run.fingerprint([pair, witness])
            path = folder.parent / "method-attempts" / digest / f"attempt-{number}.json"
            registration = [digest, number]
        else:
            path = folder / f"attempt-{number}.json"
            registration = [_draft_receipt(identity, pair, witness), number]
        return _cached_receipt(path, registration, lambda:
                               witness_methods_execution.execute_once(files, context, witness))

    cell = witness_methods_execution.run_cell(files, context, {"status": "ready", "witness": witness},
                                              run_attempt=attempt, comparison_policy=policy)
    result = {"method": witness["id"], **cell}
    first = result.get("attempts", [result])[0]
    signals = []
    for signal in result["signals"]:
        phase = signal["class"]
        public = {field: signal[field] for field in
                  ("phase", "step", "property", "requirement", "input", "expected", "observed", "message")
                  if field in signal}
        if "contract_fingerprint" in identity:
            input_data = identity.get("public_input")
            public["input"] = {"operation": public.get("input"),
                               **({"data": input_data} if input_data is not None else {"script": witness["code"]})}
            public["message"] = witness.get("description", witness["requirement"])
        signals.append(_signal(public, phase, result["stable"]))
    return {**identity, "status": result["status"], "observed": result["stable"],
            "signals": signals, "seconds": result.get("seconds", 0),
            "executions": len(result.get("attempts", [first])), "trace": result}


def _legacy_work(pair, bank, *, include_extras=True):
    yield _row(pair, "base", "public", "ordinary"), "base", None
    for witness in bank.get("witnesses", []):
        yield _row(pair, "base", "witness:" + witness["id"], witness["id"]), "witness", (witness, [])
    for witness in bank.get("model_witnesses", []):
        if witness["id"].startswith("model-contract-"):
            yield _row(pair, "base", "model:" + witness["id"], witness["id"]), "witness", (witness, [])
        elif witness["id"].startswith("model-hypothesis-"):
            yield _row(pair, "hypothesis", "model:" + witness["id"], witness["id"]), "witness", (witness, [])
    for witness in bank.get("method_witnesses", []):
        yield _row(pair, "base", witness["id"], witness["id"]), "method", witness
    if not include_extras:
        return
    for component in EXTRAS:
        extra = bank["extras"][component]
        if extra["status"] == "accepted":
            yield _row(pair, "extra", component, extra["witness"]["id"]), "witness", (
                extra["witness"], extra["required_labels"])
        else:
            yield _row(pair, "extra", component, component,
                       extra["status"] != "not_applicable", extra["reason"]), "none", None


def _work(pair, bank):
    if "contract" not in bank:
        yield from _legacy_work(pair, bank)
        return
    material = bank["contract"]
    active_requirements = pair["prior_specs"] + pair["input"]["requirements"][-1:]
    if (material["requirements"] != active_requirements or material["task_id"] != pair["task_id"]
            or material["checkpoint"] != pair["checkpoint"]):
        raise ValueError("Registered contract differs from draft public conditions")
    for identity, kind, value in _legacy_work(pair, bank, include_extras=False):
        lineage = bank.get("control_lineage", {}).get(identity["component"], {})
        yield {**gate_portfolio.bind_row(identity, material), **lineage}, kind, value
    for rejected in bank.get("rejected", []):
        component = rejected.get("component", rejected["id"])
        identity = _row(pair, "base", component, rejected["id"], True, rejected["reason"])
        lineage = bank.get("control_lineage", {}).get(component, {})
        yield {**gate_portfolio.bind_row(identity, material, admitted=False), **lineage}, "none", None
    for component, entry in gate_portfolio.registered_rows(bank["extras"]):
        status = entry["status"]
        source = "hypothesis" if status == "hypothesis" else "base" if component == "M0.commands" else "extra"
        admitted = status == "accepted"
        applicable = status != "not_applicable"
        labels = entry.get("required_labels", [])
        identity = _row(pair, source, component, entry["check"], applicable, entry.get("reason"))
        identity = gate_portfolio.bind_row(identity, material, properties=labels,
                                           admitted=admitted, carried=entry.get("carried", False))
        if "public_input" in entry:
            identity["public_input"] = entry["public_input"]
        for field in ("precondition_labels", "answer_labels"):
            if field in entry:
                identity[field] = entry[field]
        if "command_binding" in entry:
            identity["command_binding"] = entry["command_binding"]
        if "supersedes" in entry:
            identity["supersedes"] = entry["supersedes"]
        if "origin_contract_sha256" in entry:
            identity.update(origin_stage=entry["origin_stage"], scenario_fingerprint=entry["fingerprint"],
                            origin_contract_sha256=entry["origin_contract_sha256"])
            if "history_id" in entry:
                identity["history_id"] = entry["history_id"]
        if admitted and entry.get("kind") == "legacy_witness":
            yield identity, "witness", (entry["witness"], [])
        elif admitted and "policy" in entry:
            yield identity, "method_policy", (entry["witness"], entry["policy"])
        elif admitted and entry.get("kind") == "method":
            yield identity, "method", entry["witness"]
        elif (admitted or source == "hypothesis") and "witness" in entry:
            yield identity, "witness", (entry["witness"], labels)
        else:
            yield identity, "none", None


def capture_row(identity, pair, kind, value, folder):
    if kind == "none" or not identity["applicable"] or (kind != "base" and not feedback_inputs.has_program(
            pair["input"]["draft_files"], pair["input"]["draft_invalid"])):
        result = {**identity, "status": "not_run", "observed": False, "signals": [],
                  "seconds": 0, "executions": 0}
        if "contract_fingerprint" in identity and not result.get("reason"):
            result["reason"] = "no valid entry point" if kind != "none" else "scenario not admitted"
        return result
    if kind == "base":
        return _capture_base(identity, pair, folder)
    if kind == "method":
        return _capture_method(identity, pair, value, folder)
    if kind == "method_policy":
        witness, policy = value
        return _capture_method(identity, pair, witness, folder, policy=policy)
    return _capture_witness(identity, pair, *value, folder)


def capture_population(output, pairs, bank, *, jobs=1, capture=capture_row):
    """Cache each registered observation, and preserve chain order per worker."""
    plan, chains = [], {}
    for pair in sorted(pairs, key=gate_metrics.draft_key):
        task, stage = pair["task_id"], str(pair["checkpoint"])
        work = list(_work(pair, bank[task][stage]))
        plan.extend(identity for identity, _, _ in work)
        chain = (pair["dataset"], task, pair["profile"], pair["repeat"])
        chains.setdefault(chain, []).append((pair, work))
    keys = [gate_metrics.row_key(row) for row in plan]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate planned observation")
    _save(output / "planned.json", plan)

    def run_chain(entries):
        results = []
        for pair, work in entries:
            shared, raw_methods = {}, {}
            for identity, kind, value in work:
                path = output / "rows" / feedback_run.fingerprint(gate_metrics.row_key(identity))
                receipt = _draft_receipt(identity, pair, value)
                _save(path / "identity.json", receipt)
                execution_key = None
                if "contract_fingerprint" in identity and kind == "witness":
                    execution_key = feedback_run.fingerprint([identity["contract_fingerprint"], identity["source"], value,
                                                               identity.get("public_input")])
                owner = shared.get(execution_key)

                def execute():
                    if owner is None:
                        observation = capture(identity, pair, kind, value, path)
                    else:
                        observation = {**owner, **identity, "seconds": 0, "executions": 0,
                                       "shared_execution": list(gate_metrics.row_key(owner))}
                    if kind == "method_policy" and feedback_run.fingerprint(value[0]) in raw_methods:
                        raw_owner = raw_methods[feedback_run.fingerprint(value[0])]
                        observation.update(seconds=0, executions=0,
                                           shared_execution=list(gate_metrics.row_key(raw_owner)))
                    return gate_portfolio.bind_observation(identity, observation)

                try:
                    result = _cached_receipt(path / "observation.json", receipt, execute)
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    # Preserve the failed attempt. No completed observation is
                    # written, so a resumed run can fill just this missing row.
                    index = len(list(path.glob("environment-error-*.json")))
                    _save(path / f"environment-error-{index}.json", {"type": type(error).__name__})
                    continue
                if gate_metrics.row_key(result) != gate_metrics.row_key(identity):
                    raise ValueError("Observation identity mismatch")
                results.append(result)
                if execution_key is not None and owner is None:
                    shared[execution_key] = result
                if kind == "method" and result["executions"]:
                    raw_methods[feedback_run.fingerprint(value)] = result
        return results

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        observations = [row for result in pool.map(run_chain, chains.values()) for row in result]
    return plan, observations


def _blind_packets(observations):
    packets = {}
    bound = any("contract_fingerprint" in row for row in observations)
    if bound and any("contract_fingerprint" not in row for row in observations):
        raise ValueError("Mixed legacy and contract-bound observations")
    for row in observations:
        if row.get("source") == "hypothesis" and "contract_fingerprint" in row:
            continue
        for signal in row["signals"]:
            packet = gate_portfolio.packet(row, signal)
            identity = packet["id"]
            if identity in packets and packets[identity] != packet:
                raise ValueError("Conflicting evidence identity")
            packets[identity] = packet
    return [packets[key] for key in sorted(packets)]


def _summary(output, planned, observations, grades, verdicts, *, plan=None, bundle=None, attribution=None):
    packets = _blind_packets(observations)
    if set(verdicts) - {packet["id"] for packet in packets}:
        raise ValueError("Verdict outside observed evidence")
    third_round = bool(plan and any(dataset.get("coverage_third") for dataset in plan["datasets"]))
    fourth_round = bool(plan and any(dataset.get("coverage_fourth") for dataset in plan["datasets"]))
    fifth_round = bool(plan and any(dataset.get("coverage_fifth") for dataset in plan["datasets"]))
    sixth_round = bool(plan and any(dataset.get("coverage_sixth") for dataset in plan["datasets"]))
    seventh_round = bool(plan and any(dataset.get("coverage_seventh") for dataset in plan["datasets"]))
    if seventh_round:
        import gate_m_portfolio
    if sixth_round:
        import gate_l_portfolio
    fifth_additions = ()
    if fifth_round:
        import gate_k_portfolio
        fifth_additions = gate_k_portfolio.COMPONENTS
    previous_additions = (gate_portfolio.next_improvements()
                          if plan and any(dataset.get("coverage_next") for dataset in plan["datasets"]) else ())
    additions = gate_portfolio.third_improvements() if third_round else previous_additions
    earlier_additions = previous_additions if third_round else ()
    intermediate_additions = ()
    if fourth_round:
        intermediate_additions = additions
        earlier_additions = [*earlier_additions, *additions]
        additions = gate_portfolio.fourth_improvements()
    value = gate_metrics.summarize_controls(planned, observations, grades, verdicts,
                                   attribution=attribution, additions=additions,
                                   earlier_additions=earlier_additions,
                                   intermediate_additions=intermediate_additions,
                                   shared_preparation=(gate_portfolio.FOURTH_PREPARATION,) if fourth_round else (),
                                   fifth_additions=fifth_additions,
                                   fifth_preparation=gate_k_portfolio.PREPARATIONS if fifth_round else (),
                                   sixth_additions=gate_l_portfolio.COMPONENTS if sixth_round else (),
                                   sixth_preparation=gate_l_portfolio.PREPARATIONS if sixth_round else (),
                                   seventh_additions=gate_m_portfolio.COMPONENTS if seventh_round else (),
                                   seventh_preparation=gate_m_portfolio.PREPARATIONS if seventh_round else ())
    hypotheses = [row for row in planned if row["source"] == "hypothesis"]
    clues = [row for row in observations if row["source"] == "hypothesis"]
    planned_keys = {gate_metrics.row_key(row) for row in hypotheses}
    observed_keys = {gate_metrics.row_key(row) for row in clues}
    if (len(planned_keys) != len(hypotheses) or len(observed_keys) != len(clues)
            or observed_keys - planned_keys):
        raise ValueError("Invalid registered hypothesis observations")
    value["model_hypotheses"] = {
        "planned": len(hypotheses), "observations": clues,
        "missing": [list(key) for key in sorted(planned_keys - observed_keys)],
    }
    if additions:
        diagnostics = gate_metrics.describe_hypotheses(hypotheses, clues, grades)
        for dataset, report in value["datasets"].items():
            comparison = report["next_comparison"]
            for component, result in comparison["components"].items():
                diagnostic = diagnostics.get((dataset, component))
                if diagnostic:
                    result["hypotheses"] = diagnostic
                if result["status"] == "N/A" and diagnostic:
                    result["status"] = "hypothesis only"
    if plan is not None:
        blocked = dict(bundle["blocked"])
        if seventh_round:
            for dataset, readiness in bundle["readiness"]["datasets"].items():
                unresolved = len(readiness["unresolved_commands"])
                not_admitted = len(readiness["admission_gaps"])
                if unresolved or not_admitted:
                    blocked[dataset + ".readiness"] = (
                        f"unresolved required commands ({unresolved}), public admission gaps ({not_admitted})")
        if value.get("status") == "BLOCKED":
            for dataset, report in value["datasets"].items():
                if not gate_metrics.comparisons_complete(report):
                    blocked.setdefault(dataset + ".assessment", "unknown, incomplete or unresolved observations")
        value.update(run_id=plan["run_id"], status="BLOCKED" if blocked else "complete",
                     scope="registered replay of saved drafts", blocked=blocked,
                     registered_datasets=[{"id": dataset["id"], "kind": dataset["kind"],
                                           "clarifications": dataset.get("clarifications")}
                                          for dataset in plan["datasets"]],
                     cards=_cards(value["datasets"], bundle))
        if sixth_round:
            value["sixth_round_readiness"] = bundle.get("readiness")
    if any("contract_fingerprint" in row for row in planned):
        value["coverage_cards"] = gate_portfolio.coverage_cards(value["datasets"], planned, observations,
                                                                 (bundle or {}).get("calibration", {}))
        value["carry_history"] = gate_portfolio.history(planned, observations)
        value["failure_strata"] = gate_portfolio.failure_strata(value["datasets"], grades)
        if plan is not None:
            value["coverage_registration"] = plan.get("coverage_registration")
    if third_round:
        import gate_third_report
        descriptors = {row["id"]: row for row in plan["datasets"]}
        for dataset, report in value["datasets"].items():
            comparison = report["next_comparison"]
            report["third_round_admission"] = gate_third_report.admission_gaps(
                [row for row in planned if row["dataset"] == dataset],
                [row for row in observations if row["dataset"] == dataset], report["full"], verdicts)
            fourth_full = report["fifth_comparison"]["preceding"] if fifth_round else report["full"]
            report["family_estimate"] = gate_third_report.family_estimate(
                descriptors[dataset], grades, report["earlier_comparison"], fourth_full)
            report["fourth_round_family_estimate" if fourth_round else "third_round_family_estimate"] = (
                gate_third_report.family_estimate(descriptors[dataset], grades, comparison, fourth_full))
            earlier = report["earlier_comparison"]
            report["preceding_family_estimate"] = gate_third_report.family_estimate(
                descriptors[dataset], grades, {"delta": earlier["preceding_delta"]}, earlier["preceding"])
            if fourth_round:
                intermediate = report["intermediate_comparison"]
                report["third_round_family_estimate"] = gate_third_report.family_estimate(
                    descriptors[dataset], grades, {"delta": intermediate["preceding_delta"]},
                    report["preparation_comparison"]["baseline"])
                report["preceding_family_estimate"] = gate_third_report.family_estimate(
                    descriptors[dataset], grades,
                    {"delta": intermediate["initial_delta"]},
                    intermediate["baseline"])
                import gate_j_report
                report["fourth_round"] = gate_j_report.describe(
                    [row for row in planned if row["dataset"] == dataset],
                    [row for row in observations if row["dataset"] == dataset],
                    bundle["calibration"].get(dataset, {}), comparison)
            if fifth_round:
                fifth_full = report["sixth_comparison"]["preceding"] if sixth_round else report["full"]
                report["fifth_round_family_estimate"] = gate_third_report.family_estimate(
                    descriptors[dataset], grades, report["fifth_comparison"], fifth_full)
                report["fifth_round"] = gate_k_portfolio.describe(
                    [row for row in planned if row["dataset"] == dataset],
                    [row for row in observations if row["dataset"] == dataset],
                    bundle["calibration"].get(dataset, {}))
            if sixth_round:
                sixth_full = report["seventh_comparison"]["preceding"] if seventh_round else report["full"]
                report["sixth_round_family_estimate"] = gate_third_report.family_estimate(
                    descriptors[dataset], grades, report["sixth_comparison"], sixth_full)
                report["sixth_round"] = gate_l_portfolio.describe(
                    [row for row in planned if row["dataset"] == dataset],
                    [row for row in observations if row["dataset"] == dataset],
                    bundle["calibration"].get(dataset, {}), grades, report["sixth_comparison"], descriptors[dataset])
            if seventh_round:
                def subset(rows):
                    return [row for row in rows if row["dataset"] == dataset]

                comparison = report["seventh_comparison"]
                report["seventh_round_family_estimate"] = gate_third_report.family_estimate(
                    descriptors[dataset], grades, comparison, report["full"])
                report["seventh_round"] = gate_m_portfolio.describe_properties(
                    subset(planned), subset(observations), subset(grades), verdicts, attribution, descriptors[dataset])
                red_delta = comparison["delta"]["groups"]["red"]["attributed"]
                report["seventh_opportunity"] = gate_m_portfolio.opportunity(
                    [item for item in report["seventh_round"] if item["component"] in gate_m_portfolio.COMPONENTS],
                    subset(grades), comparison["baseline"]["groups"]["red"]["attributed"]["drafts"],
                    red_delta["lost"], descriptors[dataset], gains=red_delta["gained"])
        if fifth_round:
            fifth_datasets = value["datasets"]
            fifth_complete = value["status"] == "complete"
            if sixth_round:
                fifth_datasets = {name: {**report, "full": report["sixth_comparison"]["preceding"],
                                          "delta": gate_metrics._delta(report["base"],
                                                                       report["sixth_comparison"]["preceding"])}
                                  for name, report in value["datasets"].items()}
                for report in fifth_datasets.values():
                    report.pop("sixth_comparison")
                    report.pop("seventh_comparison", None)
                fifth_complete = (len(fifth_datasets) == len(plan["datasets"]) and
                                  all(gate_metrics.comparisons_complete(report) for report in fifth_datasets.values()))
            value["fifth_round_acceptance"] = gate_k_portfolio.acceptance(
                fifth_datasets, plan["datasets"], complete=fifth_complete)
        if sixth_round:
            sixth_datasets = value["datasets"]
            if seventh_round:
                sixth_datasets = {name: {**report, "full": report["seventh_comparison"]["preceding"],
                                         "delta": gate_metrics._delta(report["base"], report["seventh_comparison"]["preceding"])}
                                  for name, report in value["datasets"].items()}
                for report in sixth_datasets.values():
                    report.pop("seventh_comparison")
            value["sixth_round_acceptance"] = gate_l_portfolio.acceptance(
                sixth_datasets, plan["datasets"], complete=(value["status"] == "complete" if not seventh_round else
                    len(sixth_datasets) == len(plan["datasets"]) and all(
                        gate_metrics.comparisons_complete(report) for report in sixth_datasets.values())))
        if seventh_round:
            value["seventh_round_acceptance"] = gate_m_portfolio.acceptance(
                value["datasets"], plan["datasets"], bundle.get("readiness"), complete=value["status"] == "complete")
    report_material = [planned, observations, grades, verdicts, value]
    if attribution is not None:
        report_material.append(attribution)
    digest = feedback_run.fingerprint(report_material)
    _save(output / "reports" / f"{digest}.json", value)
    return value


def _cards(datasets, bundle):
    auxiliary = bundle["auxiliary"]
    autonomous = auxiliary.get("autonomous", {})
    cards = {f"Q{i}": {"status": "not measured", "reason": "no registered autonomous result"}
             for i in range(1, 13)}
    for card, result in autonomous.items():
        cards[card] = {"status": "registered autonomous result", "result": result}
    observations = bundle["observations"]
    for dataset_id in datasets:
        attempts = [attempt["verdict"] for row in observations
                    if row["dataset"] == dataset_id and row["source"] != "hypothesis"
                    for attempt in row.get("attempts", [])
                    if "legacy_status" in attempt.get("verdict", {})]
        transitions = {}
        for verdict in attempts:
            key = verdict["legacy_status"] + " -> " + verdict["status"]
            transitions[key] = transitions.get(key, 0) + 1
        if attempts:
            cards["Q2"]["status"] = "paired attempt measurements"
            cards["Q2"].setdefault("replay", {})[dataset_id] = transitions
    for card, component in (("Q4", "Q4.count"), ("Q5", "Q5.resume")):
        result = {dataset_id: {"status": row["components"][component]["status"],
                               "applicable": len(row["components"][component]["applicable"])}
                  for dataset_id, row in datasets.items() if component in row["components"]}
        cards[card].update(replay=result, metrics_component=component)
        if result:
            cards[card]["status"] = "see dataset metrics"
    cards["Q6"].update(status="see dataset metrics" if datasets else "not measured",
                       datasets=list(datasets))
    cards["Q7"].update(calibration=bundle.get("calibration", {}))
    if cards["Q7"]["calibration"]:
        cards["Q7"]["status"] = "reference screening recorded"
    for card in ("Q8", "Q11"):
        if card in auxiliary:
            rows = auxiliary[card]
            cards[card].update(status="registered pairs replayed", results=rows,
                               registered_pairs=len(rows), annotated=sum(row.get("expected") is not None for row in rows))
            if card == "Q8":
                cards[card]["different_decisions"] = sum(row["comparison"]["old"]["accepted"] !=
                    row["comparison"]["proposed"]["accepted"] for row in rows)
            else:
                cards[card]["advisories"] = sum(len(row["advisories"]) for row in rows)
        else:
            cards[card]["pairs"] = "no available registered pairs"
    planned = bundle["planned"]
    cards["Q10"].update(status="BLOCKED" if bundle["blocked"] else "complete",
                        planned=len(planned), observed=len(observations),
                        executions=sum(row["executions"] for row in observations),
                        repeated=sum(max(0, row["executions"] - 1) for row in observations),
                        missing=len(planned) - len(observations))
    for card in cards.values():
        if card["status"] != "not measured":
            card.pop("reason", None)
    return cards


TRANSITION_KEY = ("chain_id", "task_id", "profile", "repeat", "stage", "attempt")
TRANSITION_DIGESTS = ("input_sha256", "bank_sha256", "policy_sha256", "history_sha256")


def _registered_id(item):
    identity = item.get("id")
    if not isinstance(identity, str) or not identity:
        raise ValueError("Invalid auxiliary ID")
    return identity


def _transition_receipts(items, chain_id=None):
    ids, keys, receipts = set(), set(), []
    replay_fields = ("protected", "changes", "checks", "before", "after")
    optional_fields = ("retry_before", "retry_after", "invalid", "strict")
    for item in items:
        metadata = {field: item.get(field) for field in TRANSITION_KEY}
        metadata["chain_id"] = item.get("chain_id", chain_id)
        key = tuple(metadata.values())
        if (any(not isinstance(value, str) or not value for value in key[:3])
                or any(type(value) is not int or value < 1 for value in key[3:])):
            raise ValueError("Invalid transition identity")
        # A recorded revision-history.json has replay arguments at top level,
        # no separate ID, and an original candidate-material digest.
        native = "input" not in item
        identity = (feedback_run.fingerprint(key) if native and "id" not in item
                    else _registered_id(item))
        if identity in ids or key in keys:
            raise ValueError("Duplicate registered transition")
        ids.add(identity)
        keys.add(key)
        replay_input = ({field: item[field] for field in replay_fields + optional_fields if field in item}
                        if native else item["input"])
        if (not isinstance(replay_input, dict) or set(replay_fields) - replay_input.keys()
                or replay_input.keys() - set(replay_fields + optional_fields)):
            raise ValueError("Invalid transition replay arguments")
        history = {field: replay_input[field] for field in ("protected", "changes", "checks")}
        digests = {field: item.get(field) for field in TRANSITION_DIGESTS}
        if native and "history_sha256" not in item:
            digests["history_sha256"] = feedback_run.fingerprint(history)
        for field, digest in digests.items():
            if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("Invalid transition digest: " + field)
        available = {"history": history}
        if not native:
            available["input"] = replay_input
        elif "material" in item:
            available["input"] = item["material"]
        for field in ("bank", "policy"):
            if field in item:
                available[field] = item[field]
        for field, value in available.items():
            if feedback_run.fingerprint(value) != digests[field + "_sha256"]:
                raise ValueError("Registered transition changed: " + field)
        replay_digest = feedback_run.fingerprint(replay_input)
        if item.get("replay_sha256", replay_digest) != replay_digest:
            raise ValueError("Registered transition changed: replay input")
        receipt = {"id": identity, **metadata, **digests, "replay_sha256": replay_digest,
                   "input_verified": "input" in available}
        receipts.append((receipt, replay_input))
    return receipts


def _test_pair_receipts(items):
    ids, inputs, receipts = set(), set(), []
    for item in items:
        identity = _registered_id(item)
        digest = feedback_run.fingerprint({field: item[field] for field in ("before", "after")})
        if item.get("input_sha256", digest) != digest:
            raise ValueError("Registered test pair changed")
        if identity in ids or digest in inputs:
            raise ValueError("Duplicate registered test pair")
        ids.add(identity)
        inputs.add(digest)
        receipts.append({"id": identity, "input_sha256": digest})
    return receipts


def _auxiliary(plan, output):
    """Evaluate fixed transition and test-review pairs without generating code."""
    result = {}
    if "autonomous" in plan:
        autonomous = gate_inputs.load_registered(plan["autonomous"])
        if not isinstance(autonomous, dict) or set(autonomous) - {f"Q{i}" for i in range(1, 13)}:
            raise ValueError("Invalid autonomous result cards")
        result["autonomous"] = autonomous
    if "transitions" in plan:
        items = gate_inputs.load_registered(plan["transitions"])
        descriptor = plan["transitions"]
        receipts = _transition_receipts(items, descriptor.get("chain_id") if isinstance(descriptor, dict) else None)

        def replay_transitions():
            return [{**receipt, "comparison": dynamic_v5.replay_repair(**material),
                     "expected": item.get("expected")}
                    for item, (receipt, material) in zip(items, receipts, strict=True)]
        result["Q8"] = _cached_receipt(output / "transitions.json", [descriptor, items], replay_transitions,
                                       bind_stand=False)
    if "test_pairs" in plan:
        items = gate_inputs.load_registered(plan["test_pairs"])
        receipts = _test_pair_receipts(items)

        def review_tests():
            return [{**receipt, "advisories": audit_assertions.compare(item["before"], item["after"]),
                     "prior_findings": item.get("prior_findings"), "expected": item.get("expected")}
                    for item, receipt in zip(items, receipts, strict=True)]
        result["Q11"] = _cached_receipt(output / "test-pairs.json", items, review_tests, bind_stand=False)
    return result


def _screen_extra(folder, witness, labels, requirements, context, reference, *, case=None):
    binding = [witness, sorted(labels), requirements, _reference_binding(reference, context)]
    if case is not None:
        binding.append(case)

    def attempt(variant, number, execute):
        def checked_execute():
            receipt = execute()
            if case is None and receipt["verdict"]["status"] == "infrastructure_error":
                raise RuntimeError(receipt["verdict"]["evidence"])
            return receipt

        path = folder / feedback_run.fingerprint(variant) / f"attempt-{number}.json"
        return _cached_receipt(path, [binding, variant, number], checked_execute)

    return gate_calibration.screen(witness, labels, requirements, context, reference_files=reference,
                                   reference_context=context, run_attempt=attempt, case=case,
                                   require_transfer=case is not None)


def _fourth_controls(stage, *, fifth=False, sixth=False, seventh=False):
    controls, unassessed = [], []
    if not fifth:
        unassessed.append({"component": "public", "check": "ordinary", "fingerprint": None})

    def add(component, check, witness, labels, executable):
        identity = {"component": component, "check": check,
                    "fingerprint": feedback_run.fingerprint([witness, labels])}
        if executable:
            controls.append((identity, witness, labels))
        else:
            unassessed.append(identity)

    for witness in stage["witnesses"]:
        add("witness:" + witness["id"], witness["id"], witness, [], True)
    for witness in stage["model_witnesses"]:
        if witness["id"].startswith("model-contract-"):
            add("model:" + witness["id"], witness["id"], witness, [], True)
    for witness in stage["method_witnesses"]:
        add(witness["id"], witness["id"], witness, [], False)
    from gate_k_portfolio import PREPARATIONS
    selected = {}
    for component, entries in stage["extras"].items():
        if component.startswith("M") and component != "M0.commands" and (not seventh or component != "M1.control"):
            continue
        if component.startswith("L") and (not seventh and (not sixth or component != "L1.commands")):
            continue
        if not sixth and component.startswith("K") and (not fifth or component not in PREPARATIONS):
            continue
        if not fifth and component.startswith("J") and component != "J0.baseline":
            continue
        selected[component] = entries
    replaced = {tuple(entry["supersedes"]) for entries in selected.values() for entry in entries
                if entry["status"] == "accepted" and "supersedes" in entry}
    if fifth:
        for rejected in stage.get("rejected", []):
            component = rejected.get("component", rejected["id"])
            if ("base", component, rejected["id"]) not in replaced:
                unassessed.append({"component": component, "check": rejected["id"],
                                   "fingerprint": None, "reason": rejected["reason"]})
    for component, entries in selected.items():
        for entry in entries:
            if entry["status"] != "accepted" or "witness" not in entry:
                if (fifth and entry["status"] not in {"not_applicable", "hypothesis"}
                        and ("extra", component, entry["check"]) not in replaced):
                    unassessed.append({"component": component, "check": entry["check"],
                                       "fingerprint": entry.get("fingerprint"), "reason": entry.get("reason")})
                continue
            labels = [] if entry.get("kind") == "legacy_witness" else entry["required_labels"]
            add(component, entry["check"], entry["witness"], labels,
                entry.get("kind") != "method" and not entry.get("policy"))
    return controls, unassessed


def _ordinary_contrast(clean_files, mutant_files, context, *, preparations=()):
    """Run the actual ordinary public control in both fresh fixture variants."""
    def observe(files):
        attempts = []
        for _ in range(2):
            started = time.monotonic()
            result = gate.gate_from_context(files, context)
            resolved = set()
            prepared = []
            for binding, witness, labels in preparations:
                attempt = gate_calibration.execute_attempt(files, context, witness, set(labels))
                prepared.append(attempt)
                if attempt["verdict"]["status"] == "ok":
                    resolved.add((tuple(binding["argv"]), binding["origin"], binding["expect"]))
            for command in result["commands"]:
                if command["status"] == "ok" and command.get("expect") is None:
                    command["status"] = "inconclusive"
            public = gate.feedback(result)
            status = "caught" if feedback_inputs.base_signal(public) else "ok"
            checks = [public.get("syntax", {}), public.get("import", {}),
                      *public.get("static", []), *public.get("build", []),
                      *(command for command in public.get("commands", [])
                        if not (command["status"] in {"unrunnable", "inconclusive"}
                                and (tuple(command["argv"]), command["origin"], command["expect"]) in resolved))]
            if status == "ok" and any(check.get("status") in {"timeout", "inconclusive", "unrunnable"}
                                      for check in checks):
                status = "inconclusive"
            attempts.append({"status": status, "public": public, "prepared": prepared,
                             "seconds": time.monotonic() - started})
        statuses = {attempt["status"] for attempt in attempts}
        return {"status": next(iter(statuses)) if len(statuses) == 1 else "unstable",
                "attempts": attempts}
    clean = observe(clean_files)
    mutant = observe(mutant_files) if clean["status"] == "ok" else None
    return {"clean": clean, "mutation": mutant}


def _contrast_preparations(stage):
    return [(entry["command_binding"], entry["witness"], entry["required_labels"])
            for component in ("K2.baseline", "L1.commands", "M0.commands") for entry in stage["extras"].get(component, [])
            if entry["status"] == "accepted" and "command_binding" in entry]


def _compare_addition_siblings(folder, reference_binding, entries, focus, clean, alternative, context):
    """Compare the other applicable clients in the same switchable addition."""
    results = []
    for sibling in entries:
        if sibling is focus or sibling["status"] in {"not_applicable", "hypothesis"}:
            continue
        row = {"check": sibling["check"], "clean": "not_run", "alternative": "not_run"}
        if sibling["status"] == "accepted":
            witness, labels = sibling["witness"], sibling["required_labels"]
            binding = [reference_binding, "addition-sibling", witness, labels, clean, alternative]
            receipt = _cached_receipt(folder / (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                gate_calibration.compare_mutation(clean, alternative, context, witness, set(labels)))
            row["clean"] = receipt["clean"]["status"]
            if receipt["mutation"] is not None:
                row["alternative"] = receipt["mutation"]["status"]
        results.append(row)
    return results


def _portfolio_contrasts(stage_folder, stage, context, reference_binding, *, fifth=False, sixth=False, seventh=False):
    """Measure which earlier witnesses can actually compare the synthetic mutation.

    A narrowly scoped fixture may not implement an earlier witness's interface.
    Record that distinction instead of calling an unsupported earlier check a pass.
    """
    controls, unassessed = _fourth_controls(stage, fifth=fifth or sixth or seventh,
                                          sixth=sixth or seventh, seventh=seventh)
    synthetic = {key: context[key] for key in ("image", "env") if key in context}
    for component, entries in stage["extras"].items():
        if seventh:
            if not component.startswith(("M4", "M5", "M6", "M7")):
                continue
        elif sixth:
            if not component.startswith(("L4", "L5", "L6", "L7")):
                continue
        elif fifth:
            if not component.startswith(("K4", "K5")):
                continue
        elif not component.startswith("J") or component == "J0.baseline":
            continue
        for entry in entries:
            if entry["status"] != "accepted" or (entry.get("carried") and not seventh):
                continue
            case = entry["calibration"]
            mutants = {mutation["id"]: mutation for mutation in case["mutations"]
                       if mutation.get("files") is not None}
            if seventh:
                from gate_m_portfolio import own_control_misses, target_comparison
            detected = {item["id"]: item for item in entry["screening"]["mutations"]
                        if item["status"] == "detected" and (not seventh or target_comparison(entry, item))}
            def matches(control, witness):
                if sixth or seventh:
                    return True
                if fifth:
                    return control["check"] in entry.get("control_checks", [])
                return witness["requirement"] == entry["witness"]["requirement"]
            relevant = [(control, witness, labels) for control, witness, labels in controls
                        if matches(control, witness)]
            remaining = [*unassessed, *[control for control, witness, _ in controls
                                       if not matches(control, witness)]]
            selected_ids = {control["check"] for control, _, _ in relevant}
            missing_controls = sorted(set(entry.get("control_checks", [])) - selected_ids) if fifth or sixth or seventh else []
            round_folder = "seventh-contrasts" if seventh else "sixth-contrasts" if sixth else "fifth-contrasts"
            membership = {"task_id": stage["contract"]["task_id"], "checkpoint": stage["contract"]["checkpoint"],
                          "component": component, "check": entry["check"], "fingerprint": entry["fingerprint"]}
            contrasts = []
            for identity in detected:
                mutation = mutants[identity]
                if fifth or sixth or seventh:
                    control = {"component": "public", "check": "ordinary", "fingerprint": None}
                    preparations = _contrast_preparations(stage) if sixth or seventh else []
                    binding = [reference_binding, control, case["reference"], mutation["files"], preparations]
                    receipt_path = stage_folder / round_folder / (
                        feedback_run.fingerprint(binding) + ".json")
                    receipt = _cached_receipt(receipt_path, binding, lambda:
                        _ordinary_contrast(case["reference"], mutation["files"], context, preparations=preparations))
                    attempts = [attempt for item in receipt.values() if item is not None
                                for attempt in item["attempts"]]
                    alternative = None
                    if seventh and receipt["clean"]["status"] == "ok" and receipt["mutation"] and receipt["mutation"]["status"] == "ok":
                        binding = [reference_binding, control, case["alternative"], mutation["files"], preparations, "alternative"]
                        alt_receipt = _cached_receipt(stage_folder / round_folder /
                            (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                            _ordinary_contrast(case["alternative"], mutation["files"], context, preparations=preparations))
                        alternative = alt_receipt["clean"]["status"]
                        attempts.extend(attempt for item in alt_receipt.values() if item is not None
                                        for attempt in item["attempts"])
                    contrasts.append({**membership, "mutation": identity, "control": control,
                                      "clean": receipt["clean"]["status"],
                                      "mutant": receipt["mutation"]["status"] if receipt["mutation"] else "not_run",
                                      **({"alternative": alternative or "not_run"} if seventh else {}),
                                      "stable": False, "fact": None,
                                      "seconds": sum(attempt["seconds"] for attempt in attempts),
                                      "executions": len(attempts) + sum(len(attempt.get("prepared", [])) for attempt in attempts)})
                # The ordinary control and unresolved required clients already disprove
                # complete readiness. Measure compatible clients where a full comparison
                # remains possible; record every skipped client explicitly.
                active = relevant
                skipped = []
                if (sixth or seventh) and (remaining or receipt["clean"]["status"] != "ok"
                              or not receipt["mutation"] or receipt["mutation"]["status"] != "ok"):
                    active = [(control, witness, labels) for control, witness, labels in relevant
                              if control["check"] in entry.get("control_checks", [])]
                    skipped = [control for control, _, _ in relevant if control["check"] not in
                               entry.get("control_checks", [])]
                for control, witness, labels in active:
                    binding = [reference_binding, witness, labels, case["reference"], mutation["files"]]
                    receipt_path = stage_folder / (round_folder if fifth or sixth or seventh else "fourth-contrasts") / (
                        feedback_run.fingerprint(binding) + ".json")
                    def observe():
                        return gate_calibration.compare_mutation(
                            case["reference"], mutation["files"], synthetic, witness, set(labels))
                    receipt = _cached_receipt(receipt_path, binding, observe)
                    attempts = [attempt for item in receipt.values() if item is not None
                                for attempt in item["attempts"]]
                    broken = receipt["mutation"]
                    alternative = None
                    if seventh and receipt["clean"]["status"] == "ok" and broken and broken["status"] == "ok":
                        binding = [reference_binding, witness, labels, case["alternative"], mutation["files"], "alternative"]
                        alt_receipt = _cached_receipt(stage_folder / round_folder /
                            (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                            gate_calibration.compare_mutation(case["alternative"], mutation["files"], synthetic,
                                                              witness, set(labels)))
                        alternative = alt_receipt["clean"]["status"]
                        attempts.extend(attempt for item in alt_receipt.values() if item is not None
                                        for attempt in item["attempts"])
                    contrasts.append({**membership, "mutation": identity, "control": control,
                                      **({"alternative": alternative or "not_run"} if seventh else {}),
                                      "clean": receipt["clean"]["status"],
                                      "mutant": broken["status"] if broken else "not_run",
                                      "stable": broken["stable"] if broken else False,
                                      "fact": broken["fact"] if broken else None,
                                      "seconds": sum(attempt["seconds"] for attempt in attempts),
                                      "executions": len(attempts)})
                if not relevant:
                    contrasts.append({**membership, "mutation": identity, "control": None,
                                      "clean": "not_run", "mutant": "not_run", "seconds": 0, "executions": 0,
                                      "reason": ("No explicitly selected compatible earlier witness" if fifth else
                                                 "No admitted earlier witness quotes the same public clause")})
                if remaining or skipped:
                    contrasts.append({**membership, "mutation": identity, "control": None,
                                      "unassessed_controls": remaining + skipped, "clean": "not_run", "mutant": "not_run",
                                      "seconds": 0, "executions": 0,
                                      "reason": "Full control behavior is unestablished on the bounded fixture"})
                if missing_controls:
                    contrasts.append({**membership, "mutation": identity, "control": None,
                                      "missing_controls": missing_controls, "clean": "not_run",
                                      "mutant": "not_run", "seconds": 0, "executions": 0,
                                      "reason": "Declared earlier clients were not admitted or available"})
            entry["contrasts"] = contrasts
            if seventh:
                entry["addition_comparisons"] = [
                    {"mutation": identity, "target_label": detected[identity]["fact"]["label"],
                     "contract": gate_portfolio.fingerprint(stage["contract"]), "siblings": _compare_addition_siblings(
                        stage_folder / round_folder, reference_binding, entries, entry,
                        case["reference"], case["alternative"], synthetic)}
                    for identity in sorted(own_control_misses(contrasts))]


def _holdout_mechanism_review(case, entry):
    """Return a pinned review of how the held defect differs from a specific own mutation."""
    reviews = case.get("mechanism_reviews", {})
    if not isinstance(reviews, dict):
        raise ValueError("Invalid holdout mechanism reviews")
    review = reviews.get(entry["witness"]["id"])
    if review is None:
        return None
    fields = {"reviewer", "own_mutation", "own_mutant_sha256", "own_mechanism", "holdout_mechanism", "reason"}
    if not isinstance(review, dict) or set(review) != fields or any(
            not isinstance(value, str) or not value.strip() for value in review.values()):
        raise ValueError("Invalid holdout mechanism review")
    if review["own_mechanism"].strip() == review["holdout_mechanism"].strip():
        return None
    return review if any(
        mutation["id"] == review["own_mutation"] and mutation.get("files") is not None
        and feedback_run.fingerprint(mutation["files"]) == review["own_mutant_sha256"]
        for mutation in entry["calibration"]["mutations"]) else None


def _independent_contrasts(stage_folder, stage, context, reference_binding, cases, *, seventh=False):
    """Evaluate independently authored synthetic defects after the clients are fixed."""
    if seventh:
        from gate_m_portfolio import COMPONENTS
    else:
        from gate_l_portfolio import COMPONENTS

    controls, unassessed = _fourth_controls(stage, fifth=True, sixth=True, seventh=seventh)
    synthetic = {key: context[key] for key in ("image", "env") if key in context}
    fingerprints = set()
    for case in cases:
        component = case["component"]
        if component not in COMPONENTS or not case["explanation"] or not case["id"]:
            raise ValueError("Invalid independent calibration case")
        for field in ("clean", "mutant"):
            if not isinstance(case[field], dict) or not case[field] or not all(
                    isinstance(name, str) and isinstance(source, str) for name, source in case[field].items()):
                raise ValueError("Invalid independent fixture files")
        fixture_identity = (component, feedback_run.fingerprint(case["clean"]), feedback_run.fingerprint(case["mutant"]))
        if fixture_identity in fingerprints or fixture_identity[1] == fixture_identity[2]:
            raise ValueError("Duplicate or unchanged independent calibration fixture")
        fingerprints.add(fixture_identity)
        entries = stage["extras"].get(component, [])
        for entry in entries:
            if entry["status"] != "accepted":
                continue
            mechanism_review = _holdout_mechanism_review(case, entry) if seventh else None
            witness, labels = entry["witness"], entry["required_labels"]
            material = [reference_binding, case, witness, labels]
            folder = stage_folder / "independent-contrasts"
            receipt = _cached_receipt(folder / (feedback_run.fingerprint(material) + ".json"), material, lambda:
                gate_calibration.compare_mutation(case["clean"], case["mutant"], synthetic, witness, set(labels)))
            broken = receipt["mutation"]
            detected = bool(broken and broken["status"] == "caught" and broken["stable"]
                            and broken["fact"]["phase"] == "semantic"
                            and broken["fact"]["label"] in labels)
            prediction = case.get("predictions", {}).get(witness["id"])
            own_fixture = feedback_run.fingerprint(entry["calibration"]["reference"]) == fixture_identity[1]
            own_mutant = any(feedback_run.fingerprint(mutation["files"]) == fixture_identity[2]
                             for mutation in entry["calibration"]["mutations"] if mutation.get("files"))
            target_detected = detected
            if seventh:
                from gate_m_portfolio import target_comparison
                target_detected = detected and target_comparison(entry, broken)
            verified = bool(target_detected and prediction and not own_fixture and not own_mutant
                            and (not seventh or not case.get("development_calibration", False))
                            and gate_calibration.digest(prediction) == gate_calibration.digest(broken["fact"]))
            # To claim additional value, the complete ordinary and witness
            # controls must also compare this independent fixture.
            preparations = _contrast_preparations(stage)
            ordinary_material = [reference_binding, case, "ordinary", preparations]
            ordinary = _cached_receipt(folder / (feedback_run.fingerprint(ordinary_material) + ".json"),
                                       ordinary_material, lambda:
                                       _ordinary_contrast(case["clean"], case["mutant"], context,
                                                          preparations=preparations))
            alternative = None
            alternative_ordinary = None
            if seventh and "alternative" in case:
                files = case["alternative"]
                if (not isinstance(files, dict) or not files or not all(isinstance(name, str) and isinstance(source, str)
                        for name, source in files.items())):
                    raise ValueError("Invalid independent alternative files")
                if feedback_run.fingerprint(files) in fixture_identity[1:]:
                    raise ValueError("Independent alternative must be distinct from clean and mutant")
                binding = [reference_binding, case, witness, labels, "alternative"]
                alt = _cached_receipt(folder / (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                    gate_calibration.compare_mutation(files, case["mutant"], synthetic, witness, set(labels)))
                alternative = alt["clean"]["status"]
                binding = [reference_binding, case, "ordinary-alternative", preparations]
                alt_ordinary = _cached_receipt(folder / (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                    _ordinary_contrast(files, case["mutant"], context, preparations=preparations))
                alternative_ordinary = alt_ordinary["clean"]["status"]
            missed = (verified and ordinary["clean"]["status"] == "ok" and ordinary["mutation"]
                      and ordinary["mutation"]["status"] == "ok" and not unassessed
                      and (not seventh or mechanism_review and alternative == alternative_ordinary == "ok"))
            assessed = []
            diagnostic_controls = controls if missed else []
            if seventh and detected and not missed:
                # In development calibration, still measure the specifically
                # relevant admitted controls, preserving all omissions.
                diagnostic_controls = [item for item in controls if item[0]["check"] in entry.get("control_checks", [])]
            if diagnostic_controls:
                for control_identity, client, client_labels in diagnostic_controls:
                    binding = [reference_binding, case, client, client_labels]
                    result = _cached_receipt(folder / (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                        gate_calibration.compare_mutation(case["clean"], case["mutant"], synthetic,
                                                          client, set(client_labels)))
                    control_row = {"control": control_identity, "clean": result["clean"]["status"],
                                   "mutant": result["mutation"]["status"] if result["mutation"] else "not_run"}
                    if seventh and "alternative" in case:
                        binding = [reference_binding, case, client, client_labels, "alternative"]
                        alt = _cached_receipt(folder / (feedback_run.fingerprint(binding) + ".json"), binding, lambda:
                            gate_calibration.compare_mutation(case["alternative"], case["mutant"], synthetic,
                                                              client, set(client_labels)))
                        control_row["alternative"] = alt["clean"]["status"]
                    assessed.append(control_row)
                missed = bool(missed and all(row["clean"] == row["mutant"] == "ok"
                             and (not seventh or row.get("alternative") == "ok") for row in assessed))
            siblings = None
            if seventh and missed:
                siblings = _compare_addition_siblings(folder, reference_binding, entries, entry,
                                                      case["clean"], case["alternative"], synthetic)
                missed = all(row["clean"] == row["alternative"] == "ok" for row in siblings)
            entry.setdefault("independent_contrasts", []).append({
                "id": case["id"], "fixture_fingerprint": list(fixture_identity[1:]),
                "explanation": case["explanation"], "clean": receipt["clean"]["status"],
                "mutant": broken["status"] if broken else "not_run", "detected": detected,
                "prediction": prediction, "fact": broken["fact"] if broken else None,
                "independently_predicted": verified,
                "ordinary": {"clean": ordinary["clean"]["status"],
                             "mutant": ordinary["mutation"]["status"] if ordinary["mutation"] else "not_run"},
                **({"alternative": alternative, "alternative_ordinary": alternative_ordinary,
                    "addition_comparison": siblings,
                    "contract": gate_portfolio.fingerprint(stage["contract"]),
                    "target_label": broken["fact"]["label"] if target_detected else None,
                    "mechanism_review": mechanism_review,
                    "prediction_registered": prediction is not None, "target_detected": target_detected} if seventh else {}),
                "controls": assessed, "unassessed_controls": [*unassessed, *[
                    identity for identity, _, _ in controls
                    if identity not in [row["control"] for row in assessed]]],
                "complete_control_missed": bool(missed)})


def _screen_bank(descriptor, output):
    """Calibrate against public reference files before opening any candidate."""
    bank = gate_inputs.load_bank(descriptor)
    tasks = {task["id"]: task for task in slop.load_tasks()}
    history = gate_inputs.public_history(descriptor)
    inputs = bank["inputs"]
    if set(inputs) != set(history) or set(inputs) - set(tasks):
        raise ValueError("Registered bank task coverage differs")
    if descriptor["kind"] == "historical" and (descriptor.get("clarifications")
            or set(inputs) != set(feedback_inputs.PILOT_TASKS)):
        raise ValueError("Historical replay only supports the original pilot conditions")
    public = {}
    for task_id, entries in history.items():
        task = tasks[task_id]
        if set(inputs[task_id]) != set(entries) or set(entries) != {
                str(number) for number in range(1, task["stages"] + 1)}:
            raise ValueError("Registered bank checkpoint coverage differs")
        for checkpoint, prior in entries.items():
            number = int(checkpoint)
            if (not isinstance(prior, list) or any(type(i) is not int or not 1 <= i < number for i in prior)
                    or prior != sorted(set(prior))):
                raise ValueError("Invalid registered public history")
            stages = prior + [number]
            requirements = [slop.stage(task, i)["requirement"] for i in stages]
            if inputs[task_id][checkpoint].get("public_sha256") != witness_methods_bank.digest(requirements):
                raise ValueError("Registered bank public requirements differ")
            public[task_id, checkpoint] = (requirements, stages)
    portfolio = {}
    authored = None
    sixth_authored = None
    holdouts = {}
    if descriptor.get("coverage_fifth"):
        import gate_k_portfolio
        if "fifth_bank" in descriptor:
            authored = gate_inputs.load_registered(descriptor["fifth_bank"])
            if set(authored) != set(history) or any(set(authored[task]) != set(stages)
                                                   for task, stages in history.items()):
                raise ValueError("Fifth-round public bank lacks registered stages")
    if descriptor.get("coverage_sixth"):
        import gate_l_portfolio
        if "sixth_holdouts" in descriptor:
            holdouts = gate_inputs.load_registered(descriptor["sixth_holdouts"])
            if set(holdouts) - set(history) or any(set(stages) - set(history[task])
                                                  for task, stages in holdouts.items()):
                raise ValueError("Independent calibration case outside registered stages")
        if "sixth_bank" in descriptor:
            sixth_authored = gate_inputs.load_registered(descriptor["sixth_bank"])
            if set(sixth_authored) != set(history) or any(set(sixth_authored[task]) != set(stages)
                                                         for task, stages in history.items()):
                raise ValueError("Sixth-round public bank lacks registered stages")
    seventh = descriptor.get("coverage_seventh")
    if seventh:
        import gate_m_portfolio
        seventh_authored = gate_m_portfolio.load_stage_bank(descriptor, "seventh_bank", history)
        seventh_controls = gate_m_portfolio.load_stage_bank(descriptor, "seventh_controls", history, partial=True) or {}
        seventh_holdouts = gate_m_portfolio.load_stage_bank(descriptor, "seventh_holdouts", history, partial=True) or {}
        seventh_reviews = gate_m_portfolio.load_stage_bank(descriptor, "seventh_clause_reviews", history, partial=True) or {}
    if descriptor.get("coverage_version") == gate_portfolio.VERSION:
        for task_id, entries in sorted(inputs.items()):
            prepared = []
            prepared_commands = {}
            sixth_commands = {}
            seventh_commands = {}
            seventh_command_clients = {}
            for checkpoint in sorted(entries, key=int):
                number = int(checkpoint)
                requirements, active_stages = public[task_id, checkpoint]
                material = gate_inputs.contract_material(task_id, number, requirements,
                                                         descriptor.get("clarifications"))
                proposals = gate_portfolio.propose(task_id, number, requirements,
                                                   next_round=descriptor.get("coverage_next", False),
                                                   third_round=descriptor.get("coverage_third", False),
                                                   fourth_round=descriptor.get("coverage_fourth", False))
                if descriptor.get("coverage_fifth"):
                    import gate_k_commands
                    command_preparation = gate_k_commands.prepare(
                        task_id, number, requirements, stages=active_stages)
                    prepared_commands[number] = command_preparation["commands"]
                    proposals.update(gate_k_portfolio.proposals(
                        task_id, number, requirements,
                        authored[task_id][checkpoint] if authored is not None else None,
                        command_preparation=command_preparation))
                if descriptor.get("coverage_sixth"):
                    import gate_l_commands
                    command_preparation = gate_l_commands.prepare(
                        task_id, number, requirements, stages=active_stages)
                    sixth_commands[number] = command_preparation["commands"]
                    proposals.update(gate_l_portfolio.proposals(
                        task_id, number, requirements,
                        sixth_authored[task_id][checkpoint] if sixth_authored is not None else None,
                        command_preparation=command_preparation))
                if seventh:
                    import gate_m_control
                    import gate_m_commands
                    shared_clients = seventh_controls.get(task_id, {}).get(checkpoint, [])
                    if any(not isinstance(entry, dict) for entry in shared_clients):
                        raise ValueError("Invalid seventh_controls client")
                    command_clients = [entry for entry in shared_clients if entry.get("improvement") == "M0.commands"]
                    carried_clients = [entry for stage in active_stages[:-1]
                                       for entry in seventh_command_clients[stage]]
                    command_preparation = gate_m_commands.prepare(
                        task_id, number, requirements, stages=active_stages, registered=command_clients,
                        carried=carried_clients)
                    seventh_commands[number] = command_preparation["commands"]
                    seventh_command_clients[number] = [entry for entry in command_preparation["proposals"]
                                                       if entry.get("pinned_command")]
                    proposals["M0.commands"] = gate_m_commands.proposal_rows(command_preparation, requirements)
                    common = gate_m_control.propose(task_id, number, requirements)
                    common += [entry for entry in shared_clients if entry.get("improvement") != "M0.commands"]
                    proposals = gate_m_portfolio.stage_registration(proposals, common, requirements)
                    proposals.update(gate_m_portfolio.proposals(task_id, number, requirements,
                        seventh_authored[task_id][checkpoint] if seventh_authored is not None else None))
                for component, (family, proposer) in EXTRAS.items():
                    raw = proposer(number, requirements) if task_id == family else "different task family"
                    proposals[component] = gate_portfolio.proposal_list(raw, component, requirements)
                policies = {witness["id"]: policy for witness in entries[checkpoint].get("method_witnesses", [])
                            if (policy := gate_portfolio.method_policy(task_id, number, witness, requirements,
                                next_round=descriptor.get("coverage_next", False))) is not None}
                prepared.append({"contract": material, "proposals": proposals, "policies": policies,
                                 "control": entries[checkpoint]})
            for stage, control in zip(gate_portfolio.carry_portfolio(prepared),
                                      gate_portfolio.control_carry(task_id, prepared,
                                          next_round=descriptor.get("coverage_next", False),
                                          third_round=descriptor.get("coverage_third", False)), strict=True):
                stage["proposals"]["G2.carry-control"] = control["rows"]
                if descriptor.get("coverage_next"):
                    stage["proposals"][gate_portfolio.NEXT_CARRY] = control["additions"]
                if descriptor.get("coverage_third"):
                    stage["proposals"][gate_portfolio.THIRD_CARRY] = control["third_additions"]
                if descriptor.get("coverage_fourth"):
                    import gate_j_report
                    stage["fourth_inventory"] = gate_j_report.public_inventory(stage)
                if descriptor.get("coverage_fifth"):
                    import gate_k_carry
                    stage["proposals"][gate_k_portfolio.CARRY] = gate_k_carry.proposals(task_id, stage, control)
                    stage["carry_dispositions"] = gate_k_carry.dispositions(task_id, stage, control)
                    stage["documented_commands"] = prepared_commands[stage["contract"]["checkpoint"]]
                    stage["fifth_inventory"] = gate_k_portfolio.inventory(stage)
                if descriptor.get("coverage_sixth"):
                    stage["sixth_inventory"] = gate_l_portfolio.inventory(stage)
                    stage["sixth_commands"] = sixth_commands[stage["contract"]["checkpoint"]]
                if seventh:
                    stage["seventh_commands"] = seventh_commands[stage["contract"]["checkpoint"]]
                    current = str(stage["contract"]["checkpoint"])
                    reviews = seventh_reviews.get(task_id, {}).get(current, [])
                    stage["seventh_inventory"] = gate_m_portfolio.property_inventory(stage, reviews, entries[current])
                stage["control_lineage"] = control["lineage"]
                portfolio[task_id, str(stage["contract"]["checkpoint"])] = stage
        _save(output / "portfolio.json", [portfolio[key] for key in sorted(portfolio)])
    def screen_stage(entry):
        task_id, checkpoint, original = entry
        task = tasks[task_id]
        number = int(checkpoint)
        requirements, stages = public[task_id, checkpoint]
        reference = public_witness_bank.reference_files(task, number)
        context = public_witness_bank.reference_context(task, number, requirements)
        stage_folder = output / feedback_run.fingerprint([task_id, number])
        reference_binding = [task_id, number, requirements, _reference_binding(reference, context)]
        stage = {"witnesses": [], "model_witnesses": [], "method_witnesses": [], "extras": {},
                 "rejected": [], "hypotheses_rejected": []}
        policy_screens = []
        for field in ("witnesses", "model_witnesses"):
            for witness in original.get(field, []):
                public_witness_bank.validate_witness(witness, requirements)
                hypothesis = field == "model_witnesses" and witness["id"].startswith("model-hypothesis-")
                if field == "model_witnesses" and not (hypothesis or witness["id"].startswith("model-contract-")):
                    continue
                key = feedback_run.fingerprint([field, witness])
                binding = [reference_binding, field, witness]
                def screen():
                    return [_cached_receipt(stage_folder / key / f"attempt-{number}.json",
                                            [binding, number], lambda:
                                            public_witness.evaluate(reference, context, [witness],
                                                                    required_labels=set())[0])
                            for number in (1, 2)]
                attempts = _cached_receipt(stage_folder / f"{key}.json", binding, screen)
                if all(a["status"] == "ok" for a in attempts):
                    stage[field].append(witness)
                else:
                    rejected = "hypotheses_rejected" if hypothesis else "rejected"
                    rejection = {"id": witness["id"], "reason": "reference rejected"}
                    if (task_id, checkpoint) in portfolio:
                        prefix = "model:" if field == "model_witnesses" else "witness:"
                        rejection["component"] = prefix + witness["id"]
                    stage[rejected].append(rejection)
        for witness in original.get("method_witnesses", []):
            witness_methods_bank.validate_frozen(witness, requirements, stages, screened=True)
            bare = {k: v for k, v in witness.items() if k != "reference_checks"}
            key = feedback_run.fingerprint(bare)
            binding = [reference_binding, bare]

            def method_attempt(attempt_number):
                return _cached_receipt(stage_folder / key / f"attempt-{attempt_number}.json",
                                       [binding, attempt_number],
                                       lambda: witness_methods_execution.execute_once(reference, context, bare))

            registration = {"status": "ready", "method": bare["id"], "witness": bare, "prompt_sha256": key}
            checked = _cached_receipt(stage_folder / key / "screen.json", binding, lambda:
                witness_methods_execution.screen_reference(stage_folder / key, registration, reference, context,
                                                           run_attempt=method_attempt))
            if checked["status"] == "ready":
                stage["method_witnesses"].append(checked["witness"])
            else:
                stage["rejected"].append({"id": bare["id"], "reason": "reference rejected"})
            policy = portfolio.get((task_id, checkpoint), {}).get("policies", {}).get(bare["id"])
            if policy is not None:
                policy_checked = _cached_receipt(stage_folder / key / "policy-screen.json", [binding, policy], lambda:
                    witness_methods_execution.screen_reference(stage_folder / key, registration, reference, context,
                                                               run_attempt=method_attempt, comparison_policy=policy))
                ready = policy_checked["status"] == "ready"
                policy_screens.append({"check": bare["id"] + "-policy", "policy": policy,
                                       "witness": policy_checked["witness"],
                                       "status": "accepted" if ready else "inconclusive",
                                       "comparison": policy_checked["comparison"],
                                       "required_labels": gate_portfolio.method_labels(policy_checked["witness"]),
                                       **({"public_input": gate_portfolio.migration_digest_input()} if number == 4 else {}),
                                       **({"supersedes": ["base", bare["id"], bare["id"]]}
                                          if number == 5 and checked["status"] != "ready" else {}),
                                       "reason": None if ready else policy_checked.get("reason"),
                                       "strict_screen": checked["status"]})
        if (task_id, checkpoint) in portfolio:
            prepared = portfolio[task_id, checkpoint]
            stage["contract"] = prepared["contract"]
            stage["registry"] = prepared["registry"]
            stage["control_lineage"] = prepared["control_lineage"]
            if "fourth_inventory" in prepared:
                stage["fourth_inventory"] = prepared["fourth_inventory"]
            if "fifth_inventory" in prepared:
                stage["fifth_inventory"] = prepared["fifth_inventory"]
                stage["carry_dispositions"] = prepared["carry_dispositions"]
                stage["documented_commands"] = prepared["documented_commands"]
            if "sixth_inventory" in prepared:
                stage["sixth_inventory"] = prepared["sixth_inventory"]
                stage["sixth_commands"] = prepared["sixth_commands"]
            if seventh:
                stage["seventh_inventory"] = prepared["seventh_inventory"]
                stage["seventh_commands"] = prepared["seventh_commands"]
            stage["extras"] = _screen_portfolio(prepared["proposals"], stage_folder, requirements, context,
                                                reference, reference_binding, stages=stages)
            next_policy = descriptor.get("coverage_next") and number == 5 and task_id == "scb-mvvault"
            stage["extras"]["G1.reproducibility"] = ([] if next_policy else policy_screens) or [
                {"check": "G1.reproducibility", "status": "not_applicable", "reason": "no registered method policy"}]
            if descriptor.get("coverage_next"):
                stage["extras"][gate_portfolio.NEXT_POLICY] = (policy_screens if next_policy else []) or [
                    {"check": gate_portfolio.NEXT_POLICY, "status": "not_applicable",
                     "reason": "No additional registered comparison policy"}]
            if descriptor.get("coverage_fourth"):
                _portfolio_contrasts(stage_folder, stage, context, reference_binding)
            if descriptor.get("coverage_fifth"):
                _portfolio_contrasts(stage_folder, stage, context, reference_binding, fifth=True)
            if descriptor.get("coverage_sixth"):
                _portfolio_contrasts(stage_folder, stage, context, reference_binding, sixth=True)
                _independent_contrasts(stage_folder, stage, context, reference_binding,
                                       holdouts.get(task_id, {}).get(checkpoint, []))
            if seventh:
                _portfolio_contrasts(stage_folder, stage, context, reference_binding, seventh=True)
                _independent_contrasts(stage_folder, stage, context, reference_binding,
                                       seventh_holdouts.get(task_id, {}).get(checkpoint, []), seventh=True)
            return task_id, checkpoint, stage
        for component, (family, propose) in EXTRAS.items():
            proposal = propose(number, requirements) if task_id == family else "different task family"
            if isinstance(proposal, str):
                stage["extras"][component] = {"status": "not_applicable", "reason": proposal}
                continue
            witness, labels = proposal
            key = feedback_run.fingerprint([witness, sorted(labels)])
            verdict = _cached_receipt(stage_folder / f"{key}.json",
                                      [reference_binding, witness, sorted(labels)], lambda: _screen_extra(
                stage_folder / key, witness, labels, requirements, context, reference))
            stage["extras"][component] = {"status": verdict["status"], "witness": witness,
                                           "required_labels": sorted(labels),
                                           "calibration": verdict,
                                           "reason": None if verdict["status"] == "accepted"
                                           else verdict.get("reason") or "calibration " + verdict["status"]}
        return task_id, checkpoint, stage

    entries = [(task_id, checkpoint, original) for task_id, stages in sorted(inputs.items())
               for checkpoint, original in sorted(stages.items(), key=lambda entry: int(entry[0]))]
    result = {task_id: {} for task_id in inputs}
    jobs = descriptor.get("calibration_jobs", 1) if portfolio else 1
    if not 1 <= jobs <= 32:
        raise ValueError("Invalid calibration parallelism")
    if jobs == 1:
        for task_id, checkpoint, stage in map(screen_stage, entries):
            result[task_id][checkpoint] = stage
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for task_id, checkpoint, stage in pool.map(screen_stage, entries):
                result[task_id][checkpoint] = stage
    return result


def _screen_portfolio(proposals, folder, requirements, context, reference, reference_binding, *, stages=None):
    result = {}
    for component, entries in proposals.items():
        screened = []
        for entry in entries:
            if entry["status"] != "proposed":
                screened.append(entry)
                continue
            witness, labels = entry["witness"], entry["required_labels"]
            if entry.get("kind") == "method":
                screened.append(_screen_carried_method(entry, folder, requirements, context,
                                                       reference, reference_binding, stages))
                continue
            if entry.get("kind") == "legacy_witness":
                screened.append(_screen_carried_witness(entry, folder, requirements, context,
                                                        reference, reference_binding))
                continue
            case = entry.get("calibration")
            if component.startswith(("G", "H", "I", "J", "K", "L", "M")) and (not case or not case.get("transfer")):
                screened.append({**entry, "status": "inconclusive", "reason": "missing independent calibration or transfer"})
                continue
            key = feedback_run.fingerprint([witness, labels, case])
            verdict = _cached_receipt(folder / f"portfolio-{key}.json",
                                      [reference_binding, witness, labels, case], lambda:
                                      _screen_extra(folder / key, witness, labels, requirements, context,
                                                    reference, case=case))
            screened.append({**entry, "status": verdict["status"], "screening": verdict,
                             "reason": None if verdict["status"] == "accepted" else
                             verdict.get("reason") or "calibration " + verdict["status"]})
        result[component] = screened
    return result


def _screen_carried_witness(entry, folder, requirements, context, reference, reference_binding):
    witness = entry["witness"]
    public_witness_bank.validate_witness(witness, requirements)
    key = feedback_run.fingerprint(["carry-public", witness])
    binding = [reference_binding, witness]
    attempts = [_cached_receipt(folder / key / f"attempt-{number}.json", [binding, number], lambda:
        gate_calibration.execute_attempt(reference, context, witness, set())) for number in (1, 2)]
    ready = all(attempt["verdict"]["status"] == "ok" for attempt in attempts)
    return {**entry, "status": "accepted" if ready else "inconclusive",
            "screening": {"official": {"attempts": attempts}},
            "reason": entry["reason"] if ready else "Earlier public comparison did not pass on the reference"}


def _screen_carried_method(entry, folder, requirements, context, reference, reference_binding, stages):
    witness = entry["witness"]
    try:
        witness_methods_bank.validate_frozen(witness, requirements, stages, screened=True)
    except ValueError as error:
        return {**entry, "status": "inconclusive", "reason": str(error)}
    bare = {key: value for key, value in witness.items() if key != "reference_checks"}
    key = feedback_run.fingerprint(["carry", bare])
    binding = [reference_binding, bare]

    def attempt(number):
        return _cached_receipt(folder / key / f"attempt-{number}.json", [binding, number], lambda:
                               witness_methods_execution.execute_once(reference, context, bare))

    registered = {"status": "ready", "method": bare["id"], "witness": bare, "prompt_sha256": key}
    checked = _cached_receipt(folder / key / "screen.json", binding, lambda:
        witness_methods_execution.screen_reference(folder / key, registered, reference, context, run_attempt=attempt))
    ready = checked["status"] == "ready" and all(
        gate_portfolio.method_comparison(receipt, label) is not None
        for receipt in checked["references"] for label in entry["required_labels"])
    return {**entry, "status": "accepted" if ready else "inconclusive", "screening": checked,
            "reason": entry["reason"] if ready else checked.get("reason", "Earlier comparison was not reached on the reference")}


def _scenario_calibration(entry):
    row = {"check": entry["check"], "status": entry["status"], "reason": entry.get("reason")}
    for field in ("comparison", "strict_screen", "contrasts", "independent_contrasts", "addition_comparisons",
                  "seventh_shared", "seventh_stage_gap"):
        if field in entry:
            row[field] = entry[field]
    screening = entry.get("screening")
    if screening is None:
        return row
    variants = [screening.get(name) for name in ("clean", "alternative", "official", "transfer")]
    variants += screening.get("mutations", [])
    attempts = [attempt for variant in variants if variant for attempt in variant.get("attempts", [])]
    attempts.extend(screening.get("references", []))
    row["executions"] = len(attempts)
    row["attempt_seconds"] = [attempt.get("seconds", 0) for attempt in attempts]
    row["seconds"] = sum(row["attempt_seconds"])
    if screening.get("conflict"):
        row["conflict"] = screening["conflict"]
    if "mutations" in screening:
        row["mutations"] = {item["id"]: item["status"] for item in screening["mutations"]}
    return row


def _calibration_summary(bank):
    result = {}
    for task, entries in bank.items():
        result[task] = {}
        for checkpoint, stage in entries.items():
            result[task][checkpoint] = {
                "accepted": {field: [witness["id"] for witness in stage.get(field, [])]
                             for field in ("witnesses", "model_witnesses", "method_witnesses")},
                "rejected": stage.get("rejected", []),
                "hypotheses_rejected": stage.get("hypotheses_rejected", []),
                "extras": {key: ([_scenario_calibration(item) for item in extra]
                                 if isinstance(extra, list) else
                                 {"status": extra["status"], "reason": extra.get("reason")})
                           for key, extra in stage["extras"].items()},
            }
            if "fourth_inventory" in stage:
                result[task][checkpoint]["fourth_inventory"] = stage["fourth_inventory"]
            if "fifth_inventory" in stage:
                result[task][checkpoint]["fifth_inventory"] = stage["fifth_inventory"]
                result[task][checkpoint]["carry_dispositions"] = stage["carry_dispositions"]
                result[task][checkpoint]["documented_commands"] = stage["documented_commands"]
            if "sixth_inventory" in stage:
                result[task][checkpoint]["sixth_inventory"] = stage["sixth_inventory"]
                result[task][checkpoint]["sixth_commands"] = stage["sixth_commands"]
            if "seventh_inventory" in stage:
                result[task][checkpoint]["seventh_inventory"] = stage["seventh_inventory"]
                result[task][checkpoint]["seventh_commands"] = stage["seventh_commands"]
    return result


def _screened_bank(descriptor, folder, screen_bank):
    return _cached_receipt(folder / "bank.json", descriptor,
                           lambda: screen_bank(descriptor, folder / "calibration"))


def _portfolio_ready(readiness, datasets):
    ready = readiness["admissions_ready"] and all(readiness["comparative_ready"].values())
    if any(row.get("coverage_seventh") for row in datasets):
        ready &= all(readiness["seventh_comparative_ready"].values())
        if any(row.get("evaluation_role") != "development" and row["kind"] == "new"
               and not row.get("clarifications") for row in datasets):
            ready &= readiness["seventh_design_ready"]
    return ready


def run(plan, output, *, verdicts=None, attribution=None, preflight=_preflight, screen_bank=_screen_bank,
        prepare_only=False, capture_only=False):
    """An incomplete run can be continued; a complete run only reads receipts."""
    if capture_only and (prepare_only or verdicts is not None or attribution is not None):
        raise ValueError("Capture-only mode cannot include preparation-only or assessments")
    output = diagnostic.private_output(output)
    with diagnostic.acquire_output_lock(output):
        if not isinstance(plan["run_id"], str) or not plan["run_id"]:
            raise ValueError("A registered run ID is required")
        if any((row.get("coverage_next") or row.get("coverage_third") or row.get("coverage_fourth")
                or row.get("coverage_fifth") or row.get("coverage_sixth") or row.get("coverage_seventh"))
               and row.get("coverage_version") != gate_portfolio.VERSION for row in plan["datasets"]):
            raise ValueError("Follow-up portfolios require the registered coverage schema")
        registration = _save(output / "registration.json", _registration(plan))
        frozen = output / "observations.json"
        sixth_round = any(row.get("coverage_sixth") for row in plan["datasets"])
        seventh_round = any(row.get("coverage_seventh") for row in plan["datasets"])
        if seventh_round:
            import gate_m_portfolio
        if prepare_only and not sixth_round:
            raise ValueError("Preparation-only mode requires sixth-round registration")
        if frozen.exists():
            if prepare_only:
                readiness = diagnostic.read(output / "readiness.json")
                ready = _portfolio_ready(readiness, plan["datasets"])
                return {"status": "complete" if ready else "BLOCKED", "blocked": {},
                        "reason": "Registered public preparation", "readiness": readiness}
            bundle = _cached_receipt(frozen, registration, lambda: None)
            _save(output / "blind-packets.json", _blind_packets(bundle["observations"]))
            if capture_only:
                return {"status": "awaiting_assessment", "blocked": bundle["blocked"],
                        "drafts": len(bundle["grades"]), "observations": len(bundle["observations"])}
            report = _summary(output, bundle["planned"], bundle["observations"], bundle["grades"], verdicts or {},
                              plan=plan, bundle=bundle, attribution=attribution)
            return {"status": report["status"], "report": report, "blocked": report["blocked"],
                    "auxiliary": bundle["auxiliary"]}
        if seventh_round and (verdicts is not None or attribution is not None):
            raise ValueError("Seventh-round assessment requires frozen observations")
        planned, observations, grades, blocked, calibration = [], [], [], {}, {}
        retryable = False
        datasets = plan["datasets"]
        if len({d["id"] for d in datasets}) != len(datasets):
            raise ValueError("Duplicate dataset ID")
        coverage = [d for d in datasets if d.get("coverage_version") == gate_portfolio.VERSION]
        if coverage and (len(coverage) != len(datasets) or
                         plan.get("coverage_registration") != gate_portfolio.registration(datasets)):
            raise ValueError("Missing or inconsistent coverage registration")
        auxiliary = {}
        try:
            is_resume = (output / "preflight.json").exists()
            stand = _cached_receipt(output / "preflight.json", registration,
                                    lambda: preflight(_families(plan)) if preflight is _preflight else preflight(),
                                    bind_stand=False)
            if is_resume and preflight is _preflight:
                import gate_l_stand
                with _conditions(None):
                    source = slop.verify_source()
                    images = slop.pin_images(True, families=_families(plan))
                if ({"source": source, "images": images, "static": gate_l_stand.static_tool_receipt()}
                        != {key: stand[key] for key in ("source", "images", "static")}):
                    raise ValueError("Registered stand changed")
            # Use pinned image identities from the initial stand verification
            # even after a process restart.
            if "images" in stand:
                slop.IMAGES.update(stand["images"])
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            blocked["stand"] = f"stand unavailable: {type(error).__name__}"
            if sixth_round and isinstance(error, RuntimeError):
                blocked["stand"] += f": {error}"
            retryable = True
        ready_datasets = [] if "stand" in blocked else datasets
        screened = {}
        if coverage:
            # Fix all public scenarios and admissions before opening any D in any dataset.
            for descriptor in ready_datasets:
                folder = output / feedback_run.fingerprint(descriptor["id"])
                with _conditions(descriptor.get("clarifications")):
                    try:
                        if screen_bank is _screen_bank:
                            gate_inputs.load_bank(descriptor)
                        screened[descriptor["id"]] = _screened_bank(descriptor, folder, screen_bank)
                        calibration[descriptor["id"]] = _calibration_summary(screened[descriptor["id"]])
                    except (FileNotFoundError, RuntimeError, subprocess.SubprocessError) as error:
                        blocked[descriptor["id"]] = f"unavailable calibration: {type(error).__name__}"
                        retryable = True
            if len(screened) != len(ready_datasets):
                blocked["portfolio"] = "all registered calibration must complete before any draft is opened"
                ready_datasets = []
        readiness = None
        if sixth_round:
            import gate_l_portfolio
            if len(screened) == len(datasets):
                readiness = (gate_m_portfolio.bank_readiness(screened, datasets) if seventh_round
                             else gate_l_portfolio.bank_readiness(screened))
                readiness["bank_fingerprints"] = {name: feedback_run.fingerprint(bank)
                                                   for name, bank in screened.items()}
                _save(output / "readiness.json", readiness)
                complete_portfolio = _portfolio_ready(readiness, datasets)
                if not complete_portfolio and any(row.get("evaluation_role") != "development" for row in datasets):
                    blocked["readiness"] = "mandatory comparisons or comparative calibration incomplete"
                    ready_datasets = []
                    retryable = True
            if prepare_only:
                return {"status": "complete" if readiness and not blocked and complete_portfolio else "BLOCKED",
                        "reason": "Public preparation only", "blocked": blocked, "readiness": readiness}
        if ready_datasets:
            for field in ("autonomous", "transitions", "test_pairs"):
                if field in plan:
                    try:
                        auxiliary.update(_auxiliary({field: plan[field]}, output))
                    except FileNotFoundError:
                        blocked[field] = "registered auxiliary input unavailable"
                        retryable = True
        for descriptor in sorted(ready_datasets, key=lambda row: row["kind"] == "historical"):
            folder = output / feedback_run.fingerprint(descriptor["id"])
            with _conditions(descriptor.get("clarifications")):
                try:
                    if coverage:
                        bank = screened[descriptor["id"]]
                    else:
                        if screen_bank is _screen_bank:
                            gate_inputs.load_bank(descriptor)
                        bank = _screened_bank(descriptor, folder, screen_bank)
                    calibration[descriptor["id"]] = _calibration_summary(bank)
                    gaps = []
                    pairs = gate_inputs.load_pairs(descriptor)
                    expected, rows = capture_population(folder, pairs, bank, jobs=plan.get("jobs", 1))
                    planned.extend(expected)
                    observations.extend(rows)
                    registered = {gate_metrics.row_key(row): row for row in expected}
                    effective = gate_metrics.effective_rows(registered, registered)
                    baseline_gaps = (any(row["source"] == "base" and row["applicable"] and not row.get("admitted", True)
                                         for row in effective.values()) if coverage else
                                     any(stage.get("rejected") for stages in bank.values() for stage in stages.values()))
                    extra_gaps = (any(row["source"] == "extra" and row["applicable"] and not row.get("admitted", True)
                                      for row in effective.values()) if coverage else
                                  any(extra["status"] not in {"accepted", "not_applicable", "hypothesis"}
                                      for stages in bank.values() for stage in stages.values()
                                      for _, extra in gate_portfolio.registered_rows(stage["extras"])))
                    if baseline_gaps:
                        gaps.append("registered baseline checks rejected during calibration")
                    if extra_gaps:
                        gaps.append("applicable additions not admitted during calibration")
                    if len(rows) != len(expected):
                        gaps.append("missing observations")
                        retryable = True
                    # Grading data is read only after the current population has been captured.
                    submitted_grades = gate_inputs.load_grades(descriptor, pairs)
                    grades.extend(submitted_grades)
                    if any(row["grade"] is None for row in submitted_grades):
                        gaps.append("missing grade receipts")
                        retryable = True
                    if gaps:
                        blocked[descriptor["id"]] = ", ".join(gaps)
                except (FileNotFoundError, RuntimeError, subprocess.SubprocessError) as error:
                    blocked[descriptor["id"]] = f"unavailable input or environment: {type(error).__name__}"
                    retryable = True
        bundle = {"planned": planned, "observations": observations, "grades": grades,
                  "blocked": blocked, "auxiliary": auxiliary, "calibration": calibration}
        if sixth_round:
            bundle["readiness"] = readiness
        packets = None if seventh_round and retryable else _blind_packets(observations)
        if not retryable:
            _cached_receipt(frozen, registration, lambda: bundle)
            _save(output / "blind-packets.json", packets)
        else:
            digest = feedback_run.fingerprint(bundle)
            _save(output / "partial" / (digest + ".json"), bundle)
            if packets is not None:
                _save(output / "partial" / (digest + "-blind-packets.json"), packets)
        if capture_only or (seventh_round and retryable):
            return {"status": "BLOCKED" if retryable else "awaiting_assessment", "blocked": blocked,
                    "drafts": len(grades), "observations": len(observations)}
        report = _summary(output, planned, observations, grades, verdicts or {}, plan=plan, bundle=bundle, attribution=attribution)
        return {"status": report["status"], "blocked": report["blocked"],
                "report": report, "auxiliary": auxiliary}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verdicts", type=Path)
    parser.add_argument("--attribution", type=Path)
    parser.add_argument("--legacy", action="store_true", help="register only the original gate and Q4/Q5")
    parser.add_argument("--contributions", action="store_true",
                        help="include per-component counts in the assessment report")
    parser.add_argument("--coverage", action="store_true", help="register the G0–G9 coverage mode")
    parser.add_argument("--coverage-next", action="store_true",
                        help="register G0–G9 and independently toggle the follow-up scenarios")
    parser.add_argument("--coverage-third", action="store_true",
                        help="register G, H and independently toggle the third-round scenarios")
    parser.add_argument("--coverage-fourth", action="store_true",
                        help="register G, H, I and independently toggle the fourth-round scenarios")
    parser.add_argument("--coverage-fifth", action="store_true", help="register G–J and fifth-round scenarios")
    parser.add_argument("--coverage-sixth", action="store_true", help="register G–K and sixth-round scenarios")
    parser.add_argument("--coverage-seventh", action="store_true", help="register G–M (default)")
    parser.add_argument("--prepare-only", action="store_true", help="screen registered public bank without opening drafts")
    parser.add_argument("--capture-only", action="store_true", help="freeze observations and blind packets before assessment")
    registration = parser.add_mutually_exclusive_group()
    registration.add_argument("--register-historical", type=Path, metavar="R2")
    registration.add_argument("--register-public", action="store_true", help="register the 189 bundled historical drafts")
    parser.add_argument("--r1", type=Path, help="original author archive root")
    parser.add_argument("--r3", type=Path, help="independent method archive root")
    parser.add_argument("--bank", type=Path, help="frozen public bank including active methods")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--local-calibration", action="store_true", help="run only bundled synthetic fixtures")
    args = parser.parse_args(argv)
    registering = args.register_public or args.register_historical
    modes = (args.coverage, args.coverage_next, args.coverage_third, args.coverage_fourth,
             args.coverage_fifth, args.coverage_sixth, args.coverage_seventh)
    if (args.legacy or any(modes)) and not registering:
        parser.error("Choose the gate only during registration")
    if args.legacy and any(modes):
        parser.error("--legacy cannot be combined with a coverage mode")
    if args.contributions and (registering or args.capture_only or args.prepare_only or args.local_calibration):
        parser.error("--contributions is an assessment report option")
    if registering and not args.legacy and not any(modes):
        args.coverage_seventh = True
    if args.coverage_seventh:
        args.coverage_sixth = True
    if args.coverage_sixth:
        args.coverage_fifth = True
    if args.capture_only and (args.prepare_only or args.verdicts or args.attribution or registering or args.local_calibration):
        parser.error("Capture-only mode requires a replay plan without assessments")
    if args.prepare_only and (args.verdicts or args.attribution or registering or args.local_calibration):
        parser.error("Preparation-only mode requires a replay plan without assessments")
    if args.local_calibration:
        if args.plan or args.output or args.bank or registering or args.verdicts or args.r1 or args.r3:
            parser.error("Local calibration accepts no external inputs")
        calibration = gate_calibration.local_calibration_report()
        checks = {}
        for component, result in zip(EXTRAS, calibration["checks"], strict=True):
            assigned = [item for item in result["mutations"] if item["status"] != "equivalent"]
            clean = [*result["clean"]["attempts"], *result["alternative"]["attempts"]]
            checks[component] = {
                "status": result["status"],
                "detected": sum(item["status"] == "detected" for item in assigned),
                "mutations": len(assigned),
                "clean_passed": sum(item["verdict"]["status"] == "ok" for item in clean),
                "clean_attempts": len(clean),
                "executions": len(clean) + sum(len(item.get("attempts", [])) for item in assigned),
            }
        print(json.dumps({"scope": calibration["scope"], "checks": checks}, indent=2))
        return int(any(row["status"] != "accepted" for row in checks.values()))
    if registering:
        if not args.plan or args.plan.exists() or args.output or args.verdicts:
            parser.error("Registration needs a new --plan")
        if not 1 <= args.jobs <= 32:
            parser.error("--jobs must be in 1..32")
        if not args.plan.parent.resolve().is_dir() or args.plan.resolve().is_relative_to(diagnostic.REPO.resolve()):
            parser.error("Register in an existing directory outside the repository")
        if args.register_public:
            if args.r1 or args.r3 or args.bank:
                parser.error("Public replay uses only its bundled inputs")
            import public189
            descriptor = public189.descriptor()
        elif args.r1 and args.r3 and not args.bank:
            source = args.register_historical.resolve()
            import gate_archive
            descriptor = gate_archive.descriptor(args.r1, source, args.r3)
        elif args.bank and not args.r1 and not args.r3:
            source = args.register_historical.resolve()
            bank = args.bank.resolve()
            descriptor = {"id": "historical", "kind": "historical", "source": str(source),
                          "bank": {"path": str(bank), "sha256": _sha(bank)},
                          "registration_sha256": feedback_run.fingerprint(diagnostic.read(source / "feedback" / "plan.json")),
                          "plan_sha256": feedback_run.fingerprint(diagnostic.read(source / "feedback-plan.json"))}
            gate_inputs.load_bank(descriptor)
        else:
            parser.error("Registration needs both --r1 and --r3, or the original --bank")
        if args.coverage or args.coverage_next or args.coverage_third or args.coverage_fourth or args.coverage_fifth:
            descriptor["coverage_version"] = gate_portfolio.VERSION
            descriptor["calibration_jobs"] = args.jobs
        if args.coverage_next or args.coverage_third or args.coverage_fourth or args.coverage_fifth:
            descriptor["coverage_next"] = True
        if args.coverage_third or args.coverage_fourth or args.coverage_fifth:
            descriptor["coverage_third"] = True
        if args.coverage_fourth or args.coverage_fifth:
            descriptor["coverage_fourth"] = True
        if args.coverage_fifth:
            descriptor["coverage_fifth"] = True
        if args.coverage_sixth:
            descriptor["coverage_sixth"] = True
        if args.coverage_seventh:
            descriptor["coverage_seventh"] = True
            descriptor["evaluation_role"] = "development"
        plan = {"run_id": feedback_run.fingerprint(descriptor), "datasets": [descriptor], "jobs": args.jobs}
        if args.coverage or args.coverage_next or args.coverage_third or args.coverage_fourth or args.coverage_fifth:
            plan["coverage_registration"] = gate_portfolio.registration(plan["datasets"])
        _save(args.plan, plan)
        return 0
    if not args.plan or not args.output or args.r1 or args.r3 or args.bank:
        parser.error("Replay needs --plan and --output")
    result = run(diagnostic.read(args.plan), args.output,
                 verdicts=diagnostic.read(args.verdicts) if args.verdicts else None,
                 attribution=diagnostic.read(args.attribution) if args.attribution else None,
                 prepare_only=args.prepare_only, capture_only=args.capture_only)
    summary = {"status": result["status"], "reason": result.get("reason"), "blocked": result.get("blocked", {})}
    if args.capture_only:
        summary.update(drafts=result["drafts"], observations=result["observations"])
    if args.contributions and "report" in result:
        summary["contributions"] = {name: gate_metrics.contribution_counts(dataset)
                                    for name, dataset in result["report"]["datasets"].items()}
    print(json.dumps(summary, ensure_ascii=False))
    return int(result["status"] == "BLOCKED")


if __name__ == "__main__":
    raise SystemExit(main())
