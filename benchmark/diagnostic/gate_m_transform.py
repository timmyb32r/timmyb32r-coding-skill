"""M4 comparisons of labeled state sequences through generated clients."""

import gate_l_transform as clients
import gate_transform
import model_based as mb

_STATE = '“If column X meets predicate P, move to state S_k; otherwise keep previous state.”'
_COUNTER = '“If a boolean condition flips from false to true, start a new segment_id, otherwise keep same segment_id.”'
_NEIGHBOR = clients._NEIGHBOR
_BUFFER = clients._BUFFER
_RESUME = clients._RESUME

_ACTIONS = (0, 1, 1, 0, 2, 2, 0, 1, 0, 2, 1, 2, 0)
_OPEN = (1, 2, 7, 10)
_HOLD = (3, 6, 8, 12)
_CLOSE = (4, 5, 9, 11)
_STATES = (0, 1, 1, 1, 0, 0, 0, 1, 1, 0, 1, 0, 0)
_COUNTS = (1, 2, 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 4)


def _sample(transfer=None, counter=False):
    labels = ('free', 'busy') if transfer == 'strings' else (5, 8)
    noise = (9, -3, -3, 7, 7, 9, -3, 9, 7, -3, 9, 7, 9) if transfer == 'noise' else (
        7, 3, 3, 9, 3, 3, 9, 9, 3, 9, 3, 9, 7)
    train = [{'signal': action, 'detail': value} for action, value in zip(_ACTIONS, noise)]
    states = _COUNTS if counter else [labels[index] for index in _STATES]
    return {'train': train, 'training_expected': [{**row, 'state': state} for row, state in zip(train, states)],
            'probe': train[:-1] + train[6:9], 'labels': labels, 'counter': counter,
            'extension': 'csv' if transfer == 'format' else 'jsonl'}


_PAYLOAD = '''
import csv
import json
from pathlib import Path
sample = Path("sample")
sample.mkdir()
def write_rows(path, rows):
    if extension == "csv":
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    else:
        path.write_text("".join(json.dumps(row) + "\\n" for row in rows), encoding="utf-8")
path = str(sample / ("input." + extension))
write_rows(Path(path), train)
write_rows(sample / ("output." + extension), training_expected)
probe_path = "probe." + extension
write_rows(Path(probe_path), probe)
'''

# Each witness compares one property. Selecting positions is valid only on a
# complete sequence, so a shortened or extended output is also a failure.
_SELECT = '''
def selection(rows):
    return [{"length": len(rows)}] + [rows[index] if index < len(rows) else None for index in positions]
verify(selection(stream(path, 1)), selection(training_expected))
'''


def _witness(data, scenario, requirement, *, transfer=False):
    label = f'm4-state-{scenario}'
    code = ''.join(f'{name} = {data[name]!r}\n' for name in ('train', 'training_expected', 'probe', 'extension'))
    code += _PAYLOAD + mb._CHECK + f'LABEL = {label!r}\n' + gate_transform._COMPARE + clients._PYTHON
    description = {
        'set': 'First and repeated entry set the same state.',
        'hold': 'An unrelated row retains the previously established state.',
        'return': 'First and repeated exit restore the initial state.',
        'counter': 'Count rising edges, including a second rise after the signal falls.',
        'buffer': 'Reproduce every labeled row with a buffer spanning several transitions.',
        'resume-before': 'Reopen the original labeled input in a new process immediately before the first entry.',
        'resume-after': 'Reopen the original labeled input in a new process immediately after the first entry.',
        'prefix': 'Retain the known labels on a shared prefix with a changed tail beyond the one-row lookahead.',
    }[scenario]
    positions = {'set': _OPEN, 'hold': _HOLD, 'return': _CLOSE}.get(scenario)
    if positions:
        code += f'positions = {positions!r}\n' + _SELECT
    elif scenario in ('buffer', 'counter'):
        code += f'verify(stream(path, {4 if scenario == "buffer" else 1}), training_expected)\n'
    elif scenario.startswith('resume-'):
        cut = 1 if scenario == 'resume-before' else 2
        code += f'first = stream(path, 1, "resume_cache", {cut})\n'
        code += 'verify(first + stream(path, 4, "resume_cache"), training_expected)\n'
    elif scenario == 'prefix':
        code += 'verify(stream(probe_path, 1)[:11], training_expected[:11])\n'
    return {'id': label + ('-transfer' if transfer else ''), 'requirement': requirement,
            'description': description, 'code': code}


# Independent streaming calibration implementation: recompute state over the
# consumed prefix when reopening, persisting only the output cursor.
_FIXTURE = '''
import csv
import json
from pathlib import Path


class DynamicPreprocessor:
    def __init__(self, buffer, cache_dir=None):
        self.buffer = buffer
        self.cache_dir = cache_dir

    def __call__(self, path):
        cursor = None
        consumed = 0
        if self.cache_dir is not None:
            directory = Path(self.cache_dir)
            directory.mkdir(parents=True, exist_ok=True)
            cursor = directory / "progress"
            if cursor.exists():
                consumed = int(cursor.read_text())
                if DEFECT == "rewind":
                    consumed = max(consumed - 1, 0)
                if DEFECT == "skip":
                    consumed += 1
        state = 1 if COUNTER else LOW
        previous = False
        with open(path, encoding="utf-8") as source:
            rows = ({key: int(value) for key, value in row.items()} for row in csv.DictReader(source)) if path.endswith(".csv") else map(json.loads, source)
            for index, row in enumerate(rows):
                before = state
                if DEFECT == "buffer-reset" and self.buffer == 4 and index % 4 == 0:
                    state = LOW
                active = row["signal"] == 1
                if COUNTER:
                    if DEFECT == "count-level":
                        state += int(active)
                    elif DEFECT == "count-all-edges":
                        state += int(previous != active)
                    elif ALTERNATIVE:
                        state += int(active > previous)
                    else:
                        state += int(active and not previous)
                elif ALTERNATIVE:
                    state = {1: HIGH, 2: LOW}.get(row["signal"], state)
                elif row["signal"] == 1:
                    state = HIGH
                    if DEFECT == "toggle-entry":
                        state = LOW if before == HIGH else HIGH
                    elif DEFECT == "ignore-entry":
                        state = before
                elif row["signal"] == 2:
                    state = LOW
                    if DEFECT == "ignore-exit":
                        state = before
                    elif DEFECT == "toggle-exit":
                        state = HIGH if before == LOW else LOW
                elif DEFECT == "clear-hold":
                    state = LOW
                elif DEFECT == "set-hold":
                    state = HIGH
                previous = active
                if index < consumed:
                    continue
                if cursor is not None:
                    cursor.write_text(str(index + 1))
                if DEFECT == "large-drop" and self.buffer == 4 and index == 4:
                    continue
                yield {**row, "state": state}
        if cursor is not None:
            cursor.unlink(missing_ok=True)
'''


def _fixture(data, defect):
    low, high = data['labels']
    variables = {'LOW': low, 'HIGH': high, 'COUNTER': data['counter'],
                 'ALTERNATIVE': defect == 'alternative', 'DEFECT': defect}
    source = ''.join(f'{name} = {value!r}\n' for name, value in variables.items()) + _FIXTURE
    return clients._fixture_wrap({'freshprep/__init__.py': source})


# Expected examples are annotated independently of the calibration code. Each
# tuple lists labels on the entire stream or directly on the selected rows.
_DEVIATIONS = {
    'set': [('toggle-entry', (1, 0, 1, 1), 'Invert state on every entry instead of assigning busy.'),
            ('ignore-entry', (0, 0, 0, 0), 'Never enter busy.')],
    'hold': [('clear-hold', (0, 0, 0, 0), 'Reset state at every neutral row.'),
             ('set-hold', (1, 1, 1, 1), 'Assign busy at every neutral row.')],
    'return': [('ignore-exit', (1, 1, 1, 1), 'Ignore exit markers.'),
               ('toggle-exit', (0, 1, 0, 0), 'Invert state on every exit.')],
    'counter': [('count-level', (1, 2, 3, 3, 3, 3, 3, 4, 4, 4, 5, 5, 5), 'Count busy rows, rather than rising edges.'),
                ('count-all-edges', (1, 2, 2, 3, 3, 3, 3, 4, 5, 5, 6, 7, 7), 'Count falling edges as well.')],
}


def _deviations(data, scenario):
    whole = data['training_expected']
    if scenario in _DEVIATIONS:
        positions = {'set': _OPEN, 'hold': _HOLD, 'return': _CLOSE}.get(scenario, range(len(whole)))
        expected = [whole[index] for index in positions]
        for defect, labels, explanation in _DEVIATIONS[scenario]:
            states = labels if data['counter'] else [data['labels'][label] for label in labels]
            actual = [{**row, 'state': state} for row, state in zip(expected, states)]
            if scenario != 'counter':
                yield defect, [{'length': len(whole)}] + expected, [{'length': len(whole)}] + actual, explanation
            else:
                yield defect, expected, actual, explanation
    elif scenario.startswith('resume-'):
        cut = 1 if scenario == 'resume-before' else 2
        yield 'rewind', whole, whole[:cut] + whole[cut - 1:], 'Reopening emits one already consumed row.'
        yield 'skip', whole, whole[:cut] + whole[cut + 1:], 'Reopening skips one unconsumed row.'
    elif scenario == 'buffer':
        # Index 8 is a neutral row following a busy entry just before the boundary.
        reset = whole[:8] + [{**whole[8], 'state': data['labels'][0]}] + whole[9:]
        yield 'buffer-reset', whole, reset, 'A buffer boundary discards the previous busy state.'
        yield 'large-drop', whole, whole[:4] + whole[5:], 'A larger buffer silently omits a row.'
    elif scenario == 'prefix':
        expected = whole[:11]
        no_entry = [{**row, 'state': data['labels'][0]} for row in expected]
        toggle = whole[:2] + [{**whole[index], 'state': data['labels'][0]} for index in (2, 3)] + whole[4:11]
        yield 'ignore-entry', expected, no_entry, 'Lose the entry transition even in the retained prefix.'
        yield 'toggle-entry', expected, toggle, 'Invert the state on the repeated entry in the retained prefix.'


def _proposal(scenario, requirement, transfer_kind):
    data = _sample(counter=scenario == 'counter')
    transfer = _sample(transfer_kind, counter=scenario == 'counter')
    witness = _witness(data, scenario, requirement)
    label = witness['id']
    mutations = [{'id': defect, 'files': _fixture(data, defect), 'explanation': explanation,
                  'fact': gate_transform._fact(label, wanted, actual)}
                 for defect, wanted, actual, explanation in _deviations(data, scenario)]
    return {'improvement': 'M4.transform', 'origin_stage': 2, 'witness': witness,
            'required_labels': [label], 'public_input': data, 'control_checks': [],
            'calibration': {'reference': _fixture(data, 'clean'), 'alternative': _fixture(data, 'alternative'),
                            'mutations': mutations,
                            'transfer': {'witness': _witness(transfer, scenario, requirement, transfer=True),
                                         'required_labels': [label], 'files': _fixture(transfer, 'alternative'),
                                         'explanation': {'strings': 'Change only the discrete label type and values.',
                                                         'format': 'Change only the serialization format from JSONL to CSV.',
                                                         'noise': 'Change only the unrelated detail column.'}[transfer_kind]}}}


def propose(task_id, checkpoint, requirements):
    if task_id != 'scb-dynamic-buffer' or checkpoint < 2:
        return []
    available = '\n'.join(requirements)
    result = []
    if _STATE in available:
        for scenario, transfer in [('set', 'strings'), ('hold', 'noise'), ('return', 'format')]:
            result.append(_proposal(scenario, _STATE, transfer))
    if _COUNTER in available:
        result.append(_proposal('counter', _COUNTER, 'noise'))
    if _BUFFER in available and _STATE in available:
        result.append(_proposal('buffer', _BUFFER, 'strings'))
    if _RESUME in available and _STATE in available:
        for scenario in ('resume-before', 'resume-after'):
            result.append(_proposal(scenario, _RESUME, 'noise'))
    if _NEIGHBOR in available and _STATE in available:
        if checkpoint <= 3:
            result.append(_proposal('prefix', _NEIGHBOR, 'noise'))
        else:
            result.append({'improvement': 'M4.transform', 'check': 'm4-state-prefix', 'status': 'not_applicable',
                           'retire': True, 'reason': 'Stage 4 permits centered and partitioned windows beyond the known one-row lookahead.'})
    return result
