"""Independently repair saved failed stages, with immutable first-attempt receipts."""

import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import json
from pathlib import Path
import secrets
import subprocess
import time
from threading import Lock

import corpus as corpus_index
import diagnostic
import regressions
from grade_result import is_green, official_counts


ROOT = Path(__file__).resolve().parent
TARGET_KINDS = regressions.TARGET_KINDS
AUTHOR_INSTRUCTION = (
    'Independently inspect the supplied existing candidate for defects against the public '
    'requirements. Repair any concrete problems while preserving valid behavior and suitable '
    'existing design. Add focused regression tests where warranted. Return the complete workspace. '
    'The benchmark has not supplied official test results, hidden tests or expected hidden outputs. '
    'Do not guess them. Review your own changes before returning.'
)


def selected_targets(corpus, task_ids, all_failed=False):
    known = {task['id'] for task in corpus['tasks']}
    if not set(task_ids) <= known:
        raise ValueError('Unknown task ID')
    return [row for row in corpus['stages']
            if (not task_ids or row['task'] in task_ids)
            and (all_failed or row['regression'] in TARGET_KINDS)]


def source_selection(corpus, roots, task_ids=(), all_failed=False):
    identity, locations = regressions.roots_by_task(corpus, roots)
    planned = []
    for row in selected_targets(corpus, task_ids, all_failed):
        task_id, checkpoint = row['task'], row['checkpoint']
        root = locations.get(task_id)
        entry = {'task': task_id, 'checkpoint': checkpoint, 'source': row['source']}
        if root is None:
            planned.append({**entry, 'selection': 'source_missing', 'reason': 'No matching run scope'})
            continue
        grade, reason = regressions.ancestry_and_grade(root, checkpoint)
        if grade is None:
            planned.append({**entry, 'selection': 'source_missing', 'reason': reason})
            continue
        if grade['status'] == 'tested':
            try:
                passed, total = official_counts(grade)
            except (KeyError, ValueError):
                planned.append({**entry, 'selection': 'source_incomplete', 'reason': 'Invalid official grade counts'})
                continue
            total += grade.get('skipped', 0)
            if is_green(grade):
                planned.append({**entry, 'selection': 'source_green', 'passed': passed, 'total': total})
                continue
        elif grade['status'] == 'invalid_submission':
            passed, total = 0, row['grade'].get('total')
            if total is not None:
                total += row['grade'].get('skipped', 0)
        else:
            planned.append({**entry, 'selection': 'source_incomplete', 'reason': 'Unmeasured official grade'})
            continue
        folder = root / str(checkpoint)
        candidate = diagnostic.read(folder / 'candidate.json')
        if not candidate['files']:
            planned.append({**entry, 'selection': 'source_no_candidate', 'passed': passed, 'total': total})
            continue
        try:
            diagnostic.safe_files([{'path': name, 'contents': text}
                                   for name, text in candidate['files'].items()])
        except ValueError:
            planned.append({**entry, 'selection': 'source_no_candidate', 'reason': 'Unsafe candidate paths'})
            continue
        lineage = []
        for number in range(1, checkpoint + 1):
            ancestor = root / str(number)
            lineage.append({name: corpus_index.digest(diagnostic.read(ancestor / name))
                            for name in ('input.json', 'candidate.json')})
        planned.append({**entry, 'selection': 'repair', 'passed': passed, 'total': total,
                        'source_status': grade['status'], 'source_environment': grade.get('environment'),
                        'source_scope': str(root.parent.parent.resolve()),
                        'lineage': lineage, 'grade_sha256': corpus_index.digest(grade)})
    return {'source_arm': identity[0], 'source_skill_sha': identity[1],
            'source_skill_digest': identity[2],
            'source_manifests': {str(root.resolve()): corpus_index.digest(diagnostic.read(root / 'manifest.json'))
                                 for root in roots},
            'stages': planned}


def preserve_selection(current, frozen):
    for key in ('source_arm', 'source_skill_sha', 'source_skill_digest', 'source_manifests'):
        if current[key] != frozen[key]:
            raise ValueError(f'Source selection changed: {key}')
    by_stage = {(entry['task'], entry['checkpoint']): entry for entry in current['stages']}
    if by_stage.keys() != {(entry['task'], entry['checkpoint']) for entry in frozen['stages']}:
        raise ValueError('Selected checkpoint scope changed; use a new repair output')
    for entry in frozen['stages']:
        current_entry = by_stage[(entry['task'], entry['checkpoint'])]
        if entry['selection'] not in ('source_missing', 'source_incomplete') and entry != current_entry:
            raise ValueError(f"Source receipt changed for {entry['task']} checkpoint {entry['checkpoint']}")
    return frozen


def public_material(adapter, task, entry):
    """Use cumulative public contracts, never earlier test logs or hidden answers."""
    task_root = Path(entry['source_scope']) / 'tasks' / entry['task']
    source = task_root / str(entry['checkpoint'])
    archived_requirements = []
    for number, expected in enumerate(entry['lineage'], 1):
        records = {name: diagnostic.read(task_root / str(number) / name)
                   for name in ('input.json', 'candidate.json')}
        actual = {name: corpus_index.digest(value) for name, value in records.items()}
        if actual != expected:
            raise ValueError(f'Source candidate ancestry changed at checkpoint {number}')
        archived_requirements.append(records['input.json']['requirement'])
    if corpus_index.digest(diagnostic.read(source / 'grade.json')) != entry['grade_sha256']:
        raise ValueError('Source grade receipt changed')
    candidate = records['candidate.json']['files']
    requirements = [adapter.stage(task, number)['requirement']
                    for number in range(1, entry['checkpoint'] + 1)]
    if requirements != archived_requirements:
        raise ValueError('Pinned public task requirement differs from saved source receipt')
    if len(requirements) == 1:
        requirement = requirements[0]
    else:
        requirement = ('Cumulative public requirements. Later checkpoints supersede earlier '
                       'requirements where they explicitly conflict. Preserve all remaining contracts.\n\n'
                       + '\n\n'.join(f'Checkpoint {number}:\n{text}'
                                     for number, text in enumerate(requirements, 1)))
    return {'requirement': requirement, 'files': candidate}


def prepare_output(output, roots):
    output = output.resolve()
    for protected in (*roots, diagnostic.REPO):
        protected = protected.resolve()
        if output == protected or output.is_relative_to(protected) or protected.is_relative_to(output):
            raise ValueError('Output must be a separate private directory outside source runs and repository')
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.stat().st_mode & 0o077:
        raise ValueError('Repair output directory must be private (mode 0700)')
    return output


class QuotaGuard:
    def __init__(self, maximum, usage=diagnostic.weekly_usage):
        self.maximum = maximum
        self.usage = usage
        self.lock = Lock()
        self.next_check = 0
        self.stopped = False

    def available(self):
        with self.lock:
            if self.stopped:
                return False
            if time.monotonic() >= self.next_check:
                self.next_check = time.monotonic() + 60
                if not diagnostic.model.quota_managed():
                    print(f'QUOTA manual ({diagnostic.model.CLIENT} client, watch spend yourself)', flush=True)
                    return True
                used = self.usage()
                print(f'QUOTA {used if used is not None else "unavailable"}', flush=True)
                self.stopped = used is None or used >= self.maximum
            return not self.stopped

    def stop(self):
        with self.lock:
            self.stopped = True


def serious_feedback(verdict):
    # Feedback can be wrong: preserve the witness rather than suggesting a patch.
    return [{key: finding[key] for key in ('category', 'location', 'scenario', 'consequence')}
            for finding in verdict['findings']
            if finding['severity'] in ('critical', 'major') and finding['scenario'] and finding['consequence']]


def grade_outcome(grade, entry):
    if grade['status'] == 'invalid_submission':
        return 'failed'
    try:
        counts = official_counts(grade)
    except (KeyError, ValueError):
        return 'unmeasured'
    if counts is None:
        return 'unmeasured'
    if entry['total'] is not None and counts[1] + grade.get('skipped', 0) != entry['total']:
        return 'incomparable'
    if entry['source_environment'] is not None and grade.get('environment') != entry['source_environment']:
        return 'incomparable'
    return 'passed' if is_green(grade) else 'failed'


def receipt_alias(folder):
    path = folder / 'anonymous.json'
    alias = diagnostic.read(path)['id'] if path.exists() else secrets.token_hex(8)
    diagnostic.record(path, {'id': alias})
    return alias


def repair_stage(adapter, task, entry, output, guard, review_rounds):
    folder = output / 'tasks' / task['id'] / str(entry['checkpoint'])
    folder.mkdir(parents=True, exist_ok=True)
    material = public_material(adapter, task, entry)
    diagnostic.record(folder / 'source.json', entry)
    diagnostic.record(folder / 'input.json', material)
    if (folder / 'result.json').exists():
        return
    blind = output / 'blind'
    blind.mkdir(exist_ok=True)
    feedback = []
    prior = material
    for number in range(review_rounds + 1):
        round_dir = folder / f'round-{number}'
        round_dir.mkdir(exist_ok=True)
        diagnostic.record(round_dir / 'input.json', prior)
        candidate_path = round_dir / 'candidate.json'
        if candidate_path.exists():
            submission = diagnostic.read(candidate_path)
        else:
            if not guard.available():
                return
            author_material = {**prior, 'repair_instruction': AUTHOR_INSTRUCTION}
            if feedback:
                author_material['independent_feedback'] = {
                    'instruction': 'Verify these contract-grounded claims independently. They may be incorrect.',
                    'findings': feedback,
                }
            files, invalid = diagnostic.write(round_dir, task, author_material)
            submission = diagnostic.record(candidate_path, {'files': files, 'invalid': invalid})
        grade_path = round_dir / 'grade.json'
        if grade_path.exists():
            grade = diagnostic.read(grade_path)
        elif submission['invalid'] is not None:
            grade = diagnostic.record(grade_path, {'status': 'invalid_submission', 'log': submission['invalid']})
        else:
            graders = diagnostic.CONTAINER_GRADERS if task['group'] == 'slop' else diagnostic.HOST_GRADERS
            with graders:
                grade = adapter.grade(task, entry['checkpoint'], submission['files'])
            grade = diagnostic.record(grade_path, {'status': 'tested', **grade})
        alias = receipt_alias(round_dir)
        audit_path = round_dir / 'audit.json'
        if not audit_path.exists():
            if not guard.available():
                return
            audit = diagnostic.review(blind / f'{alias}-audit.json', prior, submission['files'], grade)
            diagnostic.record(audit_path, audit)
        result = diagnostic.record(round_dir / 'evaluation.json', {
            'outcome': grade_outcome(grade, entry), 'audit_id': alias, 'round': number,
        })
        if number == review_rounds or submission['invalid'] is not None:
            diagnostic.record(round_dir / 'result.json', {**result, 'next_round': False})
            break
        # A distinct reviewer sees public requirements and code only. Even the
        # official pass/fail count is withheld, so hidden tests cannot guide repair.
        feedback_path = round_dir / 'feedback.json'
        if feedback_path.exists():
            independent = diagnostic.read(feedback_path)
        else:
            if not guard.available():
                return
            independent = diagnostic.review(blind / f'{alias}-feedback.json', prior, submission['files'],
                                            {'status': 'withheld'}, second=True)
            diagnostic.record(feedback_path, independent)
        feedback = serious_feedback(independent)
        diagnostic.record(round_dir / 'result.json', {**result, 'next_round': bool(feedback)})
        if not feedback:
            break
        prior = {'requirement': material['requirement'], 'files': submission['files']}
    diagnostic.record(folder / 'result.json', {'last_round': number, 'outcome': result['outcome']})
    print(f"REPAIR {task['id']} {entry['checkpoint']} round={number} {result['outcome']}", flush=True)


def schedule(queue, output, guard, workers, review_rounds):
    pending = iter(queue)
    active = {}
    exhausted = False
    errors = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while active or not exhausted:
            while not exhausted and len(active) < workers:
                if not guard.available():
                    exhausted = True
                    break
                item = next(pending, None)
                if item is None:
                    exhausted = True
                    break
                adapter, task, entry = item
                future = pool.submit(repair_stage, adapter, task, entry, output, guard, review_rounds)
                active[future] = entry
            if not active:
                break
            done, _ = wait(active, timeout=15, return_when=FIRST_COMPLETED)
            for future in done:
                entry = active.pop(future)
                try:
                    future.result()
                except Exception as error:
                    errors += 1
                    diagnostic.record(output / f"failure-{entry['task']}-{entry['checkpoint']}-{time.time_ns()}.json",
                                      {'error': str(error)[:3500]})
                    if diagnostic.stop_for_error(str(error)):
                        guard.stop()
                    print(f"ERROR {entry['task']} {entry['checkpoint']} {error}", flush=True)
    return 2 if guard.stopped else int(bool(errors))


def checked_repair_rounds(output, folder, entry, maximum_round):
    """Validate published repair outcomes against the immutable local evidence."""
    published = list(folder.glob('round-*/evaluation.json'))
    final_path = folder / 'result.json'
    if not published and not final_path.is_file():
        return [], None
    if diagnostic.read(folder / 'source.json') != entry:
        raise ValueError('Repair source receipt differs from the frozen selection')
    prior = diagnostic.read(folder / 'input.json')
    evaluations = []
    markers = []
    for number in range(maximum_round + 1):
        round_dir = folder / f'round-{number}'
        path = round_dir / 'evaluation.json'
        if not path.is_file():
            break
        if number and (markers[-1] is None or markers[-1]['next_round'] is not True):
            raise ValueError('Repair round has no preceding continuation receipt')
        if diagnostic.read(round_dir / 'input.json') != prior:
            raise ValueError('Repair candidate ancestry differs')
        submission = diagnostic.read(round_dir / 'candidate.json')
        grade = diagnostic.read(round_dir / 'grade.json')
        if not isinstance(submission.get('files'), dict):
            raise ValueError('Invalid repair candidate receipt')
        if submission.get('invalid') is not None and grade['status'] != 'invalid_submission':
            raise ValueError('Rejected repair candidate was graded as accepted')
        alias = diagnostic.read(round_dir / 'anonymous.json')['id']
        if not isinstance(alias, str) or not alias or alias in ('.', '..') or Path(alias).name != alias or '\\' in alias:
            raise ValueError('Invalid repair blind receipt identity')
        audit = diagnostic.read(round_dir / 'audit.json')
        if diagnostic.read(output / 'blind' / f'{alias}-audit.json')['answer'] != audit:
            raise ValueError('Repair audit differs from blind receipt')
        evaluation = diagnostic.read(path)
        expected = {'outcome': grade_outcome(grade, entry), 'audit_id': alias, 'round': number}
        if evaluation != expected:
            raise ValueError('Repair evaluation differs from official grade')
        evaluations.append(evaluation)
        marker_path = round_dir / 'result.json'
        marker = diagnostic.read(marker_path) if marker_path.is_file() else None
        if marker is not None:
            continuation = marker.get('next_round')
            if type(continuation) is not bool or marker != {**evaluation, 'next_round': continuation}:
                raise ValueError('Repair round marker differs from evaluation')
            feedback_path = round_dir / 'feedback.json'
            if feedback_path.is_file():
                feedback = diagnostic.read(feedback_path)
                if diagnostic.read(output / 'blind' / f'{alias}-feedback.json')['answer'] != feedback:
                    raise ValueError('Repair feedback differs from blind receipt')
                if continuation != bool(serious_feedback(feedback)):
                    raise ValueError('Repair continuation differs from feedback')
            elif continuation:
                raise ValueError('Repair continuation lacks feedback')
        markers.append(marker)
        prior = {'requirement': prior['requirement'], 'files': submission['files']}
    if len(evaluations) != len(published):
        raise ValueError('Repair round evaluations are outside a consecutive declared sequence')
    completed = diagnostic.read(final_path) if final_path.is_file() else None
    if completed is not None:
        if not evaluations or markers[-1] is None or markers[-1]['next_round']:
            raise ValueError('Final repair marker lacks a completed final round')
        if completed != {'last_round': len(evaluations) - 1, 'outcome': evaluations[-1]['outcome']}:
            raise ValueError('Final repair outcome differs from its final evaluation')
    return evaluations, completed


def report(output):
    manifest = diagnostic.read(output / 'manifest.json')
    selections = Counter(row['selection'] for row in manifest['source']['stages'])
    first = Counter()
    final = Counter()
    transitions = Counter()
    stage_results = []
    for entry in manifest['source']['stages']:
        if entry['selection'] != 'repair':
            continue
        folder = output / 'tasks' / entry['task'] / str(entry['checkpoint'])
        try:
            evaluations, completed = checked_repair_rounds(
                output, folder, entry, manifest['review_rounds']
            )
        except (OSError, KeyError, TypeError) as error:
            raise ValueError(f'Incomplete repair evidence: {entry["task"]}/{entry["checkpoint"]}') from error
        initial_status = evaluations[0]['outcome'] if evaluations else 'pending'
        final_status = completed['outcome'] if completed else 'pending'
        first[initial_status] += 1
        final[final_status] += 1
        transitions[f'{initial_status}->{final_status}'] += 1
        stage_results.append({'task': entry['task'], 'checkpoint': entry['checkpoint'],
                              'source_passed': entry['passed'], 'source_total': entry['total'],
                              'first_repair': initial_status, 'final_after_optional_review': final_status,
                              'completed_rounds': completed['last_round'] + 1 if completed else None})
    return {'source_arm': manifest['source']['source_arm'], 'repair_arm': manifest['repair_arm'],
            'mode': manifest['mode'], 'selection': dict(selections), 'first_repair': dict(first),
            'final_after_optional_review': dict(final), 'transitions': dict(transitions), 'stages': stage_results}


def run(corpus, selection, roots, args):
    if (diagnostic.model.MODEL, diagnostic.model.EFFORT) != (corpus['model'], corpus['effort']):
        raise ValueError('Current model or reasoning effort differs from the pinned corpus')
    output = prepare_output(args.output, [*roots, args.skill_root])
    if (output / 'manifest.json').exists():
        selection = preserve_selection(selection, diagnostic.read(output / 'manifest.json')['source'])
    target_entries = [row for row in selection['stages'] if row['selection'] == 'repair']
    if not target_entries:
        raise ValueError('No available failed stage with a repairable candidate')
    import exercises
    import slop

    groups = {row['source'] for row in target_entries}
    selected_adapters = ([exercises] if groups - {'slop'} else []) + ([slop] if 'slop' in groups else [])
    adapters = {task['id']: (adapter, task)
                for adapter in selected_adapters for task in adapter.load_tasks() if task['group'] in groups}
    expected_tasks = {task['id']: task for task in corpus['tasks'] if task['group'] in groups}
    if {task_id: task for task_id, (_, task) in adapters.items()} != expected_tasks:
        raise ValueError('Loaded source task set differs from corpus pins')
    diagnostic.SKILL_MODE = args.repair_arm
    diagnostic.SKILL_ROOT = args.skill_root.resolve()
    diagnostic.SKILL_PROFILES.clear()
    diagnostic.freeze_skill({adapters[row['task']][1]['lang'] for row in target_entries})
    revision = 'none' if args.repair_arm == 'vanilla' else subprocess.check_output(
        ['git', '-C', str(diagnostic.SKILL_ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    environment = diagnostic.provenance(None if 'slop' in groups and groups - {'slop'} else 'slop' if 'slop' in groups else 'host')
    slop_names = {adapters[row['task']][1]['name'] for row in target_entries if row['source'] == 'slop'}
    if slop_names:
        environment['slop_archive_sha256'] = slop.verify_source()
        families = {name if name in diagnostic.SPECIAL_CHAINS else 'default' for name in slop_names}
        environment['slop_image_ids'] = slop.pin_images(True, families=families)
        for entry in target_entries:
            if entry['source'] != 'slop' or entry['source_environment'] is None:
                continue
            name = adapters[entry['task']][1]['name']
            family = name if name in diagnostic.SPECIAL_CHAINS else 'default'
            if environment['slop_image_ids'][family] != entry['source_environment']:
                raise ValueError(f"Pinned repair grader image differs for {entry['task']}")
    manifest = {'mode': 'independent_per_stage_repair', 'source': selection,
                'repair_arm': args.repair_arm, 'repair_skill_sha': revision,
                'repair_skill_digest': diagnostic.skill_digest(), 'model': diagnostic.model.MODEL,
                'effort': diagnostic.model.EFFORT, 'review_rounds': args.review_rounds,
                'environment': environment, 'runner_sha256': diagnostic.model.digest(Path(__file__).read_text())}
    with (output / '.run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        diagnostic.record(output / 'manifest.json', manifest)
        queue = [(*adapters[row['task']], row) for row in target_entries
                 if not (output / 'tasks' / row['task'] / str(row['checkpoint']) / 'result.json').exists()]
        if not queue:
            return 0
        return schedule(queue, output, QuotaGuard(args.max_weekly_used), args.jobs, args.review_rounds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', type=Path, default=ROOT / 'corpus.json')
    actions = parser.add_subparsers(dest='action', required=True)
    for action in ('plan', 'run'):
        command = actions.add_parser(action)
        command.add_argument('--source', type=Path, action='append', required=True)
        command.add_argument('--task', action='append', default=[])
        command.add_argument('--all-failed', action='store_true', help='Consider failures outside the historical 207 too')
        if action == 'run':
            command.add_argument('--output', type=Path, required=True)
            command.add_argument('--repair-arm', choices=('current', 'baseline', 'vanilla'), default='current')
            command.add_argument('--skill-root', type=Path, default=diagnostic.REPO)
            command.add_argument('--review-rounds', type=int, default=0)
            command.add_argument('--jobs', type=int, default=12)
            command.add_argument('--max-weekly-used', type=int, default=100)
    actions.add_parser('report').add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.action == 'report':
        print(json.dumps(report(args.output), ensure_ascii=False, indent=2))
        return 0
    corpus = corpus_index.read_json(args.corpus)
    corpus_index.validate(corpus)
    roots = [root.resolve() for root in args.source]
    selection = source_selection(corpus, roots, args.task, args.all_failed)
    if args.action == 'plan':
        print(json.dumps(selection, ensure_ascii=False, indent=2))
        return 0
    if args.jobs < 1 or args.review_rounds < 0 or not 1 <= args.max_weekly_used <= 100:
        parser.error('Jobs must be positive, review rounds nonnegative, and max weekly usage 1–100')
    return run(corpus, selection, roots, args)


if __name__ == '__main__':
    raise SystemExit(main())
