"""State transitions learned from public samples and checked by generated consumers."""

import gate_transform
import model_based as mb

_ROWWISE = "**Row-wise filtering** (keep or drop rows based only on values within that row)."
_FRACTIONAL = "numeric linear transforms on a single column"
_STATEFUL = "Your code generator must be able to **infer** from the sample which of these transformation types are present"
_RESUME = "The concatenation of all rows yielded across those runs must be **exactly equal** to `F`"
_BUFFER = "`buffer` size (as long as `buffer ≥ 1`)"
_NATIVE = "All stateful logic from Part 2 must behave identically to Python/JS targets."
_NEIGHBOR = "Tests will only require **nearest-neighbor** patterns"

_PAYLOAD = '''
import json
from pathlib import Path
sample = Path("sample")
sample.mkdir()
def write_rows(path, rows):
    path.write_text("".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8")
write_rows(sample / "input.jsonl", train)
write_rows(sample / "output.jsonl", training_expected)
write_rows(Path("probe.jsonl"), probe)
'''

_PYTHON = '''
import subprocess
import sys
run_cli("freshprep", "--sample", str(sample), "--output", "gen", "--python", expected_returncode=0)
Path("l5_consumer.py").write_text(r"""
import itertools
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path("gen").resolve()))
from freshprep import DynamicPreprocessor
path, buffer, cache, take = sys.argv[1:]
kwargs = {"buffer": int(buffer)}
if cache:
    kwargs["cache_dir"] = cache
rows = iter(DynamicPreprocessor(**kwargs)(path))
if take:
    observed = list(itertools.islice(rows, int(take)))
    if hasattr(rows, "close"):
        rows.close()
else:
    observed = list(rows)
print("L5_ROWS " + json.dumps(observed))
""")
def stream(path, buffer, cache="", take=""):
    result = subprocess.run([sys.executable, "-B", "l5_consumer.py", path, str(buffer), cache, str(take)],
                            capture_output=True, text=True, timeout=8)
    check(result.returncode == 0, 0, result.returncode, phase="execution")
    reports = [line.removeprefix("L5_ROWS ") for line in result.stdout.splitlines()
               if line.startswith("L5_ROWS ")]
    if len(reports) != 1:
        raise ValueError("Missing or repeated generated consumer result")
    rows = json.loads(reports[0])
    if not isinstance(rows, list):
        raise ValueError("Expected an array of generated rows")
    return rows
'''

_REPLAY_TAIL = '''
verify(stream(str(sample / "input.jsonl"), 2), training_expected)
'''

_RESUME_TAIL = '''
# Initial and resumed clients are separate OS processes, so only the public
# cache can preserve state. The cuts straddle a change followed by a hold.
path = str(sample / "input.jsonl")
parts = [stream(path, 1, "resume_cache", cuts[0]),
         stream(path, 3, "resume_cache", cuts[1] - cuts[0]),
         stream(path, 2, "resume_cache")]
verify([row for part in parts for row in part], training_expected)
'''

_BUFFER_TAIL = '''
verify(stream("probe.jsonl", 4), stream("probe.jsonl", 1))
'''

_PREFIX_TAIL = '''
# The shared prefix retains the immediate successor of every compared row.
verify(stream("probe.jsonl", 2)[:len(prefix_expected)], prefix_expected)
'''
# The existing native clients observe all output columns and preserve row order.
# Compiler and consumer failures are execution evidence, not value differences.
def _native_client(language):
    client = {"cpp": mb._CPP, "rust": mb._RUST}[language]
    source = mb._NATIVE_CHECK + client
    return (source.replace('check(process.returncode == 0, 0, process.stderr)',
                           'check(process.returncode == 0, 0, process.returncode, phase="execution")')
                  .replace('check(build.returncode == 0, 0, build.stderr)',
                           'check(build.returncode == 0, 0, build.returncode, phase="execution")'))


def _sample(transfer):
    marker, detail, output, low, high = ("pulse", "weight", "phase", 2, 5) if transfer else (
        "toggle", "reading", "state", 3, 7)
    markers = ([0, 1, 0, 0, 1, 1, 0, 1, 0, 1] if transfer else
               [0, 0, 1, 0, 1, 1, 0, 0, 1, 0])
    values = ([19, -3, 13, 19, -3, 0, 13, 19, 0, -3] if transfer else
              [37, 5, 37, -2, 5, 37, -2, 5, -2, 37])
    train = [{marker: flag, detail: value} for flag, value in zip(markers, values)]
    state = low
    expected = []
    for row in train:
        if row[marker] == 1:
            state = high if state == low else low
        expected.append({**row, output: state})
    first_transition = markers.index(1)
    cuts = [first_transition + 1, first_transition + 2]
    # Rearrange whole rows without asserting a specific inferred model on this new input.
    probe = train[3:7] + train[:3] + train[7:]
    # The first chunk contains an odd number of markers in each fixture so
    # a reset at a large-buffer boundary alters the selected label.
    if sum(row[marker] for row in probe[:4]) % 2 == 0:
        probe = train[:4][::-1] + train[4:]
    return {"marker": marker, "detail": detail, "output": output, "low": low, "high": high,
            "train": train, "training_expected": expected, "probe": probe, "cuts": cuts}


def _prefix_sample(transfer):
    data = _sample(transfer)
    train = data["train"]
    # Extend the same known prefix with different later rows. All the
    # documented stage-2 lookbehind/nearest-neighbor models agree here.
    return {**data, "probe": train[:-1] + train[1:4],
            "prefix_expected": data["training_expected"][:-2]}


_PYTHON_MODULE = '''
import json
from pathlib import Path


class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
        self.cache_dir = cache_dir

    def __call__(self, path):
        cursor = None
        state = LOW
        pos = 0
        if self.cache_dir is not None:
            directory = Path(self.cache_dir)
            directory.mkdir(parents=True, exist_ok=True)
            cursor = directory / "progress.json"
            if cursor.exists():
                pos, state = json.loads(cursor.read_text())
                if RESET:
                    state = LOW
                if REPEAT:
                    pos = max(0, pos - 1)
        seen = 0
        with open(path, encoding="utf-8") as source:
            for index, line in enumerate(source):
                if index < pos:
                    continue
                if CHUNK_RESET and self.buffer == 4 and index and index % self.buffer == 0:
                    state = LOW
                row = json.loads(line)
                if row[MARKER] == 1:
                    seen += 1
                    if not FROZEN and (not ONCE or seen == 1):
                        state = LOW + HIGH - state if ALTERNATIVE else (HIGH if state == LOW else LOW)
                if cursor is not None:
                    cursor.write_text(json.dumps((index + 1, state)))
                if not (SKIP_LARGE and self.buffer == 4 and index == 2):
                    yield {**row, OUTPUT: state}
        if cursor is not None:
            cursor.unlink(missing_ok=True)
'''


def _python_source(data, variant):
    assignments = {"MARKER": data["marker"], "OUTPUT": data["output"],
                   "LOW": data["low"], "HIGH": data["high"], "ALTERNATIVE": variant == "alternative",
                   "RESET": variant == "reset-on-resume", "REPEAT": variant == "repeat-on-resume",
                   "FROZEN": variant == "frozen-state", "ONCE": variant == "one-transition",
                   "CHUNK_RESET": variant == "chunk-reset", "SKIP_LARGE": variant == "skip-large"}
    return "".join(f"{name} = {value!r}\n" for name, value in assignments.items()) + _PYTHON_MODULE


def _fixture_wrap(files):
    # Importing the fixture is harmless. Only the documented CLI generates a module.
    return {"main.py": f'''import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("module")
    parser.add_argument("--sample", required=True)
    parser.add_argument("--output", required=True, type=Path)
    target = parser.add_mutually_exclusive_group(required=True)
    for language in ("python", "javascript", "cpp", "rust"):
        target.add_argument("--" + language, action="store_true")
    args = parser.parse_args()
    for name, source in {files!r}.items():
        path = args.output / name.replace("freshprep", args.module)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source.replace("freshprep", args.module))


if __name__ == "__main__":
    main()
'''}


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
    long long state = LOW;
    int seen = 0;
public:
    explicit DynamicPreprocessor(std::size_t) {}
    void open(const std::string& path) { source.open(path); }
    bool next(Row& out);
};
}
'''

_CPP_SOURCE = r'''
#include "dynamic_preprocessor.h"
using namespace freshprep;
long long column(const std::string& line, const std::string& key) {
    auto index = line.find("\"" + key + "\"");
    return std::stoll(line.substr(line.find(':', index) + 1));
}
Value cell(long long value) { return {ValueType::Int, false, value, 0, ""}; }
bool DynamicPreprocessor::next(Row& out) {
    std::string line;
    if (!std::getline(source, line)) return false;
    auto marker = column(line, MARKER);
    if (marker == 1) {
        ++seen;
        if (!FROZEN && (!ONCE || seen == 1))
            state = ALTERNATIVE ? LOW + HIGH - state : (state == LOW ? HIGH : LOW);
    }
    out = {{MARKER, cell(marker)}, {DETAIL, cell(column(line, DETAIL))}, {OUTPUT, cell(state)}};
    return true;
}
'''

_RUST_SOURCE = r'''
pub mod api {
    use std::{collections::BTreeMap, fs::File, io::{self, BufRead, BufReader}, path::Path};
    #[derive(Clone, Debug, PartialEq)]
    pub enum Value {Null, Bool(bool), Int(i64), Float(f64), Str(String)}
    pub type Row = BTreeMap<String, Value>;
    pub struct DynamicPreprocessor {
        source: Option<io::Lines<BufReader<File>>>,
        state: i64,
        seen: i64,
    }
    impl DynamicPreprocessor {
        pub fn new(_: usize, _: Option<&str>) -> Self {
            Self { source: None, state: LOW, seen: 0 }
        }
        pub fn open<P: AsRef<Path>>(&mut self, path: P) -> io::Result<()> {
            self.source = Some(BufReader::new(File::open(path)?).lines());
            Ok(())
        }
    }
    fn column(line: &str, key: &str) -> i64 {
        let (_, tail) = line.split_once(&format!("\"{}\"", key)).unwrap();
        let (_, value) = tail.split_once(':').unwrap();
        value.trim().split([',', '}']).next().unwrap().trim().parse().unwrap()
    }
    impl Iterator for DynamicPreprocessor {
        type Item = Row;
        fn next(&mut self) -> Option<Row> {
            let line = self.source.as_mut()?.next()?.unwrap();
            let marker = column(&line, MARKER);
            if marker == 1 {
                self.seen += 1;
                if !FROZEN && (!ONCE || self.seen == 1) {
                    self.state = if ALTERNATIVE { LOW + HIGH - self.state }
                                 else if self.state == LOW { HIGH } else { LOW };
                }
            }
            Some(Row::from([(MARKER.into(), Value::Int(marker)),
                           (DETAIL.into(), Value::Int(column(&line, DETAIL))),
                           (OUTPUT.into(), Value::Int(self.state))]))
        }
    }
}
'''


def _native_sources(data, variant, language):
    import json

    def fill(source):
        substitutions = {"MARKER": json.dumps(data["marker"]), "DETAIL": json.dumps(data["detail"]),
                         "OUTPUT": json.dumps(data["output"]), "LOW": str(data["low"]),
                         "HIGH": str(data["high"]), "FROZEN": str(variant == "frozen-state").lower(),
                         "ONCE": str(variant == "one-transition").lower(),
                         "ALTERNATIVE": str(variant == "alternative").lower()}
        for name, value in substitutions.items():
            source = source.replace(name, value)
        return source

    if language == "cpp":
        return {"freshprep/dynamic_preprocessor.h": fill(_CPP_HEADER),
                "freshprep/dynamic_preprocessor.cpp": fill(_CPP_SOURCE)}
    return {"freshprep/src/lib.rs": fill(_RUST_SOURCE),
            "freshprep/Cargo.toml": '[package]\nname="freshprep"\nversion="0.1.0"\nedition="2021"\n'}


def _fixture(data, variant, language):
    if language == "python":
        files = {"freshprep/__init__.py": _python_source(data, variant)}
    else:
        files = _native_sources(data, variant, language)
    return _fixture_wrap(files)


def _witness(data, scenario, language, requirement, *, transfer=False):
    label = f"l5-state-{scenario}-{language}"
    code = "".join(f"{name} = {data[name]!r}\n" for name in ("train", "training_expected", "probe", "cuts"))
    if language != "python":
        code += f"output_names = {list(data['training_expected'][0])!r}\n"
    if scenario == "prefix":
        code += f"prefix_expected = {data['prefix_expected']!r}\n"
    code += _PAYLOAD + mb._CHECK + f"LABEL = {label!r}\n" + gate_transform._COMPARE
    code += _PYTHON if language == "python" else _native_client(language)
    code += {"replay": _REPLAY_TAIL, "resume": _RESUME_TAIL, "buffer": _BUFFER_TAIL,
             "prefix": _PREFIX_TAIL}[scenario]
    return {"id": label + ("-transfer" if transfer else ""), "requirement": requirement,
            "description": {"replay": "Reproduce a labeled transition sample through the generated consumer.",
                            "resume": "Resume the same labeled sample at two cuts surrounding the first transition.",
                            "buffer": "Compare a rearranged sample at two buffer sizes without choosing the inferred model.",
                            "prefix": "Check the known output prefix with a changed tail beyond the permitted lookahead."}[scenario],
            "code": code}


def _mutated_rows(data, variant, *, probe=False):
    source = data["probe"] if probe else data["train"]
    state = data["low"]
    seen = 0
    rows = []
    for index, row in enumerate(source):
        if variant == "reset-on-resume" and index in data["cuts"]:
            state = data["low"]
        if variant == "chunk-reset" and index and index % 4 == 0:
            state = data["low"]
        if row[data["marker"]] == 1:
            seen += 1
            if variant != "frozen-state" and (variant != "one-transition" or seen == 1):
                state = data["high"] if state == data["low"] else data["low"]
        rows.append({**row, data["output"]: state})
    return rows


def _deviations(data, scenario):
    expected = data["training_expected"]
    if scenario == "replay":
        return [("frozen-state", expected, _mutated_rows(data, "frozen-state"), "The initial label is never changed."),
                ("one-transition", expected, _mutated_rows(data, "one-transition"), "Only the first marker changes the label.")]
    if scenario == "resume":
        first_cut, second_cut = data["cuts"]
        # Reopening twice with one-row rewind repeats the first cut row; the
        # second cut consumes that repeated row and reopens at the same offset.
        first = expected[:first_cut]
        state = first[-1][data["output"]]
        resumed = []
        for row in data["train"][first_cut - 1:]:
            if row[data["marker"]] == 1:
                state = data["high"] if state == data["low"] else data["low"]
            resumed.append({**row, data["output"]: state})
        assert second_cut == first_cut + 1
        # The second resumed process repeats the only row just re-emitted.
        return [("reset-on-resume", expected, _mutated_rows(data, "reset-on-resume"),
                 "The cursor is preserved while the state label resets on every reopening."),
                ("repeat-on-resume", expected, first + resumed[:1] + expected[first_cut - 1:],
                 "The cache rewinds one already emitted input row when reopening.")]
    if scenario == "buffer":
        whole = _mutated_rows(data, "clean", probe=True)
        return [("chunk-reset", whole, _mutated_rows(data, "chunk-reset", probe=True),
                 "The selected buffer boundary resets the state before the next row."),
                ("skip-large", whole, whole[:2] + whole[3:],
                 "A large buffer skips one output while still processing its state transition.")]
    if scenario == "prefix":
        expected = data["prefix_expected"]
        return [(variant, expected, _mutated_rows(data, variant, probe=True)[:len(expected)], description)
                for variant, description in (("frozen-state", "The first transition is lost."),
                                             ("one-transition", "Subsequent transitions are lost."))]
    raise ValueError("Unknown L5 scenario")


def _proposal(scenario, language, requirement):
    example = _prefix_sample if scenario == "prefix" else _sample
    data = example(False)
    transfer = example(True)
    witness = _witness(data, scenario, language, requirement)
    label = witness["id"]
    mutations = [{"id": variant, "files": _fixture(data, variant, language),
                  "explanation": description, "fact": gate_transform._fact(label, wanted, actual)}
                 for variant, wanted, actual, description in _deviations(data, scenario)]
    return {"improvement": "L5.transform", "origin_stage": 2 if language == "python" else 3,
            "witness": witness, "required_labels": [label], "public_input": data,
            "control_checks": [], "calibration": {
                "reference": _fixture(data, "clean", language),
                "alternative": _fixture(data, "alternative", language),
                "mutations": mutations,
                "transfer": {"witness": _witness(transfer, scenario, language, requirement, transfer=True),
                             "required_labels": [label], "files": _fixture(transfer, "alternative", language),
                             "explanation": "Different field names, labels, pulse order, and unrelated values."}}}


def _decimal_sample(transfer):
    field, auxiliary, output = ("weight", "code", "score") if transfer else ("amount", "ticket", "scaled")
    values = [(8, 201), (-3, 104), (6, 201), (0, 87)] if transfer else [(4, 17), (-2, 91), (3, 17), (0, 6)]
    slope, offset = (0.75, -0.5) if transfer else (1.5, 0.25)
    train = [{field: value, auxiliary: other} for value, other in values]
    expected = [{**row, output: slope * row[field] + offset} for row in train]
    order = [2, 0, 1, 2, 3]
    return {"field": field, "output": output, "slope": slope, "offset": offset,
            "train": train, "training_expected": expected,
            "probe": [train[index] for index in order], "probe_expected": [expected[index] for index in order]}


def _decimal_fixture(data, variant):
    expression = f"{data['slope']!r} * value + {data['offset']!r}"
    if variant == "alternative":
        expression = f"value / {1 / data['slope']!r} + {data['offset']!r}"
    if variant == "truncate":
        expression = f"int({expression})"
    if variant == "drop-offset":
        expression = f"{data['slope']!r} * value"
    module = f'''import json


class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer

    def __call__(self, path):
        with open(path, encoding="utf-8") as source:
            for line in source:
                row = json.loads(line)
                value = row[{data['field']!r}]
                yield {{**row, {data['output']!r}: {expression}}}
'''
    return _fixture_wrap({"freshprep/__init__.py": module})


def _decimal_witness(data, known_rows, *, transfer=False):
    label = "l5-decimal-known-rows" if known_rows else "l5-decimal-replay"
    requirement = _ROWWISE if known_rows else _FRACTIONAL
    code = "".join(f"{name} = {data[name]!r}\n" for name in ("train", "training_expected", "probe", "probe_expected"))
    code += _PAYLOAD + mb._CHECK + f"LABEL = {label!r}\n" + gate_transform._COMPARE + _PYTHON
    code += ('verify(stream("probe.jsonl", 2), probe_expected)\n' if known_rows else _REPLAY_TAIL)
    return {"id": label + ("-transfer" if transfer else ""), "requirement": requirement,
            "description": "Preserve fractional derived values for reordered and repeated known rows." if known_rows else
                           "Reproduce signed fractional transformations from the training sample.", "code": code}


def _decimal_proposal(known_rows):
    data = _decimal_sample(False)
    transfer = _decimal_sample(True)
    witness = _decimal_witness(data, known_rows)
    label = witness["id"]
    expected = data["probe_expected" if known_rows else "training_expected"]
    output = data["output"]
    deviations = [("truncate", [{**row, output: int(row[output])} for row in expected],
                   "Fractional values are silently truncated to integers."),
                  ("drop-offset", [{**row, output: data["slope"] * row[data["field"]]} for row in expected],
                   "The inferred intercept is lost.")]
    return {"improvement": "L5.transform", "origin_stage": 1,
            "witness": witness, "required_labels": [label], "public_input": data, "control_checks": [],
            "calibration": {"reference": _decimal_fixture(data, "clean"),
                            "alternative": _decimal_fixture(data, "alternative"),
                            "mutations": [{"id": variant, "files": _decimal_fixture(data, variant),
                                           "explanation": description,
                                           "fact": gate_transform._fact(label, expected, actual)}
                                          for variant, actual, description in deviations],
                            "transfer": {"witness": _decimal_witness(transfer, known_rows, transfer=True),
                                         "required_labels": [label], "files": _decimal_fixture(transfer, "alternative"),
                                         "explanation": "New columns, values, nonintegral slope and intercept."}}}


def propose(task_id, checkpoint, requirements):
    if task_id != "scb-dynamic-buffer" or checkpoint < 1:
        return []
    available = "\n".join(requirements)
    scenarios = []
    if _FRACTIONAL in available:
        scenarios.append(_decimal_proposal(False))
    if checkpoint == 1:
        if _FRACTIONAL in available and _ROWWISE in available:
            scenarios.append(_decimal_proposal(True))
        return scenarios
    if _STATEFUL in available and _ROWWISE in available and _FRACTIONAL in available:
        scenarios.append({"improvement": "L5.transform", "check": "l5-decimal-known-rows",
                          "status": "not_applicable", "retire": True,
                          "reason": "Stateful transforms can depend on previous rows from stage 2 onward."})
    if _STATEFUL in available:
        scenarios.append(_proposal("replay", "python", _STATEFUL))
    if _BUFFER in available:
        scenarios.append(_proposal("buffer", "python", _BUFFER))
    if _NEIGHBOR in available:
        if checkpoint <= 3:
            scenarios.append(_proposal("prefix", "python", _NEIGHBOR))
        else:
            scenarios.append({"improvement": "L5.transform", "check": "l5-state-prefix-python",
                              "status": "not_applicable", "retire": True,
                              "reason": "Stage 4 permits centered windows and longer lookahead."})
    if _RESUME in available:
        scenarios.append(_proposal("resume", "python", _RESUME))
    if checkpoint >= 3 and _NATIVE in available:
        for language in ("cpp", "rust"):
            scenarios.append(_proposal("replay", language, _NATIVE))
    return scenarios
