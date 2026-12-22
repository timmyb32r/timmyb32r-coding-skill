"""Matched profile experiment with bounded lookup and public repair; hidden checks offline."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
from statistics import mean
from threading import BoundedSemaphore

import run as holdout
import codegen_pilot as base
import profile_tasks as fixtures
import profile_ablation as profile_source

run, d = base.run, base.d
ARMS = tuple('ABCDEFGH')
REPEATS = (1, 2)
SCHEMA = holdout.AUTHOR


def guidance_for(args):
    v2 = json.loads(args.v2_profile.read_text())["guidance"]
    v5 = (json.loads(args.v5_profile.read_text())["guidance"] if args.v5_profile
          else run.frozen_profile("workspace-snapshot"))
    profiles = profile_source.profiles(v2, v5)
    if set(profiles) != set(ARMS):
        raise ValueError('Expected exactly eight pilot profiles')
    return {**profiles, 'vanilla': ''}, profile_source.load_rules(run.REPO)


def rule_details(answer, guidance, catalog):
    allowed = set(re.findall(r'\b[A-Z][A-Z_]*\d+\b', guidance)) & catalog.keys()
    ids = list(dict.fromkeys(answer.get('requested_rules', [])))[:3]
    return {rule: catalog[rule] for rule in ids if rule in allowed}


def candidate(receipt):
    answer = receipt.get('answer') or {}
    return {'code': answer.get('code', ''), 'self_tests': answer.get('self_tests', ''),
            'requested_rules': answer.get('requested_rules', [])}


def prompt_for(requirements, prior, guidance):
    return ('Implement the Python task as a complete solution.py (`code`). Include runnable '\
            'self-tests (`self_tests`) if useful. No tools. Do not claim tests ran. '\
            'Preserve every previous requirement. If exact index rule details would resolve '\
            'a concrete uncertainty, request at most three rule IDs in requested_rules. '\
            'Always return a candidate.\n<guidance>' + guidance + '</guidance>\n' +
            json.dumps({'requirements': requirements, 'prior': prior}, ensure_ascii=False))


def grade(folder, name, checks, code, image):
    key = run.digest([checks, code, image])
    path = folder / f'{name}-{key}.json'
    if path.exists():
        result = d.read(path)
        holdout.integrity.validate_grade(result, len(checks))
        return result
    with run.docker_slots:
        result = holdout.grade(checks, code, image)
    return d.record(path, result)


def public_regressed(old, new):
    return any(a['pass'] and not b['pass'] for a, b in zip(old['checks'], new['checks'], strict=True))


def fail_evidence(checks, observed):
    return [{'check': check, 'error': row.get('error', '')}
            for check, row in zip(checks, observed['checks'], strict=True) if not row['pass']]


def author_receipt(folder, prompt, guidance, catalog, schema, *, ask=None):
    """One author call and optional exact lookup continuation for either benchmark."""
    ask = ask or base.ask
    receipt = ask(folder, prompt, schema)
    answer = receipt.get('answer') or {}
    tokens = base.tokens(receipt)
    details = rule_details(answer, guidance, catalog)
    lookup_count = 0
    if details:
        lookup = ask(folder, prompt + '\n<exact_requested_details>' +
                          json.dumps(details, ensure_ascii=False) + '</exact_requested_details>\n' +
                          json.dumps({'draft': answer}, ensure_ascii=False) +
                          '\nReturn complete candidate; no further detail requests.', schema)
        tokens += base.tokens(lookup)
        lookup_count = 1
        if not lookup.get('invalid'):
            receipt = lookup
    return receipt, tokens, details, lookup_count


def evaluate_stage(folder, requirements, prior, guidance, catalog, checks, image):
    prompt = prompt_for(requirements, prior, guidance)
    receipt, tokens, details, lookup_count = author_receipt(folder, prompt, guidance, catalog, SCHEMA)
    draft = candidate(receipt)
    d.record(folder / 'first-candidate.json', draft)
    observed = grade(folder, 'public', checks['public'], draft['code'], image)
    final, repairs = draft, 0
    accepted = False
    if observed['passed'] < observed['total']:
        evidence = fail_evidence(checks['public'], observed)
        repair = base.ask(folder, prompt + '\nRepair this candidate using concrete public check failures only. '\
                          'Preserve every passing check; return complete candidate. No more details.\n' +
                          json.dumps({'draft': draft, 'public_failures': evidence,
                                      'exact_requested_details': details}, ensure_ascii=False), SCHEMA)
        tokens += base.tokens(repair)
        repairs = 1
        proposal = candidate(repair)
        revised = grade(folder, 'public', checks['public'], proposal['code'], image)
        if revised['passed'] > observed['passed'] and not public_regressed(observed, revised):
            final = proposal
            accepted = True
    d.record(folder / 'final-candidate.json', final)
    # Never publish held-out details to authors, including later stages.
    first_grade = grade(folder, 'holdout-first', checks['holdout'], draft['code'], image)
    final_grade = (grade(folder, 'holdout-final', checks['holdout'], final['code'], image)
                   if final['code'] != draft['code'] else first_grade)
    return final, d.record(folder / 'result.json', {
        'first_passed': first_grade['passed'], 'final_passed': final_grade['passed'],
        'total': first_grade['total'], 'tokens': tokens, 'lookups': lookup_count,
        'repairs': repairs, 'repair_accepted': accepted, 'prior_sha': run.digest(prior),
        'candidate_sha': run.digest(final),
    })


def chain(output, task, repeat, arm, guide, catalog, image):
    folder = output / 'chains' / task['id'] / str(repeat) / arm
    prior, requirements, stages = {}, [], []
    for number, stage in enumerate(task['stages'], 1):
        requirements.append(stage['requirement'])
        checks = fixtures.task_cases(task['id'], number, repeat)
        prior, outcome = evaluate_stage(folder / str(number), requirements, prior,
                                        guide, catalog, checks, image)
        stages.append(outcome)
    result = d.record(folder / 'chain.json', {'domain': task['id'], 'repeat': repeat,
                                              'arm': arm, 'stages': stages})
    print('CHAIN', task['id'], repeat, arm, stages, flush=True)
    return result


def summarize(rows, arms):
    totals = {}
    for arm in arms:
        chains = [row for row in rows if row['arm'] == arm]
        stages = [stage for row in chains for stage in row['stages']]
        totals[arm] = {
            'first_fraction': mean(row['first_passed']/row['total'] for row in stages),
            'final_fraction': mean(row['final_passed']/row['total'] for row in stages),
            'first_passed': sum(row['first_passed'] for row in stages),
            'final_passed': sum(row['final_passed'] for row in stages),
            'total': sum(row['total'] for row in stages),
            'green_stages': sum(row['final_passed'] == row['total'] for row in stages),
            'green_chains': sum(all(s['final_passed'] == s['total'] for s in row['stages']) for row in chains),
            'completed_stages': len(stages), 'completed_chains': len(chains),
            'tokens': sum(row['tokens'] for row in stages),
            'lookups': sum(row['lookups'] for row in stages),
            'repairs': sum(row['repairs'] for row in stages),
            'repair_accepted': sum(row['repair_accepted'] for row in stages),
            'by_domain': {domain: mean(s['final_passed']/s['total'] for row in chains
                                       if row['domain'] == domain for s in row['stages'])
                          for domain in sorted({row['domain'] for row in chains})},
            'by_chain': {f"{row['domain']}/{row['repeat']}":
                         mean(stage['final_passed']/stage['total'] for stage in row['stages'])
                         for row in chains},
        }
    ranked = sorted(arms, key=lambda a: (-totals[a]['final_fraction'], -totals[a]['green_chains'],
                                         -totals[a]['first_fraction'], totals[a]['tokens'], a))
    return {'winner': ranked[0], 'ranked': ranked, 'totals': totals, 'chains': len(rows)}


def freeze(output, guides, catalog, image, tasks, repeats, arms):
    banks = {f"{task['id']}/{repeat}/{number}":
             run.digest(fixtures.task_cases(task['id'], number, repeat))
             for task in tasks for repeat in repeats for number in range(1, len(task['stages'])+1)}
    dependencies = (Path(__file__), Path(base.__file__), Path(run.__file__),
                    Path(holdout.__file__), Path(holdout.integrity.__file__), Path(d.__file__),
                    Path(d.model.__file__), Path(fixtures.__file__), Path(profile_source.__file__))
    d.record(output/'manifest.json', {
        'tasks': list(tasks), 'repeats': list(repeats), 'arms': list(arms), 'banks': banks,
        'guidance_sha': run.digest(guides), 'catalog_sha': run.digest(catalog), 'image': image,
        'model': d.model.MODEL, 'effort': d.model.EFFORT, 'client': d.model.CLIENT,
        'sources': {str(p.name): run.digest(p.read_text()) for p in dependencies},
        'schema': SCHEMA, 'repair_limit': 1, 'lookup_limit': 3,
        'ranking': ['final_fraction desc', 'green_chains desc', 'first_fraction desc',
                    'tokens asc', 'name asc'],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--v2-profile', type=Path, required=True)
    parser.add_argument('--v5-profile', type=Path)
    parser.add_argument('--jobs', type=int, default=24)
    parser.add_argument('--container-jobs', type=int, default=4)
    parser.add_argument('--max-weekly-used', type=int, default=92)
    parser.add_argument('--phase', choices=('pilot', 'confirm'), default='pilot')
    args = parser.parse_args()
    if min(args.jobs, args.container_jobs) < 1:
        parser.error('Job limits must be positive')
    output = d.private_output(args.output)
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    holdout.SHARED = d.private_output(output / 'docker')
    image = holdout.integrity.image_id(holdout.IMAGE)
    guides, catalog = guidance_for(args)
    repeats, arms, tasks = REPEATS, ARMS, fixtures.TASKS
    with d.acquire_output_lock(output):
        d.record(output/'profiles.json', guides)
        d.record(output/'catalog.json', catalog)
        if args.phase == 'confirm':
            summary = d.read(output / 'pilot' / 'summary.json')
            arms = tuple(dict.fromkeys((summary['winner'], 'A', 'B', 'vanilla')))
            if hasattr(fixtures, 'CONFIRM_TASKS'):
                tasks = fixtures.CONFIRM_TASKS
            repeats = (3,)
        phase = output / args.phase
        freeze(phase, guides, catalog, image, tasks, repeats, arms)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(chain, phase, task, repeat, arm, guides[arm], catalog, image)
                       for task in tasks for repeat in repeats for arm in arms]
            rows = [future.result() for future in as_completed(futures)]
        summary = d.record(phase/'summary.json', summarize(rows, arms))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == '__main__':
    main()
