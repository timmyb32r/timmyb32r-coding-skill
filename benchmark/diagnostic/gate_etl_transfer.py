"""Independent public ETL checks for normalization and row transformations."""

import copy

import model_based as mb

_NORMALIZATION = "All steps are normalized before output:"
_ARITHMETIC = "**Arithmetic**: Any operation with a null operand produces `null`"
_ORDERING = "**Ordering** (`<`, `<=`, `>`, `>=`): Type mismatch returns `false`"


def _normalization_example(transfer):
    label, count, units, renamed, output = (" rack ", " bin ", "mass", "weight", "score") if transfer else (
        " label ", " count ", "units", "volume", "next")
    measure = " " + renamed + " raw "
    expr = f"{renamed} + {7 if transfer else 2}"
    limit = 6 if transfer else 0
    steps = [{"columns": [label, count, units], "op": " SELECT ", "annotation": "ignored"},
             {"mapping": {count: measure}, "op": " ReName "},
             {"to": f" {renamed} ", "op": " Rename ", "from": f" {units} "},
             {"expr": f" {expr} ", "as": f" {output} ", "op": " MAP ", "note": False},
             {"n": limit, "op": " Limit "}]
    normalized = [{"op": "select", "columns": [label, count, units]},
                  {"op": "rename", "mapping": {count: measure}},
                  {"op": "rename", "mapping": {units: renamed}},
                  {"op": "map", "as": output, "expr": expr},
                  {"op": "limit", "n": limit}]
    return {"pipeline": {"steps": steps}, "dataset": [], "ignored": True}, {
        "status": "ok", "steps": normalized, "field_order": [list(step) for step in normalized]}


def _map_example(transfer):
    left, right, value = ("weight", "crate", 14) if transfer else ("credit", "slots", 18)
    target = "rate"
    rows = [{"label": "valid", left: value, right: 2, target: 99},
            {"label": "zero", left: value, right: 0, target: 99},
            {"label": "explicit", left: None, right: 2, target: 99},
            {"label": "missing", right: 2, target: 99}]
    expected = [{**row, target: result} for row, result in zip(rows, (value / 2, None, None, None))]
    request = {"pipeline": {"steps": [{"op": "map", "as": target, "expr": f"{left} / {right}"}]}, "dataset": rows}
    return request, _execution_result(rows, expected)


def _filter_example(transfer):
    field, boundary = ("quality", 11) if transfer else ("rank", 5)
    rows = [{"label": "low", field: boundary - 1}, {"label": "equal", field: boundary},
            {"label": "high", field: boundary + 2}, {"label": "null", field: None},
            {"label": "missing"}, {"label": "numeric-text", field: str(boundary + 1)}]
    request = {"pipeline": {"steps": [{"op": "filter", "where": f"{field} >= {boundary}"}]}, "dataset": rows}
    return request, _execution_result(rows, [rows[1], rows[2]])


def _execution_result(source, output):
    return {"status": "ok", "data": output, "metrics": {"rows_in": len(source), "rows_out": len(output)}}


_NORMALIZE_FIXTURE = '''
import json
import sys
request = json.load(sys.stdin)

def normalize(step):
    op = step['op'].strip().lower()
    if ALTERNATIVE:
        fields = {'select': ('columns',), 'map': ('as', 'expr'), 'limit': ('n',)}
        if op == 'rename':
            mapping = step.get('mapping')
            if mapping is None:
                mapping = {step['from'].strip(): step['to'].strip()}
            data = {'mapping': mapping}
        else:
            data = {key: step[key].strip() if key in ('as', 'expr') else step[key] for key in fields[op]}
    elif op == 'select':
        data = {'columns': step['columns']}
    elif op == 'map':
        data = {'as': step['as'].strip(), 'expr': step['expr'].strip()}
    elif op == 'limit':
        data = {'n': step['n']}
    else:
        data = {'mapping': step['mapping'] if 'mapping' in step else {step['from'].strip(): step['to'].strip()}}
    if TRIM_MAPPING and op == 'rename':
        data['mapping'] = {key.strip(): value.strip() for key, value in data['mapping'].items()}
    if STRING_LIMIT and op == 'limit':
        data['n'] = str(data['n'])
    return {'op': op, **dict(sorted(data.items()))}

steps = [normalize(step) for step in request['pipeline']['steps']]
print(json.dumps({'status': 'ok', 'normalized': {'steps': steps}}))
'''

_MAP_FIXTURE = '''
import json
import sys
request = json.load(sys.stdin)
source = request['dataset']
step, = request['pipeline']['steps']
left, right = step['expr'].split('/')
left, right = left.strip(), right.strip()

def divide(row):
    numerator, denominator = row.get(left), row.get(right)
    if ALTERNATIVE:
        try:
            return numerator / denominator
        except (TypeError, ZeroDivisionError):
            return None
    if numerator is None or denominator is None:
        return NULL_VALUE
    if denominator == 0:
        return ZERO_VALUE
    return numerator / denominator

rows = [{**row, step['as']: divide(row)} for row in source]
print(json.dumps({'status': 'ok', 'data': rows, 'metrics': {'rows_in': len(source), 'rows_out': len(rows)}}))
'''

_FILTER_FIXTURE = '''
import json
import sys
request = json.load(sys.stdin)
source = request['dataset']
step, = request['pipeline']['steps']
field, boundary = step['where'].split('>=')
field, boundary = field.strip(), int(boundary)

def matches(row):
    value = row.get(field)
    if COERCE and isinstance(value, str):
        value = int(value)
    if ALTERNATIVE:
        return type(value) in (int, float) and not value < boundary
    return type(value) in (int, float) and value OP boundary

rows = [row for row in source if matches(row)]
print(json.dumps({'status': 'ok', 'data': rows, 'metrics': {'rows_in': len(source), 'rows_out': len(rows)}}))
'''


def _fixture(kind, variant):
    if kind == "normalize":
        source = (_NORMALIZE_FIXTURE.replace("TRIM_MAPPING", repr(variant == "trim-mapping"))
                  .replace("STRING_LIMIT", repr(variant == "string-limit")))
    elif kind == "map":
        source = (_MAP_FIXTURE.replace("NULL_VALUE", repr(0 if variant == "null-zero" else None))
                  .replace("ZERO_VALUE", repr(0 if variant == "divide-zero" else None)))
    else:
        source = (_FILTER_FIXTURE.replace("COERCE", repr(variant == "coerce-string"))
                  .replace("OP", ">" if variant == "strict-boundary" else ">="))
    return {"main.py": source.replace("ALTERNATIVE", repr(variant == "alternative"))}


def _witness(kind, requirement, request, expected, transfer):
    args = '"--execute", ' if kind != "normalize" else ""
    code = ("import json\n" + f"request = {request!r}\nexpected = {expected!r}\n" + mb._CHECK
            + f"response = run_cli({args}input=json.dumps(request), expected_returncode=0)\n"
            + "result = json.loads(response.stdout)\n")
    if kind == "normalize":
        code += '''
normalized = result.get("normalized") if isinstance(result, dict) else None
steps = normalized.get("steps") if isinstance(normalized, dict) else None
field_order = [list(step) for step in steps] if isinstance(steps, list) and all(isinstance(step, dict) for step in steps) else None
observed = {"status": result.get("status"), "steps": steps, "field_order": field_order} if isinstance(result, dict) else result
'''
    else:
        code += '''
observed = {key: result.get(key) for key in expected} if isinstance(result, dict) else result
'''
    label = "etl-" + kind
    code += f"check(equivalent(observed, expected), expected, observed, label={label!r})\n"
    return {"id": f"transfer-etl-{kind}" + ("-second" if transfer else ""), "requirement": requirement,
            "description": f"Compare public ETL {kind} structure and values on a fixed independent example.", "code": code}


def _deviations(kind, request, expected):
    first, second = copy.deepcopy(expected), copy.deepcopy(expected)
    if kind == "normalize":
        mapping = first["steps"][1]["mapping"]
        first["steps"][1]["mapping"] = {key.strip(): value.strip() for key, value in mapping.items()}
        second["steps"][-1]["n"] = str(second["steps"][-1]["n"])
        return [("trim-mapping", first, "Significant spaces in mapping keys and values are stripped."),
                ("string-limit", second, "A normalized integer limit becomes a text field.")]
    if kind == "map":
        first["data"][1]["rate"] = 0
        for row in second["data"][2:]:
            row["rate"] = 0
        return [("divide-zero", first, "Division by zero emits zero instead of null."),
                ("null-zero", second, "Missing and null operands yield zero instead of null.")]
    rows = request["dataset"]
    return [("strict-boundary", _execution_result(rows, [rows[2]]), "The inclusive numerical boundary becomes exclusive."),
            ("coerce-string", _execution_result(rows, [rows[1], rows[2], rows[5]]), "A string is incorrectly coerced before comparison.")]


def _proposal(kind, requirement, improvement, origin, example):
    request, expected = example(False)
    witness = _witness(kind, requirement, request, expected, False)
    second_request, second_expected = example(True)
    label = "etl-" + kind
    mutations = [{"id": variant, "files": _fixture(kind, variant), "explanation": explanation,
                  "fact": {"phase": "semantic", "label": label, "complete": True,
                           "expected": expected, "observed": observed}}
                 for variant, observed, explanation in _deviations(kind, request, expected)]
    return {"witness": witness, "required_labels": [label], "public_input": {"request": request, "mode": kind},
            "origin_stage": origin, "improvement": improvement,
            "calibration": {"reference": _fixture(kind, "clean"), "alternative": _fixture(kind, "alternative"),
                            "mutations": mutations,
                            "transfer": {"witness": _witness(kind, requirement, second_request, second_expected, True),
                                         "required_labels": [label], "files": _fixture(kind, "alternative"),
                                         "explanation": "Separate example varies column names and input values while preserving the promised property."}}}


def propose(checkpoint, requirements):
    """Use normalization in every stage and expression semantics starting at checkpoint two."""
    cases = (("normalize", _NORMALIZATION, "I3.formats", 1, _normalization_example),
             ("map", _ARITHMETIC, "I4.transforms", 2, _map_example),
             ("filter", _ORDERING, "I4.transforms", 2, _filter_example))
    return [_proposal(*case) for case in cases if checkpoint >= case[3] and any(case[1] in text for text in requirements)]
