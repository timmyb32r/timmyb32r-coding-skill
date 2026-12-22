"""One targeted model-witness repair of each eligible frozen A final candidate.

Run with TIMMY_SCB_CLARIFICATIONS=v3 and TIMMY_DIAGNOSTIC_SOURCES set,
--source <completed clarified A run> --output <new private directory>.
Selection uses public contract-mode observations only; no later-stage
propagation. Both official grades are assembled after the repair is frozen.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
from threading import BoundedSemaphore

import clarified_run as run

d = run.d
fi = run.fi
slop = run.slop
fr = run.fr
digest = run.digest
FAMILY = 'scb-dynamic-buffer'


def caught_contracts(observations, witnesses):
    """Retain only observed failures tied to an exact frozen contract witness."""
    contract = {w['id']: w for w in witnesses if w['id'].startswith('model-contract-')}
    result = []
    for observation in observations:
        if observation.get('status') != 'caught' or observation.get('id') not in contract:
            continue
        witness = contract[observation['id']]
        if any(observation.get(key) != witness[key] for key in ('requirement', 'code')):
            raise ValueError('Observed model witness differs from frozen bank')
        result.append(observation)
    if len({item['id'] for item in result}) != len(result):
        raise ValueError('Duplicate contract witness observation')
    return result


def eligible(source, tasks):
    """Freeze the complete 36-stage Dynamic Buffer enrollment before paid calls."""
    manifest = d.read(source/'manifest.json')
    if manifest['policy'] != 'A':
        raise ValueError('The source must use frozen policy A')
    task, = [task for task in tasks if task['id'] == FAMILY]
    cohort = []
    for arm in manifest['profiles']:
        for repeat in (1, 2, 3):
            for number in range(1, task['stages']+1):
                relative = Path(arm)/str(repeat)/FAMILY/str(number)
                folder = source/'runs'/relative
                if not (folder/'result.json').is_file():
                    raise ValueError(f'Source stage incomplete: {relative}')
                material = d.read(folder/'input.json')
                candidate = d.read(folder/'final.json')
                bank = d.read(source/'banks'/FAMILY/str(number)/'result.json')
                if (bank['public_sha256'] != digest(material['requirements']) or
                    material['model_digest'] != digest(bank['model_witnesses']) or
                    material['witness_digest'] != digest(bank['witnesses']) or
                    material['method_digest'] != digest(bank['method_witnesses'])):
                    raise ValueError('Source bank changed')
                public_path = folder/('final-public-model.json' if (folder/'final-public.json').exists()
                                      else 'public-model.json')
                observations = d.read(public_path) if public_path.exists() else []
                failures = caught_contracts(observations, bank['model_witnesses'])
                if failures and not fi.has_program(candidate['files'], candidate['invalid']):
                    raise ValueError('Caught model contract requires an executable source candidate')
                cohort.append({
                    'profile': arm, 'repeat': repeat, 'task_id': FAMILY, 'checkpoint': number,
                    'relative': relative.as_posix(), 'selected': bool(failures),
                    'candidate_sha256': digest(candidate), 'input_sha256': digest(material),
                    'bank_sha256': digest(bank), 'observation_sha256': digest(observations),
                })
    if len(cohort) != 36:
        raise ValueError('Incorrect Dynamic Buffer cohort')
    return task, cohort


def repair_prompt(profile, requirements, candidate, failures):
    material = {'requirements': requirements, 'draft_files': candidate['files'],
                'draft_invalid': candidate['invalid']}
    feedback = {'semantic_witnesses': run.compact_model_feedback(failures)}
    return fr.refinement_prompt(profile, material, feedback) + (
        '\nCorrect verified public contract violations only. Preserve every allowed interpretation; '
        'do not hardcode names, samples or expected results. Return a complete workspace.'
    )


def repair_candidate(folder, profile, requirements, candidate, failures, assets):
    final_path = folder/'final.json'
    if final_path.exists():
        return d.read(final_path)
    if (folder/'revision-timeout.json').exists() or (folder/'invalid-revision.json').exists():
        return d.record(final_path, candidate)
    try:
        receipt = run.sample(folder, 'revision', repair_prompt(profile, requirements, candidate, failures))
    except subprocess.TimeoutExpired:
        d.record(folder/'revision-timeout.json', {'seconds': 1200})
        return d.record(final_path, candidate)
    revised = fr.candidate_from_sample(receipt, assets)
    if revised['invalid']:
        d.record(folder/'invalid-revision.json', revised)
        revised = candidate
    return d.record(final_path, revised)


def evaluate(source, output, task, entry, profiles):
    relative = Path(entry['relative'])
    folder = output/'runs'/relative
    source_folder = source/'runs'/relative
    result_path = folder/'result.json'
    if result_path.exists():
        return d.read(result_path)
    candidate = d.read(source_folder/'final.json')
    material = d.read(source_folder/'input.json')
    bank = d.read(source/'banks'/FAMILY/str(entry['checkpoint'])/'result.json')
    path = source_folder/('final-public-model.json' if (source_folder/'final-public.json').exists()
                          else 'public-model.json')
    observations = d.read(path)
    if (digest(candidate) != entry['candidate_sha256'] or digest(material) != entry['input_sha256']
        or digest(bank) != entry['bank_sha256'] or digest(observations) != entry['observation_sha256']):
        raise ValueError('Source changed after enrollment')
    failures = caught_contracts(observations, bank['model_witnesses'])
    if not failures:
        raise ValueError('Missing selected public evidence')
    d.record(folder/'input.json', {'requirements': material['requirements'],
                                  'candidate': candidate, 'failures': failures,
                                  'source': entry})
    final = repair_candidate(folder, profiles[entry['profile']], material['requirements'],
                             candidate, failures, slop._assets(task['name']))
    witnesses = list(bank['witnesses'])
    review_path = source_folder/'functional-review-result.json'
    if review_path.exists():
        witnesses.extend(d.read(review_path)['witnesses'])
    pair = run.pair_for(task, entry['checkpoint'], material['requirements'], material['prior'],
                        final, witnesses, bank['method_witnesses'])
    public = run.public_diagnostics(folder, 'final-public', pair, 'B', bank['model_witnesses'])
    # Official data enters only after the new candidate is immutable.
    base = d.read(source_folder/'result.json')['final']
    d.record(folder/'baseline-grade.json', base)
    new = run.grade(folder, 'final-grade', task, entry['checkpoint'], final) if final != candidate else base
    d.record(folder/'final-grade.json', new)
    result = {key: entry[key] for key in ('profile', 'repeat', 'task_id', 'checkpoint')}
    result.update({'baseline': base, 'final': new, 'caught': [row['id'] for row in failures],
                   'final_signal': fi.has_signal(public),
                   'repaired': final != candidate,
                   'revision_timeout': (folder/'revision-timeout.json').exists()})
    return d.record(result_path, result)


def summarize(cohort, results):
    totals = {}
    for arm in sorted({entry['profile'] for entry in cohort}):
        rows = [row for row in results if row['profile'] == arm]
        matched = [row for row in rows
                   if type(row['baseline'].get('total')) is int
                   and row['baseline']['total'] == row['final'].get('total')]
        deltas = [row['final']['passed'] - row['baseline']['passed'] for row in matched]
        totals[arm] = {'selected': sum(e['selected'] for e in cohort if e['profile'] == arm),
                       'completed': len(rows), 'comparable': len(matched),
                       'net_gain': sum(deltas), 'improved': sum(x>0 for x in deltas),
                       'regressed': sum(x<0 for x in deltas), 'unchanged': sum(x==0 for x in deltas)}
    return {'profiles': totals, 'cohort': len(cohort),
            'limitations': 'Selected by public contract failures; isolated stage repair, not chain replay.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=24)
    parser.add_argument('--container-jobs', type=int, default=4)
    parser.add_argument('--max-weekly-used', type=int, default=88)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if args.jobs not in range(1,25) or args.container_jobs not in range(1,5):
        parser.error('Jobs must be 1..24 and container jobs 1..4')
    if not 1 <= args.max_weekly_used <= 100:
        parser.error('Quota threshold must be 1..100')
    if source == output or output.is_relative_to(run.REPO):
        parser.error('Choose separate private output outside the checkout')
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    if output.stat().st_uid != os.getuid() or output.stat().st_mode & 0o077:
        parser.error('Keep output directory private and owned (mode 0700)')
    with d.acquire_output_lock(output):
        return execute_locked(args,source,output)


def execute_locked(args,source,output):
    if os.environ.get('TIMMY_SCB_CLARIFICATIONS') != 'v3':
        raise ValueError('Clarification variant v3 required')
    source_manifest = d.read(source/'manifest.json')
    corpus = slop.verify_source()
    images = slop.pin_images(True,families={'default','dynamic_buffer'})
    if corpus != source_manifest['corpus'] or images != source_manifest['images']:
        raise ValueError('Source benchmark or image changed')
    tasks = slop.load_tasks()
    task, cohort = eligible(source,tasks)
    profiles = {arm:d.read(source/'profiles'/f'{arm}.json')['guidance']
                for arm in source_manifest['profiles']}
    if digest(profiles) != source_manifest['guidance_sha256']:
        raise ValueError('Source guidance changed')
    d.record(output/'manifest.json', {
        'source_manifest_sha256': digest(source_manifest), 'cohort': cohort,
        'model': d.model.MODEL, 'effort': d.model.EFFORT,
        'runner_sha256': d.model.digest(Path(__file__).read_text()),
        'shared_runner_sha256': d.model.digest(Path(run.__file__).read_text()),
        'policy': 'one-public-contract-revision',
        'quota_limit': args.max_weekly_used, 'jobs': args.jobs, 'container_jobs':args.container_jobs,
    })
    if (d.model.MODEL,d.model.EFFORT,d.model.CLIENT) != ('gpt-6.2-sol','medium','codex'):
        raise ValueError('Unexpected model configuration')
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    results = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(evaluate,source,output,task,entry,profiles)
                   for entry in cohort if entry['selected']]
        for future in futures:
            result = future.result()
            results.append(result)
            print('DONE',result['profile'],result['repeat'],result['checkpoint'],
                  result['baseline'].get('passed'),result['final'].get('passed'),flush=True)
    summary = summarize(cohort,results)
    d.record(output/'summary.json',summary)
    print(summary,flush=True)


if __name__ == '__main__':
    main()
