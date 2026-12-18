"""Compare direct generation, preliminary contract analysis and rule loading."""

import argparse
from collections import Counter
import json
from pathlib import Path

from compare_full import completed_receipt
from diagnostic import read
from grade_result import is_green, official_counts

MODES = ('direct', 'plan', 'details')


def summarize(roots):
    manifests = {mode: read(root / 'manifest.json') for mode, root in roots.items()}
    common = ('skill_sha', 'skill_digest', 'arm', 'model', 'effort', 'tasks', 'scope', 'task_filter', 'selected_ids')
    first = manifests['direct']
    for mode, manifest in manifests.items():
        if manifest.get('author_workflow', 'direct') != mode or any(manifest.get(key) != first.get(key) for key in common):
            raise ValueError(f'Incomparable workflow manifest: {mode}')
        ignored = {'preflight_driver', 'rule_catalog'}
        if {k: v for k,v in manifest['provenance'].items() if k not in ignored} != {k:v for k,v in first['provenance'].items() if k not in ignored}:
            raise ValueError('Different common benchmark environment')
    if manifests['plan']['provenance'].get('rule_catalog') != manifests['details']['provenance'].get('rule_catalog'):
        raise ValueError('Different preflight rule catalog')
    scope = first.get('scope')
    selected = {task['id'] for task in first['tasks']
                if scope is None or task['group'] == scope or (scope == 'host' and task['group'] != 'slop')}
    for key in ('task_filter', 'selected_ids'):
        if first.get(key) is not None:
            selected &= set(first[key])
    stages = [(task['id'], stage) for task in first['tasks'] if task['id'] in selected for stage in range(1, task['stages']+1)]
    results = []
    usage = {mode: Counter() for mode in MODES}
    selected_rules = Counter()
    for task, checkpoint in stages:
        row = {'task': task, 'checkpoint': checkpoint, 'arms': {}}
        folders = {mode: root/'tasks'/task/str(checkpoint) for mode, root in roots.items()}
        requirements = set()
        plans = {}
        for mode, folder in folders.items():
            receipt = completed_receipt(roots[mode], task, checkpoint)
            if receipt is None:
                continue
            material = read(folder/'input.json')
            requirements.add(material['requirement'])
            grade = receipt.grade
            score = {'status': grade['status'], 'green': is_green(grade)}
            counts = official_counts(grade)
            if counts:
                score.update(passed=counts[0], total=counts[1], skipped=grade.get('skipped', 0))
            review_path = roots[mode]/'blind'/f'{receipt.result["identity"]}.json'
            receipts = [folder/'writer.json', folder/'writer_detail.json', folder/'preflight.json', review_path, review_path.with_name(review_path.stem+'-second.json')]
            for path in receipts:
                if path.is_file():
                    for key, value in read(path).get('usage', {}).items():
                        if type(value) is int:
                            usage[mode][key] += value
            if mode != 'direct':
                plans[mode] = read(folder/'preflight.json')
                selection = read(folder/'preflight_selection.json')
                if selection['loaded'] != (mode=='details'):
                    raise ValueError('Wrong rule loading receipt')
                score['selected_rules'] = selection['chosen']
                if mode == 'details':
                    selected_rules.update(selection['chosen'])
            row['arms'][mode]=score
        if len(requirements) > 1:
            raise ValueError('Different public requirements for the same workflow comparison')
        if 'plan' in plans and 'details' in plans:
            plan, details = folders['plan'], folders['details']
            if read(plan/'input.json') == read(details/'input.json') and plans['plan'] != plans['details']:
                raise ValueError('Identical inputs must reuse exactly the same preflight receipt')
        results.append(row)
    matched = [row for row in results if len(row['arms']) == len(MODES)]
    return {'selected': len(stages), 'matched': len(matched),
            'green': {mode: sum(row['arms'][mode]['green'] for row in matched) for mode in MODES},
            'selected_rule_counts': dict(selected_rules), 'usage_effective': {mode: dict(values) for mode, values in usage.items()}, 'stages': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for mode in MODES:
        parser.add_argument('--'+mode, type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(summarize({mode: getattr(args, mode) for mode in MODES}), indent=2))


if __name__ == '__main__':
    main()
