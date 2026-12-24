"""Run only the 36 Dynamic Buffer stage cases with matched V5 public contracts.

Set TIMMY_SCB_CLARIFICATIONS=v5 and TIMMY_DIAGNOSTIC_SOURCES to the pinned
cache. Prepare banks and pilot-v5/summary.json under PRIVATE_DIRECTORY first.
Resume by calling exactly the same command with the same source, V2 profile,
bank and pilot. Unconfirmed model receipts prevent automatic resampling.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import random
import subprocess
from threading import BoundedSemaphore

import clarified_bank as bank
import clarified_run as run
from gate_history import compare_history


d, slop, fi, fr = run.d, run.slop, run.fi, run.fr
PROFILES = ('vanilla', 'baseline', 'current')
CHECKPOINTS = 4
REPEATS = (1, 2, 3)
REPAIR_LIMIT = {'A': 1, 'B': 2}


def policy_from_pilot(pilot, stress=None):
    if (pilot['winner'] not in REPAIR_LIMIT or pilot['completed_chains'] != pilot['planned_chains']
            or pilot['planned_chains'] != 12 or not {'V2', 'A', 'B'} <= pilot['totals'].keys()):
        raise ValueError('Incomplete independent V5 pilot')
    if pilot['totals']['A']['passed'] != pilot['totals']['B']['passed']:
        return pilot['winner']
    if (stress is None or stress['winner'] not in REPAIR_LIMIT
            or stress['completed_chains'] != stress['planned_chains']
            or stress['planned_chains'] != 12 or not {'V2', 'A', 'B'} <= stress['totals'].keys()):
        raise ValueError('Incomplete independent V5 stress repair pilot')
    return stress['winner']


def candidate(folder, name, prompt, task, author=None):
    """Freeze a returned answer, including a known timeout, before diagnostics."""
    path = folder / (name + '-candidate.json')
    timeout_path = folder / (name + '-timeout.json')
    if path.exists():
        return d.read(path)
    if not timeout_path.exists():
        try:
            receipt = run.sample(folder, name, prompt) if author is None else author(folder, name, prompt)
        except subprocess.TimeoutExpired:
            d.record(timeout_path, {'seconds': 1200})
        else:
            return d.record(path, fr.candidate_from_sample(receipt, slop._assets(task['name'])))
    return d.record(path, {'files': {}, 'invalid': name + ' timeout', 'seconds': 1200, 'usage': None})


def verified_witnesses(previous, introduced, requirements, number):
    cumulative, dropped = bank.carry_witnesses({'witnesses': previous}, {'witnesses': introduced},
                                               requirements, number)
    return cumulative['witnesses'], dropped


def history_catalog(witnesses, methods, model_witnesses):
    """Independent checks with the exact identity used in public feedback."""
    result = {}
    for field, rows in (('witnesses', witnesses), ('method_witnesses', methods),
                        ('model_witnesses', model_witnesses)):
        for witness in rows:
            identifier = witness['id']
            if (identifier == 'candidate-self-tests' or identifier.startswith('model-hypothesis-')
                    or field == 'model_witnesses' and not identifier.startswith('model-contract-')):
                continue
            kind = 'method_checks' if field == 'method_witnesses' else 'semantic_witnesses'
            identity = f'{kind}:{identifier}'
            if identity in result:
                raise ValueError(f'Duplicate independent check: {identity}')
            executable = {key: witness[key] for key in ('code', 'method_data', 'required_labels', 'reference_checks')
                          if key in witness}
            result[identity] = {'id': identity, 'fingerprint': run.digest(executable),
                                'field': field, 'witness': witness}
    return result


def history_changes(protected, previous, current, requirements, number):
    """Missing bank entries remain protected unless explicitly superseded."""
    decisions = []
    known = {row['id']: row['fingerprint'] for row in protected}
    for identity, fingerprint in known.items():
        if identity in current:
            if current[identity]['fingerprint'] != fingerprint:
                raise ValueError(f'Independent check changed without replacement: {identity}')
            continue
        old = previous[identity]
        _, dropped = bank.carry_witnesses({old['field']: [old['witness']]}, {}, requirements, number)
        if dropped:
            decisions.append({'id': identity, 'fingerprint': fingerprint, 'action': 'retire',
                              'stage': number, 'reason': dropped[0]['reason']})
    for identity, row in current.items():
        if identity not in known:
            decisions.append({'id': identity, 'fingerprint': row['fingerprint'], 'action': 'add',
                              'stage': number, 'reason': row['witness']['requirement']})
    return decisions


def _observations(checks, feedback):
    observations = []
    active = {row['id']: row['fingerprint'] for row in checks}
    if len(active) != len(checks):
        raise ValueError('Duplicate active independent check')
    for kind in ('semantic_witnesses', 'method_checks'):
        for row in feedback.get(kind, []):
            identity = f"{kind}:{row['id']}"
            if identity in active and row.get('status') is not None:
                observations.append({'id': identity, 'fingerprint': active[identity], 'status': row['status']})
    # Validate the executable identity even for a bank entry whose result is
    # missing. Its status is still unknown; the original feedback is preserved.
    seen = {row['id'] for row in observations}
    observations.extend({'id': identity, 'fingerprint': fingerprint, 'status': 'inconclusive'}
                        for identity, fingerprint in active.items() if identity not in seen)
    return observations


def _transition(protected, changes, checks, feedback):
    return compare_history(protected, changes, _observations(checks, feedback))


def _remaining_additions(changes, protected):
    known = {row['id'] for row in protected}
    return [dict(row, action='add') for row in changes
            if row['action'] in ('add', 'replace') and row['id'] not in known]


def _repair_transitions(protected, changes, checks, before, after):
    draft = _transition(protected, changes, checks, before)
    accrued = draft['next_protected']
    proposal = _transition(accrued, _remaining_additions(changes, accrued), checks, after)
    return {'before': draft, 'after': proposal}


def _history_decision(strict_decision, transitions):
    after = transitions['after']
    decision = dict(strict_decision)
    if after['lost']:
        decision.update(accepted=False, reason='confirmed history loss')
    elif after['unverified'] and not decision['regressions']:
        decision.update(accepted=False, reason='history obligations unverified')
    return decision


def replay_repair(protected, changes, checks, before, after, *, retry_before=None,
                  retry_after=None, invalid=None, strict=True):
    """Compare historical and proposed acceptance on saved public feedback.

    ``protected``, ``changes`` and ``checks`` carry Q3 IDs/fingerprints. Checks
    describe the active bank, using the namespaced public-status IDs. Supply
    both repeated public snapshots when ``retry_needed`` is true. This pure
    function never runs diagnostics or changes the historical decision.
    """
    if (retry_before is None) != (retry_after is None):
        raise ValueError('Both repeated snapshots are required')
    initial = _repair_transitions(protected, changes, checks, before, after)
    strict_decision = run.repair_decision(before, after)
    if invalid:
        strict_decision.update(accepted=False, reason=invalid)
    if strict:
        old = dict(strict_decision)
    else:
        regressions = run.public_regressions(before, after)
        reason = invalid or ('confirmed regression' if regressions else '')
        old = {'accepted': not bool(reason), 'reason': reason, 'regressions': regressions}
    old_retry = strict and not invalid and bool(old['unverified']) and not old['regressions']
    uncertain = (strict_decision['unverified'] or initial['before']['unverified']
                 or initial['after']['unverified'])
    new_retry = (not invalid and not strict_decision['regressions'] and not initial['after']['lost']
                 and bool(uncertain))
    proposed = dict(strict_decision) if invalid else _history_decision(strict_decision, initial)
    repeated = None
    if retry_before is not None:
        if not (old_retry or new_retry):
            raise ValueError('Unrequested repeated snapshots')
        repeated_decision, _ = run.recheck_uncertain_repair(
            before, strict_decision, lambda: (retry_before, retry_after))
        if old_retry:
            old = repeated_decision
        accrued = initial['before']['next_protected']
        repeated = _repair_transitions(accrued, _remaining_additions(changes, accrued), checks,
                                       retry_before, retry_after)
        if new_retry:
            proposed = _history_decision(repeated_decision, repeated)
    retry_needed = bool(old_retry or new_retry)
    # A decision requiring a paired repeat cannot yet establish acceptance.
    if new_retry and repeated is None:
        proposed.update(accepted=False, reason='history recheck required')
    return {'old': old, 'proposed': proposed, 'initial': initial, 'retry': repeated,
            'retry_needed': retry_needed,
            'difference_reason': proposed['reason'] if old['accepted'] and not proposed['accepted'] else
                                 old['reason'] if proposed['accepted'] and not old['accepted'] else ''}


def chain(task, arm, repeat, profile, policy, author=None, strict=True, *, observe_history=False):
    prior = {}
    prior_public = {}
    reviewer_witnesses = []
    requirements = []
    protected, previous_catalog, origin = [], {}, None
    for number in range(1, task['stages']+1):
        requirements.append(slop.stage(task, number)['requirement'])
        folder = run.ROOT/'runs'/arm/str(repeat)/task['id']/str(number)
        folder.mkdir(parents=True, exist_ok=True)
        if (folder/'result.json').exists():
            carried = d.read(folder/'carry.json')
            prior, prior_public, reviewer_witnesses = (carried[key] for key in ('files','public','reviewer_witnesses'))
            if observe_history:
                history = d.read(folder/'gate-history.json')
                if history['carried_files_sha256'] != run.digest(prior):
                    raise ValueError(f'History and carried snapshot differ at stage {number}')
                protected, previous_catalog, origin = (history[key] for key in ('next_protected', 'catalog', 'origin'))
            continue
        witnesses, methods, model_witnesses = run.wait_bank(task, number, requirements)
        reviewer_witnesses, dropped = verified_witnesses(reviewer_witnesses, [], requirements, number)
        witnesses, _ = verified_witnesses(witnesses, reviewer_witnesses, requirements, number)
        d.record(folder/'input.json', {'requirements': list(requirements), 'prior': prior,
                 'prior_public': prior_public, 'reviewer_witnesses': reviewer_witnesses, 'superseded': dropped,
                 'witness_digest': run.digest(witnesses), 'method_digest': run.digest(methods),
                 'model_digest': run.digest(model_witnesses)})
        prompt = run.material_prompt(profile, requirements, prior, witnesses, methods, 'B')
        draft = candidate(folder, 'author', prompt, task, author) if author else candidate(folder, 'author', prompt, task)
        d.record(folder/'draft.json', draft)
        print('DRAFT', arm, repeat, number, flush=True)

        def pair_for(proposal):
            return run.pair_for(task, number, list(requirements), prior, proposal, witnesses, methods)

        def public_for(name, proposal):
            return run.public_diagnostics(folder, name, pair_for(proposal), 'B', model_witnesses, strict=strict)

        public = public_for('public', draft)
        if run.review_eligible(public, draft):
            pair = pair_for(draft)
            pair['model_hypotheses'] = public.get('model_hypotheses', [])
            review = run.independent_review(folder, pair, model_witnesses)
            public = run.wb.add_review_feedback(public, review)
            reviewer_witnesses, _ = verified_witnesses(reviewer_witnesses, review['witnesses'], requirements, number)
            witnesses, _ = verified_witnesses(witnesses, review['witnesses'], requirements, number)
        d.record(folder/'combined-public.json', public)
        if observe_history:
            catalog = history_catalog(witnesses, methods, model_witnesses)
            checks = list(catalog.values())
            changes = history_changes(protected, previous_catalog, catalog, requirements, number)
            draft_transition = _transition(protected, changes, checks, public)
            accrued = draft_transition['next_protected']
            bank_sha = run.digest({'witnesses': witnesses, 'methods': methods, 'model_witnesses': model_witnesses})
            policy_sha = run.digest({'policy': policy, 'repair_limit': REPAIR_LIMIT[policy],
                                     'strict': strict, 'observe_history': True})
        final, final_public = draft, public
        repairs = []
        for attempt in range(1, REPAIR_LIMIT[policy]+1):
            if not (run.confirmed_targets(final_public) if strict else fi.has_signal(final_public)) or (folder/'author-timeout.json').exists():
                break
            name = f'revision-{attempt}'
            unresolved = run.public_regressions(prior_public, final_public)
            feedback = {**final_public, 'previously_passing_regressions': unresolved,
                        'rejected_repairs': repairs}
            if strict:
                prompt = run.localized_repair_prompt(profile, pair_for(final)['input'], feedback)
            else:
                prompt = fr.refinement_prompt(profile, pair_for(final)['input'], feedback) + (
                    '\nPreserve every verified passing check, including previous stages. Fix confirmed public failures. '
                    'Bounded hypotheses are clues, not proven defects; avoid sample-specific branches. '
                    'Return the complete workspace, including previously supported behavior and new features.')
            proposal = candidate(folder, name, prompt, task, author) if author else candidate(folder, name, prompt, task)
            observed = public_for(name+'-public', proposal) if not proposal['invalid'] else {}
            if observe_history:
                pending = _remaining_additions(changes, accrued)
                replay = replay_repair(accrued, pending, checks, final_public, observed,
                                       invalid=proposal['invalid'], strict=strict)
                retry_before = retry_after = None
                if replay['retry_needed']:
                    retry_before = public_for(name+'-retry-before', final)
                    retry_after = public_for(name+'-retry-after', proposal)
                    replay = replay_repair(accrued, pending, checks, final_public, observed,
                                           retry_before=retry_before, retry_after=retry_after,
                                           invalid=proposal['invalid'], strict=strict)
                d.record(folder/(name+'-history.json'), {
                    **replay, 'task_id': task['id'], 'profile': arm, 'repeat': repeat,
                    'stage': number, 'attempt': attempt, 'protected': accrued, 'changes': pending,
                    'checks': checks, 'before': final_public, 'after': observed,
                    'retry_before': retry_before, 'retry_after': retry_after, 'invalid': proposal['invalid'],
                    'strict': strict, 'input_sha256': run.digest({'requirements': requirements, 'prior': prior,
                                                               'before': final, 'after': proposal}),
                    'bank_sha256': bank_sha, 'policy_sha256': policy_sha,
                })
                decision = dict(replay['old'])
                if 'initial' in decision:
                    observed = retry_after
            elif strict:
                decision = run.repair_decision(final_public, observed)
                if proposal['invalid']:
                    decision.update(accepted=False, reason=proposal['invalid'])
                elif decision['unverified'] and not decision['regressions']:
                    # Re-run both snapshots on the identical bank before promoting an
                    # inconclusive result. Never discard an earlier passing guarantee.
                    decision, observed = run.recheck_uncertain_repair(
                        final_public, decision,
                        lambda: (public_for(name+'-retry-before', final),
                                 public_for(name+'-retry-after', proposal)))
            else:
                regressions = run.public_regressions(final_public, observed)
                reason = proposal['invalid'] or ('confirmed regression' if regressions else '')
                decision = {'accepted': not bool(reason), 'reason': reason, 'regressions': regressions}
            decision['attempt'] = attempt
            d.record(folder/(name+'-decision.json'), decision)
            repairs.append(decision)
            if decision['accepted']:
                final, final_public = proposal, observed
                if observe_history:
                    accrued = _transition(accrued, _remaining_additions(changes, accrued), checks,
                                          final_public)['next_protected']
            if (folder/(name+'-timeout.json')).exists():
                break
        unresolved = run.public_regressions(prior_public, final_public)
        d.record(folder/'final.json', final)
        d.record(folder/'final-public.json', final_public)
        repaired = any(decision['accepted'] for decision in repairs)
        # Even unresolved prior regressions are carried visibly; do not revert a valid
        # stage to last stage's implementation, which would omit its new functionality.
        usable = fi.has_program(final['files'], final['invalid'])
        carried = d.record(folder/'carry.json', {'files': final['files'] if usable else prior,
                 'public': final_public if usable else prior_public,
                 'reviewer_witnesses': reviewer_witnesses})
        if observe_history:
            transition = _transition(accrued, _remaining_additions(changes, accrued), checks,
                                     final_public if usable else {})
            protected = transition['next_protected']
            previous_catalog = {identity: (catalog[identity] if identity in catalog else previous_catalog[identity])
                                for identity in (row['id'] for row in protected)}
            if usable:
                origin = number
            d.record(folder/'gate-history.json', {
                'task_id': task['id'], 'profile': arm, 'repeat': repeat, 'stage': number,
                'changes': changes, 'draft': draft_transition, 'final': transition,
                'next_protected': protected, 'catalog': previous_catalog, 'origin': origin,
                'carried_files_sha256': run.digest(carried['files']),
                'input_sha256': run.digest({'requirements': requirements, 'prior': prior}),
                'bank_sha256': bank_sha, 'policy_sha256': policy_sha,
            })
        first_grade = run.grade(folder, 'draft-grade', task, number, draft)
        final_grade = run.grade(folder, 'final-grade', task, number, final) if repaired else first_grade
        result = {'profile': arm, 'repeat': repeat, 'task_id': task['id'], 'checkpoint': number,
                  'first': first_grade, 'final': final_grade, 'signal': bool(run.confirmed_targets(public)) if strict else fi.has_signal(public),
                  'final_signal': bool(run.confirmed_targets(final_public)) if strict else fi.has_signal(final_public), 'repaired': repaired,
                  'reviewed': (folder/'functional-review-result.json').exists(), 'repairs': repairs,
                  'author_timeout': (folder/'author-timeout.json').exists(),
                  'revision_timeout': any(folder.glob('revision-*-timeout.json')),
                  'unresolved_prior_regressions': unresolved, 'carried_previous_files': not usable}
        d.record(folder/'result.json', result)
        print('DONE', arm, repeat, number, first_grade.get('passed'), final_grade.get('passed'), '/',
              final_grade.get('total'), 'unresolved prior', len(unresolved), flush=True)
        prior, prior_public, reviewer_witnesses = (carried[key] for key in ('files','public','reviewer_witnesses'))


def verify_pilot_guidance(path, profiles):
    registration = d.read(path/'manifest.json')
    expected = run.digest({'V2': profiles['baseline'], 'A': profiles['current'], 'B': profiles['current']})
    if (registration['guidance_sha'] != expected or registration['model'] != d.model.MODEL
            or registration['effort'] != d.model.EFFORT):
        raise ValueError('Pilot and benchmark guidance/model differ')
    return run.digest(registration)


def execute(args):
    run.ROOT = args.output.resolve()
    run.model_slots = BoundedSemaphore(args.jobs)
    run.docker_slots = BoundedSemaphore(args.container_jobs)
    run.quota_limit = args.max_weekly_used
    run.quota_value, run.quota_time = None, 0.0
    run.stopped.clear()
    if os.environ.get('TIMMY_SCB_CLARIFICATIONS') != 'v5':
        raise ValueError('V5 clarification required')
    corpus = slop.verify_source()
    images = slop.pin_images(True, families={'dynamic_buffer'})
    task, = [item for item in slop.load_tasks() if item['id'] == 'scb-dynamic-buffer']
    if task['stages'] != CHECKPOINTS:
        raise ValueError('Unexpected Dynamic Buffer cohort')
    run.BANK_HASHES = run.freeze_banks(run.ROOT, [task])
    pilot = d.read(run.ROOT/'pilot-v5'/'summary.json')
    stress_path = run.ROOT/'pilot-v5-stress'/'summary.json'
    stress = d.read(stress_path) if stress_path.is_file() else None
    policy = policy_from_pilot(pilot, stress)
    profiles = {'vanilla': '', 'baseline': d.read(args.v2_profile)['guidance'],
                'current': run.frozen_profile('workspace-snapshot')}
    if not all(isinstance(value, str) for value in profiles.values()) or not profiles['baseline'] or not profiles['current']:
        raise ValueError('Missing V2 or current guidance')
    pilot_registration = verify_pilot_guidance(run.ROOT/'pilot-v5', profiles)
    stress_registration = verify_pilot_guidance(run.ROOT/'pilot-v5-stress', profiles) if stress else None
    for arm, guidance in profiles.items():
        d.record(run.ROOT/'profiles'/f'{arm}.json', {'guidance': guidance})
    sources = run.REPO/'benchmark/diagnostic'
    manifest = {'profiles': {'vanilla': None, 'baseline': 'frozen-v2', 'current': 'workspace-snapshot'},
                'guidance_sha256': run.digest(profiles), 'corpus': corpus, 'images': images,
                'tasks': [task], 'bank_sha256': run.BANK_HASHES, 'pilot_sha256': run.digest(pilot),
                'pilot_registration_sha256': pilot_registration, 'stress_registration_sha256': stress_registration,
                'stress_sha256': run.digest(stress) if stress else None, 'policy': policy, 'repair_limit': REPAIR_LIMIT[policy], 'model': d.model.MODEL,
                'effort': d.model.EFFORT, 'repeats': list(REPEATS), 'runner_sha256': run.digest(Path(__file__).read_text()),
                'repository': subprocess.check_output(['git', '-C', str(run.REPO), 'rev-parse', 'HEAD'], text=True).strip(),
                'model_jobs': args.jobs, 'container_jobs': args.container_jobs, 'quota_limit': run.quota_limit,
                'diagnostic_source_sha256': {str(path.relative_to(run.REPO)): run.digest(path.read_text())
                                             for path in sorted([*sources.glob('*.py'), *sources.glob('slop_clarifications*.json')])},
                'protocol': 'cumulative public checks; verified reviewer carry; bounded hypotheses clues; same pilot-selected repair limit; hidden grade after freeze',
                'repair_acceptance': 'legacy' if args.legacy_repair else 'strict',
                'observe_history': args.observe_history}
    d.record(run.ROOT/'manifest.json', manifest)
    if d.model.MODEL != 'gpt-6.2-sol' or d.model.EFFORT != 'medium' or d.model.CLIENT != 'codex':
        raise ValueError('Unexpected model configuration')
    run.quota()
    work = [(arm, repeat) for arm in PROFILES for repeat in REPEATS]
    random.Random(42).shuffle(work)
    failures = []
    with ThreadPoolExecutor(max_workers=min(args.jobs,len(work))) as pool:
        futures = {pool.submit(chain, task, arm, repeat, profiles[arm], policy, strict=not args.legacy_repair,
                               observe_history=args.observe_history): (arm, repeat)
                   for arm, repeat in work}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as error:
                print('ERROR', futures[future], type(error).__name__, str(error)[:350], flush=True)
                failures.append(futures[future])
    print('FAILED CHAINS', failures, flush=True)
    return int(bool(failures))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--v2-profile', type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=24)
    parser.add_argument('--container-jobs', type=int, default=4)
    parser.add_argument('--max-weekly-used', type=int, default=88)
    parser.add_argument('--legacy-repair', action='store_true', help='Use historical repair acceptance for comparative reproduction')
    parser.add_argument('--observe-history', action='store_true', help='Record proposed interstage repair acceptance without changing the historical output')
    args = parser.parse_args(argv)
    if args.jobs < 1 or args.container_jobs < 1 or not 1 <= args.max_weekly_used <= 100:
        parser.error('Jobs must be positive and quota threshold must be 1..100')
    args.output = d.private_output(args.output)
    with d.acquire_output_lock(args.output):
        return execute(args)


if __name__ == '__main__':
    raise SystemExit(main())
