"""Confirm the independently selected profile on the frozen V5 Dynamic Buffer cohort."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import random
import sys
import subprocess
from threading import BoundedSemaphore

import dynamic_v5 as previous
import dynamic_v5_report as report
from profile_ablation import rule_index

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'diagnostic_hard_holdout'))
import profile_ablation_run as pilot

run, d, slop = previous.run, previous.d, previous.slop
ARMS = ('vanilla', 'baseline', 'current')


def verify_selection(pilot_root, prior_root, design_root=None):
    """Use only the independent pilot to choose; never inspect Dynamic grades here."""
    guides = d.read(pilot_root / 'profiles.json')
    catalog = d.read(pilot_root / 'catalog.json')
    manifest = d.read(pilot_root / 'pilot/manifest.json')
    summary = d.read(pilot_root / 'pilot/summary.json')
    expected_arms = tuple(pilot.ARMS)
    if (set(guides) != {*expected_arms, 'vanilla'} or guides['vanilla'] != ''
            or tuple(manifest['arms']) != expected_arms
            or manifest['tasks'] != json.loads(json.dumps(pilot.fixtures.TASKS))
            or tuple(manifest['repeats']) != tuple(pilot.REPEATS)
            or manifest['guidance_sha'] != run.digest(guides)
            or manifest['catalog_sha'] != run.digest(catalog)):
        raise ValueError('Pilot registration does not match frozen guidance or cohort')
    if (manifest['model'], manifest['effort'], manifest['client']) != (d.model.MODEL, d.model.EFFORT, d.model.CLIENT):
        raise ValueError('Pilot and confirmation must use the same model')
    index = rule_index(guides['A'])
    indexed = {line.split()[0] for line in index.splitlines() if line.split()}
    if not set(catalog) <= indexed or any(rule_index(guides[arm]) != index for arm in expected_arms):
        raise ValueError('Incomplete rule index')
    for key, arm in (('baseline', 'A'), ('current', 'B')):
        if guides[arm] != d.read(prior_root / 'profiles' / f'{key}.json')['guidance']:
            raise ValueError('Pilot did not use frozen V2 and V5 controls')
    expected_banks = {f"{task['id']}/{repeat}/{number}": run.digest(pilot.fixtures.task_cases(task['id'], number, repeat))
                      for task in manifest['tasks'] for repeat in manifest['repeats'] for number in range(1, len(task['stages'])+1)}
    if manifest['banks'] != expected_banks:
        raise ValueError('Pilot case bank changed')
    rows = []
    for task in manifest['tasks']:
        for repeat in manifest['repeats']:
            for arm in expected_arms:
                row = d.read(pilot_root/'pilot/chains'/task['id']/str(repeat)/arm/'chain.json')
                if (row['domain'], row['repeat'], row['arm'], len(row['stages'])) != (task['id'], repeat, arm, len(task['stages'])):
                    raise ValueError('Incomplete or incorrect pilot chain')
                rows.append(row)
    if summary != pilot.summarize(rows, expected_arms):
        raise ValueError('Pilot summary does not match complete cohort')
    winner = summary['winner']
    hashes = {'pilot': run.digest(manifest), 'summary': run.digest(summary)}
    if design_root is not None:
        from profile_design import behavior_key, verify_design
        winner, design_hashes = verify_design(design_root, summary)
        best = summary['totals'][summary['winner']]
        if winner not in expected_arms or behavior_key(summary['totals'][winner]) != behavior_key(best):
            raise ValueError('Design tiebreaker selected a behavior-inferior profile')
        hashes.update(design_hashes)
    return guides, catalog, winner, hashes


def freeze_bank(output, prior_root, task, expected):
    source_hashes = run.freeze_banks(prior_root, [task])
    if source_hashes != expected:
        raise ValueError('Prior frozen public bank changed')
    for key in source_hashes:
        source = prior_root/'banks'/key/'result.json'
        d.record(output/'banks'/key/'result.json', d.read(source))
    if run.freeze_banks(output, [task]) != expected:
        raise ValueError('Copied public bank differs')
    return source_hashes


def author_for(guidance, catalog):
    def author(folder, name, prompt):
        if not guidance:
            return run.sample(folder, name, prompt)
        if name != 'author':
            lookup = folder/'author-lookup.json'
            requested = d.read(lookup)['requested'] if lookup.exists() else []
            details = {rule: catalog[rule] for rule in requested}
            if details:
                prompt += '\n<exact_requested_details>' + json.dumps(details, ensure_ascii=False) + '</exact_requested_details>'
            prompt += '\nReturn an empty requested_rules array.'
            return run.sample(folder, name, prompt)
        prompt = prompt.replace('requested_rules must be empty.', '')
        prompt += ('\nIf exact index rule details would resolve a concrete uncertainty, request at most three '
                   'rule IDs in requested_rules. Always return a candidate.')
        calls = 0

        def ask(directory, text, schema):
            nonlocal calls
            sample_name = name if calls == 0 else name + '-detail'
            calls += 1
            if calls == 1:
                return run.sample(directory, sample_name, text, schema, timeout=1200)
            timeout_path = directory/(sample_name+'-timeout.json')
            if timeout_path.exists():
                return d.read(timeout_path)
            try:
                return run.sample(directory, sample_name, text, schema, timeout=1200)
            except subprocess.TimeoutExpired:
                return d.record(timeout_path, {'invalid': 'detail lookup timeout', 'seconds': 1200, 'usage': None})

        receipt, _, details, lookup_count = pilot.author_receipt(folder, prompt, guidance, catalog, d.WRITER, ask=ask)
        d.record(folder/(name+'-lookup.json'), {'requested': list(details), 'lookups': lookup_count})
        return receipt
    return author


def compare(output, prior_root, winner):
    rows = report.rows_at(output, ARMS)
    old = report.rows_at(prior_root, ARMS)
    if set(rows) != report.expected_keys(ARMS) or set(old) != report.expected_keys(ARMS):
        raise ValueError('Comparison requires both complete Dynamic cohorts')
    ids = report.inventory(old)
    if set(ids) != set(report.CHECKPOINTS) or any(ids.get(stage) != seen for stage, seen in report.inventory(rows).items()):
        raise ValueError('Official case identities differ')
    def summarize(cohort):
        return {arm: {phase: report.group_scores(cohort, ids, arm, phase) for phase in report.PHASES}
                | {'diagnostic': report.diagnostic(cohort, ids, arm)} for arm in ARMS}
    acceptance = {label: d.read(root/'manifest.json').get('repair_acceptance', 'legacy')
                  for label, root in (('v5', prior_root), ('confirmation', output))}
    result = {'winner': winner, 'repair_acceptance': acceptance, 'v5': summarize(old), 'confirmation': summarize(rows),
              'model_cost': report.costs(output)}
    d.record(output/'comparison.json', result)
    lines = ['# Dynamic Buffer profile confirmation', '',
             f'Profile {winner} selected exclusively by independent evaluation. Both cohorts use amended V5 requirements.', '',
             f"Repair acceptance: V5 = {acceptance['v5']}; confirmation = {acceptance['confirmation']}.", '']
    if acceptance['v5'] != acceptance['confirmation']:
        lines += ['Repair acceptance changed between cohorts; differences measure both guidance and promotion policy.', '']
    lines += [
             '| Profile | Completed | Passed / expected | Macro | Green checkpoints |',
             '|---|---:|---:|---:|---:|']
    for cohort in ('v5', 'confirmation'):
        labels = {'vanilla': 'vanilla', 'baseline': 'frozen V2', 'current': 'frozen V5' if cohort == 'v5' else winner}
        for arm in ARMS:
            for phase in report.PHASES:
                lines.append(report.row_text(f'{cohort} {labels[arm]} {phase}', result[cohort][arm][phase]))
    markdown = '\n'.join(lines) + '\n'
    (output/'comparison.md').write_text(markdown, encoding='utf-8')
    print(markdown, flush=True)


def execute(args):
    if os.environ.get('TIMMY_SCB_CLARIFICATIONS') != 'v5':
        raise ValueError('V5 clarification required')
    guides, catalog, winner, selection = verify_selection(args.pilot_output, args.v5_output, args.design_output)
    old = d.read(args.v5_output/'manifest.json')
    corpus = slop.verify_source()
    images = slop.pin_images(True, families={'dynamic_buffer'})
    task, = [item for item in slop.load_tasks() if item['id'] == report.TASK]
    if (old['tasks'] != [task] or old['corpus'] != corpus or old['images'] != images
            or old['policy'] != 'A' or old['repair_limit'] != previous.REPAIR_LIMIT['A']
            or old['repeats'] != list(previous.REPEATS) or task['stages'] != previous.CHECKPOINTS
            or (old['model'], old['effort']) != (d.model.MODEL, d.model.EFFORT)
            or (d.model.MODEL, d.model.EFFORT, d.model.CLIENT) != ('gpt-6.2-sol', 'medium', 'codex')):
        raise ValueError('Prior V5 cohort provenance or settings differ')
    run.ROOT = args.output.resolve()
    run.BANK_HASHES = freeze_bank(run.ROOT, args.v5_output, task, old['bank_sha256'])
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    run.quota_value, run.quota_time = None, 0.0
    run.stopped.clear()
    profiles = {'vanilla': '', 'baseline': guides['A'], 'current': guides[winner]}
    deps = sorted({*Path(__file__).parent.glob('*.py'), *Path(__file__).parent.glob('slop_clarifications*.json'),
                   Path(pilot.__file__), Path(pilot.base.__file__), Path(d.model.__file__)})
    if args.design_output is not None:
        deps.append(Path(pilot.__file__).with_name('profile_design.py'))
    manifest = {'selection': selection, 'winner': winner, 'profiles': {'vanilla': None, 'baseline': 'A', 'current': winner},
                'guidance_sha256': run.digest(profiles), 'catalog_sha256': run.digest(catalog),
                'source_v5_manifest_sha256': run.digest(old), 'corpus': corpus, 'images': images,
                'tasks': [task], 'bank_sha256': run.BANK_HASHES, 'policy': 'A', 'repair_limit': previous.REPAIR_LIMIT['A'],
                'repeats': list(previous.REPEATS), 'model': d.model.MODEL, 'effort': d.model.EFFORT, 'client': d.model.CLIENT,
                'sources': {str(p.relative_to(run.REPO)): run.digest(p.read_text()) for p in deps},
                'jobs': args.jobs, 'container_jobs': args.container_jobs, 'quota_limit': args.max_weekly_used,
                'repair_acceptance': 'legacy' if args.legacy_repair else 'strict'}
    d.record(run.ROOT/'manifest.json', manifest)
    for arm, guidance in profiles.items():
        d.record(run.ROOT/'profiles'/f'{arm}.json', {'guidance': guidance})
    d.record(run.ROOT/'catalog.json', catalog)
    run.quota()
    work = [(arm, repeat) for arm in ARMS for repeat in previous.REPEATS]
    random.Random(42).shuffle(work)
    with ThreadPoolExecutor(max_workers=min(args.jobs,len(work))) as pool:
        futures = {pool.submit(previous.chain, task, arm, repeat, profiles[arm], 'A', author_for(profiles[arm], catalog), strict=not args.legacy_repair): (arm, repeat)
                   for arm, repeat in work}
        failures = []
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as error:
                failures.append(futures[future])
                print('ERROR', futures[future], type(error).__name__, str(error)[:350], flush=True)
    if failures:
        print('FAILED CHAINS', failures, flush=True)
        return 1
    compare(run.ROOT, args.v5_output, winner)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--pilot-output', type=Path, required=True)
    parser.add_argument('--v5-output', type=Path, required=True)
    parser.add_argument('--design-output', type=Path, help='Verified independent blind architecture tiebreaker output')
    parser.add_argument('--jobs', type=int, default=24)
    parser.add_argument('--container-jobs', type=int, default=4)
    parser.add_argument('--max-weekly-used', type=int, default=92)
    parser.add_argument('--legacy-repair', action='store_true', help='Use historical repair acceptance for comparative reproduction')
    args = parser.parse_args(argv)
    if min(args.jobs, args.container_jobs) < 1 or not 1 <= args.max_weekly_used <= 100:
        parser.error('Jobs must be positive and quota threshold must be 1..100')
    args.output = d.private_output(args.output)
    if any(args.output.is_relative_to(path.resolve()) for path in (args.pilot_output, args.v5_output, args.design_output) if path is not None):
        parser.error('Use a new private confirmation directory')
    with d.acquire_output_lock(args.output):
        return execute(args)


if __name__ == '__main__':
    raise SystemExit(main())
