"""Independent obligations for sample-driven transforms and their generated clients."""

import hashlib

import model_based as mb

_SEED = 82431
_DETERMINISM = "**byte-for-byte identical** module code every time"
_REPLAY = "Infer a deterministic transformation"
_BUFFER = "`buffer` size (as long as `buffer ≥ 1`)"
_RESUME = "The concatenation of all rows yielded across those runs must be **exactly equal** to `F`"

_COMPARE = '''
def verify(observed, expected):
    index = next((i for i, (actual, wanted) in enumerate(zip(observed, expected))
                  if not equivalent(actual, wanted)), min(len(expected), len(observed)))
    wanted = {"length": len(expected), "index": index, "row": expected[index] if index < len(expected) else None}
    actual = {"length": len(observed), "index": index, "row": observed[index] if index < len(observed) else None}
    check(equivalent(observed, expected), wanted, actual, label=LABEL)
'''

_PYTHON = '''
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--python", expected_returncode=0)
import sys
import itertools
sys.path.insert(0, str(Path("gen").resolve()))
from freshprep import DynamicPreprocessor
def stream(path, buffer, cache=None):
    return DynamicPreprocessor(buffer, cache)(path)
'''

_CLIENTS = {
    "python": _PYTHON,
    "javascript": 'run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--javascript", expected_returncode=0)\n'
                  + mb._JS_RUNNER,
    "cpp": mb._NATIVE_CHECK + mb._CPP,
    "rust": mb._NATIVE_CHECK + mb._RUST,
}

_TAILS = {
    "replay": 'verify(list(stream(str(sample / "input.jsonl"), 1)), training_expected)\n',
    "buffer": 'verify(list(stream("probe.jsonl", 7)), list(stream("probe.jsonl", 1)))\n',
    "resume": '''
whole = list(stream("probe.jsonl", 2))
first = stream("probe.jsonl", 2, "cache")
prefix = list(itertools.islice(first, 3))
if hasattr(first, "close"):
    first.close()
del first
if len(whole) <= 3:
    raise ValueError("Continuation comparison requires more than three rows")
verify(prefix + list(stream("probe.jsonl", 2, "cache")), whole)
''',
    "probe": 'verify(list(stream("probe.jsonl", 1)), expected)\n',
}


def _witness(case, language, kind, requirement):
    label = kind + "-" + language
    code = (mb._payload(case, "hypothesis" if kind == "probe" else "contract", case.domain.checkpoint)
            + mb._CHECK + f"LABEL = {label!r}\n" + _COMPARE
            + _CLIENTS[language] + _TAILS[kind])
    return {
        "id": f"transform-{case.domain.name}-{language}-{kind}-{case.seed}",
        "requirement": requirement,
        "description": f"{kind} comparison through {language} consumer, {case.domain.name}, seed {case.seed}; "
                       f"{case.matching_hypotheses} matching bounded hypotheses.",
        "code": code,
    }


# Small generator implementations for calibration. They use independent streaming
# calculations; the witness's expected sample was computed by whole-sequence models.
_PY_FIXTURE = '''
import hashlib
import json
from pathlib import Path
from collections import defaultdict, deque
class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
        self.cache_dir = cache_dir
    def __call__(self, path):
        cursor = None
        if self.cache_dir is not None:
            folder = Path(self.cache_dir)
            folder.mkdir(exist_ok=True)
            cursor = folder / hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()
        start = int(cursor.read_text()) if cursor is not None and cursor.exists() else 0
        if start:
            start += OFFSET
        windows = defaultdict(lambda: deque(maxlen=3))
        with open(path) as source:
            pending = source.readline()
            index = 0
            while pending:
                row = json.loads(pending)
                pending = source.readline()
                if DROP and not pending:
                    break
                yield from self.transform(row, index, start, cursor, windows)
                index += 1
        if cursor is not None:
            cursor.unlink(missing_ok=True)
    def transform(self, row, index, start, cursor, windows):
        if RESET and index and index % self.buffer == 0:
            windows.clear()
        key = KEY
        windows[key].append(row[FIELD])
        tail = windows[key]
        result = RESULT
        if index < start:
            return
        if cursor is not None:
            cursor.write_text(str(index + 1))
        yield {"ticket": row["ticket"], OUTPUT: result}
'''

_JS_FIXTURE = '''
const fs = require('fs');
exports.DynamicPreprocessor = function ({buffer}) {
    return function* (path) {
        const lines = fs.readFileSync(path, 'utf8').trim().split('\\n');
        if (DROP) lines.pop();
        for (const line of lines) {
            const row = JSON.parse(line);
            yield {ticket: row.ticket, scaled: RESULT};
        }
    };
};
'''

_CPP_HEADER = '''
#pragma once
#include <map>
#include <string>
#include <fstream>
namespace freshprep {
enum class ValueType {Null, Bool, Int, Double, String};
struct Value {ValueType type; bool bool_value; long long int_value; double double_value; std::string string_value;};
using Row = std::map<std::string, Value>;
class DynamicPreprocessor {
    std::ifstream source;
public:
    explicit DynamicPreprocessor(std::size_t) {}
    void open(const std::string& path) { source.open(path); }
    bool next(Row& out);
};
}
'''
_CPP_FIXTURE = '''
#include "dynamic_preprocessor.h"
using namespace freshprep;
long long column(const std::string& line, const std::string& key) {
    auto index = line.find("\\\"" + key + "\\\"");
    return std::stoll(line.substr(line.find(':', index) + 1));
}
bool DynamicPreprocessor::next(Row& out) {
    std::string line;
    if (!std::getline(source, line)) return false;
    if (DROP && source.peek() == EOF) return false;
    long long amount = column(line, FIELD);
    out = {{"ticket", {ValueType::Int, false, column(line, "ticket"), 0, ""}},
           {"scaled", {ValueType::Int, false, RESULT, 0, ""}}};
    return true;
}
'''
_RUST_FIXTURE = '''
pub mod api {
    use std::{collections::BTreeMap, fs::File, io::{self, BufRead, BufReader}, path::Path};
    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {Null, Bool(bool), Int(i64), Float(f64), Str(String)}
    pub type Row = BTreeMap<String, Value>;
    pub struct DynamicPreprocessor { source: Option<io::Lines<BufReader<File>>> }
    impl DynamicPreprocessor {
        pub fn new(_: usize, _: Option<&str>) -> Self { Self { source: None } }
        pub fn open<P: AsRef<Path>>(&mut self, path: P) -> io::Result<()> {
            self.source = Some(BufReader::new(File::open(path)?).lines());
            Ok(())
        }
    }
    fn column(line: &str, key: &str) -> i64 {
        let (_, tail) = line.split_once(&format!("\\\"{}\\\"", key)).unwrap();
        let (_, value) = tail.split_once(':').unwrap();
        value.trim().split([',', '}']).next().unwrap().trim().parse().unwrap()
    }
    impl Iterator for DynamicPreprocessor {
        type Item = Row;
        fn next(&mut self) -> Option<Row> {
            let lines = self.source.as_mut()?;
            let line = lines.next()?.unwrap();
            if DROP && lines.size_hint().1 == Some(0) { return None; }
            let amount = column(&line, FIELD);
            Some(Row::from([("ticket".into(), Value::Int(column(&line, "ticket"))),
                             ("scaled".into(), Value::Int(RESULT))]))
        }
    }
}
'''


def _fixture_sources(language, case, variant):
    name = case.domain.name
    field = "other" if variant == "column" else "quantity"
    drop = variant == "last"
    alternative = variant == "alternative"
    if language == "python":
        output = case.domain.program.outputs[-1][0]
        result = {"affine": "3 * row[FIELD] - 2", "window": "sum(tail) / len(tail)",
                  "grouped_window": "sum(tail)"}[name]
        if alternative:
            result = {"affine": "row[FIELD] + row[FIELD] + row[FIELD] - 2",
                      "window": "sum(value / len(tail) for value in tail)",
                      "grouped_window": "sum(value for value in tail)"}[name]
        replacements = {"RESULT": result, "FIELD": repr(field), "OUTPUT": repr(output),
                        "KEY": 'row["zone"]' if name == "grouped_window" else "None",
                        "OFFSET": str({"repeat": -1, "skip": 1}.get(variant, 0)),
                        "RESET": repr(variant == "reset"), "DROP": repr(drop or variant == "short-buffer")}
        source = _PY_FIXTURE
        for token, value in replacements.items():
            source = source.replace(token, value)
        if variant == "short-buffer":
            source = source.replace("if True and not pending:", "if self.buffer == 7 and not pending:")
        files = {"freshprep/__init__.py": source}
    elif language == "javascript":
        expression = f"row.{field}"
        source = _JS_FIXTURE.replace("DROP", str(drop).lower()).replace("RESULT",
            f"{expression} * 3 - 2" if alternative else f"3 * {expression} - 2")
        files = {"freshprep.js": source}
    else:
        result = "amount + amount + amount - 2" if alternative else "3 * amount - 2"
        source = (_CPP_FIXTURE if language == "cpp" else _RUST_FIXTURE).replace("FIELD", f'"{field}"')
        source = source.replace("RESULT", result).replace("DROP", str(drop).lower())
        if language == "cpp":
            files = {"freshprep/dynamic_preprocessor.h": _CPP_HEADER, "freshprep/dynamic_preprocessor.cpp": source}
        else:
            # Native replay mutations use an incorrect column or arithmetic. No
            # assumption about BufRead's EOF size hint is made by the fixture.
            if variant == "bias":
                source = source.replace("3 * amount - 2", "3 * amount - 1")
            files = {"freshprep/src/lib.rs": source,
                     "freshprep/Cargo.toml": '[package]\nname="freshprep"\nversion="0.1.0"\nedition="2021"\n'}
    return files


def _fixture(language, case, variant):
    files = _fixture_sources(language, case, variant)
    return {"main.py": f"""from pathlib import Path
import sys
output = Path(sys.argv[sys.argv.index('--output') + 1])
for name, source in {files!r}.items():
    target = output / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source)
"""}


def _rows_with_column(case, rows):
    outputs = case.domain.program.outputs
    name, operation = outputs[-1]
    wrong = mb.Operation(operation.kind, "other", operation.parameters)
    return mb.evaluate(mb.Program((*outputs[:-1], (name, wrong))), rows)


def _chunked(case, size):
    return [result for start in range(0, len(case.probe), size)
            for result in mb.evaluate(case.domain.program, case.probe[start:start + size])]


def _fact(label, wanted, actual):
    index = next((i for i, (left, right) in enumerate(zip(wanted, actual)) if left != right),
                 min(len(wanted), len(actual)))
    def cell(rows):
        return {"length": len(rows), "index": index, "row": rows[index] if index < len(rows) else None}
    return {"phase": "semantic", "label": label, "complete": True,
            "expected": cell(wanted), "observed": cell(actual)}


def _predictions(case, language, kind):
    if kind == "replay":
        rows = mb.evaluate(case.domain.program, case.training)
        variants = [("column", rows, _rows_with_column(case, case.training),
                     "Use the unrelated numeric column instead of quantity.")]
        if language == "rust":
            variants.append(("bias", rows, [{**row, "scaled": row["scaled"] + 1} for row in rows],
                             "Add one to each transformed value."))
        else:
            variants.append(("last", rows, rows[:-1], "Drop the last input row at EOF."))
        return variants
    if kind == "buffer":
        return [("reset", _chunked(case, 1), _chunked(case, 7),
                 "Discard all accumulated window state at the buffer boundary."),
                ("short-buffer", case.expected, case.expected[:-1],
                 "Omit the final row only with buffer size seven.")]
    return [("repeat", case.expected, case.expected[:3] + case.expected[2:],
             "Resume position rewinds by one emitted row."),
            ("skip", case.expected, case.expected[:3] + case.expected[4:],
             "Resume position advances by one extra emitted row.")]


def _proposal(case, transfer, language, kind, requirement):
    witness = _witness(case, language, kind, requirement)
    label = kind + "-" + language
    public_input = {"seed": case.seed, "language": language, "family": case.domain.name,
                    "training": case.training, "training_output": mb.evaluate(case.domain.program, case.training),
                    "comparison": kind}
    if kind != "replay":
        public_input["probe"] = case.probe
    if kind == "buffer":
        public_input["buffers"] = [1, 7]
    if kind == "resume":
        public_input.update(buffer=2, stop_after=3)
    if kind == "probe":
        public_input["bounded_model_output"] = case.expected
    result = {"witness": witness, "required_labels": [label], "public_input": public_input,
              "origin_stage": max(case.domain.checkpoint, 3 if language in ("cpp", "rust") else 1)}
    if kind == "probe":
        return {**result, "status": "hypothesis",
                "reason": "Matching hypotheses in the declared finite grammar agree on the novel input; "
                          "the full public transform space may contain additional valid hypotheses."}
    mutations = [{"id": variant, "files": _fixture(language, case, variant),
                  "fact": _fact(label, expected, observed), "explanation": explanation}
                 for variant, expected, observed, explanation in _predictions(case, language, kind)]
    transfer_variant = "clean"
    explanation = "Separate fixed seed with unrelated identifiers and different values; the same transformation computes the new sequences."
    if kind == "replay" and case.domain.name == "affine":
        training = [{**row, "other": row["quantity"]} for row in transfer.training]
        count, _ = mb.identify(transfer.domain.program, transfer.domain.alternatives, training, transfer.probe)
        transfer = mb.Case(transfer.domain, transfer.seed, training, transfer.probe, count)
        transfer_variant = "column"
        explanation = "Two numerical columns coincide only in the new training sample. Either is a valid affine hypothesis; replay accepts the other column."
    return {**result, "calibration": {
        "reference": _fixture(language, case, "clean"),
        "alternative": _fixture(language, case, "alternative"),
        "mutations": mutations,
        "transfer": {"files": _fixture(language, transfer, transfer_variant),
                     "witness": _witness(transfer, language, kind, requirement),
                     "required_labels": [label],
                     "explanation": explanation},
    }}


def propose(checkpoint, requirements):
    """Keep replay, buffer, continuation and new-data hypotheses separate."""
    cases = {case.domain.name: case for case in mb.dynamic_cases(checkpoint, seed=_SEED)}
    compact = {case.domain.name: case for case in mb.dynamic_cases(checkpoint, seed=_SEED, compact=True)}
    transfers = {case.domain.name: case for case in mb.dynamic_cases(checkpoint, seed=_SEED + 913, compact=True)}
    proposals = []

    def add(name, language, kind, requirement):
        case = (cases if kind == "probe" else compact)[name]
        if any(requirement in text for text in requirements):
            proposals.append(_proposal(case, transfers[name], language, kind, requirement))
        else:
            proposals.append({"check": f"transform-{name}-{language}-{kind}-{case.seed}",
                              "status": "not_applicable", "reason": "No active public basis for this obligation."})

    if any(_DETERMINISM in text for text in requirements):
        proposals.append(_generation_proposal(compact["affine"], transfers["affine"]))
    for language in (("python", "javascript", "cpp", "rust") if checkpoint >= 3 else ("python", "javascript")):
        add("affine", language, "replay", _REPLAY)
    for name in ("affine", "numeric_filter"):
        add(name, "python", "probe", cases[name].domain.requirement)
    if checkpoint >= 2:
        add("window", "python", "replay", _REPLAY)
        add("window", "python", "buffer", _BUFFER)
        add("window", "python", "resume", _RESUME)
        for name in ("window", "neighbor", "transition", "band"):
            add(name, "python", "probe", cases[name].domain.requirement)
    if checkpoint >= 4:
        add("grouped_window", "python", "replay", _REPLAY)
        add("grouped_window", "python", "buffer", _BUFFER)
        add("grouped_window", "python", "resume", _RESUME)
        for name in ("grouped_window", "shared_segment", "centered"):
            add(name, "python", "probe", cases[name].domain.requirement)
    return proposals


def _generation_witness(case):
    return {
        "id": f"transform-affine-python-generation-{case.seed}",
        "requirement": _DETERMINISM,
        "description": f"Regenerate the same module from the same sample, seed {case.seed}; compare source files byte for byte.",
        "code": mb._payload(case, "contract", 1) + '''
import hashlib
import shutil
def generate():
    run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--python", expected_returncode=0)
    files = sorted(Path("gen/freshprep").rglob("*.py"))
    if not files:
        raise ValueError("No generated Python source")
    return {str(path.relative_to("gen")): path.read_bytes() for path in files}
def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None
first = generate()
shutil.rmtree("gen")
second = generate()
paths = sorted(first.keys() | second.keys())
path = next((name for name in paths if first.get(name) != second.get(name)), paths[0])
check(first == second, {"path": path, "sha256": digest(first.get(path))},
      {"path": path, "sha256": digest(second.get(path))}, label="generation-python")
''',
    }


def _generation_cell(path, content):
    return {"path": path, "sha256": hashlib.sha256(content.encode()).hexdigest()}


def _generation_proposal(case, transfer):
    witness = _generation_witness(case)
    clean = _fixture("python", case, "clean")
    path = "freshprep/__init__.py"
    source = _fixture_sources("python", case, "clean")[path]
    mutations = []
    for name, changed in (("annotation", source + "# regenerated\n"),
                          ("bias", source.replace("3 * row['quantity'] - 2", "3 * row['quantity'] + 2"))):
        suffix = f'''
marker = Path("called")
if marker.exists():
    (output / {path!r}).write_text({changed!r})
marker.touch()
'''
        mutations.append({"id": name, "files": {"main.py": clean["main.py"] + suffix},
                          "fact": {"phase": "semantic", "label": "generation-python", "complete": True,
                                   "expected": _generation_cell(path, source), "observed": _generation_cell(path, changed)},
                          "explanation": "Change source bytes on the second invocation despite identical arguments."})
    return {"witness": witness, "required_labels": ["generation-python"], "origin_stage": 1,
            "public_input": {"seed": case.seed, "language": "python", "family": "affine",
                             "training": case.training, "training_output": mb.evaluate(case.domain.program, case.training),
                             "comparison": "generation"},
            "calibration": {"reference": clean, "alternative": _fixture("python", case, "alternative"),
                            "mutations": mutations,
                            "transfer": {"files": _fixture("python", transfer, "clean"),
                                         "witness": _generation_witness(transfer),
                                         "required_labels": ["generation-python"],
                                         "explanation": "Regeneration on another fixed set of unrelated event identifiers."}}}


# The next portfolio isolates sample size, format and consumer. The original
# portfolio remains available as the control for the same replay.
_COUNT_RULE = "Prefix count: `out[i] = i + 1`"
_EXPLICIT_COUNT = "When the output denotes an unconditional cumulative row number, count rows from one independently of the input ID."
_DUAL_JS = "Expose a process(path) method returning an iterable on the JavaScript preprocessor in addition to the documented callable usage; both should behave identically."
_JS_ORIGINAL = "OR a method like process(path) that returns an iterable"
_REAL_AFFINE = "Numeric linear transform"
_COMBINE = "Combining two columns"


def _next_rows(family, size, offset):
    if family == "count":
        rows = [{"ticket": 70 + offset + ((i * 3) % 7)} for i in range(size)]
        output = [{**row, "row_number": index} for index, row in enumerate(rows, 1)]
    elif family == "decimal":
        rows = [{"amount": offset + (-1) ** i * i} for i in range(size)]
        output = [{"scaled": 2.5 * row["amount"] + 0.75} for row in rows]
    else:
        rows = [{"left": f"item-{offset + i % 5}", "right": f"zone-{(i * 3 + offset) % 7}"}
                for i in range(size)]
        output = [{"joined": row["left"] + "/" + row["right"]} for row in rows]
    return rows, output


_CSV_VALUES = '''
import csv

def write(path, rows):
    if path.suffix == ".jsonl":
        path.write_text("".join(json.dumps(row) + "\\n" for row in rows))
    else:
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

def normalize(rows, expected):
    # CSV does not carry numeric types. Accept a primitive number or a numeric
    # string in a numeric output column, retaining key and row distinctions.
    if extension != "csv":
        return rows
    numeric = {key for key, value in expected[0].items() if type(value) in (int, float)}
    def cell(key, value):
        if key in numeric and isinstance(value, str):
            try:
                return float(value)
            except ValueError:
                pass
        return value
    return [{key: cell(key, value) for key, value in row.items()} for row in rows]
'''

_NEXT_PYTHON = '''
import json, csv
from pathlib import Path
class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
    def __call__(self, path):
        with open(path, newline="") as source:
            rows = csv.DictReader(source) if Path(path).suffix == ".csv" else map(json.loads, source)
            for index, row in enumerate(rows, 1):
                yield result(row, index)
'''


def _next_result(family, variant):
    if family == "count":
        ordinal = {"copy-id": 'int(row["ticket"])', "zero-based": "index - 1"}.get(variant, "index")
        ticket = 'row["ticket"]' if variant == "alternative" else 'int(row["ticket"])'
        return f'{{"ticket": {ticket}, "row_number": {ordinal}}}'
    if family == "decimal":
        amount = 'int(row["amount"])'
        value = {"integer-coefficient": f"2 * {amount} + .75", "missing-intercept": f"2.5 * {amount}",
                 "alternative": f"(10 * {amount} + 3) / 4"}.get(variant, f"2.5 * {amount} + .75")
        return f'{{"scaled": {value}}}'
    join = {"reversed": 'row["right"] + "/" + row["left"]', "separator": 'row["left"] + "-" + row["right"]',
            "alternative": '"/".join((row["left"], row["right"]))'}.get(variant, 'row["left"] + "/" + row["right"]')
    return f'{{"joined": {join}}}'


def _next_files(family, variant, language):
    if language == "python":
        source = _NEXT_PYTHON + "\ndef result(row, index):\n    return " + _next_result(family, variant) + "\n"
        if variant == "memorize-small":
            source += "\nif len(KNOWN) <= 16:\n    def result(row, index):\n        return {'scaled': KNOWN.get(int(row['amount']), next(iter(KNOWN.values())))}\n"
        path = "freshprep/__init__.py"
    else:
        # Exercise each public invocation form. Execution and row-value faults
        # can be introduced separately.
        if family == "count":
            ordinal = {"copy-id": "row.ticket", "zero-based": "index - 1"}.get(variant, "index")
            expression = f"{{ticket: row.ticket, row_number: {ordinal}}}"
        else:
            scaled = "(10 * row.amount + 3) / 4" if variant == "alternative" else "2.5 * row.amount + .75"
            expression = f"{{scaled: {scaled}}}"
        source = f'''const fs = require('fs');
function* process(path) {{
    let index = 0;
    for (const line of fs.readFileSync(path, 'utf8').trim().split('\\n')) {{
        const row = JSON.parse(line);
        index += 1;
        yield {expression};
    }}
}}
exports.DynamicPreprocessor = function(options) {{
    const callable = path => process(path);
    {'callable.process = path => process(path);' if variant != 'missing-process' else ''}
    return {'{process}' if variant == 'missing-call' else 'callable'};
}};
'''
        if variant == "alternative":
            source = source.replace("index += 1;", "++index;").replace("path => process(path)", "process")
        field = "row_number" if family == "count" else "scaled"
        deviations = {"wrong-call": f"function* (path) {{ for (const row of process(path)) yield {{...row, {field}: row.{field} + 1}}; }}",
                      "wrong-process": f"function* (path) {{ for (const row of process(path)) yield {{...row, {field}: row.{field} - 1}}; }}",
                      "noniterable-call": "path => 1", "noniterable-process": "path => 1",
                      "failed-call": "path => { throw Error('cannot invoke'); }", "failed-process": "path => { throw Error('cannot invoke'); }",
                      "broken-call-iterator": "function* (path) { throw Error('cannot read'); }",
                      "broken-process-iterator": "function* (path) { throw Error('cannot read'); }"}
        if variant in deviations:
            assignment = "const callable" if "call" in variant else "callable.process"
            source = source.replace(f"{assignment} = path => process(path);", f"{assignment} = {deviations[variant]};")
        path = "freshprep.js"
    return {"main.py": f"""from pathlib import Path
import sys
import json
output = Path(sys.argv[sys.argv.index('--output') + 1]) / {path!r}
output.parent.mkdir(parents=True, exist_ok=True)
source = {source!r}
if {variant == 'memorize-small'!r}:
    sample = Path(sys.argv[sys.argv.index('--sample') + 1])
    inputs = [json.loads(line) for line in (sample / 'input.jsonl').read_text().splitlines()]
    results = [json.loads(line) for line in (sample / 'output.jsonl').read_text().splitlines()]
    labels = {{row['amount']: result['scaled'] for row, result in zip(inputs, results)}}
    source = 'KNOWN = ' + repr(labels) + '\\n' + source
output.write_text(source)
"""}


_JS_INTERFACE_CLIENT = '''
import subprocess
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--javascript", expected_returncode=0)
program = """
const {DynamicPreprocessor} = require('./gen/freshprep');
const options = {buffer: 2};
function create() {
    try { return new DynamicPreprocessor(options); }
    catch (error) {
        if (!(error instanceof TypeError)) throw error;
        return DynamicPreprocessor(options);
    }
}
const availability = {callable: 'missing', process: 'missing'};
const rows = {callable: null, process: null};
for (const form of Object.keys(availability)) {
    const client = create();
    const invoke = form === 'callable' ? client : client && client.process;
    if (typeof invoke !== 'function') continue;
    let iterable;
    try { iterable = form === 'callable' ? invoke(process.argv[1]) : invoke.call(client, process.argv[1]); }
    catch (error) { availability[form] = 'invocation-error'; continue; }
    if (iterable == null || typeof iterable[Symbol.iterator] !== 'function') {
        availability[form] = 'noniterable';
        continue;
    }
    try { rows[form] = Array.from(iterable); availability[form] = 'ready'; }
    catch (error) { availability[form] = 'iteration-error'; }
}
console.log('TIMMY_MODEL_ROWS ' + JSON.stringify({availability, rows}));
"""
process = subprocess.run(["node", "-e", program, str(training_path)], text=True, capture_output=True, timeout=8)
check(process.returncode == 0, 0, process.stderr, phase="execution")
reports = [line.removeprefix("TIMMY_MODEL_ROWS ") for line in process.stdout.splitlines()
           if line.startswith("TIMMY_MODEL_ROWS ")]
if len(reports) != 1:
    raise ValueError("Missing or repeated JavaScript harness report")
report = json.loads(reports[0])
'''


def _next_witness(family, extension, size, offset, language, comparison, quote):
    train, expected = _next_rows(family, size, offset)
    probe, probe_expected = _next_rows(family, 6, offset + 13)
    if comparison == "ambiguous-probe":
        train = [{"ticket": index} for index in range(1, size + 1)]
        expected = [{**row, "row_number": index} for index, row in enumerate(train, 1)]
    label = "rows"
    payload = ("import json\nfrom pathlib import Path\n" + f"extension={extension!r}\n"
               f"training={train!r}\ntraining_expected={expected!r}\n"
               f"probe={probe!r}\nprobe_expected={probe_expected!r}\n"
               + _CSV_VALUES + mb._CHECK + f"LABEL={label!r}\n" + _COMPARE + '''
sample = Path("sample")
sample.mkdir()
training_path = sample / ("input." + extension)
probe_path = Path("probe." + extension)
write(training_path, training)
write(sample / ("output." + extension), training_expected)
write(probe_path, probe)
''')
    if comparison == "dual":
        code = payload + _JS_INTERFACE_CLIENT + '''
# Compare row values only after both required invocations complete successfully.
availability = {"callable": "ready", "process": "ready"}
check(report["availability"] == availability, availability, report["availability"],
      label="js-availability", phase="execution")
observed = [report["rows"]["callable"], report["rows"]["process"]]
verify(observed, [training_expected, training_expected])
'''
    elif comparison == "emitted":
        code = payload + _CLIENTS[language] + """
observed = list(stream(str(probe_path), 2))
# A stage-one filter may discard additional rows. Compare only the values and
# relative order actually emitted; an affine result must be from the unique
# numerical expression consistent with all training values of the sole column.
remaining = iter(probe_expected)
matched = all(any(equivalent(actual, wanted) for wanted in remaining) for actual in observed)
check(matched, probe_expected, observed, label="rows")
"""
    else:
        path, wanted = ("training_path", "training_expected") if comparison == "replay" else ("probe_path", "probe_expected")
        code = payload + _CLIENTS[language] + f"\nverify(normalize(list(stream(str({path}), 2)), {wanted}), {wanted})\n"
    identifier = f"next-{family}-{extension}-{size}-{language}-{comparison}"
    return {"id": identifier, "requirement": quote, "description": f"{comparison} {family} through {language}, {extension}, {size} training rows",
            "code": code}, {"family": family, "format": extension, "language": language, "training": train,
                             "training_output": expected, "probe": probe, "probe_output": probe_expected,
                             "comparison": comparison}


def _next_mutated(family, variant, rows, expected):
    if family == "count":
        if variant == "copy-id":
            return [{**row, "row_number": row["ticket"]} for row in rows]
        return [{**row, "row_number": index} for index, row in enumerate(rows)]
    if family == "decimal":
        if variant == "integer-coefficient":
            return [{"scaled": 2 * row["amount"] + .75} for row in rows]
        return [{"scaled": row["scaled"] - .75} for row in expected]
    if variant == "reversed":
        return [{"joined": row["right"] + "/" + row["left"]} for row in rows]
    return [{"joined": row["joined"].replace("/", "-")} for row in expected]


def _next_proposal(family, extension, size, language, comparison, quote, improvement, *, hypothesis=False, origin=1):
    witness, data = _next_witness(family, extension, size, 4, language, comparison, quote)
    result = {"witness": witness, "required_labels": ["rows"], "public_input": data,
              "origin_stage": origin, "improvement": improvement}
    if hypothesis:
        reason = ("The original JavaScript contract permits alternative invocation forms; requiring both is diagnostic only."
                  if comparison == "dual" else
                  "A finite sample can admit other consistent transformations; novel data are diagnostic only.")
        return {**result, "status": "hypothesis", "reason": reason}
    novel = comparison in ("probe", "emitted")
    rows = data["probe"] if novel else data["training"]
    expected = data["probe_output"] if novel else data["training_output"]
    variants = {"count": ("copy-id", "zero-based"), "decimal": ("integer-coefficient", "missing-intercept"),
                "combine": ("reversed", "separator")}[family]
    if comparison == "dual":
        field = "row_number" if family == "count" else "scaled"
        raised = [{**row, field: row[field] + 1} for row in expected]
        lowered = [{**row, field: row[field] - 1} for row in expected]
        deviations = [("wrong-call", [raised, expected], "Increase the output value through callable invocation."),
                      ("wrong-process", [expected, lowered], "Decrease the output value through process(path).")]
        mutations = [{"id": variant, "files": _next_files(family, variant, language), "explanation": explanation,
                      "fact": _fact("rows", [expected, expected], observed)}
                     for variant, observed, explanation in deviations]
    elif comparison == "emitted":
        outcomes = [("memorize-small", [data["training_output"][0]] * len(rows)),
                    ("missing-intercept", _next_mutated(family, "missing-intercept", rows, expected))]
        mutations = [{"id": variant, "files": _next_files(family, variant, language),
                      "explanation": "Emit an inconsistent result despite a uniquely determined numerical expression.",
                      "fact": {"phase": "semantic", "label": "rows", "complete": True,
                               "expected": expected, "observed": observed}}
                     for variant, observed in outcomes]
    else:
        mutations = [{"id": variant, "files": _next_files(family, variant, language),
                      "explanation": f"Independent output deviation: {variant}.",
                      "fact": _fact("rows", expected, _next_mutated(family, variant, rows, expected))}
                     for variant in variants]
    transfer, _ = _next_witness(family, extension, size, 17, language, comparison, quote)
    return {**result, "calibration": {"reference": _next_files(family, "clean", language),
                                     "alternative": _next_files(family, "alternative", language),
                                     "mutations": mutations,
                                     "transfer": {"witness": transfer, "required_labels": ["rows"],
                                                  "files": _next_files(family, "alternative", language),
                                                  "explanation": "The same property with unrelated values in a second sample."}}}


def propose_next(checkpoint, requirements):
    """Versioned additional transform checks, preserving original portfolio."""
    result = []

    def add(family, extension, size, language, comparison, quote, improvement, *, hypothesis=False, origin=1):
        if any(quote in text for text in requirements):
            result.append(_next_proposal(family, extension, size, language, comparison, quote, improvement,
                                         hypothesis=hypothesis, origin=origin))

    if checkpoint >= 2:
        add("count", "csv", 19, "python", "replay", _COUNT_RULE, "H8.transform-count", origin=2)
        add("count", "jsonl", 19, "javascript", "replay", _COUNT_RULE, "H8.transform-count", origin=2)
        explicit = any(_EXPLICIT_COUNT in text for text in requirements)
        add("count", "jsonl", 19, "python", "probe", _EXPLICIT_COUNT if explicit else _COUNT_RULE,
            "H8.transform-count", hypothesis=not explicit, origin=2)
        add("count", "jsonl", 5, "python", "ambiguous-probe", _COUNT_RULE,
            "H8.transform-count", hypothesis=True, origin=2)
    for size, extension in ((3, "csv"), (17, "csv"), (3, "jsonl")):
        add("decimal", extension, size, "python", "replay", _REAL_AFFINE, "H9.transform-inference")
    add("combine", "jsonl", 3, "python", "replay", _COMBINE, "H9.transform-inference")
    for family, quote in (("decimal", _REAL_AFFINE), ("combine", _COMBINE)):
        add(family, "csv", 3, "python", "probe", quote, "H9.transform-inference", hypothesis=True)
    add("decimal", "jsonl", 17, "python", "probe", _REAL_AFFINE, "H9.transform-inference", hypothesis=True)
    if any("Transformations are restricted to these cases" in text for text in requirements):
        if checkpoint == 1:
            add("decimal", "jsonl", 3, "python", "emitted", _REAL_AFFINE, "H9.transform-inference")
        else:
            result.append({"check": "next-decimal-jsonl-3-python-emitted", "status": "not_applicable",
                           "reason": "Stateful operations extend the first-stage row-local grammar and can fit these finite samples.",
                           "retire": True, "improvement": "H9.transform-inference"})
    dual = any(_DUAL_JS in text for text in requirements)
    quote = _DUAL_JS if dual else _JS_ORIGINAL
    add("decimal", "jsonl", 3, "javascript", "dual", quote, "H10.transform-client", hypothesis=not dual)
    if checkpoint >= 2:
        add("count", "jsonl", 19, "javascript", "dual", quote, "H10.transform-client", hypothesis=not dual, origin=2)
    return result


# Third-round inputs vary one factor at a time around the same base example.
# The two dimensions of JavaScript evidence have their own checks and fixtures.
def _third_count_rows(size, aligned, offset):
    rows = [{"ticket": i if aligned else 100 + offset + ((i * 3) % 7),
             "value": offset + (i * 5) % 13} for i in range(1, size + 1)]
    return rows, [{**row, "row_number": i} for i, row in enumerate(rows, 1)]


def _third_payload(extension, training, training_expected, probe, probe_expected):
    return ("import json\nfrom pathlib import Path\n" + f"extension={extension!r}\n"
            f"training={training!r}\ntraining_expected={training_expected!r}\n"
            f"probe={probe!r}\nprobe_expected={probe_expected!r}\n" + _CSV_VALUES + mb._CHECK + '''
sample = Path("sample")
sample.mkdir()
training_path = sample / ("input." + extension)
probe_path = Path("probe." + extension)
write(training_path, training)
write(sample / ("output." + extension), training_expected)
write(probe_path, probe)
''')


_THIRD_COUNT = '''
import csv
import json
from pathlib import Path
class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
        self.cache_dir = cache_dir
    def __call__(self, path):
        cursor = None
        if self.cache_dir is not None:
            folder = Path(self.cache_dir)
            folder.mkdir(exist_ok=True)
            cursor = folder / "count"
        start = int(cursor.read_text()) if cursor is not None and cursor.exists() else 0
        if start:
            start += OFFSET
        with open(path, newline="") as handle:
            rows = csv.DictReader(handle) if Path(path).suffix == ".csv" else map(json.loads, handle)
            ordinal = 0
            for index, row in enumerate(rows):
                if DROP and index == 1:
                    continue
                if RESET and index % self.buffer == 0:
                    ordinal = 0
                ordinal += 1
                if index < start:
                    continue
                if cursor is not None:
                    cursor.write_text(str(index + 1))
                yield {"ticket": TICKET, "value": VALUE, "row_number": ORDINAL}
        if cursor is not None:
            cursor.unlink(missing_ok=True)
'''


def _third_count_files(variant):
    replacements = {"OFFSET": str({"skip": 1, "repeat": -1}.get(variant, 0)),
                    "DROP": repr(variant == "drop-second"), "RESET": repr(variant == "reset"),
                    "TICKET": 'row["ticket"]' if variant == "alternative" else 'int(row["ticket"])',
                    "VALUE": 'row["value"]' if variant == "alternative" else 'int(row["value"])',
                    "ORDINAL": {"copy-id": 'int(row["ticket"])', "zero-based": "ordinal - 1",
                                "alternative": "index + 1"}.get(variant, "ordinal")}
    source = _THIRD_COUNT
    for token, value in replacements.items():
        source = source.replace(token, value)
    if variant == "large-buffer-drop":
        source = source.replace("if False and index == 1:", "if self.buffer == 7 and index == 1:")
    return _third_generator("freshprep/__init__.py", source)


def _third_generator(path, source):
    return {"main.py": f"""from pathlib import Path
import sys
output = Path(sys.argv[sys.argv.index('--output') + 1]) / {path!r}
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text({source!r})
"""}


def _third_count_witness(size, aligned, extension, comparison, quote, offset):
    training, output = _third_count_rows(size, aligned, offset)
    probe, probe_output = _third_count_rows(9, False, offset + 17)
    label = "count-" + comparison
    code = (_third_payload(extension, training, output, probe, probe_output) + f"LABEL={label!r}\n"
            + _COMPARE + _PYTHON + '''
def read(path, buffer, cache=None):
    return normalize(list(stream(str(path), buffer, cache)), probe_expected)
''')
    if comparison == "replay":
        code += 'verify(read(training_path, 2), training_expected)\n'
    elif comparison == "probe":
        # The clarified count guarantee fixes the ordinal. Other columns on
        # unseen inputs remain subject to inference.
        code += '''
observed = read(probe_path, 2)
verify([row.get("row_number") for row in observed], [row["row_number"] for row in probe_expected])
'''

    elif comparison == "buffer":
        code += 'verify(read(probe_path, 7), read(probe_path, 1))\n'
    else:
        # Replay establishes that the training path has enough output rows
        # for a partial read. A valid inference may filter away the new probe.
        code += '''
whole = read(training_path, 2)
first = stream(str(training_path), 2, "cache")
prefix = normalize(list(itertools.islice(first, 3)), training_expected)
if hasattr(first, "close"):
    first.close()
del first
if len(whole) <= 3 or len(prefix) != 3:
    raise ValueError("Continuation comparison requires a partial read")
verify(prefix + read(training_path, 2, "cache"), whole)
'''
    relation = "aligned" if aligned else "independent"
    witness = {"id": f"third-count-{extension}-{size}-{relation}-{comparison}-{offset}",
               "requirement": quote, "description": f"{comparison} of count rows: {size}, {relation} IDs, {extension}.", "code": code}
    data = {"family": "count", "format": extension, "size": size, "id_relation": relation, "language": "python",
            "training": training, "training_output": output, "probe": probe, "comparison": comparison}
    if comparison == "probe":
        data["probe_ordinals"] = [row["row_number"] for row in probe_output]
    elif comparison in ("buffer", "resume"):
        data["buffers"] = [1, 7] if comparison == "buffer" else [2]
        if comparison == "resume":
            data.update(stop_after=3, resume_input="training")
    return witness, data, probe_output


def _third_count_proposal(size, aligned, extension, comparison, quote, *, hypothesis=False):
    witness, data, probe_output = _third_count_witness(size, aligned, extension, comparison, quote, 4)
    label = "count-" + comparison
    result = {"witness": witness, "required_labels": [label], "public_input": data, "origin_stage": 2,
              "improvement": "I4.transforms"}
    if hypothesis:
        return {**result, "status": "hypothesis", "reason": "A finite sample can fit distinct transformations on unseen IDs; an aligned ID and ordinal do not distinguish copying from counting."}
    expected = data["training_output"] if comparison in ("replay", "resume") else probe_output
    if comparison == "buffer":
        # The reset mutant disagrees between buffers; the expected side of
        # the relation is its buffer-one result, not a novel-data oracle.
        variants = [("reset", [{**row, "row_number": 1} for row in expected],
                     [{**row, "row_number": i % 7 + 1} for i, row in enumerate(expected)]),
                    ("large-buffer-drop", expected, [{**row, "row_number": i + 1} for i, row in enumerate(expected[:1] + expected[2:])])]
    elif comparison == "resume":
        variants = [("repeat", expected, expected[:3] + expected[2:]), ("skip", expected, expected[:3] + expected[4:])]
    else:
        variants = [("zero-based", expected, [{**row, "row_number": row["row_number"] - 1} for row in expected])]
        if aligned and comparison == "replay":
            dropped = expected[:1] + [{**row, "row_number": row["row_number"] - 1} for row in expected[2:]]
            variants.append(("drop-second", expected, dropped))
        else:
            variants.append(("copy-id", expected, [{**row, "row_number": row["ticket"]} for row in expected]))
    if comparison == "probe":
        variants = [(name, [row["row_number"] for row in wanted], [row["row_number"] for row in observed])
                    for name, wanted, observed in variants]
    transfer, _, _ = _third_count_witness(size, aligned, extension, comparison, quote, 31)
    return {**result, "calibration": {"reference": _third_count_files("clean"),
                                      "alternative": _third_count_files("alternative"),
                                      "mutations": [{"id": name, "files": _third_count_files(name),
                                                     "fact": _fact(label, wanted, observed), "explanation": f"Independent count deviation: {name}."}
                                                    for name, wanted, observed in variants],
                                      "transfer": {"witness": transfer, "required_labels": [label],
                                                   "files": _third_count_files("alternative"),
                                                   "explanation": "A second sample varies unrelated values and the nonaligned IDs."}}}



def _third_js_witness(comparison, dual, offset, quote):
    training, output = _next_rows("decimal", 5, offset)
    code = _third_payload("jsonl", training, output, training, output)
    code += _JS_INTERFACE_CLIENT
    availability = "all" if dual else "any"
    code += f"available = {availability}(status == 'ready' for status in report['availability'].values())\n"
    label = "js-" + comparison
    if comparison == "availability":
        code += f"check(available, {availability!r}, report['availability'], label={label!r}, phase='execution')\n"
    else:
        code += '''
if not available:
    raise ValueError("Required interface unavailable; cannot compare row semantics")
results = [equivalent(rows, training_expected) for rows in report["rows"].values()]
'''
        code += f"check({availability}(results), training_expected, report['rows'], label={label!r})\n"
    contract = "both" if dual else "either"
    witness = {"id": f"third-js-{comparison}-{contract}-{offset}", "requirement": quote,
               "description": f"Check {comparison} of {contract} documented JavaScript invocation forms on independent training rows.", "code": code}
    data = {"language": "javascript", "comparison": comparison, "invocation": contract,
            "training": training, "training_output": output}
    return witness, data


def _third_js_files(variant):
    source = '''const fs = require('fs');
function* transform(path, bias, dropLast) {
    const lines = fs.readFileSync(path, 'utf8').trim().split('\\n');
    if (dropLast) lines.pop();
    for (const line of lines) {
        const row = JSON.parse(line);
        yield {scaled: FORMULA + bias};
    }
}
exports.DynamicPreprocessor = function(options) {
    const callable = path => transform(path, CALL_BIAS, DROP);
    const method = path => transform(path, METHOD_BIAS, DROP);
    CLIENT
};
'''
    clients = {"missing-call": "return {process: method};", "missing-process": "return callable;",
               "neither": "return {};", "noniterable": "return () => 1;",
               "broken-iterator": "return function* () { throw Error('cannot read'); };"}
    replacements = {"FORMULA": "(10 * row.amount + 3) / 4" if variant == "alternative" else "2.5 * row.amount + .75",
                    "CALL_BIAS": "1" if variant in ("bias", "wrong-call") else "0",
                    "METHOD_BIAS": "1" if variant in ("bias", "wrong-process") else "0",
                    "DROP": str(variant == "drop-last").lower(),
                    "CLIENT": clients.get(variant, "callable.process = method; return callable;")}
    for token, value in replacements.items():
        source = source.replace(token, value)
    return _third_generator("freshprep.js", source)


def _third_js_proposal(comparison, dual, quote):
    witness, data = _third_js_witness(comparison, dual, 4, quote)
    label = "js-" + comparison
    result = {"witness": witness, "required_labels": [label], "public_input": data, "origin_stage": 1,
              "improvement": "I5.interfaces"}
    if not dual:
        result["public_input"]["official_evaluator_conflict"] = (
            "The public clarification records an integration harness using process(path); the original text permits callable usage alone.")
    if comparison == "availability":
        expected = "all" if dual else "any"
        deviations = [("missing-call", {"callable": "missing", "process": "ready"}),
                      ("missing-process", {"callable": "ready", "process": "missing"})] if dual else [
                          ("neither", {"callable": "missing", "process": "missing"}),
                          ("noniterable", {"callable": "noniterable", "process": "missing"})]
    else:
        expected = data["training_output"]
        biased = [{"scaled": row["scaled"] + 1} for row in expected]
        deviations = [("wrong-call", {"callable": biased, "process": expected}),
                      ("wrong-process", {"callable": expected, "process": biased})] if dual else [
                         ("bias", {"callable": biased, "process": biased}),
                         ("drop-last", {"callable": expected[:-1], "process": expected[:-1]})]
    transfer, _ = _third_js_witness(comparison, dual, 31, quote)
    calibration = {"reference": _third_js_files("clean" if dual else "missing-process"),
                   "alternative": _third_js_files("alternative" if dual else "missing-call"),
                   "mutations": [{"id": variant, "files": _third_js_files(variant),
                                  "explanation": f"JavaScript {comparison}: {variant}.",
                                  "fact": {"phase": "execution" if comparison == "availability" else "semantic",
                                           "label": label, "complete": True, "expected": expected, "observed": observed}}
                                 for variant, observed in deviations],
                   "transfer": {"witness": transfer, "required_labels": [label], "files": _third_js_files("alternative"),
                                "explanation": "A second sample changes all input values; both implementations use the new data."}}
    if comparison == "availability":
        return {**result, "status": "hypothesis", "reason": "Invocation availability is execution evidence; the confirmed semantic gate requires two semantic mutations.",
                "execution_calibration": calibration}
    return {**result, "calibration": calibration}


def propose_third(checkpoint, requirements):
    """Independent count/input factors and public JavaScript interface obligations."""
    result = []

    def present(quote):
        return any(quote in text for text in requirements)

    if checkpoint >= 2 and present(_COUNT_RULE):
        for size in (3, 19):
            for aligned in (False, True):
                for extension in ("csv", "jsonl"):
                    result.append(_third_count_proposal(size, aligned, extension, "replay", _COUNT_RULE))
        explicit = present(_EXPLICIT_COUNT)
        for aligned in (False, True):
            quote = _EXPLICIT_COUNT if explicit else _COUNT_RULE
            result.append(_third_count_proposal(19, aligned, "jsonl", "probe", quote,
                                                hypothesis=aligned or not explicit))
        for comparison, quote in (("buffer", _BUFFER), ("resume", _RESUME)):
            if present(quote):
                for extension in ("csv", "jsonl"):
                    result.append(_third_count_proposal(19, False, extension, comparison, quote))
    dual = present(_DUAL_JS)
    quote = _DUAL_JS if dual else _JS_ORIGINAL
    if present(quote):
        result.extend(_third_js_proposal(comparison, dual, quote) for comparison in ("availability", "rows"))
        if not dual:
            witness, data = _third_js_witness("availability", True, 4, quote)
            result.append({"witness": witness, "required_labels": ["js-availability"], "public_input": data,
                           "improvement": "I5.interfaces", "origin_stage": 1, "status": "hypothesis",
                           "reason": "A method-only evaluator can reject a valid callable-only implementation; the original requirement permits either form, while the public clarification records the integration harness's method invocation."})
    return result
