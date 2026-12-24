"""Shared early-stage controls for local migrations and backup simulations."""

from gate_j_data import _case
import gate_j_baseline

_ORDER = 'Rules are applied in lexicographic order by rule name.'
_RENAME = 'This renames the key while preserving its value.'
_SKIP_ABSENT = "If a key path doesn't exist for `replace_value` or `rename_key`, skip that rule for that file silently"

_CLIENT = '''
from pathlib import Path
import tempfile

with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    configs = root / "configs"
    for name, value in REQUEST["files"].items():
        target = configs / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value), encoding="utf-8")
    rules = root / "rules.json"
    rules.write_text(json.dumps(REQUEST["rules"]), encoding="utf-8")
    result = run_cli(str(rules), str(configs), expected_returncode=0)
    observed = {"files": {name: json.loads((configs / name).read_text(encoding="utf-8"))
                          for name in REQUEST["files"]}}
    events = [json.loads(line) for line in result.stdout.splitlines()]
    required_fields = ("event", "file", "rules_applied")
    projected = [{key: event.get(key) for key in required_fields} for event in events]
    observed["events"] = sorted(projected, key=lambda event: str(event["file"]))
    check(equivalent(observed, EXPECTED), EXPECTED, observed, label=LABEL)
'''

# Local calibration implementation for both documented rules. The two variants
# implement rename either by updating the mapping or by reconstructing it.
_FIXTURE = '''
import json
from pathlib import Path
import sys


def locate(config, key):
    *sections, field = key.split(".")
    parent = config
    for section in sections:
        if section not in parent:
            return None, field
        parent = parent[section]
    return parent, field


def apply(config, rule):
    kind = rule["type"]
    source, field = locate(config, rule["old_key"] if kind == "rename_key" else rule["key"])
    if source is None or field not in source:
        return False
    if kind == "replace_value":
        source[field] = rule["value"]
    else:
        target, name = locate(config, rule["new_key"])
        if ALTERNATIVE and source is target:
            renamed = {name if key == field else key: value for key, value in source.items()}
            source.clear()
            source.update(renamed)
        elif DEFECT == "copy-key":
            target[name] = source[field]
        else:
            target[name] = source.pop(field)
    return True


def main():
    rules = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    directory = Path(sys.argv[2])
    names = list(rules) if DEFECT == "insertion-order" else sorted(rules)
    for path in directory.rglob("*.json"):
        config = json.loads(path.read_text(encoding="utf-8"))
        applied = [name for name in names if apply(config, rules[name])]
        if applied:
            path.write_text(json.dumps(config), encoding="utf-8")
            print(json.dumps({"event": "file_updated", "file": path.relative_to(directory).as_posix(),
                              "rules_applied": applied}))


if __name__ == "__main__":
    main()
'''


def _example(transfer):
    section, old, new, sibling = ('display', 'width', 'columns', 'height') if transfer else (
        'render', 'quality', 'level', 'scale')
    original, replacement, independent = (15, 24, 9) if transfer else (4, 7, 2)
    target = 'panels/item.json' if transfer else 'widgets/item.json'
    skipped = 'other.json'
    request = {
        'rules': {'z_replace': {'type': 'replace_value', 'key': f'{section}.{new}', 'value': replacement},
                  'a_rename': {'type': 'rename_key', 'old_key': f'{section}.{old}', 'new_key': f'{section}.{new}'}},
        'files': {target: {section: {old: original, sibling: independent}},
                  skipped: {section: {sibling: independent}}},
        'target': target, 'section': section, 'old': old, 'new': new,
    }
    expected = {'files': {target: {section: {new: replacement, sibling: independent}},
                          skipped: request['files'][skipped]},
                'events': [{'event': 'file_updated', 'file': target, 'rules_applied': ['a_rename', 'z_replace']}]}
    return request, expected


def _deviations(request, expected):
    target, section, old, new = (request[key] for key in ('target', 'section', 'old', 'new'))
    original = request['files'][target][section][old]
    config = expected['files'][target][section]
    for defect, changed, applied, explanation in (
        ('insertion-order', {**config, new: original}, ['a_rename'],
         'Apply the replacement before the rename creates its input key.'),
        ('copy-key', {**config, old: original}, ['a_rename', 'z_replace'],
         'Copy the old value without removing the renamed key.'),
    ):
        observed = {'files': {**expected['files'], target: {section: changed}},
                    'events': [{**expected['events'][0], 'rules_applied': applied}]}
        yield defect, observed, explanation


def _migrate_proposals(checkpoint, requirements):
    if checkpoint < 1:
        return []
    if not all(any(quote in specification for specification in requirements)
               for quote in (_ORDER, _RENAME, _SKIP_ABSENT)):
        return []
    return [_case('j3-migrate-ordered-rules', 1, _ORDER,
                  'Rename a key before replacing it, preserve siblings, and report only modifications.',
                  _CLIENT, _FIXTURE, _example, _deviations)]


_PATHS = "Patterns are evaluated relative to the job's `source`."
_FIRST_MATCH = 'For `FILE_EXCLUDED`, the `pattern` is the **first** pattern (list order) that matches.'
_BACKUP_CLIENT = gate_j_baseline._BACKUP_CLIENT.replace(
    '(mount / name).write_text(name, encoding="utf-8")',
    'path = mount / name\n        path.parent.mkdir(parents=True, exist_ok=True)\n        path.write_text(name, encoding="utf-8")')

_BACKUP_FIXTURE = '''
import argparse
from datetime import datetime
import fnmatch
import json
from pathlib import Path
import yaml


def emit(event, **details):
    print(json.dumps({"event": event, **details}, separators=(",", ":")))


def matches(path, pattern):
    # Calibration uses only segment-level wildcard patterns.
    parts = path.split("/")
    masks = pattern.split("/")
    return len(parts) == len(masks) and all(fnmatch.fnmatchcase(part, mask)
                                           for part, mask in zip(parts, masks))


def main():
    parser = argparse.ArgumentParser()
    for flag in ("schedule", "now", "duration", "mount"):
        parser.add_argument("--" + flag, required=True)
    args = parser.parse_args()
    schedule = yaml.safe_load(Path(args.schedule).read_text(encoding="utf-8"))
    now = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
    mount = Path(args.mount)
    emit("SCHEDULE_PARSED", timezone=schedule["timezone"], jobs_total=len(schedule["jobs"]))
    for job in sorted(schedule["jobs"], key=lambda item: item["id"]):
        if job["when"]["at"] != now.strftime("%H:%M"):
            continue
        job_id = job["id"]
        emit("JOB_ELIGIBLE", job_id=job_id, kind=job["when"]["kind"], now_local=now.isoformat())
        patterns = job["exclude"]
        emit("JOB_STARTED", job_id=job_id, exclude_count=len(patterns))
        source = mount / job["source"].removeprefix("mount://")
        paths = sorted(path for path in source.rglob("*") if path.is_file())
        if ALTERNATIVE:
            excluded = {path: pattern for pattern in reversed(patterns) for path in source.glob(pattern)}
        else:
            excluded = {}
            for path in paths:
                relative = path.relative_to(mount if DEFECT == "mount-relative" else source).as_posix()
                for pattern in patterns:
                    if matches(relative, pattern):
                        excluded[path] = pattern
                        if DEFECT != "last-match":
                            break
        for path in paths:
            relative = path.relative_to(source).as_posix()
            if path in excluded:
                emit("FILE_EXCLUDED", job_id=job_id, path=relative, pattern=excluded[path])
            else:
                emit("FILE_SELECTED", job_id=job_id, path=relative)
        emit("JOB_COMPLETED", job_id=job_id, selected=len(paths) - len(excluded), excluded=len(excluded))


if __name__ == "__main__":
    main()
'''


def _backup_example(checkpoint, transfer):
    folder, child, stem, suffix, at = ('reports', 'daily', 'data', 'csv', '15:20') if transfer else (
        'gallery', 'drafts', 'note', 'tmp', '08:15')
    job = 'local-simulation'
    now = f'2026-02-13T{at}:00'
    patterns = [f'{child}/*.{suffix}', f'{child}/{stem}.*']
    overlap, second, selected, root_file = (f'{child}/{stem}.{suffix}', f'{child}/{stem}.txt',
                                             f'{child}/z.txt', 'index.txt')
    schedule = {'version': 1, 'timezone': 'UTC', 'jobs': [{'id': job, 'source': f'mount://{folder}',
                 'when': {'kind': 'daily', 'at': at}, 'exclude': patterns,
                 'destination': 'backup://store' if checkpoint >= 3 else 'ignored://sink'}]}
    request = {'schedule': schedule, 'now': now + 'Z',
               'files': [f'{folder}/{name}' for name in (selected, second, root_file, overlap)] + ['outside.txt']}
    expected = [
        {'event': 'SCHEDULE_PARSED', 'timezone': 'UTC', 'jobs_total': 1},
        {'event': 'JOB_ELIGIBLE', 'job_id': job, 'kind': 'daily', 'now_local': now + '+00:00'},
        {'event': 'JOB_STARTED', 'job_id': job, 'exclude_count': 2},
    ]
    file_events = [
        {'event': 'FILE_EXCLUDED', 'job_id': job, 'path': overlap, 'pattern': patterns[0]},
        {'event': 'FILE_EXCLUDED', 'job_id': job, 'path': second, 'pattern': patterns[1]},
        {'event': 'FILE_SELECTED', 'job_id': job, 'path': selected},
        {'event': 'FILE_SELECTED', 'job_id': job, 'path': root_file},
    ]
    expected.extend(sorted(file_events, key=lambda event: event['path']))
    expected.append({'event': 'JOB_COMPLETED', 'job_id': job, 'selected': 2, 'excluded': 2})
    return request, expected


def _backup_deviations(request, expected):
    patterns = request['schedule']['jobs'][0]['exclude']
    last = [{**event, 'pattern': patterns[1]} if event.get('pattern') == patterns[0] else event for event in expected]
    mounted = [{key: value for key, value in event.items() if key != 'pattern'} for event in expected]
    for event in mounted:
        if event['event'] == 'FILE_EXCLUDED':
            event['event'] = 'FILE_SELECTED'
        elif event['event'] == 'JOB_COMPLETED':
            event.update(selected=4, excluded=0)
    return [('last-match', last, 'Report the last matching exclusion instead of the first.'),
            ('mount-relative', mounted, 'Apply source-relative rules from the mount root instead.')]


def _backup_proposals(checkpoint, requirements):
    if checkpoint < 1 or not all(any(quote in specification for specification in requirements)
                                 for quote in (_PATHS, _FIRST_MATCH)):
        return []
    return [_case('j3-backup-source-paths', 1, _FIRST_MATCH,
                  'Compare selection, first matching source-relative exclusions, and summary counts.',
                  _BACKUP_CLIENT, _BACKUP_FIXTURE, lambda transfer: _backup_example(checkpoint, transfer),
                  _backup_deviations)]


def propose(task_id, checkpoint, requirements):
    if task_id == 'scb-migrate-configs':
        return _migrate_proposals(checkpoint, requirements)
    if task_id == 'scb-file-backup':
        return _backup_proposals(checkpoint, requirements)
    return []
