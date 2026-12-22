"""Finite model-based witnesses for sample-driven transformations.

The oracle computes whole sequences directly, independently of streaming code
or the benchmark reference. Identifiability is established in the declared
finite grammar, never claimed for arbitrary programs.
"""
from dataclasses import dataclass
from itertools import product
from decimal import Decimal
import json
import operator
import random


@dataclass(frozen=True)
class Operation:
    kind: str
    field: str = "quantity"
    parameters: tuple = ()


@dataclass(frozen=True)
class Program:
    outputs: tuple[tuple[str, Operation], ...]
    selection: Operation = Operation("all")


def _groups(rows, key, reset):
    groups = []
    active = {}
    for index, row in enumerate(rows):
        keys = (key,) if isinstance(key, str) else key or ()
        reset_fields = (reset,) if isinstance(reset, str) else reset or ()
        value = tuple(row[name] for name in keys)
        if value not in active or any(row[name] for name in reset_fields):
            active[value] = len(groups)
            groups.append([])
        groups[active[value]].append(index)
    return groups


def values(operation, rows):
    """Reference semantics use direct slicing/reduction, not incremental state."""
    if not rows:
        return []
    kind, field, args = operation.kind, operation.field, operation.parameters
    if kind == "all":
        return [True] * len(rows)
    column = [row[field] for row in rows] if field in rows[0] else []
    if kind == "copy":
        return column
    if kind == "literal":
        return [args[0]] * len(rows)
    if kind == "affine":
        scale, bias = args
        return [scale * value + bias for value in column]
    if kind == "decimal_affine":
        scale, bias = map(Decimal, args)
        return [float(scale * Decimal(str(value)) + bias) for value in column]
    if kind == "lower":
        return [value.lower() for value in column]
    if kind == "upper":
        return [value.upper() for value in column]
    if kind == "trim":
        return [value.strip() for value in column]
    if kind == "prefix":
        return [args[0] + value for value in column]
    if kind == "suffix":
        return [value + args[0] for value in column]
    if kind == "split":
        delimiter, index = args
        return [value.split(delimiter)[index] for value in column]
    if kind == "combine":
        other, delimiter = args
        return [value + delimiter + row[other] for row, value in zip(rows, column)]
    if kind == "truth":
        return [value == args[0] for value in column]
    if kind == "compare":
        comparison, constant = args
        comparator = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt,
                      "le": operator.le, "gt": operator.gt, "ge": operator.ge}[comparison]
        return [comparator(value, constant) for value in column]
    if kind in ("and", "or"):
        selections = [values(child, rows) for child in args]
        combine = all if kind == "and" else any
        return [combine(flags) for flags in zip(*selections)]
    if kind == "neighbor":
        offset, retain_edge = args[:2]
        comparison = args[2] if len(args) == 3 else "ne"
        comparator = operator.eq if comparison == "eq" else operator.ne
        return [comparator(value, column[index + offset]) if 0 <= index + offset < len(rows)
                else retain_edge for index, value in enumerate(column)]
    if kind == "segment_id":
        group, reset = args
        result = [None] * len(rows)
        counts = {}
        for indices in _groups(rows, group, reset):
            keys = (group,) if isinstance(group, str) else group or ()
            key = tuple(rows[indices[0]][name] for name in keys)
            counts[key] = counts.get(key, 0) + 1
            for index in indices:
                result[index] = counts[key]
        return result
    if kind == "rank":
        group, descending = args
        result = [None] * len(rows)
        for indices in _groups(rows, group, None):
            ordered = sorted({column[index] for index in indices}, reverse=descending)
            ranks = {value: index + 1 for index, value in enumerate(ordered)}
            for index in indices:
                result[index] = ranks[column[index]]
        return result
    if kind == "band":
        lower, upper = args
        return [0 if value < lower else 1 if value < upper else 2 for value in column]
    if kind == "transition":
        threshold, mode = args
        flags = [value >= threshold for value in column]
        events = [False] + [
            now if mode == "level" else (now and not before if mode == "rise" else now != before)
            for before, now in zip(flags, flags[1:])
        ]
        return [1 + sum(events[:index + 1]) for index in range(len(rows))]
    if kind == "window":
        left, right, aggregation, group, reset = args
        result = [None] * len(rows)
        for indices in _groups(rows, group, reset):
            for position, index in enumerate(indices):
                start = 0 if left is None else max(0, position - left)
                end = len(indices) if right is None else position + right + 1
                window = [column[item] for item in indices[start:end]]
                if aggregation == "sum":
                    output = sum(window)
                elif aggregation == "mean":
                    output = sum(window) / len(window)
                elif aggregation == "median":
                    output = sorted(window)[(len(window) - 1) // 2]
                elif aggregation == "position":
                    output = position + 1
                elif aggregation == "distance":
                    output = position
                else:
                    raise ValueError(f"Unknown aggregation {aggregation}")
                result[index] = output
        return result
    raise ValueError(f"Unknown operation {kind}")


def evaluate(program, rows):
    if not rows:
        return []
    keep = values(program.selection, rows)
    columns = [(name, values(operation, rows)) for name, operation in program.outputs]
    return [{name: column[index] for name, column in columns}
            for index in range(len(rows)) if keep[index]]


@dataclass(frozen=True)
class Domain:
    name: str
    checkpoint: int
    program: Program
    alternatives: tuple[Program, ...]
    requirement: str


@dataclass(frozen=True)
class Case:
    domain: Domain
    seed: int
    training: list[dict]
    probe: list[dict]
    matching_hypotheses: int

    @property
    def expected(self):
        return evaluate(self.domain.program, self.probe)


def _program(operation, *, output="result", selection=Operation("all")):
    return Program((("ticket", Operation("copy", "ticket")), (output, operation)), selection)


def _family(name, stage, target, alternatives, quote, **kwargs):
    return Domain(name, stage, _program(target, **kwargs),
                  tuple(_program(candidate, **kwargs) for candidate in alternatives), quote)


def domains(*, extended=False):
    numeric_fields = ("quantity", "other", "ticket")
    affine = [Operation("affine", field, (scale, bias))
              for field, scale, bias in product(numeric_fields, range(-3, 5), range(-4, 5))]
    window = [Operation("window", field, (left, 0, aggregation, None, None))
              for field, left, aggregation in product(numeric_fields, [None, *range(64)], ("sum", "mean"))]
    grouped = [Operation("window", field, (left, right, aggregation, group, reset))
               for field, left, right, aggregation, group, reset in product(
                   ("quantity", "other"), [None, *range(9)], range(3), ("sum", "median", "position"),
                   (None, "zone"), (None, "marker"))
               if left is not None or right == 0]
    copy = Operation("copy", "quantity")
    fields = (("ticket", Operation("copy", "ticket")), ("quantity", copy))
    comparisons = [Operation("compare", field, (op, bound))
                   for field, op, bound in product(numeric_fields, ("lt", "le", "gt", "ge", "eq", "ne"),
                                                    range(-8, 9))]
    flags = [Operation("truth", field, (value,))
             for field, value in product(("marker", "flag"), (False, True))]
    combined_flags = [Operation(op, parameters=(left, right))
                      for op, left, right in product(("and", "or"), flags, flags)]
    select_quote = "Boolean combinations using AND / OR"
    segment_outputs = (("ticket", Operation("copy", "ticket")),
                       ("segment", Operation("segment_id", parameters=("zone", ("marker", "flag")))))
    segment_windows = [Operation("window", field, (None, 0, agg, group, reset))
                       for field, agg, group, reset in product(
                           ("quantity", "other"), ("sum", "median"), (None, "zone"),
                           (None, "marker", "flag", ("marker", "flag")))]
    shared_segments = [Program((("ticket", Operation("copy", "ticket")),
                                ("segment", Operation("segment_id", parameters=(group, reset))),
                                ("total", window)))
                       for group, reset, window in product(
                           (None, "zone"), (None, "marker", "flag", ("marker", "flag")), segment_windows)]
    neighbor_relations = [Operation("neighbor", field, (offset, edge, op))
                          for field, offset, edge, op in product(
                              ("zone", "label"), (-1, 1), (False, True), ("eq", "ne"))]
    existing = (
        _family("affine", 1, Operation("affine", "quantity", (3, -2)), affine,
                "numeric linear transforms on a single column", output="scaled"),
        _family("combine", 1, Operation("combine", "zone", ("label", "/")),
                [Operation("combine", field, (other, sep))
                 for field, other in (("zone", "label"), ("label", "zone")) for sep in ("/", "-", " ")],
                "Combining two columns", output="combined"),
        Domain("neighbor", 2, Program(fields, Operation("neighbor", "zone", (-1, True))),
               tuple(Program(fields, Operation("neighbor", field, (offset, edge)))
                     for field, offset, edge in product(("zone", "label"), (-1, 1), (False, True))),
               "nearest-neighbor"),
        _family("transition", 2, Operation("transition", "quantity", (0, "change")),
                [Operation("transition", field, (threshold, mode))
                 for field, threshold, mode in product(numeric_fields, range(-5, 6), ("level", "rise", "change"))],
                "state transitions", output="segment"),
        _family("band", 2, Operation("band", "quantity", (-2, 4)),
                [Operation("band", field, (lower, upper))
                 for field, lower, upper in product(numeric_fields, range(-6, 7), range(-6, 7))
                 if lower < upper], "thresholds or markers", output="band"),
        _family("window", 2, Operation("window", "quantity", (2, 0, "mean", None, None)),
                window, "Running mean over last W values", output="average"),
        Domain("filtered_prefix", 2,
               _program(Operation("window", "quantity", (None, 0, "sum", None, None)),
                        output="total", selection=Operation("truth", "marker", (True,))),
               tuple(_program(op, output="total", selection=Operation("truth", "marker", (True,)))
                     for op in window), "Prefix sum:"),
        _family("grouped", 4, Operation("window", "quantity", (None, 0, "sum", "zone", None)),
                grouped, "independently per group", output="total"),
        _family("segment", 4, Operation("window", "quantity", (None, 0, "sum", "zone", "marker")),
                grouped, "bounded by segments", output="total"),
        _family("reset_distance", 4,
                Operation("window", "quantity", (None, 0, "distance", "zone", ("marker", "flag"))),
                [Operation("window", "quantity", (None, 0, aggregation, group, reset))
                 for aggregation, group, reset in product(
                     ("position", "distance"), (None,"zone","label",("zone","label")),
                     (None,"marker","flag",("marker","flag")))],
                "number of rows since the last reset condition was true", output="distance"),
        _family("centered", 4, Operation("window", "quantity", (1, 1, "median", None, None)),
                grouped, "lower middle", output="median"),
        Domain("numeric_filter", 1, Program(fields, Operation("compare", "quantity", ("gt", 3))),
               tuple(Program(fields, op) for op in comparisons), "Comparisons (`==`"),
        Domain("boolean_filter", 1, Program(fields, Operation("truth", "marker", (True,))),
               tuple(Program(fields, op) for op in flags + comparisons), select_quote),
        Domain("combined_filter", 1,
               Program(fields, Operation("and", parameters=(flags[1], flags[2]))),
               tuple(Program(fields, op) for op in flags + combined_flags), select_quote),
        Domain("neighbor_equal", 2, Program(fields, Operation("neighbor", "zone", (1, False, "eq"))),
               tuple(Program(fields, op) for op in neighbor_relations), "nearest-neighbor"),
        _family("grouped_window", 4, Operation("window", "quantity", (2, 0, "sum", "zone", None)),
                grouped, "independently per group", output="total"),
        Domain("shared_segment", 4,
               Program((*segment_outputs,
                        ("total", Operation("window", "quantity", (None, 0, "sum", "zone", ("marker", "flag")))))),
               tuple(shared_segments), "bounded by segments"),
        _family("dense_rank", 4, Operation("rank", "quantity", ("zone", True)),
                [Operation("rank", field, (group, descending))
                 for field, group, descending in product(numeric_fields, (None, "zone", "label"), (False, True))],
                "rank across the full partition", output="rank"),
        Domain("or_filter", 1,
               Program(fields, Operation("or", parameters=(flags[1], flags[2]))),
               tuple(Program(fields, op) for op in flags + combined_flags), select_quote),
        _family("grouped_position", 4,
                Operation("window", "quantity", (None, 0, "position", ("zone", "label"), None)),
                [Operation("window", "quantity", (None, 0, "position", group, reset))
                 for group, reset in product((None, "zone", "label", ("zone", "label")), (None, "marker"))],
                "row_number", output="position"),
        _family("segment_median", 4,
                Operation("window", "quantity", (None, 0, "median", "zone", "marker")),
                grouped, "bounded by segments", output="median"),
    )

    if not extended:
        return existing
    strings = [Operation(kind, field, args)
               for field in ("label", "zone")
               for kind, args in (("copy", ()), ("lower", ()), ("upper", ()),
                                  ("trim", ()), ("prefix", ("tag:",)),
                                  ("suffix", ("!",)), ("split", ("|", 0)),
                                  ("split", ("|", 1))) ]
    transformations = (
        ("lower", (), "converting to lowercase or uppercase"),
        ("upper", (), "converting to lowercase or uppercase"),
        ("trim", (), "trimming whitespace at both ends"),
        ("prefix", ("tag:",), "Adding a prefix/suffix"),
        ("suffix", ("!",), "Adding a prefix/suffix"),
        ("split", ("|", 1), "Splitting"),
    )
    extra = tuple(_family("string_" + kind, 1, Operation(kind, "label", args), strings, quote,
                          output="text") for kind, args, quote in transformations)
    decimals = [Operation("decimal_affine", field, (scale, bias))
                for field, scale, bias in product(numeric_fields, ("0.5", "1.1", "1.25"), ("0", "-3", "5"))]
    return existing + extra + (_family("decimal_affine", 1,
        Operation("decimal_affine", "quantity", ("1.1", "5")), decimals,
        "Numeric linear transform", output="scaled"),)


def _rows(rng, length):
    # Independently vary semantic fields, input order and values. Force
    # boundaries to be observed; ids do not encode position or amount.
    tickets = rng.sample(range(1000, 100000), length)
    return [{"ticket": ticket, "quantity": rng.randrange(-18, 19),
             "other": rng.randrange(-24, 25), "zone": rng.choice(("cedar", "birch", "maple")),
             "label": rng.choice(("pond", "hill", "field")), "marker": bool(rng.getrandbits(1))}
            for ticket in tickets]


def identify(target, alternatives, training, probe):
    """Only assert an expected output if matching bounded hypotheses agree on it."""
    training_expected = evaluate(target, training)
    probe_expected = evaluate(target, probe)
    matches = [candidate for candidate in set((*alternatives, target))
               if evaluate(candidate, training) == training_expected]
    return len(matches), all(evaluate(candidate, probe) == probe_expected for candidate in matches)


def dynamic_cases(checkpoint, *, seed=82431, compact=False, extended=False):
    result = []
    for index, domain in enumerate(domains(extended=extended)):
        if domain.checkpoint > checkpoint:
            continue
        rng = random.Random(seed + index)
        for _ in range(12):
            # Include exact adjacent integer boundaries, used when a threshold
            # is inferred. Random independent fields break accidental trends.
            training = _rows(rng, 66 if not compact and domain.name in ("window", "filtered_prefix") else 16 if domain.checkpoint == 4 else 20)
            training[0]["quantity"], training[1]["quantity"] = -1, 0
            probe = _rows(rng, 66 if not compact and domain.name in ("window", "filtered_prefix") else 18)
            if domain.name.startswith("string_"):
                for index, row in enumerate(training + probe):
                    row["label"] = f"  A{rng.randrange(10000)}z|b{index}Q  "
                    row["zone"] = f"X{rng.randrange(10000)}y|J{index}m"
            if domain.name == "decimal_affine":
                for index, row in enumerate(training + probe):
                    row["quantity"] = (index - 7) * 100 if index % 2 == 0 else index * 3 - 10
            if domain.name == "band":
                for row,value in zip(training,(-3,-2,-1,3,4,5)):
                    row["quantity"] = value
            if domain.name in ("reset_distance", "shared_segment", "boolean_filter", "combined_filter", "or_filter"):
                for row in training + probe:
                    row["flag"]=bool(rng.getrandbits(1))
                # Both reset conditions must independently change behavior.
                for row,marker,flag in zip(training,(False,False,True,False,False,False),
                                          (False,False,False,False,True,False)):
                    row["zone"],row["marker"],row["flag"]="cedar",marker,flag
            if domain.name == "numeric_filter":
                # Both sides of the integer threshold must be observed.
                for row, amount in zip(training, (1, 2, 3, 4, 5, 6)):
                    row["quantity"] = amount
                for row, amount in zip(probe, (2, 3, 4, 5)):
                    row["quantity"] = amount
            if domain.name in ("boolean_filter", "combined_filter", "or_filter"):
                # Include each truth-table combination repeatedly with unrelated identifiers.
                for rows in (training, probe):
                    for row, (marker, flag) in zip(rows, product((False, True), repeat=2)):
                        row["marker"], row["flag"] = marker, flag
            if domain.name in ("grouped","segment", "grouped_window", "segment_median"):
                # A long run without reset distinguishes a segment prefix
                # from shorter fixed windows. Keep other groups interleaved.
                for i,row in enumerate(training[:13]):
                    if i % 5 != 3:
                        row["zone"], row["marker"] = "cedar", False
                training[13]["zone"], training[13]["marker"] = "cedar", True
            if domain.name in ("filtered_prefix", "grouped", "segment"):
                for row in training + probe:
                    row["quantity"] = abs(row["quantity"])
            if domain.name in ("window", "filtered_prefix"):
                for row in training + probe:
                    del row["zone"], row["label"]
                    if domain.name == "window":
                        del row["marker"]
            matches, consistent = identify(domain.program, domain.alternatives, training, probe)
            if consistent and evaluate(domain.program, training):
                result.append(Case(domain, seed + index, training, probe, matches))
                break
        else:
            raise ValueError(f"Could not distinguish bounded hypotheses for {domain.name}")
    return result


_PYTHON = '''
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--python", expected_returncode=0)
import sys
sys.path.insert(0, str(Path("gen").resolve()))
from freshprep import DynamicPreprocessor
for buffer in (1, 5):
    observed = list(DynamicPreprocessor(buffer=buffer)("probe.jsonl"))
    compare(observed, expected)
'''

_JS_RUNNER = '''
import subprocess
def stream(path, buffer):
    process = subprocess.run(["node", "-e", """
const {DynamicPreprocessor} = require('./gen/freshprep');
const options = {buffer:Number(process.argv[2])};
let p;
try { p = new DynamicPreprocessor(options); }
catch (error) {
    if (!(error instanceof TypeError)) throw error;
    p = DynamicPreprocessor(options);
}
const rows = typeof p.process === "function" ? p.process(process.argv[1]) : p(process.argv[1]);
console.log("TIMMY_MODEL_ROWS " + JSON.stringify(Array.from(rows)));
""", path, str(buffer)], text=True, capture_output=True, timeout=8)
    check(process.returncode == 0, 0, process.stderr)
    reports = [line.removeprefix("TIMMY_MODEL_ROWS ") for line in process.stdout.splitlines()
               if line.startswith("TIMMY_MODEL_ROWS ")]
    if len(reports) != 1:
        raise ValueError("Missing or repeated JavaScript harness report")
    return json.loads(reports[0])
'''
_JS = '''
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--javascript", expected_returncode=0)
''' + _JS_RUNNER + '''
compare(stream("probe.jsonl",2), expected)
'''


_CHECK = """
import math
def equivalent(left, right):
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    if isinstance(left, (int,float)) and isinstance(right, (int,float)):
        return math.isclose(left, right, rel_tol=1e-8, abs_tol=1e-8)
    if isinstance(left,list) and isinstance(right,list):
        return len(left)==len(right) and all(equivalent(a,b) for a,b in zip(left,right))
    if isinstance(left,dict) and isinstance(right,dict):
        return left.keys()==right.keys() and all(equivalent(left[k],right[k]) for k in left)
    return left==right
def compare(observed, expected, phase="probe"):
    if equivalent(observed, expected):
        check(True, phase, phase)
        return
    index = next((i for i,(wanted,actual) in enumerate(zip(expected,observed))
                  if not equivalent(wanted,actual)), min(len(expected),len(observed)))
    wanted = expected[index] if index < len(expected) else "<end>"
    actual = observed[index] if index < len(observed) else "<end>"
    check(False, (phase, len(expected), index, wanted),
                 (phase, len(observed), index, actual))
"""

_PYTHON_CONTRACT = """
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--python", expected_returncode=0)
import sys
import itertools
sys.path.insert(0, str(Path("gen").resolve()))
from freshprep import DynamicPreprocessor
def stream(path, buffer, cache=None):
    if cache is None:
        return DynamicPreprocessor(buffer=buffer)(path)
    return DynamicPreprocessor(buffer=buffer, cache_dir=cache)(path)
training_output=list(stream(str(sample/'input.jsonl'), 1))
compare(training_output, training_expected, "training replay")
whole=list(stream("probe.jsonl", 1))
compare(list(stream("probe.jsonl", 7)), whole, "buffer invariance")
if checkpoint >= 2 and len(whole) > 1:
    first=stream("probe.jsonl", 2, "resume")
    prefix=list(itertools.islice(first, min(3, len(whole)-1)))
    if hasattr(first, "close"):
        first.close()
    del first
    compare(prefix+list(stream("probe.jsonl", 2, "resume")), whole, "resume invariance")
"""

_JS_CONTRACT = '''
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--javascript", expected_returncode=0)
''' + _JS_RUNNER + '''
compare(stream(str(sample/'input.jsonl'),1), training_expected, "training replay")
compare(stream("probe.jsonl",1), stream("probe.jsonl",7), "buffer invariance")
'''


_NATIVE_CHECK = """
def run_native(command):
    process = subprocess.run(command, text=True, capture_output=True, timeout=8)
    check(process.returncode == 0, 0, process.stderr)
    cells = [json.loads(line.removeprefix("TIMMY_MODEL_ROW ")) for line in process.stdout.splitlines()
             if line.startswith("TIMMY_MODEL_ROW ")]
    if any(not isinstance(row,list) or len(row)!=len(output_names) for row in cells):
        raise ValueError("Malformed native harness report")
    return [dict(zip(output_names,row)) for row in cells]
"""

_CPP = r'''
import subprocess
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--cpp", expected_returncode=0)
Path("harness.cpp").write_text(r"""
#include "dynamic_preprocessor.h"
#include <iostream>
#include <iomanip>
#include <stdexcept>
using namespace freshprep;
double number(const Value& value) {
    if (value.type == ValueType::Int) return value.int_value;
    if (value.type == ValueType::Double) return value.double_value;
    throw std::runtime_error("expected numeric result");
}
int main(int argc, char** argv) {
    if (argc != 3) return 1;
    DynamicPreprocessor pre(std::stoul(argv[2]));
    pre.open(argv[1]);
    Row row;
    std::cout << std::setprecision(17);
    while (pre.next(row)) {
        if (row.size() != COUNT) return 2;
        std::cout << "TIMMY_MODEL_ROW [" << COLUMNS << "]\n";
    }
}
""".replace("COUNT",str(len(output_names))).replace("COLUMNS",
    ' << "," << '.join('number(row.at('+json.dumps(c)+'))' for c in output_names)))
build = subprocess.run(["g++", "-std=c++17", "-Igen/freshprep", "harness.cpp",
    "gen/freshprep/dynamic_preprocessor.cpp", "-o", "harness"], capture_output=True,
    text=True, timeout=15)
check(build.returncode == 0, 0, build.stderr)
def stream(path, buffer):
    return run_native(["./harness", path, str(buffer)])
'''

_RUST = r'''
import subprocess
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--rust", expected_returncode=0)
consumer=Path("diagnostic_consumer")
(consumer/"src").mkdir(parents=True)
(consumer/"Cargo.toml").write_text("""
[package]
name = "diagnostic_consumer"
version = "0.1.0"
edition = "2021"
[dependencies]
freshprep = { path = "../gen/freshprep" }
""")
(consumer/"src/main.rs").write_text(r"""
use freshprep::api::{DynamicPreprocessor, Value};
fn number(v: &Value) -> f64 {
    match v {
        Value::Int(n) => *n as f64,
        Value::Float(n) => *n,
        _ => panic!("numeric value expected")
    }
}
fn main() {
    let path=std::env::args().nth(1).unwrap();
    let buffer=std::env::args().nth(2).unwrap().parse().unwrap();
    let mut pre=DynamicPreprocessor::new(buffer,None);
    pre.open(path).unwrap();
    for row in pre {
        assert_eq!(row.len(),COUNT);
        println!("FORMAT",COLUMNS);
    }
}
""".replace("COUNT",str(len(output_names))).replace("FORMAT",
    "TIMMY_MODEL_ROW [" + ",".join("{}" for c in output_names) + "]").replace("COLUMNS",
    ",".join("number(&row["+json.dumps(c)+"])" for c in output_names)))
build=subprocess.run(["cargo","build","--offline","--quiet","--target-dir","target"],
                     cwd=consumer,capture_output=True,text=True,timeout=22)
check(build.returncode == 0, 0, build.stderr)
def stream(path,buffer):
    return run_native([str(consumer/"target/debug/diagnostic_consumer"),path,str(buffer)])
'''

_NATIVE_CONTRACT = """
compare(stream(str(sample/'input.jsonl'), 1), training_expected, "training replay")
compare(stream("probe.jsonl", 1), stream("probe.jsonl", 7), "buffer invariance")
"""

_NATIVE_HYPOTHESIS = """
compare(stream("probe.jsonl", 1), expected)
"""


def _compact_table(rows):
    names = list(rows[0]) if rows else []
    return names, [[row[name] for name in names] for row in rows]


def _payload(case, mode, checkpoint):
    training_expected = evaluate(case.domain.program, case.training)
    values = {
        "train": _compact_table(case.training),
        "training_expected": _compact_table(training_expected),
        "probe": _compact_table(case.probe),
    }
    if mode == "hypothesis":
        values["expected"] = _compact_table(case.expected)
    data = (
        "import json\nfrom pathlib import Path\n"
        "def table(names, entries): return [dict(zip(names,row)) for row in entries]\n"
        "def write(path, data): path.write_text(''.join(json.dumps(row)+'\\n' for row in data))\n"
        "sample=Path('sample'); sample.mkdir()\n"
        f"checkpoint={checkpoint}\n"
        f"output_names={list(training_expected[0])!r}\n"
    )
    for name, value in values.items():
        data += f"{name}=table(*json.loads({json.dumps(value,separators=(',',':'))!r}))\n"
    return data + (
        "write(sample/'input.jsonl',train)\n"
        "write(sample/'output.jsonl',training_expected)\n"
        "write(Path('probe.jsonl'),probe)\n"
    )


def dynamic_witnesses(checkpoint, requirements, *, seed=82431, languages=("python",), limit=None,
                      mode="hypothesis", extended=False):
    """Build public witnesses using independently generated input data.

    Hypothesis mode has an exact expected answer within the declared model.
    Contract mode checks replay, buffer invariance and resume independently
    of which consistent hypothesis was chosen. Only contract mode is
    unconditional even when a benchmark reference disagrees.
    """
    if mode not in ("hypothesis", "contract"):
        raise ValueError(f"Unknown witness mode {mode}")
    witnesses = []
    cases = dynamic_cases(checkpoint, seed=seed, compact=(mode=="contract"), extended=extended)
    cases.sort(key=lambda case: -case.domain.checkpoint)
    scripts = {
        ("hypothesis","python"): _PYTHON,
        ("hypothesis","javascript"): _JS,
        ("contract","python"): _PYTHON_CONTRACT,
        ("contract","javascript"): _JS_CONTRACT,
        **{(kind, language): _NATIVE_CHECK + adapter + tail
           for kind, tail in (("contract",_NATIVE_CONTRACT),("hypothesis",_NATIVE_HYPOTHESIS))
           for language, adapter in (("cpp",_CPP),("rust",_RUST))},
    }
    for case in cases:
        quote = case.domain.requirement
        if not any(quote in requirement for requirement in requirements):
            continue
        for language in languages:
            if (mode,language) not in scripts:
                raise ValueError(f"Unsupported witness language {language}")
            if language in ("cpp", "rust"):
                if checkpoint < 3 or any(not isinstance(value,(int,float)) or isinstance(value,bool)
                                         for row in case.expected for value in row.values()):
                    continue
            code = _payload(case,mode,checkpoint) + _CHECK + scripts[mode,language]
            if len(code) > 8000:
                if language in ("cpp", "rust"):
                    continue  # retain full examples for Python/JS
                raise ValueError(f"Witness too long: {case.domain.name}")
            witnesses.append({
                "id": f"model-{mode}-{case.domain.name}-{language}",
                "requirement": quote,
                "description": f"Independent {case.domain.name} {mode} oracle; separate data, seed {case.seed}; "
                               f"{case.matching_hypotheses} matching bounded hypotheses agree on probe.",
                "code": code,
            })
    return witnesses if limit is None else witnesses[:limit]
