"""Summarize matched official grades and their manually adjudicated mechanisms."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from statistics import mean


SHARDS = {
    'v3': ('v3-slop', 'v3-regression-slop', 'v3-slop-tail-0', 'v3-slop-tail-1'),
    'v2': ('current-slop',),
    'baseline': ('baseline-slop',),
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_manifests(root):
    provenance = None
    profiles = {}
    expected = None
    for name, shards in SHARDS.items():
        for shard in shards:
            manifest = json.loads((root / shard / 'manifest.json').read_text())
            source = manifest['provenance']
            declared = {(task['id'], checkpoint) for task in manifest['tasks'] if task['group'] == 'slop'
                        for checkpoint in range(1, task['stages'] + 1)}
            if expected is not None and declared != expected:
                raise ValueError(f'Incomparable expected checkpoints: {shard}')
            expected = declared
            current = {
                'model': manifest['model'], 'effort': manifest['effort'],
                'archive_sha256': source['slop_archive_sha256'],
                'image_ids': source['slop_image_ids'],
            }
            if provenance is not None and current != provenance:
                raise ValueError(f'Incomparable grader provenance: {shard}')
            provenance = current
            profile = manifest['skill_digest']
            if name in profiles and profiles[name] != profile:
                raise ValueError(f'Incomparable profile: {shard}')
            profiles[name] = profile
    return {'grader': provenance, 'profiles': profiles}, expected


def load_receipts(root, shards):
    receipts = {}
    for shard in shards:
        for path in (root / shard / 'tasks').glob('*/*/grade.json'):
            task, checkpoint = path.parent.parent.name, int(path.parent.name)
            if (task, checkpoint) in receipts:
                _, previous = receipts[task, checkpoint]
                if (digest(path) != digest(previous) or
                        digest(path.with_name('candidate.json')) != digest(previous.with_name('candidate.json'))):
                    raise ValueError(f'Conflicting shard receipt: {task}/{checkpoint}')
                continue
            grade = json.loads(path.read_text())
            if grade.get('status') != 'tested' or not grade.get('total'):
                continue
            receipts[task, checkpoint] = grade, path
    return receipts


def score(receipt):
    grade, path = receipt
    return {
        'passed': grade['passed'], 'total': grade['total'],
        'grade_sha256': digest(path),
        'candidate_sha256': digest(path.parent / 'candidate.json'),
    }


def failure_names(receipt):
    grade, _ = receipt
    return set(re.findall(r'^FAILED (.+?)(?: - |$)', grade['log'], re.MULTILINE))


def paired_summary(current, comparator):
    groups = defaultdict(list)
    for key in current.keys() & comparator.keys():
        left, right = current[key][0], comparator[key][0]
        if left['total'] == right['total']:
            groups[key[0]].append((left['passed'], right['passed'], left['total']))
    stages = [stage for group in groups.values() for stage in group]
    if not stages:
        return {'matched_tasks': 0, 'matched_stages': 0}
    task_deltas = {task: mean((a - b) / total for a, b, total in group)
                   for task, group in sorted(groups.items())}
    return {
        'matched_tasks': len(groups), 'matched_stages': len(stages),
        'v3_wins': sum(a > b for a, b, _ in stages),
        'ties': sum(a == b for a, b, _ in stages),
        'v3_losses': sum(a < b for a, b, _ in stages),
        'v3_passed': sum(a for a, _, _ in stages),
        'comparator_passed': sum(b for _, b, _ in stages),
        'total_checks': sum(total for _, _, total in stages),
        'mean_stage_delta': mean((a - b) / total for a, b, total in stages),
        'mean_task_delta': mean(task_deltas.values()),
        'task_deltas': task_deltas,
    }


def snapshot(root, causes):
    provenance, expected = verify_manifests(root)
    arms = {name: load_receipts(root, shards) for name, shards in SHARDS.items()}
    different_denominators = {'v2': [], 'baseline': []}
    losses = []
    for (task, checkpoint), current in sorted(arms['v3'].items()):
        comparators = {}
        for name in ('v2', 'baseline'):
            other = arms[name].get((task, checkpoint))
            if other is None:
                continue
            first, second = current[0], other[0]
            if first['total'] != second['total']:
                different_denominators[name].append({
                    'task': task, 'checkpoint': checkpoint,
                    'v3_total': first['total'], 'comparator_total': second['total'],
                    'v3_skipped': first.get('skipped', 0), 'comparator_skipped': second.get('skipped', 0),
                })
                continue
            if first['passed'] < second['passed']:
                extra = failure_names(current) - failure_names(other)
                comparators[name] = {
                    **score(other), 'extra_failure_count': len(extra),
                    'representative_failure_names': sorted(extra)[:8],
                }
        if comparators:
            losses.append({
                'task': task, 'checkpoint': checkpoint, 'v3': score(current),
                'higher_scoring_arms': comparators,
                'cause': causes.get(f'{task}/{checkpoint}', causes.get(task, {'status': 'unadjudicated', 'reason': 'Pending receipt inspection'})),
            })
    return {
        'schema_version': 1,
        'scope': 'Matched equal-denominator official tested stages from canonical and tail run directories; partial while jobs are active. Stage losses are correlated across checkpoints and are not estimates of causal skill effects.',
        'provenance': provenance,
        'expected_stage_count': len(expected),
        'missing_by_arm': {name: [list(key) for key in sorted(expected - receipts.keys())]
                           for name, receipts in arms.items()},
        'excluded_different_denominators': {name: len(stages) for name, stages in different_denominators.items()},
        'excluded_stages': different_denominators,
        'completed_by_arm': {name: len(receipts) for name, receipts in arms.items()},
        'matched_by_arm': {name: len(arms['v3'].keys() & receipts.keys()) for name, receipts in arms.items() if name != 'v3'},
        'paired_summary': {name: paired_summary(arms['v3'], arms[name]) for name in ('v2', 'baseline')},
        'losses': losses,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_root', type=Path)
    parser.add_argument('--output', type=Path, default=Path(__file__).with_name('losses.json'))
    arguments = parser.parse_args()
    causes = json.loads(Path(__file__).with_name('causes.json').read_text())
    result = snapshot(arguments.run_root, causes)
    arguments.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    print(result['completed_by_arm'], result['matched_by_arm'], len(result['losses']))


if __name__ == '__main__':
    main()
