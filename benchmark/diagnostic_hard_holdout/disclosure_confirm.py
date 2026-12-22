"""Confirm the selected disclosure mechanism on a fresh two-stage task."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import BoundedSemaphore

import disclosure_pilot as pilot
import native_confirmation as fixtures

run, d = pilot.run, pilot.d


def select(pilot_output):
    manifest = d.read(pilot_output/'manifest.json')
    guidance = d.read(pilot_output/'guidance.json')['guidance']
    catalog = d.read(pilot_output/'catalog.json')
    tasks = json.loads(json.dumps(pilot.fixtures.TASKS))
    if (manifest['arms'] != list(pilot.ARMS) or manifest['repeats'] != list(pilot.REPEATS)
            or manifest['tasks'] != tasks or manifest['sources'] != pilot.source_hashes()
            or manifest['runner_sha'] != run.digest(Path(pilot.__file__).read_text())
            or manifest['guidance_sha'] != run.digest(guidance) or manifest['catalog_sha'] != run.digest(catalog)):
        raise ValueError('Pilot registration differs from frozen inputs')
    if (manifest['model'], manifest['effort'], manifest['client']) != (d.model.MODEL, d.model.EFFORT, d.model.CLIENT):
        raise ValueError('Pilot and confirmation must use the same model')
    banks = {f"{task['id']}/{repeat}/{i}": run.digest(pilot.fixtures.task_cases(task['id'], i, repeat))
             for task in tasks for repeat in pilot.REPEATS for i in range(1, len(task['stages'])+1)}
    if banks != manifest['banks']:
        raise ValueError('Pilot case bank changed')
    rows = []
    for task in tasks:
        for repeat in pilot.REPEATS:
            for arm in pilot.ARMS:
                folder = pilot_output/'chains'/task['id']/str(repeat)/arm
                row = d.read(folder/'chain.json')
                stages = [d.read(folder/str(i)/'result.json') for i in range(1, len(task['stages'])+1)]
                if row != {'domain': task['id'], 'repeat': repeat, 'arm': arm, 'stages': stages}:
                    raise ValueError('Incomplete or incorrect pilot chain')
                rows.append(row)
    summary = pilot.summarize(rows)
    if summary != d.read(pilot_output/'summary.json'):
        raise ValueError('Pilot summary does not match the complete cohort')
    winner = summary['winner']
    arms = list(dict.fromkeys((winner, 'A', 'B')))
    if len(arms) < 3:
        arms.append(next(arm for arm in summary['ranked'] if arm not in arms))
    return winner, arms, guidance, catalog, {'pilot_manifest_sha': run.digest(manifest), 'pilot_summary_sha': run.digest(summary)}


def chain(output, task, arm, guidance, catalog, image):
    prior, requirements, rows = {}, [], []
    for number, item in enumerate(task['stages'], 1):
        requirements.append(item['requirement'])
        checks = fixtures.task_cases(task['id'], number, 1)
        prior, result = pilot.stage(output/'chains'/task['id']/arm/str(number), arm, requirements, prior, guidance, catalog, checks, image)
        rows.append(result)
    print('CONFIRM', arm, [(row['final_passed'], row['total']) for row in rows], flush=True)
    return {'domain': task['id'], 'repeat': 1, 'arm': arm, 'stages': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--pilot-output', type=Path, required=True)
    parser.add_argument('--max-weekly-used', type=int, default=88)
    args = parser.parse_args()
    output = d.private_output(args.output)
    if output.is_relative_to(args.pilot_output.resolve()) or args.pilot_output.resolve().is_relative_to(output):
        parser.error('Use a separate private confirmation directory')
    winner, arms, guidance, catalog, provenance = select(args.pilot_output)
    run.model_slots = BoundedSemaphore(len(arms))
    run.docker_slots = BoundedSemaphore(len(arms))
    run.quota_limit = args.max_weekly_used
    pilot.pilot.holdout.SHARED = d.private_output(output/'docker')
    image = pilot.pilot.holdout.integrity.image_id(pilot.pilot.holdout.IMAGE)
    if image != d.read(args.pilot_output/'manifest.json')['image']:
        raise ValueError('Use the same pinned image as the pilot')
    task, = fixtures.TASKS
    if task['id'] in {row['id'] for row in pilot.fixtures.TASKS}:
        raise ValueError('Confirmation task overlaps pilot')
    with d.acquire_output_lock(output):
        d.record(output/'manifest.json', {**provenance, 'selected': winner, 'arms': arms,
                'task': json.loads(json.dumps(task)), 'bank_sha': run.digest([fixtures.task_cases(task['id'], i, 1) for i in range(1, len(task['stages'])+1)]),
                'fixture_sha': run.digest(Path(fixtures.__file__).read_text()), 'runner_sha': run.digest(Path(__file__).read_text()),
                'sources': pilot.source_hashes(),
                'image': image, 'model': d.model.MODEL, 'effort': d.model.EFFORT, 'client': d.model.CLIENT})
        with ThreadPoolExecutor(max_workers=len(arms)) as pool:
            rows = list(pool.map(lambda arm: chain(output, task, arm, guidance, catalog, image), arms))
        result = d.record(output/'summary.json', {'selected': winner, **pilot.pilot.summarize(rows, arms)})
    print(json.dumps(result, indent=2), flush=True)


if __name__ == '__main__':
    main()
