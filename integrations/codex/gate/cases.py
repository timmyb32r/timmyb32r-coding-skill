"""Authorize and compare independent process observations."""
from collections import Counter
from itertools import islice

from . import project
from .contracts import canonical, decode


MAX_PACKET_BYTES = 16 * 1024


def _yaml(raw):
    import yaml

    class MappingLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            keys = [key.value for key, _ in node.value if key.tag == "tag:yaml.org,2002:str"]
            if len(keys) != len(node.value) or len(keys) != len(set(keys)):
                raise ValueError("YAML keys must be unique strings")
            return super().construct_mapping(node, deep)

    events = list(islice(yaml.parse(raw, Loader=MappingLoader), 256))
    if (len(events) >= 256 or len(events) < 5
            or not isinstance(events[2], yaml.MappingStartEvent)
            or events[2].flow_style
            or any(getattr(e, "anchor", None) or getattr(e, "tag", None) for e in events)):
        raise ValueError("expected bounded block mapping")
    return yaml.load(raw, Loader=MappingLoader)


def _unordered(rule):
    if "unordered" not in rule:
        return False
    if (rule["op"] != "json" or not isinstance(rule.get("value"), list)
            or type(rule["unordered"]) is not bool):
        raise ValueError("unordered requires a JSON array and a boolean flag")
    return rule["unordered"]


def compare(expect, exit_code, stdout):
    if exit_code != expect["exit"] or len(stdout) > 65536:
        return False
    rule = expect["stdout"]
    op = rule["op"]
    unordered = _unordered(rule)
    if op == "empty":
        return not stdout
    if op == "exact":
        return stdout == rule["value"].encode()
    if op not in ("json", "yaml"):
        raise ValueError("unsupported comparison")
    errors = (ValueError, TypeError, RecursionError, OverflowError)
    if op == "yaml":
        import yaml
        errors += (yaml.YAMLError,)
    try:
        actual = decode(stdout) if op == "json" else _yaml(stdout)
        if unordered:
            return (isinstance(actual, list)
                    and Counter(map(canonical, actual)) == Counter(map(canonical, rule["value"])))
        return canonical(actual) == canonical(rule["value"])
    except errors:
        return False


def json_mismatch_path(rule, stdout):
    """Locate a difference in ordered JSON without publishing actual keys or values."""
    if _unordered(rule) or len(stdout) > 65536:
        return None
    try:
        return _first_difference(rule["value"], decode(stdout))
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None


def _first_difference(expected, actual):
    if type(expected) is not type(actual):
        return []
    if isinstance(expected, dict):
        for key in sorted(expected):
            if key not in actual:
                return [key]
            nested = _first_difference(expected[key], actual[key])
            if nested is not None:
                return [key, *nested]
        return [] if len(expected) != len(actual) else None
    if isinstance(expected, list):
        for index, (left, right) in enumerate(zip(expected, actual)):
            nested = _first_difference(left, right)
            if nested is not None:
                return [index, *nested]
        return [min(len(expected), len(actual))] if len(expected) != len(actual) else None
    return None if canonical(expected) == canonical(actual) else []


def calibrate(expect):
    code = expect["exit"]
    rule = expect["stdout"]
    op = rule["op"]
    if type(code) is not int or not 0 <= code <= 125:
        raise ValueError("invalid exit")
    if op == "empty":
        good = b""
    elif op == "exact":
        good = rule["value"].encode()
    elif op == "json":
        good = canonical(rule["value"])
    elif op == "yaml":
        import yaml
        good = yaml.safe_dump(rule["value"], default_flow_style=False).encode()
    else:
        raise ValueError("unsupported stdout")
    bad = b"broken output: [" if good != b"broken output: [" else b""
    if not compare(expect, code, good) or compare(expect, code + 1, good) or compare(expect, code, bad):
        raise ValueError("case failed calibration")
    if op == "json" and isinstance(rule["value"], list):
        values = rule["value"]
        reversed_output = canonical(values[::-1])
        allowed = _unordered(rule) or reversed_output == good
        if compare(expect, code, reversed_output) != allowed:
            raise ValueError("array order calibration failed")
        changed = values[:-1] if values else [None]
        if compare(expect, code, canonical(changed)):
            raise ValueError("array multiplicity calibration failed")


def authorize(case, profile):
    if case["adapter"] != profile["adapter"] or case["fixture"] != profile["fixture"]:
        raise ValueError("unapproved invocation")
    if project.enabled(profile):
        project.validate_client(profile, case["args"])
        if case["expect"]["exit"] == 125:
            raise ValueError("reserved container exit code")
    elif case["args"] not in profile["allowed_args"]:
        raise ValueError("unapproved invocation")
    calibrate(case["expect"])


def validate(packet, assignment, requirements, profile):
    project.validate_profile(profile)
    if len(canonical(packet)) > MAX_PACKET_BYTES or packet["assignment"] != assignment:
        raise ValueError("wrong assignment or oversized packet")
    if packet["gaps"] or packet["questions"]:
        raise ValueError("resolve missing requirements first")
    cases = packet["cases"]
    if not isinstance(cases, list) or len(cases) > 24:
        raise ValueError("expected at most 24 cases")
    sources = {c["source"] for c in requirements if c.get("proof") == "process"}
    ids = {"build", "tests"}
    covered = set()
    for case in cases:
        name = case["case"]
        if not isinstance(name, str) or not name or name in ids:
            raise ValueError("duplicate or empty case")
        ids.add(name)
        authorize(case, profile)
        if case["source"] not in sources or not case["reason"].strip():
            raise ValueError("missing case justification")
        covered.add(case["source"])
    if covered != sources:
        raise ValueError("missing process coverage")
    return cases
