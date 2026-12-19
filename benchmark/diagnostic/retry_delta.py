"""Recover a timed-out full-workspace author using an explicitly recorded delta."""

import argparse
import json
from pathlib import Path
import subprocess

import diagnostic
import slop

EDIT = diagnostic.model.shape(path='string', old='string', new='string')
PATCH = diagnostic.model.shape(edits={'type': 'array', 'items': EDIT}, files=diagnostic.FILES,
                               remove={'type': 'array', 'items': {'type': 'string'}})


def apply_delta(files, delta):
    updated = files.copy()
    for path in delta['remove']:
        if path not in updated:
            raise ValueError(f'No file to remove: {path}')
        del updated[path]
    for edit in delta['edits']:
        path = edit['path']
        before = edit['old']
        text = updated.get(path, '')
        if not before or text.count(before) != 1 or text.find(before) != text.rfind(before):
            raise ValueError(f'Edit anchor must occur exactly once: {path}')
        updated[path] = text.replace(before, edit['new'], 1)
    updated.update(diagnostic.safe_files(delta['files']))
    return diagnostic.safe_files({'path': path, 'contents': contents} for path, contents in updated.items())


def recover(folder, task, cached_only=False):
    material = diagnostic.read(folder / 'input.json')
    profile = diagnostic.SKILL_PROFILES[task['lang']]
    prompt = ('Text-only benchmark. Do not call tools. Continue the existing solution for the new requirement. '
              'Return only edits, new or replaced whole files and deletions. Each old edit anchor must occur exactly once. '
              'Omitted files remain unchanged. Preserve intended tests and the normal entry point. No external tests or answers are accessible.\n'
              f'<engineering_guidance>{profile}</engineering_guidance>\n'
              f'<current_requirement>{material["requirement"]}</current_requirement>\n'
              f'<previous_files>{json.dumps(material["files"], ensure_ascii=False)}</previous_files>')
    receipts = [folder / 'writer_delta.json']
    if cached_only and not receipts[0].is_file():
        return False
    answer = diagnostic.model_sample(receipts[0], prompt, PATCH, timeout=960)['answer']
    try:
        updated = apply_delta(material['files'], answer)
    except ValueError as error:
        receipts.append(folder / 'writer_delta_retry.json')
        if cached_only and not receipts[-1].is_file():
            return False
        retry = diagnostic.model_sample(receipts[-1], prompt + f'\nThe operation list could not apply: {error}. Return a mechanically applicable list.', PATCH, timeout=960)
        updated = apply_delta(material['files'], retry['answer'])
    diagnostic.record(folder / 'candidate.json', {'files': updated, 'invalid': None,
                      'transport': 'delta after timed-out complete snapshots', 'author_receipts': [receipt.name for receipt in receipts]})
    return True


def verify_recovery_protocol(manifest):
    if manifest.get('provenance', {}).get('author_protocol') != diagnostic.author_protocol():
        raise ValueError('Different or unrecorded author protocol; use the frozen driver')


def recovery_target(root, manifest, task_id, checkpoint):
    if manifest.get('scope') not in (None, 'slop') or manifest.get('author_workflow', 'direct') != 'direct':
        raise ValueError('Delta recovery requires a direct SlopCodeBench author run')
    for key in ('task_filter', 'selected_ids'):
        if key in manifest and task_id not in manifest[key]:
            raise ValueError('Task is outside the declared run scope')
    tasks = [task for task in manifest['tasks'] if task['id'] == task_id and task['group'] == 'slop']
    if len(tasks) != 1 or not 1 <= checkpoint <= tasks[0]['stages']:
        raise ValueError('Unknown checkpoint')
    binding = diagnostic.read(root / 'author_reuse.json')
    task_root = root / 'tasks' / task_id
    if binding != diagnostic.read(task_root / 'author_reuse.json') or binding['preflight'] is not None:
        raise ValueError('Incompatible author source binding')
    folder = task_root / str(checkpoint)
    if binding['authors'] is not None:
        if not binding['allow_missing']:
            raise ValueError('Strict author reuse cannot generate a delta')
        previous_run = Path(binding['authors']['directory'])
        if diagnostic.receipt_source_identity(previous_run) != binding['authors']:
            raise ValueError('Different author source manifest')
        prior = previous_run / 'tasks' / task_id / str(checkpoint)
        if (prior / 'candidate.json').is_file():
            raise ValueError('A saved author candidate must be reused')
        if (prior / 'input.json').is_file() and diagnostic.read(prior / 'input.json') != diagnostic.read(folder / 'input.json'):
            raise ValueError('Saved author input differs')
    return tasks[0], folder


def require_snapshot_timeouts(folder):
    events = [diagnostic.read(path) for path in folder.glob('writer-timeout-*.json')]
    if sum(event.get('phase') == 'full_snapshot' for event in events) < 2:
        raise ValueError('Delta recovery requires repeated full-snapshot timeouts at this checkpoint')


def quota_allows():
    """Manual clients always proceed; managed ones stop on missing or exhausted quota."""
    if not diagnostic.model.quota_managed():
        return True
    used = diagnostic.weekly_usage()
    return used is not None and used < 100


def recover_run(args):
    diagnostic.SKILL_ROOT = args.skill_root.resolve()
    root = diagnostic.private_output(args.run)
    with diagnostic.acquire_output_lock(root):
        source = diagnostic.read(root / 'manifest.json')
        diagnostic.SKILL_MODE = source['arm']
        sha = ('none' if diagnostic.SKILL_MODE == 'vanilla' else subprocess.check_output(
            ['git', '-C', str(diagnostic.SKILL_ROOT), 'rev-parse', 'HEAD'], text=True).strip())
        diagnostic.freeze_skill({task['lang'] for task in source['tasks']})
        if (source['model'], source['effort'], source['skill_sha'], source['skill_digest']) != (
            diagnostic.model.MODEL, diagnostic.model.EFFORT, sha, diagnostic.skill_digest()):
            raise ValueError('Different model, effort or exact skill content')
        if (source.get('client') or 'codex') != diagnostic.model.CLIENT:
            raise ValueError('Different or unrecorded client')
        if (diagnostic.model.client_endpoint()
                and source.get('provenance', {}).get('endpoint') != diagnostic.model.client_endpoint()):
            raise ValueError('Different endpoint')
        verify_recovery_protocol(source)
        slop.verify_source()
        task, folder = recovery_target(root, source, args.task, args.checkpoint)
        if (folder / 'candidate.json').is_file():
            return
        require_snapshot_timeouts(folder)
        spec = slop.stage(task, args.checkpoint)
        previous = spec.get('files', {}) if args.checkpoint == 1 else diagnostic.read(folder.parent / str(args.checkpoint - 1) / 'candidate.json')['files']
        if diagnostic.read(folder / 'input.json') != {'requirement': spec['requirement'], 'files': previous}:
            raise ValueError('Saved checkpoint input differs from its public contract or predecessor')
        if recover(folder, task, cached_only=True):
            return
        if not quota_allows():
            raise ValueError('Weekly usage unavailable or exhausted')
        recover(folder, task)
        print(f'AUTHORED {args.task} {args.checkpoint} via delta')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('task')
    parser.add_argument('checkpoint', type=int)
    parser.add_argument('--skill-root', type=Path, default=diagnostic.REPO)
    args = parser.parse_args()
    try:
        recover_run(args)
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
