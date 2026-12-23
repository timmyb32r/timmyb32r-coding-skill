"""Sample inference checks using properties shared by admissible transforms."""

from itertools import combinations

import model_based as mb

_ROWWISE = "**Row-wise filtering** (keep or drop rows based only on values within that row)."
_STATEFUL = "Your code generator must be able to **infer** from the sample which of these transformation types are present"


_CLIENT = '''
import json
import sys
from pathlib import Path

def write(path, rows):
    path.write_text(''.join(json.dumps(row) + '\\n' for row in rows))

for index, expected in enumerate(outputs):
    sample = Path(f'sample{index}')
    sample.mkdir()
    write(sample / 'input.jsonl', training)
    write(sample / 'output.jsonl', expected)
    module = f'freshprep{index}'
    run_cli(module, '--sample', str(sample), '--output', 'generated', '--python', expected_returncode=0)

sys.path.insert(0, str(Path('generated').resolve()))
write(Path('replay.jsonl'), training)
write(Path('probe.jsonl'), probe)
for index, expected in enumerate(outputs):
    processor = __import__(f'freshprep{index}').DynamicPreprocessor
    replay = list(processor(buffer=2)('replay.jsonl'))
    check(equivalent(replay, expected), expected, replay, label='sample-fidelity')
    first = list(processor(buffer=1)('probe.jsonl'))
    second = list(processor(buffer=4)('probe.jsonl'))
    check(equivalent(first, second), first, second, label='buffer-independent')
    if rowwise:
        wanted = predictions[index]
        check(equivalent(first, wanted), wanted, first, label='known-row-consistency')
'''

_FIXTURE = '''
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('module')
parser.add_argument('--sample', type=Path)
parser.add_argument('--output', type=Path)
parser.add_argument('--python', action='store_true')
args = parser.parse_args()
source = [json.loads(line) for line in (args.sample / 'input.jsonl').read_text().splitlines()]
target = [json.loads(line) for line in (args.sample / 'output.jsonl').read_text().splitlines()]
field, = source[0]
if STALE_SAMPLE and args.module.endswith('1'):
    target = [json.loads(line) for line in (args.sample.parent / 'sample0' / 'output.jsonl').read_text().splitlines()]
output = next(key for key in target[0] if key != field)
if ALTERNATIVE:
    # Fit the affine coefficients from all retained pairs.
    xs = [row[field] for row in target]
    ys = [row[output] for row in target]
    xmean, ymean = sum(xs)/len(xs), sum(ys)/len(ys)
    slope = sum((x-xmean)*(y-ymean) for x,y in zip(xs,ys)) / sum((x-xmean)**2 for x in xs)
    bias = ymean-slope*xmean
    known = set(xs)
    expression = f'({slope!r} * value + {bias!r})'
else:
    first, second = target[:2]
    slope = (second[output]-first[output])/(second[field]-first[field])
    bias = first[output]-slope*first[field]
    rejected = {row[field] for row in source} - {row[field] for row in target}
    known = {row[field] for row in target}
    expression = f'({slope!r} * value + {bias!r})'

if ALTERNATIVE:
    predicate = f'value in {sorted(known)!r}'
else:
    predicate = f'value not in {sorted(rejected)!r}'

code = f"""
import json
class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
    def __call__(self, path):
        with open(path) as stream:
            for index, line in enumerate(stream):
                row = json.loads(line)
                value = row[{field!r}]
                if {predicate}:
                    if BUFFER_DEFECT and self.buffer == 4 and index == 0:
                        continue
                    yield {{**row, {output!r}: {expression}}}
                if TRUNCATE_REORDERED and index == 0 and value != FIRST_VALUE:
                    break
"""
code = code.replace("FIRST_VALUE", repr(source[0][field]))
folder = args.output / args.module
folder.mkdir(parents=True, exist_ok=True)
(folder / '__init__.py').write_text(code)
'''


def _fixture(variant):
    return {"main.py": (_FIXTURE.replace("ALTERNATIVE", repr(variant == "alternative"))
                        .replace("STALE_SAMPLE", repr(variant == "stale-sample"))
                        .replace("BUFFER_DEFECT", repr(variant == "buffer-defect"))
                        .replace("TRUNCATE_REORDERED", repr(variant == "truncate-probe")))}


def _example(transfer):
    field, result, values = ("weight", "score", [4, 6, 9, 13]) if transfer else ("amount", "converted", [2, 5, 7, 11])
    training = [{field: value} for value in values]
    # Exactly one ordered triple of the inputs can map affinely to these retained values.
    # This avoids ambiguous row correspondence even if the preserved field itself was transformed.
    retained = [values[0], values[2], values[3]]
    compatible = [triple for triple in combinations(values, 3)
                  if (triple[1] - triple[0]) * (retained[2] - retained[1])
                  == (retained[1] - retained[0]) * (triple[2] - triple[1])]
    assert compatible == [tuple(retained)]
    # Both samples use the same input but show different transformations.
    def output_rows(source, slope, bias):
        return [{field: value, result: slope * value + bias} for value in source if value in retained]
    coefficients = ((2, 1), (3, -2)) if transfer else ((3, 1), (2, -3))
    outputs = [output_rows(values, *pair) for pair in coefficients]
    probe_values = [values[3], values[1], values[0], values[0], values[2]]
    probe = [{field: value} for value in probe_values]
    predictions = [output_rows(probe_values, *pair) for pair in coefficients]
    return dict(training=training, outputs=outputs, probe=probe, predictions=predictions)


def _witness(data, checkpoint, transfer):
    # At later stages, stateful interpretations can agree on training but disagree on reordered examples.
    # The only required probe property then is buffer independence of the chosen interpretation.
    rowwise = checkpoint == 1
    code = "".join(f"{key} = {value!r}\n" for key, value in data.items())
    code += f"rowwise = {rowwise!r}\n" + mb._CHECK + _CLIENT
    return {"id": "j6-row-inference" + ("-stateful" if not rowwise else "") + ("-transfer" if transfer else ""),
            "requirement": _ROWWISE if rowwise else _STATEFUL,
            "description": "Infer two distinct transforms from the same inputs and check replay, buffer invariance and, at the rowwise stage, known rows in new order.",
            "code": code}


def _proposal(checkpoint):
    data = _example(False)
    transfer = _example(True)
    labels = ["sample-fidelity", "buffer-independent"]
    if checkpoint == 1:
        labels.append("known-row-consistency")
    # The fixture fits coefficients using true division, so its derived column is a float
    # even when the mathematically equivalent public training and probe values are integers.
    result_field = next(key for key in data["outputs"][0][0] if key not in data["training"][0])
    def fixture_rows(rows):
        return [{**row, result_field: float(row[result_field])} for row in rows]
    stale = fixture_rows(data["outputs"][0])
    probe = fixture_rows(data["predictions"][0])
    deviations = [("stale-sample", "sample-fidelity", data["outputs"][1], stale,
                   "The second generated module ignores its own output example."),
                  ("buffer-defect", "buffer-independent", probe, probe[1:],
                   "Choosing a different buffer loses the first output row.")]
    if checkpoint == 1:
        deviations.append(("truncate-probe", "known-row-consistency", data["predictions"][0],
                           probe[:1], "The module emits only the first row of the new input."))
    return {"check": "j6-inference", "witness": _witness(data, checkpoint, False),
            "required_labels": labels, "public_input": data,
            "origin_stage": min(checkpoint, 2), "improvement": "J6.inference",
            "calibration": {"reference": _fixture("clean"), "alternative": _fixture("alternative"),
                            "mutations": [{"id": name, "files": _fixture(name), "explanation": description,
                                           "fact": {"phase": "semantic", "label": label, "complete": True,
                                                    "expected": expected, "observed": observed}}
                                          for name, label, expected, observed, description in deviations],
                            "transfer": {"witness": _witness(transfer, checkpoint, True), "required_labels": labels,
                                         "files": _fixture("alternative"),
                                         "explanation": "New column names, values and coefficients preserve the same observable inference properties."}}}


def propose(task_id, checkpoint, requirements):
    if task_id != "scb-dynamic-buffer" or checkpoint < 1:
        return []
    requirement = _ROWWISE if checkpoint == 1 else _STATEFUL
    return [_proposal(checkpoint)] if any(requirement in text for text in requirements) else []
