"""Blind design tiebreaker for the already completed profile-ablation pilot."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import random
from pathlib import Path
from statistics import mean
from threading import BoundedSemaphore

import profile_ablation_run as pilot
import design_compare

run, d = pilot.run, pilot.d
CRITERIA = design_compare.CRITERIA
PRESENTATIONS = (1, 2)


def assignment(domain, repeat, presentation, arms):
    ordered = list(arms)
    random.Random(f'profile-design-v1:{domain}:{repeat}:{presentation}').shuffle(ordered)
    return {f'item_{i:02}': arm for i, arm in enumerate(ordered, 1)}


def prompt(records, mapping):
    # The common diagnostic prompt masks profile identifiers in code and omits grades.
    return design_compare.prompt(records, mapping).replace(
        'three anonymous implementations', f'{len(mapping)} anonymous implementations', 1)


def materials(root, task, repeat, arms):
    records, input_digests = {}, {}
    requirements = '\n\n'.join(stage['requirement'] for stage in task['stages'])
    for arm in arms:
        folder = root / 'pilot' / 'chains' / task['id'] / str(repeat) / arm
        prior = d.read(folder/'1'/'final-candidate.json')
        final = d.read(folder/'2'/'final-candidate.json')
        stage1 = d.read(folder/'1'/'result.json')
        stage2 = d.read(folder/'2'/'result.json')
        if (stage1['candidate_sha'] != run.digest(prior) or stage2['prior_sha'] != run.digest(prior)
                or stage2['candidate_sha'] != run.digest(final)):
            raise ValueError(f'Candidate ancestry differs for {task["id"]}/{repeat}/{arm}')
        records[arm] = {'requirement': requirements, 'previous': {'solution.py': prior['code']},
                        'files': {'solution.py': final['code']}}
        input_digests[arm] = {'stage1': run.digest(prior), 'stage2': run.digest(final)}
    return records, input_digests


def prepare(root, pilot_summary):
    pilot_manifest = d.read(root/'pilot'/'manifest.json')
    if pilot_summary != d.read(root/'pilot'/'summary.json'):
        raise ValueError('Pilot summary changed')
    arms = tuple(pilot_manifest['arms'])
    tasks = pilot_manifest['tasks']
    repeats = pilot_manifest['repeats']
    chain_rows = [d.read(root/'pilot'/'chains'/task['id']/str(repeat)/arm/'chain.json')
                  for task in tasks for repeat in repeats for arm in arms]
    if pilot.summarize(chain_rows, arms) != pilot_summary:
        raise ValueError('Pilot summary differs from completed chains')
    dependencies = (Path(__file__), Path(design_compare.__file__), Path(pilot.__file__),
                    Path(d.__file__), Path(d.model.__file__), Path(pilot.base.__file__), Path(run.__file__))
    manifest = {'pilot_sha': run.digest(pilot_summary), 'pilot_manifest_sha': run.digest(pilot_manifest),
                'criteria': list(CRITERIA), 'presentations': list(PRESENTATIONS),
                'selection_rule': 'Behavior tie; if both presentations select the same top arm by equal-weight '
                    'design means, tokens, name, choose it; otherwise retain registered pilot winner.',
                'model': d.model.MODEL, 'effort': d.model.EFFORT, 'client': d.model.CLIENT,
                'sources': {p.name: run.digest(p.read_text()) for p in dependencies}, 'groups': {}}
    calls = []
    for task in tasks:
        for repeat in repeats:
            records, input_digests = materials(root, task, repeat, arms)
            domain = task['id']
            for presentation in PRESENTATIONS:
                mapping = assignment(domain, repeat, presentation, arms)
                message = prompt(records, mapping)
                schema = d.model.shape(**{alias: design_compare.DESIGN for alias in mapping})
                group = f'{domain}/{repeat}/{presentation}'
                manifest['groups'][group] = {'assignment': mapping, 'candidate_sha': input_digests,
                                             'prompt_sha': d.model.digest(message), 'schema': schema}
                calls.append((group, message, schema, mapping))
    return manifest, calls


def decoded(receipt, mapping):
    answer = receipt.get('answer')
    if receipt.get('invalid') or not isinstance(answer, dict) or set(answer) != set(mapping):
        raise ValueError('Invalid blind design assessment')
    for row in answer.values():
        if (not isinstance(row, dict) or set(row) != {*CRITERIA, 'evidence'} or
                not all(type(row[c]) is int and 0 <= row[c] <= 4 for c in CRITERIA) or
                not isinstance(row['evidence'], str) or not row['evidence'].strip()):
            raise ValueError('Invalid score or missing code-specific evidence')
    return {mapping[alias]: row for alias, row in answer.items()}


def read_row(root, call):
    group, message, _, mapping = call
    receipt = d.read(root/'design'/'groups'/group/f'{d.model.digest(message)}.json')
    if receipt['prompt_sha256'] != d.model.digest(message):
        raise ValueError('Judge receipt does not match frozen prompt')
    return {'group': group, 'scores': decoded(receipt, mapping),
            'receipt_sha': run.digest(receipt), 'tokens': pilot.base.tokens(receipt)}


def behavior_key(row):
    return row['final_fraction'], row['green_chains'], row['first_fraction']


def select(pilot_summary, rows, manifest):
    controls = pilot_summary['totals']
    original = pilot_summary['winner']
    eligible = [arm for arm, row in controls.items() if behavior_key(row) == behavior_key(controls[original])]
    means, top = {}, {}
    for presentation in PRESENTATIONS:
        selected = [row for row in rows if row['group'].endswith(f'/{presentation}')]
        if not selected:
            raise ValueError('Missing design presentation')
        means[str(presentation)] = {
            arm: {c: mean(row['scores'][arm][c] for row in selected) for c in CRITERIA}
            for arm in controls}
        top[str(presentation)] = min(eligible, key=lambda arm: (
            -mean(means[str(presentation)][arm].values()), controls[arm]['tokens'], arm))
    winner = top['1'] if top['1'] == top['2'] else original
    averages = {arm: {c: mean(row['scores'][arm][c] for row in rows) for c in CRITERIA}
                for arm in controls}
    return {'winner': winner, 'pilot_winner': original, 'eligible': sorted(eligible),
            'pilot_sha': manifest['pilot_sha'], 'design_manifest_sha': run.digest(manifest),
            'presentation_winners': top, 'agreed': top['1'] == top['2'],
            'mean': averages, 'by_presentation': means,
            'rows': sorted(rows, key=lambda row: row['group']),
            'groups': len(rows), 'tokens': sum(row['tokens'] for row in rows)}


def verify_design(root, pilot_summary):
    manifest, calls = prepare(root, pilot_summary)
    if manifest != d.read(root/'design'/'manifest.json'):
        raise ValueError('Frozen design manifest differs')
    selection = select(pilot_summary, [read_row(root, call) for call in calls], manifest)
    if selection != d.read(root/'selection.json'):
        raise ValueError('Design selection differs from judge receipts')
    return selection['winner'], {'design_manifest_sha': run.digest(manifest),
                                 'design_selection_sha': run.digest(selection)}


def assess(root, call):
    group, message, schema, _ = call
    pilot.base.ask(root/'design'/'groups'/group, message, schema)
    row = read_row(root, call)
    print('DESIGN', group, flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=16)
    parser.add_argument('--max-weekly-used', type=int, default=92)
    args = parser.parse_args()
    root = d.private_output(args.output)
    run.model_slots = BoundedSemaphore(args.jobs)
    run.quota_limit = args.max_weekly_used
    with d.acquire_output_lock(root):
        summary = d.read(root/'pilot'/'summary.json')
        manifest, calls = prepare(root, summary)
        d.record(root/'design'/'manifest.json', manifest)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(assess, root, call) for call in calls]
            rows = [future.result() for future in as_completed(futures)]
        result = d.record(root/'selection.json', select(summary, rows, manifest))
    print('WINNER', result['winner'], result['presentation_winners'], result['mean'], flush=True)


if __name__ == '__main__':
    main()
