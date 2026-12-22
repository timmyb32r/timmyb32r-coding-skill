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
