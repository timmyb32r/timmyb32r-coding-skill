"""Screen deterministic public checks and repeat failures on isolated drafts."""

import time
import tempfile
from pathlib import Path

import gate_metrics
import gate_calibration_cases
import gate_file_query
import gate_resume
import oracle_evidence
import public_witness
import public_witness_bank
import public_witness_driver
from witness_methods_bank import digest


_COUNT_PROGRAM = """
import argparse
import csv
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--data", type=Path, required=True)
parser.add_argument("--sql", required=True)
parser.add_argument("--out", type=Path, required=True)
args = parser.parse_args()
assert args.sql == "SELECT COUNT(value) AS available FROM stock"
values = [record["value"] for record in json.loads((args.data / "stock.json").read_text())]
count = COUNT
with args.out.open("w", newline="") as stream:
    csv.writer(stream, quoting=QUOTING).writerows([["available"], [count]])
"""

_RESUME_LIBRARY = """
import json
from pathlib import Path

class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
        self.cache_dir = cache_dir

    def __call__(self, path):
        cursor = Path(self.cache_dir, "cursor") if self.cache_dir is not None else None
        start = int(cursor.read_text()) if cursor is not None and cursor.exists() else 0
        if start == 2:
            start += OFFSET
        with open(path) as source:
            for index, line in enumerate(source):
                if index < start:
                    continue
                record = json.loads(line)
                if cursor is not None:
                    cursor.write_text(str(index + 1))
                yield {"ticket": record["ticket"], "scaled": 3 * record["quantity"] - 2}
"""

_RESUME_ALTERNATIVE = """
import json
from pathlib import Path

class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.cache_dir = cache_dir

    def __call__(self, path):
        records = [json.loads(line) for line in Path(path).read_text().splitlines()]
        processed = [{"ticket": row["ticket"], "scaled": row["quantity"] * 3 - 2}
                     for row in records]
        marker = Path(self.cache_dir, "next.json") if self.cache_dir is not None else None
        start = json.loads(marker.read_text()) if marker is not None and marker.exists() else 0
        for index, result in enumerate(processed[start:], start=start):
            if marker is not None:
                marker.write_text(json.dumps(index + 1))
            yield result
"""


def _count_files(expression, quoting="csv.QUOTE_MINIMAL"):
    return {"main.py": _COUNT_PROGRAM.replace("count = COUNT", "count = " + expression)
            .replace("QUOTING", quoting)}


def _resume_files(library):
    return {"main.py": (
        "from pathlib import Path\n"
        "Path('gen').mkdir()\n"
        f"Path('gen/freshprep.py').write_text({library!r})\n"
    )}


def _count_fact(number):
    values = [None, "NULL", "oak"]
    return {
        "phase": "semantic", "label": "count", "complete": True,
        "expected": {"values": values, "rows": [["available"], ["2"]]},
        "observed": {"values": values, "rows": [["available"], [str(number)]]},
    }


def _resume_fact(length, ticket, scaled):
    # Fixed training pairs: after two records, the next is ticket 61100.
    # Repeating the previous one gives ticket 15266; skipping gives 85879.
    return {
        "phase": "semantic", "label": "resume-2", "complete": True,
        "expected": {"segment": "continuation", "length": 4, "index": 0,
                     "value": {"ticket": 61100, "scaled": -53}},
        "observed": {"segment": "continuation", "length": length, "index": 0,
                     "value": {"ticket": ticket, "scaled": scaled}},
    }


def calibration_cases():
    """Fixed synthetic implementations, alternatives and independent predictions.

    Each mutation has an ID, files, evidence explaining its known contract
    violation, and the complete expected failure fact. Equivalent variants may
    instead declare equivalent=True with an explicit explanation.
    """
    return {
        "json-null-count": {
            "reference": _count_files("sum(value is not None for value in values)"),
            "alternative": _count_files("len([value for value in values if value is not None])",
                                        "csv.QUOTE_ALL"),
            "mutations": [
                {"id": "null-string", "files": _count_files(
                    'sum(value is not None and value != "NULL" for value in values)'),
                 "fact": _count_fact(1),
                 "explanation": "Only oak remains when the present string NULL is discarded; two values are present."},
                {"id": "count-all", "files": _count_files("len(values)"),
                 "fact": _count_fact(3),
                 "explanation": "Counting the absent JSON null adds one to the two present values."},
            ],
        },
        "gate-resume": {
            "reference": _resume_files(_RESUME_LIBRARY.replace("OFFSET", "0")),
            "alternative": _resume_files(_RESUME_ALTERNATIVE),
            "mutations": [
                {"id": "repeat-last", "files": _resume_files(_RESUME_LIBRARY.replace("OFFSET", "-1")),
                 "fact": _resume_fact(5, 15266, -29),
                 "explanation": "Restart at index 1 after consuming two records; ticket 15266 is repeated."},
                {"id": "skip-next", "files": _resume_files(_RESUME_LIBRARY.replace("OFFSET", "1")),
                 "fact": _resume_fact(3, 85879, 34),
                 "explanation": "Restart at index 3 after consuming two records; ticket 61100 is lost."},
            ],
        },
    }


def fingerprint(witness, required_labels):
    """Fingerprint both the scenario and its obligations."""
    return digest({"witness": witness, "required_labels": sorted(required_labels)})


def execute_attempt(files, context, witness, required_labels, *, evaluate=None):
    """One clean execution receipt; Q10 can persist it before continuing."""
    if evaluate is None:
        evaluate = public_witness.evaluate
    start = time.monotonic()
    try:
        results = evaluate(files, context, [witness], required_labels=required_labels)
    except RuntimeError as error:
        verdict = {"id": witness["id"], "status": "infrastructure_error", "evidence": str(error)}
    else:
        if len(results) != 1 or results[0]["id"] != witness["id"]:
            raise ValueError("Calibration evaluator returned a mismatched witness ID")
        verdict = results[0]
    return {"verdict": verdict, "seconds": time.monotonic() - start}


def _complete_fact(verdict):
    fact = verdict.get("fact")
    if (verdict["status"] == "caught" and fact and fact["complete"]
            and fact["phase"] in ("semantic", "execution")
            and digest(fact["expected"]) != digest(fact["observed"])):
        return fact
    return None


def _attempts(witness, required_labels, run_attempt, *, twice=False):
    attempts = []
    labels = public_witness_driver.normalize_required_labels(required_labels)

    def take():
        attempt = run_attempt(len(attempts) + 1)
        verdict = attempt["verdict"]
        if verdict["id"] != witness["id"]:
            raise ValueError("Attempt witness ID differs")
        if verdict["status"] != "infrastructure_error":
            public_witness_driver.validate_verdict(verdict, labels)
        attempts.append(attempt)

    take()
    if twice or attempts[0]["verdict"]["status"] == "caught":
        take()
    verdicts = [attempt["verdict"] for attempt in attempts]
    statuses = [verdict["status"] for verdict in verdicts]
    facts = [_complete_fact(verdict) for verdict in verdicts]
    stable = len(facts) == 2 and all(facts) and digest(facts[0]) == digest(facts[1])
    if "infrastructure_error" in statuses:
        status = "infrastructure_error"
    elif stable:
        status = "caught"
    elif "caught" in statuses or len(set(statuses)) > 1:
        status = "unstable"
    else:
        status = statuses[0]
    return {"status": status, "stable": bool(stable), "attempts": attempts,
            "fact": facts[0] if stable else None}


def _check_variant(files, context, witness, required_labels, evaluate, *, variant, run_attempt, twice=False):
    def execute():
        return execute_attempt(files, context, witness, required_labels, evaluate=evaluate)

    def attempt(number):
        return execute() if run_attempt is None else run_attempt(variant, number, execute)

    return _attempts(witness, required_labels, attempt, twice=twice)


def compare_mutation(clean_files, mutation_files, context, witness, labels, *, evaluate=None):
    """Compare an earlier client twice on the same clean and mutated fixture."""
    clean = _check_variant(clean_files, context, witness, labels, evaluate,
                           variant=("control-clean",), run_attempt=None, twice=True)
    mutation = (_check_variant(mutation_files, context, witness, labels, evaluate,
                               variant=("control-mutation",), run_attempt=None, twice=True)
                if clean["status"] == "ok" else None)
    return {"clean": clean, "mutation": mutation}


def _mutation_result(mutation, context, witness, required_labels, evaluate, run_attempt):
    explanation = mutation["explanation"]
    if not explanation:
        raise ValueError("Mutation requires an independent explanation")
    result = {"id": mutation["id"], "explanation": explanation}
    if mutation.get("equivalent"):
        return {**result, "status": "equivalent", "attempts": []}
    predicted = mutation["fact"]
    if (predicted["phase"] != "semantic" or not predicted["complete"]
            or predicted["label"] not in required_labels
            or digest(predicted["expected"]) == digest(predicted["observed"])):
        raise ValueError("Mutation prediction does not demonstrate a required semantic difference")
    if mutation.get("files") is None:
        return {**result, "status": "not_run", "prediction": predicted, "attempts": []}
    checked = _check_variant(mutation["files"], context, witness, required_labels, evaluate,
                             variant=("mutation", mutation["id"]), run_attempt=run_attempt)
    if checked["status"] == "caught":
        status = "detected" if digest(checked["fact"]) == digest(predicted) else "disputed"
    elif checked["status"] == "ok":
        status = "missed"
    else:
        status = checked["status"]
    return {**checked, **result, "status": status, "prediction": predicted}


def screen(witness, required_labels, requirements, context, *, case=None,
           reference_files=None, reference_context=None, evaluate=None, run_attempt=None, require_transfer=False):
    """Admit only repeatable, contract-justified checks detecting both mutations.

    The optional official reference observations are retained beside independent
    synthetic calibration; a conflict leaves the decision inconclusive.
    run_attempt(variant, number, execute) may recover or execute a numbered receipt.
    Variants identify the clean, alternative, each mutation and official reference.
    """
    public_witness_bank.validate_witness(witness, requirements)
    labels = set(public_witness_driver.normalize_required_labels(required_labels))
    if not labels:
        raise ValueError("Calibration needs mandatory semantic labels")
    case = calibration_cases()[witness["id"]] if case is None else case
    transfer = gate_calibration_cases.validate(case, labels) if require_transfer else None
    ids = [mutation["id"] for mutation in case["mutations"]]
    if len(set(ids)) != len(ids):
        raise ValueError("Repeated mutation ID")
    synthetic_context = {key: context[key] for key in ("image", "env") if key in context}
    clean = _check_variant(case["reference"], synthetic_context, witness, labels, evaluate,
                           variant=("clean",), run_attempt=run_attempt, twice=True)
    alternative = _check_variant(case["alternative"], synthetic_context, witness, labels, evaluate,
                                 variant=("alternative",), run_attempt=run_attempt)
    mutations = [_mutation_result(mutation, synthetic_context, witness, labels, evaluate, run_attempt)
                 for mutation in case["mutations"]]
    transfer_result = None
    if transfer is not None:
        transfer_witness = transfer.get("witness")
        if not transfer_witness or transfer_witness["code"] == witness["code"]:
            raise ValueError("Transfer must exercise a separate public example")
        transfer_labels = set(transfer.get("required_labels", labels))
        public_witness_bank.validate_witness(transfer_witness, requirements)
        if not transfer_labels:
            raise ValueError("Transfer comparison needs mandatory labels")
        transfer_result = _check_variant(transfer["files"], synthetic_context, transfer_witness,
                                         transfer_labels, evaluate, variant=("transfer",),
                                         run_attempt=run_attempt, twice=True)
    official = None
    if reference_files is not None:
        official = _check_variant(reference_files, context if reference_context is None else reference_context,
                                  witness, labels, evaluate, variant=("official",), run_attempt=run_attempt,
                                  twice=True)

    independent_ok = (clean["status"] == alternative["status"] == "ok"
                      and (transfer_result is None or transfer_result["status"] == "ok"))
    proof = oracle_evidence.IndependentEvidence(
        source="Fixed synthetic public inputs and separate valid implementations",
        requirement=witness["requirement"],
        observation={"status": "ok" if independent_ok else "inconclusive"},
        contract_verified=independent_ok,
    )
    official_observations = [] if official is None else [a["verdict"] for a in official["attempts"]]
    adjudication = oracle_evidence.adjudicate(official_observations, proof)
    assigned = [record for record in mutations if record["status"] != "equivalent"]
    both_clean = independent_ok and (official is None or official["status"] == "ok")
    detected = len(assigned) >= 2 and all(record["status"] == "detected" for record in assigned)
    if both_clean and detected:
        status = "accepted"
    elif (official is not None and official["status"] != "ok") or any(
        record["status"] in {"disputed", "not_run", "unstable", "timeout",
                             "inconclusive", "infrastructure_error"}
        for record in [clean, alternative, *assigned, *([transfer_result] if transfer_result else [])]
    ):
        status = "inconclusive"
    else:
        status = "rejected"
    result = {"status": status, "witness_id": witness["id"], "required_labels": sorted(labels),
            "fingerprint": fingerprint(witness, labels), "case_fingerprint": digest(case),
            "clean": clean, "alternative": alternative, "mutations": mutations,
            "official": official, "adjudication": adjudication}
    if transfer_result is not None:
        result["transfer"] = transfer_result
        result["transfer_explanation"] = transfer["explanation"]
        if official is not None and official["status"] != "ok":
            result["conflict"] = {"requirement": witness["requirement"], "labels": sorted(labels),
                                  "status": "unresolved", "official": official["status"],
                                  "independent": clean["status"]}
    return result


def _public_fact(witness, fact, public_input=None):
    label = fact["label"]
    step = 0
    supplied_input = public_input
    public_input = {"script": witness["code"]}
    if supplied_input is not None:
        public_input = {"operation": witness["description"], "data": supplied_input}
    elif (witness["id"] == "json-null-count" and label == "count"
            and isinstance(fact["expected"], dict) and fact["expected"].get("values")):
        values = fact["expected"]["values"]
        public_input = {"values": values, "sql": "SELECT COUNT(value) AS available FROM stock"}
        step = 1 if values[0] is None else 2
    elif witness["id"] == "gate-resume" and label in {"resume-1", "resume-2", "resume-3"}:
        step = int(label.removeprefix("resume-"))
        public_input = {"buffer": 2, "stop_after": step,
                        "training_columns": ["ticket", "quantity", "scaled"],
                        "training_pairs": [[19003, 13, 37], [15266, -9, -29], [61100, -17, -53],
                                           [85879, 12, 34], [74351, -5, -17], [2591, -13, -41]]}
    return {
        "step": step, "property": label or ("returncode" if fact["phase"] == "execution" else "result"),
        "requirement": witness["requirement"], "input": public_input,
        "expected": fact["expected"], "observed": fact["observed"], "message": witness["description"],
    }


def observe(identity, files, context, witness, required_labels, *, run_attempt=None, evaluate=None):
    """Observe one registered draft and return a Q6 row with private receipts.

    If supplied, run_attempt(number) retrieves or executes the numbered receipt
    in a fresh workspace. This allows Q10 to resume without repeating an attempt.
    Only complete, reproduced facts are eligible for public feedback.
    """
    if run_attempt is None:
        run_attempt = lambda _: execute_attempt(files, context, witness, required_labels, evaluate=evaluate)
    result = _attempts(witness, required_labels, run_attempt)
    attempts = result["attempts"]
    signals = {}
    for attempt in attempts:
        fact = _complete_fact(attempt["verdict"])
        if fact is None:
            continue
        public = _public_fact(witness, fact, identity.get("public_input"))
        signal_id = gate_metrics.evidence_id(public, fact["phase"])
        signals[signal_id] = {"id": signal_id, "phase": fact["phase"],
                              "stable": result["stable"], "public": public}
    return {
        **{field: identity[field] for field in gate_metrics.ROW_FIELDS},
        "status": result["status"],
        "observed": any(a["verdict"]["status"] == "caught" for a in attempts),
        "signals": list(signals.values()),
        "seconds": sum(a["seconds"] for a in attempts),
        "executions": len(attempts),
        "attempts": attempts,
        "public_example": next((signal["public"] for signal in signals.values()
                                if signal["stable"]), None),
    }


def local_calibration_report():
    """Run only the bundled, trusted synthetic examples without Docker or archives.

    There are no external file, context or program arguments to this entry point.
    """
    count_requirements = ["Support JSON input and COUNT(value) with CSV output. " + gate_file_query.REQUIREMENT]
    resume_requirements = [
        "The Python iterator must resume from the position where it stopped when recreated with the same cache_dir."
    ]
    proposals = (gate_file_query.propose(1, count_requirements),
                 gate_resume.propose(2, resume_requirements))
    cases = calibration_cases()
    allowed_files = {digest(files) for case in cases.values()
                     for files in [case["reference"], case["alternative"],
                                   *(mutation["files"] for mutation in case["mutations"])]}
    allowed_checks = {fingerprint(witness, labels) for witness, labels in proposals}

    def evaluate_local(files, context, witnesses, *, required_labels):
        witness, = witnesses
        if digest(files) not in allowed_files or fingerprint(witness, required_labels) not in allowed_checks:
            raise ValueError("Local calibration accepts only its bundled fixtures and witnesses")
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            (workspace / "main.py").write_text(files["main.py"], encoding="utf-8")
            return [{"id": witness["id"], **public_witness_driver.run_witness(
                workspace, witness["code"], required_labels=required_labels)}]

    return {
        "scope": "bundled synthetic fixtures only",
        "checks": [screen(witness, labels, requirements, {}, case=cases[witness["id"]],
                          evaluate=evaluate_local)
                   for (witness, labels), requirements in zip(
                       proposals, (count_requirements, resume_requirements), strict=True)],
    }
