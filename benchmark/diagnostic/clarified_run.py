"""Run 189 matched SCB v3/v4 stages against a frozen public bank.

Set TIMMY_SCB_CLARIFICATIONS=v3 or v4 and TIMMY_DIAGNOSTIC_SOURCES to the
verified source cache. Run with --output PRIVATE_DIRECTORY (outside the
checkout), containing banks/<task>/<stage>/result.json and the independent
pilot/summary.json and stress/summary.json when the pilot ties. Use --policy
A/B/C only to register an explicitly selected policy before any author calls.
The same output directory resumes without resampling accepted receipts.
Official checks execute after finalization and stay evaluator-side.
"""
import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import BoundedSemaphore, Lock, Event
import tomllib

ROOT = None
BANK_HASHES = {}
REPO = Path(__file__).resolve().parents[2]
import diagnostic as d
import slop
import feedback_inputs as fi
import feedback_run as fr
import public_witness_bank as wb
import self_test_feedback
from witness_methods_bank import digest

TASKS = {'scb-file-query-tool', 'scb-dynamic-buffer', 'scb-mvvault', 'scb-execution-server'}
PROFILES = {'vanilla': None, 'baseline': '29e04dcf0b8351154d07439e44bd5af3401d9623',
            'current': 'workspace-snapshot'}
PATHS = ('skills/timmy-code-style/SKILL.md','skills/timmy-posd/SKILL.md',
         'skills/timmy-code-style/references/python.md','skills/timmy-posd/references/other.md')
DETAIL_PATHS = ('skills/timmy-code-style/references/behavior.md','skills/timmy-code-style/references/quality.md')
RULE_IDS = ('D03','D21','D31','D33','D42','D43','D51','D53')
NEW_RULE_IDS = ('D79','I02','D80','D87','D09','D23','D76')
model_slots = BoundedSemaphore(24)
docker_slots = BoundedSemaphore(4)
quota_lock = Lock()
stopped = Event()
quota_value = None
quota_time = 0.0
quota_limit = 88

def frozen_profile(revision):
    if revision is None:
        return ''
    def show(path, optional=False):
        if revision == 'workspace-snapshot':
            source = REPO / path
            if optional and not source.exists():
                return ''
            return source.read_text(encoding='utf-8')
        result = subprocess.run(['git','-C',str(REPO),'show',f'{revision}:{path}'],
                                capture_output=True,text=True,check=False)
        if result.returncode:
            if optional:
                return ''
            raise ValueError(f'Missing profile file {path}')
        return result.stdout
    rules = tomllib.loads(show('tools/rules.toml'))
    sections = [show(path) for path in PATHS]
    sections.extend(show(path, optional=True) for path in DETAIL_PATHS)
    detail_ids = (*RULE_IDS,*NEW_RULE_IDS) if revision == 'workspace-snapshot' else RULE_IDS
    sections.extend(f"{key} {rules[key]['A']}" for key in detail_ids if key in rules and 'A' in rules[key])
    return '\n\n'.join(filter(None, sections))

def quota():
    global quota_value, quota_time
    with quota_lock:
        if stopped.is_set():
            raise RuntimeError('Quota guard stopped new model calls')
        if time.monotonic() - quota_time >= 60 or quota_value is None:
            quota_value = d.weekly_usage()
            quota_time = time.monotonic()
            print('QUOTA',quota_value,flush=True)
        if quota_value is None or quota_value >= quota_limit:
            stopped.set()
            raise RuntimeError('Quota guard stopped new model calls')

def sample(folder, name, prompt, schema=d.WRITER, timeout=1200):
    path = folder / (name+'.json')
    intent = folder / (name+'-intent.json')
    if not path.exists():
        if intent.exists():
            raise RuntimeError(f'Unconfirmed model call {name}; do not bill again automatically')
    with model_slots:
        if not path.exists():
            quota()
            d.record(intent, {'prompt_sha256':d.model.digest(prompt)})
        return d.model.sample(path,prompt,schema,timeout=timeout,allow_invalid=True)

def wait_bank(task, number, requirements):
    path=ROOT/'banks'/task['id']/str(number)/'result.json'
    deadline=time.monotonic()+1800
    while not path.exists():
        if time.monotonic()>deadline:
            raise RuntimeError(f'Public bank incomplete: {task["id"]}/{number}')
        time.sleep(2)
    result=d.read(path)
    bank_key=f"{task['id']}/{number}"
    if BANK_HASHES and BANK_HASHES.get(bank_key)!=digest(result):
        raise ValueError('Frozen bank content changed')
    if result['public_sha256'] != digest(requirements):
        raise ValueError('Public bank input mismatch')
    witnesses=result['witnesses']
    methods=result['method_witnesses']
    model_witnesses=result['model_witnesses']
    all_ids=[w['id'] for w in [*witnesses,*model_witnesses]]
    if len(set(all_ids))!=len(all_ids):
        raise ValueError('Duplicate public witness ID')
    return witnesses,methods,model_witnesses


def material_prompt(profile, requirements, prior, witnesses, methods, policy):
    checks = [{key: w[key] for key in ('id','requirement','description','code') if key in w}
              for w in [*witnesses,*methods]]
    data = {'requirements':requirements,'files':prior,'independently_proposed_public_checks':checks}
    return ('Text-only programming task. No tools, shell or delegation. Return the complete Python '
            'workspace as text files, including implementation and compact self-tests in test_*.py when appropriate. '
            'Treat the prior workspace as the starting point. Preserve earlier requirements except '
            'when explicitly superseded. The public checks were authored independently before the draft; '
            'use only expectations justified by requirements, and do not hardcode test cases. '
            'Do not claim tests ran. requested_rules must be empty.\n'
            + ('Submit runnable Python self-tests; the isolated harness will execute them and return observed failures.\n' if policy=='C' else '')
            + '<engineering_guidance>'
            + profile + '</engineering_guidance>\n<task_input>'
            + json.dumps(data,ensure_ascii=False) + '</task_input>')

def pair_for(task,number,requirements,prior,candidate,witnesses,methods):
    return {'task':task,'checkpoint':number,'prior_specs':requirements[:-1],
            'input':{'requirements':requirements,'input_files':prior,
                     'draft_files':candidate['files'],'draft_invalid':candidate['invalid']},
            'witnesses':witnesses,'method_witnesses':methods}

def compact_model_feedback(observations):
    """Keep all results and a few executable reproductions; avoid huge prompts."""
    detailed=0
    result=[]
    for observation in observations:
        if observation.get('status')=='caught' and 'code' in observation:
            detailed+=1
            if detailed>3:
                observation={k:v for k,v in observation.items() if k!='code'}
        result.append(observation)
    return result


def method_checks(report):
    """Normalize stable, independently reproduced method checks to public statuses."""
    return [
        {'id': row['method'], 'status': 'ok' if row['status'] == 'passed' else
         'caught' if row['stable'] and row['status'] in ('semantic', 'execution') else 'inconclusive'}
        for row in report['checks']
    ]


def public_diagnostics(folder, name, pair, policy, model_witnesses, *, strict=False):
    path=folder/(name+'.json')
    if path.exists():
        return d.read(path)
    with docker_slots:
        public=dict(fi.public_feedback(pair))
        runnable=fi.has_program(pair['input']['draft_files'],pair['input']['draft_invalid'])
        if runnable and pair['method_witnesses']:
            report=fi.method_report(pair)
            d.record(folder/(name+'-methods.json'),report)
            if strict or os.environ.get('TIMMY_SCB_CLARIFICATIONS') in ('v4', 'v5'):
                public['method_checks'] = method_checks(report)
            if report['text']:
                public['method_feedback']=report['text']
        if runnable and model_witnesses:
            additional=fi.evaluate_witnesses(pair,model_witnesses)
            d.record(folder/(name+'-model.json'),additional)
            if policy in ('B','C'):
                if strict or os.environ.get('TIMMY_SCB_CLARIFICATIONS') in ('v4', 'v5'):
                    contracts = [row for row in additional if row['id'].startswith('model-contract-')]
                    hypotheses = [row for row in additional if row['id'].startswith('model-hypothesis-') and row['status'] == 'caught']
                    public['semantic_witnesses'] = [*public.get('semantic_witnesses', []), *compact_model_feedback(contracts)]
                    public['model_hypotheses'] = compact_model_feedback(hypotheses)
                else:
                    public['semantic_witnesses']=[*public.get('semantic_witnesses',[]),*compact_model_feedback(additional)]
        if runnable and policy=='C':
            self_tests=self_test_feedback.evaluate(pair['input']['draft_files'],fi.draft_context(pair))
            d.record(folder/(name+'-self-tests.json'),self_tests)
            public['self_tests']=self_tests
            if self_tests['status']=='caught':
                public['semantic_witnesses']=[*public.get('semantic_witnesses',[]),
                    {**self_tests,'id':'candidate-self-tests',
                     'description':'Author self-test failed; verify its expectation against the public contract before repairing.'}]
    return d.record(path,public)


def independent_review(folder, pair, model_witnesses):
    """Review the public draft without access to skill identity or grades."""
    path = folder / 'functional-review-result.json'
    if path.exists():
        return d.read(path)
    existing = [
        {key: witness[key] for key in ('id', 'requirement', 'description') if key in witness}
        for witness in [*pair['witnesses'], *pair['method_witnesses'], *model_witnesses]
    ]
    prompt = wb.review_prompt(pair['input']['requirements'], pair['input']['draft_files'], existing)
    if pair.get('model_hypotheses'):
        prompt += ('\nBounded model hypotheses disagree with some output. They are investigative clues, '
                   'not proof; propose a witness only when the public contract independently entails it.\n'
                   + json.dumps(pair['model_hypotheses'], ensure_ascii=False))
    try:
        receipt = sample(folder, 'functional-review', prompt, wb.SCHEMA, timeout=360)
    except subprocess.TimeoutExpired:
        return d.record(path, {'witnesses': [], 'rejected': [{'reason': 'review timed out'}],
                               'semantic_witnesses': []})
    with docker_slots:
        result = wb.review_feedback(pair, receipt.get('answer'))
    return d.record(path, result)


def grade(folder,name,task,number,candidate):
    path=folder/(name+'.json')
    if path.exists():
        return d.read(path)
    if candidate['invalid']:
        result={'status':'invalid_submission','log':candidate['invalid'],'cases':{}}
    else:
        with docker_slots:
            result={'status':'tested',**slop.grade(task,number,candidate['files'],include_cases=True)}
    return d.record(path,result)

def public_statuses(feedback, *, strict=True):
    """Stable identities for independently observed public checks."""
    results = {key: feedback.get(key, {}).get('status') for key in ('syntax', 'import')}
    for kind, field in (('static', 'file'), ('build', 'file'), ('semantic_witnesses', 'id'), ('method_checks', 'id')):
        for row in feedback.get(kind, []):
            identity = row.get(field)
            if (identity and identity != 'candidate-self-tests'
                    and not (strict and kind == 'semantic_witnesses' and identity.startswith('model-hypothesis-'))):
                results[f'{kind}:{identity}'] = row.get('status')
    for row in feedback.get('commands', []):
        results[f"command:{digest([row.get('argv'), row.get('expect')])}"] = row.get('status')
    if feedback.get('entry') in ('present', 'missing'):
        results['entry'] = 'ok' if feedback['entry'] == 'present' else 'caught'
    valid = feedback.get('submission', {}).get('valid')
    if isinstance(valid, bool):
        results['submission'] = 'ok' if valid else 'caught'
    return results


def public_regressions(before, after):
    """Historical v4 comparison, also used to flag known cross-stage losses."""
    original, observed = public_statuses(before, strict=False), public_statuses(after, strict=False)
    return sorted(key for key, state in original.items()
                  if state == 'ok' and observed.get(key) == 'caught')


def repair_evidence(before, after):
    """Compare a draft and repair against the same applicable public bank."""
    original, observed = public_statuses(before), public_statuses(after)
    return {
        'fixed': sorted(key for key, state in original.items()
                        if state == 'caught' and observed.get(key) == 'ok'),
        'regressions': sorted(key for key, state in original.items()
                              if state == 'ok' and observed.get(key) == 'caught'),
        'unverified': sorted(key for key, state in original.items()
                             if state == 'ok' and observed.get(key) not in ('ok', 'caught')),
    }


def repair_decision(before, after):
    evidence = repair_evidence(before, after)
    if evidence['regressions']:
        reason = 'confirmed regression'
    elif evidence['unverified']:
        reason = 'previously passing checks unverified'
    elif not evidence['fixed']:
        reason = 'no confirmed target fix'
    else:
        reason = ''
    return {**evidence, 'reason': reason, 'accepted': not bool(reason)}


def recheck_uncertain_repair(before, decision, recheck):
    """Retry both snapshots with the same bank, retaining original guarantees."""
    repeated_before, repeated_after = recheck()
    repeated = repair_decision(repeated_before, repeated_after)
    protected = repair_evidence(before, repeated_before)
    repeated['unverified'] = sorted(set(repeated['unverified'] + protected['unverified'] + protected['regressions']))
    repeated['fixed'] = sorted(set(repeated['fixed']) & set(confirmed_targets(before)))
    if repeated['unverified']:
        repeated.update(accepted=False, reason='previously passing checks unverified on recheck')
    elif not repeated['fixed']:
        repeated.update(accepted=False, reason='no confirmed target fix on recheck')
    return {**repeated, 'initial': decision}, repeated_after


def confirmed_targets(feedback):
    return sorted(key for key, status in public_statuses(feedback).items() if status == 'caught')


def localized_repair_prompt(profile, material, feedback):
    statuses = public_statuses(feedback)
    constraints = {'confirmed_targets': confirmed_targets(feedback),
                   'protected_checks': sorted(key for key, status in statuses.items() if status == 'ok')}
    return fr.refinement_prompt(profile, material, {**feedback, 'repair_constraints': constraints}) + (
        '\nFor each confirmed target, identify the violated public requirement and the smallest '
        'reproducing observation. Trace its root cause and affected functions and contracts. '
        'Change only what the root cause requires; justify broader changes in code or self-tests. '
        'Preserve every verified passing check, including previous stages. Bounded hypotheses are '
        'clues, not proven defects; avoid sample-specific branches. Check independently '
        'whether an author self-test expectation follows from the public contract. '
        'Return the complete workspace, including previously supported behavior and new features.')


def review_eligible(public, draft):
    if not fi.has_program(draft['files'], draft['invalid']):
        return False
    if os.environ.get('TIMMY_SCB_CLARIFICATIONS') not in ('v4', 'v5'):
        return not fi.has_signal(public)
    # A peripheral compiler failure or semantic witness must not suppress
    # independent review of the remaining executable program.
    return all(public.get(key, {}).get('status') != 'caught' for key in ('syntax', 'import'))


def chain(task,arm,repeat,profile,policy,strict=True):
    prior={}
    requirements=[]
    for number in range(1,task['stages']+1):
        requirements.append(slop.stage(task,number)['requirement'])
        folder=ROOT/'runs'/arm/str(repeat)/task['id']/str(number)
        folder.mkdir(parents=True,exist_ok=True)
        if (folder/'result.json').exists():
            finalized=d.read(folder/'final.json')
            if not (folder/'author-timeout.json').exists():
                prior=finalized['files']
            continue
        witnesses,methods,model_witnesses=wait_bank(task,number,requirements)
        context={'requirements':list(requirements),'prior':prior,
                 'witness_digest':digest(witnesses),'method_digest':digest(methods),'model_digest':digest(model_witnesses)}
        d.record(folder/'input.json',context)
        if (folder/'draft.json').exists():
            draft=d.read(folder/'draft.json')
        else:
            try:
                receipt=sample(folder,'author',material_prompt(profile,requirements,prior,witnesses,methods,policy))
            except subprocess.TimeoutExpired:
                d.record(folder/'author-timeout.json', {'seconds':1200})
                draft=d.record(folder/'draft.json',{'files': {}, 'invalid':'author timeout',
                                                    'seconds':1200,'usage':None})
            else:
                draft=d.record(folder/'draft.json',fr.candidate_from_sample(receipt,slop._assets(task['name'])))
        print('DRAFT',arm,repeat,task['id'],number,flush=True)
        pair=pair_for(task,number,list(requirements),prior,draft,witnesses,methods)
        public=public_diagnostics(folder,'public',pair,policy,model_witnesses,strict=strict)
        if review_eligible(public, draft):
            pair['model_hypotheses'] = public.get('model_hypotheses', [])
            review=independent_review(folder,pair,model_witnesses if policy in ('B','C') else [])
            public=wb.add_review_feedback(public,review)
            witnesses=[*witnesses,*review['witnesses']]
            pair=pair_for(task,number,list(requirements),prior,draft,witnesses,methods)
        d.record(folder/'combined-public.json',public)
        final=draft
        repaired=False
        if (confirmed_targets(public) if strict else fi.has_signal(public)) and not (folder/'author-timeout.json').exists():
            if (folder/'revision-candidate.json').exists():
                final=d.read(folder/'revision-candidate.json')
            elif (folder/'final.json').exists():
                final=d.read(folder/'final.json')
            elif (folder/'revision-timeout.json').exists() or (folder/'invalid-revision.json').exists():
                final=draft
            else:
                prompt=fr.refinement_prompt(profile,pair['input'],public) + (
                    '\nFor a model-derived test, distinguish an unconditional contract violation from a bounded hypothesis. '
                    'Use public requirements, avoid sample-specific branches, and preserve other valid interpretations. '
                    'For author self-test failures verify the expectation independently before making a change.'
                )
                if strict:
                    prompt = localized_repair_prompt(profile, pair['input'], public)
                try:
                    receipt=sample(folder,'revision',prompt)
                except subprocess.TimeoutExpired:
                    d.record(folder/'revision-timeout.json', {'seconds':1200})
                else:
                    final=fr.candidate_from_sample(receipt,slop._assets(task['name']))
            repaired=not any((folder/name).exists() for name in ('revision-timeout.json','invalid-revision.json'))
            if repaired and final['invalid']:
                d.record(folder/'invalid-revision.json',final)
                final=draft
                repaired=False
        final_public = public
        v4 = os.environ.get('TIMMY_SCB_CLARIFICATIONS') == 'v4'
        if repaired and (v4 or strict):
            d.record(folder/'revision-candidate.json', final)

            def recheck(name, proposal):
                return public_diagnostics(folder, name, pair_for(task,number,list(requirements),prior,proposal,witnesses,methods),policy,model_witnesses,strict=strict)

            revised_public = recheck('revision-public', final)
            if strict:
                decision = repair_decision(public, revised_public)
                if decision['unverified'] and not decision['regressions']:
                    decision, revised_public = recheck_uncertain_repair(
                        public, decision, lambda: (recheck('revision-retry-before', draft),
                                                   recheck('revision-retry-after', final)))
                d.record(folder/'revision-decision.json', decision)
            else:
                regressions = public_regressions(public, revised_public)
                decision = {'accepted': not regressions, 'regressions': regressions}
            if not decision['accepted']:
                d.record(folder/'revision-rejected.json', {'regressions': decision['regressions']})
                final, repaired = draft, False
            else:
                final_public = revised_public
        d.record(folder/'final.json',final)
        if repaired and not v4 and not strict:
            final_public=public_diagnostics(folder,'final-public',pair_for(task,number,list(requirements),prior,final,witnesses,methods),policy,model_witnesses,strict=strict)
        # Official checks follow finalization and are never inserted into model prompts.
        first_grade=grade(folder,'draft-grade',task,number,draft)
        final_grade=grade(folder,'final-grade',task,number,final) if repaired else first_grade
        data={'profile':arm,'repeat':repeat,'task_id':task['id'],'checkpoint':number,
              'first':first_grade,'final':final_grade,'signal':bool(confirmed_targets(public)) if strict else fi.has_signal(public),
              'final_signal':bool(confirmed_targets(final_public)) if strict else fi.has_signal(final_public),'repaired':repaired,
              'reviewed':(folder/'functional-review-result.json').exists(),
              'author_timeout':(folder/'author-timeout.json').exists(),
              'revision_timeout':(folder/'revision-timeout.json').exists(),
              'revision_rejected':(folder/'revision-rejected.json').exists()}
        d.record(folder/'result.json',data)
        print('DONE',arm,repeat,task['id'],number,first_grade.get('passed'),final_grade.get('passed'),
              '/',final_grade.get('total'),'repair',repaired,flush=True)
        if not (folder/'author-timeout.json').exists():
            prior=final['files']

def recover_author_timeouts(root):
    """Complete known timeout bookkeeping without another paid model call."""
    recovered = 0
    for marker in (root/'runs').rglob('author-timeout.json'):
        folder = marker.parent
        draft = folder/'draft.json'
        if draft.exists():
            continue
        if not (folder/'author-intent.json').is_file() or (folder/'author.json').exists():
            raise ValueError(f'Inconsistent timeout marker: {folder}')
        timeout = d.read(marker)['seconds']
        d.record(draft, {'files': {}, 'invalid': 'author timeout',
                         'seconds': timeout, 'usage': None})
        recovered += 1
    return recovered


def select_policy(root, explicit):
    if explicit is not None:
        return explicit, None, None
    if os.environ.get('TIMMY_SCB_CLARIFICATIONS') == 'v4':
        pilot = d.read(root/'pilot-v4'/'summary.json')
        if pilot['completed_chains'] != pilot['planned_chains'] or pilot['planned_chains'] < 6:
            raise ValueError('Independent multi-stage pilot incomplete')
        if pilot['winner'] not in ('A', 'B', 'C'):
            raise ValueError('Invalid pilot policy')
        scores = {(entry['passed'], entry['total']) for entry in pilot['totals'].values()}
        if len(scores) != 1:
            return pilot['winner'], pilot, None
        stress = d.read(root/'codegen-stress'/'summary.json')
        if (stress['completed_mutants'] != stress['planned_mutants'] or
                stress['confirmed_mutants'] != stress['planned_mutants'] or
                stress['planned_mutants'] < 12 or stress['winner'] not in ('A', 'B')):
            raise ValueError('Incomplete independent stress calibration')
        return stress['winner'], pilot, stress
    pilot = d.read(root/'pilot'/'summary.json')
    if pilot['pairs'] != 16:
        raise ValueError('Independent clean pilot incomplete')
    scores = {(entry['official'], entry['supplemental']) for entry in pilot['totals'].values()}
    stress = d.read(root/'stress'/'summary.json') if len(scores) == 1 else None
    if stress is not None and stress['pairs'] != 16:
        raise ValueError('Independent diagnostic stress pilot incomplete')
    policy = (stress or pilot)['winner']
    if policy not in ('A', 'B', 'C'):
        raise ValueError('Invalid pilot policy')
    return policy, pilot, stress


def freeze_banks(root,tasks):
    frozen={}
    for task in tasks:
        requirements=[]
        for number in range(1,task['stages']+1):
            requirements.append(slop.stage(task,number)['requirement'])
            key=f"{task['id']}/{number}"
            result=d.read(root/'banks'/key/'result.json')
            if result['public_sha256']!=digest(requirements):
                raise ValueError(f'Public bank input mismatch: {key}')
            frozen[key]=digest(result)
    return frozen


def main(argv=None):
    global ROOT, PROFILES, BANK_HASHES, model_slots, docker_slots, quota_limit, quota_value, quota_time
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', default=PROFILES['baseline'])
    parser.add_argument('--jobs', type=int, default=24)
    parser.add_argument('--container-jobs', type=int, default=4)
    parser.add_argument('--max-weekly-used', type=int, default=88)
    parser.add_argument('--policy', choices=('A', 'B', 'C'))
    parser.add_argument('--legacy-repair', action='store_true', help='Use historical repair acceptance for comparative reproduction')
    args = parser.parse_args(argv)
    if args.jobs < 1 or args.container_jobs < 1 or not 1 <= args.max_weekly_used <= 100:
        parser.error('Jobs must be positive and quota threshold must be 1..100')
    ROOT = args.output.resolve()
    if ROOT.is_relative_to(REPO):
        parser.error('Keep model receipts and fixture banks outside the checkout')
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        parser.error('Keep output directory private and owned (mode 0700)')
    with d.acquire_output_lock(ROOT):
        return execute_locked(args)


def execute_locked(args):
    global PROFILES, BANK_HASHES, model_slots, docker_slots, quota_limit, quota_value, quota_time
    PROFILES = {**PROFILES, 'baseline': subprocess.check_output(
        ['git', '-C', str(REPO), 'rev-parse', '--verify', args.baseline + '^{commit}'],
        text=True).strip()}
    model_slots = BoundedSemaphore(args.jobs)
    docker_slots = BoundedSemaphore(args.container_jobs)
    quota_limit = args.max_weekly_used
    quota_value, quota_time = None, 0.0
    stopped.clear()
    if os.environ.get('TIMMY_SCB_CLARIFICATIONS') not in ('v3', 'v4'):
        raise ValueError('Clarification variant required')
    corpus=slop.verify_source()
    images=slop.pin_images(True,families={'default','dynamic_buffer'})
    tasks=[task for task in slop.load_tasks() if task['id'] in TASKS]
    if len(tasks)!=4 or sum(t['stages'] for t in tasks)!=21:
        raise ValueError('Incorrect matched cohort')
    BANK_HASHES=freeze_banks(ROOT,tasks)
    policy,pilot,stress=select_policy(ROOT,args.policy)
    profiles={arm:frozen_profile(revision) for arm,revision in PROFILES.items()}
    (ROOT/'profiles').mkdir(exist_ok=True)
    for arm, guidance in profiles.items():
        d.record(ROOT/'profiles'/f'{arm}.json', {'guidance':guidance})
    manifest={'profiles':PROFILES,'guidance_sha256':digest(profiles),'corpus':corpus,'images':images,
              'tasks':tasks,'bank_sha256':BANK_HASHES,'policy':policy,'pilot_sha256':digest(pilot) if pilot else None,'stress_sha256':digest(stress) if stress else None,'model':d.model.MODEL,'effort':d.model.EFFORT,
              'runner_sha256':d.model.digest(Path(__file__).read_text()),
              'repository':subprocess.check_output(['git','-C',str(REPO),'rev-parse','HEAD'],text=True).strip(),
              'selection':'explicit' if args.policy else 'pilot',
              'repair_acceptance':'legacy' if args.legacy_repair else 'strict',
              'model_jobs':args.jobs,'container_jobs':args.container_jobs,'quota_limit':quota_limit,
              'protocol':'shared public checks; selected pilot policy; model-based checks in shadow for A; independent reviewer on eligible draft; at most one revision; carry revised files; no hidden grade feedback; no design judge'}
    manifest['workspace_diff_sha256'] = d.model.digest(subprocess.check_output(
        ['git','-C',str(REPO),'diff','--binary','HEAD'],text=True))
    diagnostic_root=REPO/'benchmark/diagnostic'
    manifest['diagnostic_source_sha256'] = {
        str(path.relative_to(REPO)): d.model.digest(path.read_text())
        for path in sorted([*diagnostic_root.glob('*.py'), *diagnostic_root.glob('slop_clarifications*.json')])
    }
    d.record(ROOT/'manifest.json',manifest)
    if d.model.MODEL!='gpt-6.2-sol' or d.model.EFFORT!='medium' or d.model.CLIENT!='codex':
        raise ValueError('Unexpected model configuration')
    print('Recovered author timeout drafts:',recover_author_timeouts(ROOT),flush=True)
    quota()
    work=[(t,a,r) for t in tasks for a in PROFILES for r in (1,2,3)]
    random.Random(42).shuffle(work)
    failures=[]
    with ThreadPoolExecutor(max_workers=36) as pool:
        futures={pool.submit(chain,t,a,r,profiles[a],policy, not args.legacy_repair):(t['id'],a,r) for t,a,r in work}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as error:
                print('ERROR',futures[future],type(error).__name__,str(error)[:350],flush=True)
                failures.append(futures[future])
    print('FAILED CHAINS',failures,flush=True)
    return int(bool(failures))

if __name__=='__main__':
    raise SystemExit(main())
