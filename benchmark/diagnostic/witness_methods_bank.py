"""Generate one independently motivated public witness per method and stage."""

import ast
from itertools import combinations, product
import json
from pathlib import Path

from diagnostic import model, read, record
from witness_methods_scenario import same_json_value


# Complements the existing gate. Frozen before any new candidate is opened.
DEFAULT_METHODS = ("M08", "M09", "M12")


def digest(value):
    return model.digest(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False))


# Roles refer to actual checked operation IDs, not a description of intended calls.
METHODS = {
    "C0": ("", ("result",)),
    "M01": ("Reconstruct a literal documented example from self-contained fixtures; "
            "compare its demonstrated result, quoting the example.", ("example",)),
    "M02": ("Test the closest allowed values below, at and above a boundary. "
            "Include numeric values in method_data.values in the same order.", ("below", "at", "above")),
    "M03": ("Choose two or three binary factors. Greedily cover all allowed pairs with "
            "at most eight rows, breaking ties in level order. Supply factors as lists "
            "of two distinct strings, rows as {step, levels}, and forbidden as full "
            "level arrays. Each level must be visible in actual input.", ("rows",)),
    "M04": ("Combine two grammar constructs where one changes the meaning of the other. "
            "Supply the two literal input fragments in method_data.fragments.", ("combined",)),
    "M05": ("Distinguish two easily confused legal representations by changing one field. "
            "Compare the promised outcomes.", ("first", "second")),
    "M06": ("Show a valid request, violate just one precondition, then verify the "
            "absence of the promised side effect.", ("valid", "invalid", "state")),
    "M07": ("Compute a tiny expected result independently by brute-force enumeration. "
            "Supply method_data.cases as the distinct enumerated alternatives (at least two), "
            "and compare the selected answer or property against the computed result.", ("model",)),
    "M08": ("Transform an input while preserving a specified result. Compare an actual "
            "result of both calls and the invariant, using a common observation label "
            "for the unchanged field.", ("original", "transformed")),
    "M09": ("Change one significant input and independently compute the expected numeric "
            "difference; record both numeric public results with the same observation label "
            "and supply method_data.delta.", ("before", "after")),
    "M10": ("Compare a full-input result with composition of at least two part results. "
            "Check each part and compare composition to full.", ("full", "parts")),
    "M11": ("Export, independently check the intermediate representation, import into "
            "clean state, then compare the restored data.", ("export", "imported", "restored")),
    "M12": ("Compare two equivalent public paths on independent copies of one input. "
            "Use the same comparison label for the shared promised result.", ("path1", "path2")),
    "M13": ("Choose at least three state transitions and independently compute/check "
            "state after every transition.", ("transitions",)),
    "M14": ("Write A, modify B, then read A to check isolation. Alternatively recreate "
            "a key and check the contract for generation changes.", ("first", "change", "read")),
    "M15": ("Compare a clean run to a failure, recovery and retry sequence. "
            "Check failure, retry and final effect.", ("clean", "failure", "retry", "effect")),
    "M16": ("Use a prior client's public guarantee and new behavior together. "
            "Include a short prior guarantee quote in method_data.prior_quote and "
            "its checkpoint number in method_data.prior_stage.", ("old", "new", "old_again")),
}

PROMPT_API = """Use a Python scenario with standard library only. Each run starts
in a fresh candidate working directory. Create fixtures yourself. Do not edit
candidate source or read its implementation. Use at most eight public operations
and 32 trace entries. Use run_cli(*argv, input=None, timeout=10,
expected_returncode=0) for CLI; it records the actual command/input and checks
the documented exit code before returning CompletedProcess. Expected domain
errors may specify expected_returncode explicitly. For localhost HTTP or other
public operations, call operation(label, actual_input) immediately before the
real invocation and keep the returned step ID. Server readiness polling is
bounded separately, and do terminate the server in finally. Use
observe(label, expected, observed, operation=None) to compare concrete JSON
values exactly, or check(condition, expected, observed, operation=None) for
contract properties. The operation argument defaults to the latest public
operation. Compare the actual result of the specified operation, never a
constant True or a fabricated observation. Use explicit checks for required
output shape before parsing. Unexpected script exceptions are inconclusive.
Trace values must be finite JSON data; each entry is limited to 4096 characters.
The scenario must finish in 30 seconds; each call must also have a timeout."""


SCHEMA = model.shape(status="string", reason="string", requirement="string",
                     requirement_stage="integer", description="string", code="string",
                     method_data="string")


def _numbered(requirements, stages):
    stages = list(range(1, len(requirements) + 1)) if stages is None else list(stages)
    if not requirements or len(requirements) != len(stages) or sorted(set(stages)) != stages:
        raise ValueError("Invalid public requirement history")
    return dict(zip(stages, requirements, strict=True))


def generation_prompt(method, requirements, *, stages=None):
    instruction, roles = METHODS[method]
    numbered = _numbered(requirements, stages)
    prompt = (
        "Construct exactly one small executable witness for the PUBLIC contract. "
        "Use only these requirements, respect superseding requirements, and derive expected "
        "results independently. If no suitable contract exists, return status not_applicable "
        "with reason and empty code, requirement and method_data. Otherwise return status ready, "
        "an exact short verbatim requirement quote and its checkpoint number, a concise description, "
        "Python code (8000 characters maximum), and method_data as a JSON object encoded in a string. "
        "No more than eight application operations. Every normal execution must check a concrete "
        "public observation; do not rely on implementation details, external network, hidden tests "
        "or assumed fixture files. Create fixtures yourself. Do not execute tools.\n"
        "Witness API:\n" + PROMPT_API + "\n"
    )
    if instruction:
        prompt += ("Method: " + instruction + "\n"
                   "method_data.roles maps these names to nonempty lists of checked public "
                   "operation IDs (1-based sequential IDs from the witness API): "
                   + ", ".join(roles) + ". All roles have an actual public comparison. "
                   "Use distinct operation IDs across roles.\n")
    else:
        prompt += 'Use method_data.roles = {"result": [checked public operation IDs]}.\n'
    return prompt + "Public requirements by checkpoint:\n" + json.dumps(numbered, ensure_ascii=False)


def _require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def _numeric(value):
    return type(value) in (int, float)


def _validate_metadata(method, data, numbered):
    _require(isinstance(data, dict), "method_data must be an object")
    roles = data.get("roles")
    _require(isinstance(roles, dict) and set(roles) == set(METHODS[method][1]),
             "Method roles differ")
    steps = []
    for group in roles.values():
        _require(isinstance(group, list) and group and all(type(x) is int and 1 <= x <= 8 for x in group),
                 "Invalid operation IDs")
        steps.extend(group)
    _require(len(set(steps)) == len(steps), "Method roles overlap")
    if method == "M02":
        values = data.get("values")
        _require(isinstance(values, list) and len(values) == 3 and all(_numeric(x) for x in values)
                 and values[0] < values[1] < values[2], "Invalid boundary values")
    elif method == "M03":
        _pair_coverage(data)
    elif method == "M04":
        fragments = data.get("fragments")
        _require(isinstance(fragments, list) and len(fragments) == 2
                 and all(isinstance(x, str) and x for x in fragments)
                 and fragments[0] != fragments[1], "Missing combined grammar fragments")
    elif method == "M07":
        cases = data.get("cases")
        _require(isinstance(cases, list) and len({digest(x) for x in cases}) >= 2,
                 "Missing independent model alternatives")
    elif method == "M09":
        _require(_numeric(data.get("delta")) and data["delta"] != 0, "Missing predicted change")
    elif method == "M10":
        _require(len(roles["parts"]) >= 2, "Need multiple parts")
    elif method == "M13":
        _require(len(roles["transitions"]) >= 3, "Need three state transitions")
    elif method == "M16":
        prior_stage = data.get("prior_stage")
        quote = data.get("prior_quote")
        _require(type(prior_stage) is int and prior_stage in numbered
                 and prior_stage < max(numbered) and isinstance(quote, str)
                 and quote.strip() and quote in numbered[prior_stage], "Missing prior guarantee")


def _pair_coverage(data):
    factors = data.get("factors")
    _require(isinstance(factors, list) and 2 <= len(factors) <= 3,
             "Need two or three factors")
    for levels in factors:
        _require(isinstance(levels, list) and len(levels) == 2 and
                 all(isinstance(x, str) and x for x in levels) and levels[0] != levels[1],
                 "Need two distinct levels")
    all_rows = list(product(*factors))
    forbidden = data.get("forbidden")
    _require(isinstance(forbidden, list) and all(isinstance(row, list)
                 and tuple(row) in all_rows for row in forbidden), "Invalid forbidden combinations")
    allowed = [row for row in all_rows if list(row) not in forbidden]
    _require(bool(allowed), "Need allowed combinations")

    def pairs(row):
        return {(i, row[i], j, row[j]) for i, j in combinations(range(len(factors)), 2)}

    uncovered = set().union(*(pairs(row) for row in allowed))
    rows = data.get("rows")
    _require(isinstance(rows, list) and all(isinstance(row, dict) and
             set(row) == {"step", "levels"} and isinstance(row["levels"], list)
             and tuple(row["levels"]) in allowed for row in rows), "Invalid pairwise rows")
    _require([row["step"] for row in rows] == data["roles"]["rows"], "Rows do not match operation IDs")
    for row in rows:
        preferred = max(allowed, key=lambda x: len(pairs(x) & uncovered))
        _require(bool(uncovered) and tuple(row["levels"]) == preferred, "Non-greedy pair coverage")
        uncovered -= pairs(preferred)
    _require(not uncovered, "Incomplete pair coverage")


def _arguments(call):
    first = "condition" if call.func.id == "check" else "label"
    arguments = dict(zip((first, "expected", "observed"), call.args))
    arguments.update({item.arg: item.value for item in call.keywords})
    return arguments


def _exit_names(tree):
    """Recognize local names assigned directly from a process return code."""
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        if isinstance(node.value, ast.Attribute) and node.value.attr == "returncode":
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(target.id for target in targets if isinstance(target, ast.Name))
    return names


def _observes_result(call, exit_names):
    """Reject obvious placeholders and process-status-only checks before execution."""
    arguments = _arguments(call)
    if call.func.id == "check":
        condition = arguments.get("condition")
        if isinstance(condition, ast.Constant):
            return False
    value = arguments.get("observed")
    if value is None or any((isinstance(node, ast.Attribute) and node.attr == "returncode")
                            or (isinstance(node, ast.Name) and node.id in exit_names)
                            for node in ast.walk(value)):
        return False
    return any(isinstance(node, ast.Name) for node in ast.walk(value))


def _auxiliary_labels(code):
    """A process check can guard a call, but cannot prove a relation between its results."""
    labels = {"property"}
    tree = ast.parse(code)
    exit_names = _exit_names(tree)
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "observe") or _observes_result(call, exit_names):
            continue
        label = _arguments(call).get("label")
        _require(isinstance(label, ast.Constant) and isinstance(label.value, str),
                 "A technical observation must have a distinct literal label")
        labels.add(label.value)
    return labels


def validate_answer(method, answer, requirements, *, stages=None):
    numbered = _numbered(requirements, stages)
    _require(isinstance(answer, dict) and set(answer) == set(SCHEMA["required"]),
             "Invalid response fields")
    for name in set(answer) - {"requirement_stage"}:
        _require(isinstance(answer[name], str), f"Invalid {name}")
        answer[name].encode("utf-8")
    if answer["status"] == "not_applicable":
        _require(answer["reason"].strip() and not answer["code"].strip(),
                 "Not applicable requires a reason and no script")
        return {"status": "not_applicable", "reason": answer["reason"]}
    _require(answer["status"] == "ready", "Invalid response status")
    stage = answer["requirement_stage"]
    quote = answer["requirement"]
    _require(type(stage) is int and stage in numbered and 0 < len(quote.strip()) <= 1000
             and quote in numbered[stage], "Requirement is not a verbatim quote from its stage")
    _require(0 < len(answer["description"].strip()) <= 500 and 0 < len(answer["code"]) <= 8000
             and len(answer["method_data"]) <= 8000, "Invalid description or script size")
    tree = ast.parse(answer["code"])
    exit_names = _exit_names(tree)
    calls = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]
    _require(any(node.func.id in {"operation", "run_cli"} for node in calls)
             and any(node.func.id in {"check", "observe"} and _observes_result(node, exit_names) for node in calls),
             "Need public operation and comparison")
    data = json.loads(answer["method_data"])
    # Decoding can expose a lone surrogate even when the outer JSON is valid UTF-8.
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    _validate_metadata(method, data, numbered)
    witness = {"id": method, "requirement": quote, "requirement_stage": stage,
               "description": answer["description"], "code": answer["code"], "method_data": data}
    return {"status": "ready", "witness": witness}


def _contains_input_value(value, needle):
    if isinstance(value, dict):
        return any(_contains_input_value(x, needle) for x in value.values())
    if isinstance(value, list):
        return any(_contains_input_value(x, needle) for x in value)
    if isinstance(value, str):
        return str(needle) in value
    return type(value) is type(needle) and value == needle


def validate_trace(method, witness, result):
    """Reject an accepted-looking reference execution that missed the method's defining structure."""
    _require(result["status"] == "passed", "Reference did not pass")
    trace = result["observations"]
    operations = {x["step"]: x for x in trace if x["kind"] == "operation"}
    _require(0 < len(operations) <= 8 and sorted(operations) == list(range(1, len(operations) + 1)),
             "Invalid public operation trace")
    comparisons = {}
    for item in trace:
        if item["kind"] == "comparison" and item["matched"]:
            comparisons.setdefault(item["step"], []).append(item)
    data = witness["method_data"]
    roles = data["roles"]
    for group in roles.values():
        _require(all(step in operations and step in comparisons for step in group),
                 "Claimed operation or comparison was not reached")
    inputs = {step: operations[step]["input"] for step in operations}

    def distinct(left, right):
        _require(digest(inputs[roles[left][0]]) != digest(inputs[roles[right][0]]),
                 "Method repeats the same input")

    def same_label(left, right, condition):
        first = comparisons[roles[left][-1]]
        second = comparisons[roles[right][-1]]
        auxiliary = _auxiliary_labels(witness.get("code", ""))
        _require(any(a["label"] == b["label"] and a["label"] not in auxiliary
                     and condition(a["observed"], b["observed"])
                     for a in first for b in second), "Method relation not observed")

    if method == "M02":
        for role, value in zip(METHODS[method][1], data["values"], strict=True):
            _require(_contains_input_value(inputs[roles[role][0]], value),
                     "Boundary value absent in public operation")
        distinct("below", "at")
        distinct("at", "above")
    elif method == "M03":
        for row in data["rows"]:
            _require(all(_contains_input_value(inputs[row["step"]], level) for level in row["levels"]),
                     "Factor levels absent from public operation")
        _require(len({digest(inputs[row["step"]]) for row in data["rows"]}) == len(data["rows"]),
                 "Duplicate pairwise operations")
    elif method == "M04":
        _require(all(_contains_input_value(inputs[roles["combined"][0]], x) for x in data["fragments"]),
                 "Grammar fragment absent from public operation")
    elif method == "M05":
        distinct("first", "second")
    elif method == "M06":
        distinct("valid", "invalid")
        _require(max(roles["invalid"]) < min(roles["state"]), "State not checked after failure")
    elif method == "M08":
        distinct("original", "transformed")
        same_label("original", "transformed", same_json_value)
    elif method == "M09":
        distinct("before", "after")
        same_label("before", "after", lambda a, b: _numeric(a) and _numeric(b) and b - a == data["delta"])
    elif method == "M10":
        _require(len({digest(inputs[step]) for step in roles["full"] + roles["parts"]}) >= 3,
                 "Full and partial inputs must differ")
    elif method == "M11":
        _require(max(roles["export"]) < min(roles["imported"]) < min(roles["restored"]),
                 "Round trip not observed in order")
    elif method == "M12":
        distinct("path1", "path2")
        same_label("path1", "path2", same_json_value)
    elif method == "M13":
        steps = roles["transitions"]
        _require(steps == sorted(steps) and len({digest(inputs[step]) for step in steps}) >= 2,
                 "Transitions not observed")
    elif method in {"M14", "M15", "M16"}:
        groups = [roles[role] for role in METHODS[method][1]]
        _require(all(max(a) < min(b) for a, b in zip(groups, groups[1:])),
                 "Protocol phases not observed in order")


def validate_frozen(witness, requirements, stages, *, screened=False):
    """Check the stored, decoded scenario against the same public schema."""
    if screened:
        witness = dict(witness)
        checks = witness.pop("reference_checks", None)
        _require(isinstance(checks, list) and 1 <= len(checks) <= 32 and all(
            isinstance(item, list) and len(item) == 2 and type(item[0]) is int
            and 1 <= item[0] <= 8 and isinstance(item[1], str) and item[1].strip()
            for item in checks
        ), "Missing or invalid reference comparisons")
    method = witness["id"]
    answer = {field: witness[field] for field in ("requirement", "requirement_stage", "description", "code")}
    answer.update(status="ready", reason="", method_data=json.dumps(
        witness["method_data"], ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    validated = validate_answer(method, answer, requirements, stages=stages)
    _require(validated["witness"] == witness, "Frozen method differs")


def generate_stage(folder, method, requirements, *, stages=None, before_sample=lambda: None):
    folder = Path(folder)
    prompt = generation_prompt(method, requirements, stages=stages)
    prompt_sha256 = model.digest(prompt)
    result_path = folder / "result.json"
    if result_path.exists():
        result = read(result_path)
        _require(result["prompt_sha256"] == prompt_sha256, "Witness input changed")
        return result
    sample_path = folder / "sample.json"
    intent_path = folder / "intent.json"
    if not sample_path.exists():
        if intent_path.exists():
            raise ValueError("Unconfirmed witness model call; operator reconciliation required")
        before_sample()
        record(intent_path, {"prompt_sha256": prompt_sha256})
    # Timeouts and transport failures leave an unresolved intent. They must be
    # reconciled before another paid attempt, even if no model answer was saved.
    try:
        sample = model.sample(sample_path, prompt, SCHEMA, timeout=300, allow_invalid=True)
    except RuntimeError as error:
        if str(error) != "Unexpected tool use, discard sample":
            raise
        return record(result_path, {"prompt_sha256": prompt_sha256,
                                    "public_sha256": digest(requirements), "method": method,
                                    "status": "infrastructure_error", "reason": str(error),
                                    "usage": None, "seconds": None})
    try:
        result = validate_answer(method, sample.get("answer"), requirements, stages=stages)
    except (ValueError, SyntaxError, UnicodeError) as error:
        result = {"status": "invalid", "reason": str(error)}
    return record(result_path, {"prompt_sha256": prompt_sha256, "public_sha256": digest(requirements),
                                "method": method, "usage": sample.get("usage"),
                                "seconds": sample.get("seconds"), **result})
