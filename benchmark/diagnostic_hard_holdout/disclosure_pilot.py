"""Compare eight ways to deliver the same rule index on independent tasks."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import random
import re
from threading import BoundedSemaphore

import profile_ablation_run as pilot
import native_tasks as fixtures
import runtime_provenance as provenance

run, d = pilot.run, pilot.d
ARMS = tuple('ABCDEFGH')
REPEATS = (1, 2)
CALL_LIMIT = 4
RULE_LIMIT = 3
RULES_SCHEMA = d.model.shape(requested_rules={'type': 'array', 'items': {'type': 'string'}}, plan='string')
PLAN_SCHEMA = d.model.shape(plan='string')
ROUTES = (
    (r'\b(infer|hypothes[ie]s|examples|observations|grammar)\b', ('I02', 'D21', 'D79')),
    (r'\b(atomic|rollback|transaction|merge|state|retry|replay)\b', ('D09', 'D23', 'D66')),
    (r'\b(generate|compiler|serialize|format|encoding)\b', ('D53', 'D80', 'D11')),
    (r'\b(api|compatible|preserve|version|contract)\b', ('D31', 'D43', 'D03')),
)


def source_hashes():
    return provenance.source_hashes(pilot.base, pilot.holdout, fixtures, pilot, pilot.profile_source)


def register(output, manifest):
    return provenance.register(d, output, manifest)


def encoded(data):
    return json.dumps(data, ensure_ascii=False)


def deterministic_ids(requirements):
    text = '\n'.join(requirements).lower()
    ids = [rule_id for pattern, rules in ROUTES if re.search(pattern, text) for rule_id in rules]
    return list(dict.fromkeys(ids or ['D03', 'D21', 'D43']))[:RULE_LIMIT]


def author_prompt(requirements, prior, guidance):
    return ('Implement the task as a complete solution.py (`code`), with runnable self_tests if useful. '
            'No tools. Do not claim tests ran. Preserve previous requirements. '
            'Return a complete candidate.\n<guidance>' + guidance + '</guidance>\n' +
            encoded({'requirements': requirements, 'prior': prior}))


def stage(folder, arm, requirements, prior, guidance, catalog, checks, image, *, ask=None, grade=None):
    ask = ask or pilot.base.ask
    grade = grade or pilot.grade
    calls, tokens, loaded = 0, 0, []
    public = checks['public']
    prompt = author_prompt(requirements, prior, guidance)

    def sample(message, schema=pilot.SCHEMA):
        nonlocal calls, tokens
        if calls >= CALL_LIMIT:
            raise ValueError('Disclosure call budget exhausted')
        calls += 1
        receipt = ask(folder, message, schema)
        tokens += pilot.base.tokens(receipt)
        return receipt

    def details(ids):
        selected = pilot.rule_details({'requested_rules': ids}, guidance, catalog)
        loaded.extend(selected)
        return selected

    def route(role, material, *, with_rules=True):
        request = ('Select at most three exact rule IDs from the index that address specific risks, and explain '
                   'what action or check each requires.' if with_rules else
                   'Identify concrete risks, useful implementation steps, and checks.')
        receipt = sample(role + '\n' + request + '\n<index>' + guidance + '</index>\n' + encoded(material),
                         RULES_SCHEMA if with_rules else PLAN_SCHEMA)
        answer = receipt.get('answer') or {}
        return encoded({'plan': answer.get('plan', ''),
                        'details': details(answer.get('requested_rules', [])) if with_rules else {}})

    context = ''
    if arm == 'C':
        context = route('Prepare your implementation plan before writing code.', {'requirements': requirements, 'prior': prior})
    elif arm == 'D':
        context = encoded({'details': details(deterministic_ids(requirements))})
    elif arm == 'G':
        context = route('You are an independent public-contract expert, not the implementation author. Recommend relevant constraints.',
                        {'requirements': requirements})
    elif arm == 'H':
        context = route('Prepare your implementation plan before writing code.', {'requirements': requirements, 'prior': prior}, with_rules=False)
    request = '\nOptional: if exact index details would resolve uncertainty, request at most three IDs in requested_rules.' if arm == 'B' else '\nReturn requested_rules empty.'
    receipt = sample(prompt + '\n<planning>' + context + '</planning>' + request)
    draft = pilot.candidate(receipt)
    if arm == 'B':
        selected = details(draft['requested_rules'])
        if selected:
            followup = sample(prompt + '\n' + encoded({'draft': draft, 'details': selected}) + '\nReturn complete candidate; no further requests.')
            if not followup.get('invalid'):
                draft = pilot.candidate(followup)
    elif arm == 'E':
        risk_context = route('Identify concrete risks of the draft before final implementation.', {'requirements': requirements, 'draft': draft})
        followup = sample(prompt + '\n' + encoded({'draft': draft, 'risk_analysis': risk_context}) + '\nReturn the final complete candidate.')
        if not followup.get('invalid'):
            draft = pilot.candidate(followup)
    d.record(folder/'first-candidate.json', draft)
    observed = grade(folder, 'public', public, draft['code'], image)
    final = draft
    repaired = False
    attempted = 0
    evidence = pilot.fail_evidence(public, observed)
    if arm == 'F':
        context = route('You are an independent reviewer. Select rules needed to assess the draft.',
                        {'requirements': requirements, 'draft': draft, 'public_failures': evidence})
    if evidence or arm == 'F':
        selected = {rule: catalog[rule] for rule in dict.fromkeys(loaded)}
        proposal = pilot.candidate(sample(prompt + '\n' + encoded({'draft': draft, 'public_failures': evidence,
                    'review_context': context, 'details': selected}) +
                    '\nIndependently review public guarantees. Fix demonstrated failures with minimal changes. '
                    'Preserve every passing check. If no verified failure is reported, preserve the draft.'))
        attempted = 1
        revised = grade(folder, 'public-repair', public, proposal['code'], image)
        if revised['passed'] > observed['passed'] and not pilot.public_regressed(observed, revised):
            final, repaired = proposal, True
    d.record(folder/'final-candidate.json', final)
    first_score = grade(folder, 'holdout-first', checks['holdout'], draft['code'], image)
    final_score = first_score if draft['code'] == final['code'] else grade(folder, 'holdout-final', checks['holdout'], final['code'], image)
    result = {'first_passed': first_score['passed'], 'final_passed': final_score['passed'], 'total': first_score['total'],
              'calls': calls, 'tokens': tokens, 'lookups': len(set(loaded)), 'loaded_ids': list(dict.fromkeys(loaded)),
              'repairs': attempted, 'repair_accepted': repaired, 'prior_sha': run.digest(prior), 'candidate_sha': run.digest(final)}
    return final, d.record(folder/'result.json', result)


def chain(output, task, repeat, arm, guidance, catalog, image):
    folder = output/'chains'/task['id']/str(repeat)/arm
    prior, requirements, stages = {}, [], []
    for number, item in enumerate(task['stages'], 1):
        requirements.append(item['requirement'])
        checks = fixtures.task_cases(task['id'], number, repeat)
        prior, row = stage(folder/str(number), arm, requirements, prior, guidance, catalog, checks, image)
        stages.append(row)
    print('CHAIN', task['id'], repeat, arm, [(r['final_passed'], r['total'], r['calls'], r['lookups']) for r in stages], flush=True)
    return d.record(folder/'chain.json', {'domain': task['id'], 'repeat': repeat, 'arm': arm, 'stages': stages})


def summarize(rows):
    result = pilot.summarize(rows, ARMS)
    for arm, totals in result['totals'].items():
        stages = [stage for row in rows if row['arm'] == arm for stage in row['stages']]
        totals['calls'] = sum(stage['calls'] for stage in stages)
        totals['stages_with_details'] = sum(bool(stage['loaded_ids']) for stage in stages)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--profile', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=24)
    parser.add_argument('--container-jobs', type=int, default=4)
    parser.add_argument('--max-weekly-used', type=int, default=88)
    args = parser.parse_args()
    if min(args.jobs, args.container_jobs) < 1:
        parser.error('Jobs must be positive')
    output = d.private_output(args.output)
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    pilot.holdout.SHARED = d.private_output(output/'docker')
    image = pilot.holdout.integrity.image_id(pilot.holdout.IMAGE)
    guidance = pilot.profile_source.rule_index(d.read(args.profile)['guidance'])
    catalog = pilot.profile_source.load_rules(run.REPO)
    if set(catalog) - set(re.findall(r'\b[A-Z][A-Z_]*\d+\b', guidance)):
        raise ValueError('Index omits canonical rules')
    tasks = fixtures.TASKS
    jobs = [(task, repeat, arm) for task in tasks for repeat in REPEATS for arm in ARMS]
    random.Random(1271).shuffle(jobs)
    with d.acquire_output_lock(output):
        d.record(output/'guidance.json', {'guidance': guidance})
        d.record(output/'catalog.json', catalog)
        register(output, {
            'tasks': list(tasks), 'arms': list(ARMS), 'repeats': list(REPEATS),
            'model': d.model.MODEL, 'effort': d.model.EFFORT, 'client': d.model.CLIENT, 'image': image,
            'max_calls_per_stage': CALL_LIMIT, 'max_rules_per_route': RULE_LIMIT,
            'guidance_sha': run.digest(guidance), 'catalog_sha': run.digest(catalog),
            'sources': source_hashes(),
            'runner_sha': run.digest(Path(__file__).read_text()),
            'banks': {f"{task['id']}/{repeat}/{i}": run.digest(fixtures.task_cases(task['id'], i, repeat))
                      for task in tasks for repeat in REPEATS for i in range(1, len(task['stages'])+1)}})
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(chain, output, task, repeat, arm, guidance, catalog, image) for task, repeat, arm in jobs]
            rows = [future.result() for future in as_completed(futures)]
        result = d.record(output/'summary.json', summarize(rows))
    print(encoded(result), flush=True)


if __name__ == '__main__':
    main()
