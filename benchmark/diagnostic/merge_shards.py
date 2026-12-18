"""Merge disjoint or explicitly append-only recovery shards without overwriting evidence."""

import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from compare_full import completed_receipt
from diagnostic import acquire_output_lock, private_output, read, record


def files_under(path):
    if path.is_symlink():
        raise ValueError('Symlink in benchmark receipts')
    result = {}
    for child in path.rglob('*'):
        if child.is_symlink():
            raise ValueError('Symlink in benchmark receipts')
        if child.is_file():
            result[child.relative_to(path)] = hashlib.sha256(child.read_bytes()).hexdigest()
    return result


def same_file(first, second):
    if not first.is_file() or first.is_symlink() or second.is_symlink():
        return False
    return first.read_bytes() == second.read_bytes()


def check_root(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Run root must be a real directory')
    for name in ('tasks', 'blind', 'merged-shards'):
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise ValueError(f'Unsafe receipt directory: {name}')
    for name in ('manifest.json', '.run.lock'):
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f'Unsafe receipt file: {name}')
    return private_output(root)


def copy_receipt(source, destination, scratch):
    destination.parent.mkdir(parents=True, exist_ok=True)
    # An interrupted publication must not leave a temporary file inside a task receipt.
    with tempfile.NamedTemporaryFile(dir=scratch, prefix=".merge-receipt-") as stream:
        with source.open('rb') as original:
            shutil.copyfileobj(original, stream)
        stream.flush()
        os.link(stream.name, destination)


def full_manifest(shard):
    return {key: value for key, value in shard.items()
            if key not in ('task_filter', 'selected_ids')}


def selected_tasks(shard):
    scope = shard['scope']
    declared = {task['id'] for task in shard['tasks']
                if scope is None or task['group'] == scope or (scope == 'host' and task['group'] != 'slop')}
    filters = [set(shard[key]) for key in ('task_filter', 'selected_ids') if shard.get(key) is not None]
    selected = set.intersection(*filters) if filters else set()
    if not selected or not selected <= declared:
        raise ValueError('Shard must declare a valid disjoint task subset')
    return selected


def require_disjoint(target, shard):
    if target == shard or target.is_relative_to(shard) or shard.is_relative_to(target):
        raise ValueError('Run directories must be disjoint')


def initialize(target, shard):
    """Derive a full-scope manifest from a stopped shard, preserving provenance."""
    shard = check_root(shard)
    require_disjoint(target.resolve(), shard)
    if target.is_symlink():
        raise ValueError('Run root must be a real directory')
    if target.exists():
        target = check_root(target)
    else:
        target = private_output(target)
    with ExitStack() as stack:
        stack.enter_context(acquire_output_lock(target))
        stack.enter_context(acquire_output_lock(shard))
        addition = read(shard / 'manifest.json')
        selected_tasks(addition)
        manifest = full_manifest(addition)
        path = target / 'manifest.json'
        if path.exists():
            if read(path) != manifest:
                raise ValueError('Different benchmark manifest')
        else:
            if any(child.name != '.run.lock' for child in target.iterdir()):
                raise ValueError('Cannot initialize a nonempty directory without a manifest')
            record(path, manifest)


def recovery_files(destination, task, contents, existing):
    """Require the complete existing task prefix before allowing any append."""
    if any(contents.get(path) != digest for path, digest in existing.items()):
        raise ValueError(f"Recovery changed or omitted existing task receipt: {task}")
    pending = contents.keys() - existing.keys()
    if any((destination / path).exists() for path in pending):
        raise ValueError(f"Recovery file conflicts with existing receipt directory: {task}")
    return pending


def validate_completed_receipts(target, shard, task, contents, existing, stages):
    for path in contents:
        if path.parts[0].isdigit() and not 1 <= int(path.parts[0]) <= stages:
            raise ValueError(f"Stage outside declared task bounds: {task}/{path.parts[0]}")
        if path.name != "result.json":
            continue
        if len(path.parts) != 2 or not path.parts[0].isdigit():
            raise ValueError(f"Unexpected completed result path: {task}")
        try:
            number = int(path.parts[0])
            if number < 1 or str(number) != path.parts[0]:
                raise ValueError("Invalid stage number")
            receipt = completed_receipt(shard, task, number)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Incomplete or invalid completed result receipt: {task}/{path.parts[0]}") from error
        if receipt is None:
            raise ValueError(f"Incomplete completed result receipt: {task}/{path.parts[0]}")
        if path in existing:
            alias = receipt.result["identity"]
            names = [f"{alias}.json"]
            if receipt.result["second"] is not None:
                names.append(f"{alias}-second.json")
            if any(not same_file(target / "blind" / name, shard / "blind" / name) for name in names):
                raise ValueError(f"Recovery changed or omitted existing blind receipt: {task}")


def merge(target, shard, *, append_recovery=False):
    target, shard = check_root(target), check_root(shard)
    require_disjoint(target, shard)
    with ExitStack() as stack:
        stack.enter_context(acquire_output_lock(target))
        stack.enter_context(acquire_output_lock(shard))
        base, addition = read(target/'manifest.json'), read(shard/'manifest.json')
        if base.get('task_filter') is not None or base.get('selected_ids') is not None:
            raise ValueError('Target must be a full-scope run')
        if full_manifest(base) != full_manifest(addition):
            raise ValueError('Different benchmark manifest')
        selected = selected_tasks(addition)
        individual = [(p, target/'blind'/p.name) for p in (shard/'blind').glob('*')]
        individual += [(p,target/p.name) for p in shard.glob('failure-*.json')]
        for source, destination in individual:
            if source.is_symlink() or not source.is_file() or destination.is_symlink() or (destination.exists() and not same_file(source,destination)):
                raise ValueError('Conflicting or unsafe independent receipt')
            read(source)
        incoming = sorted((shard/'tasks').iterdir()) if (shard/'tasks').exists() else []
        if append_recovery:
            present = {task.name for task in incoming}
            if any((target / "tasks" / task).exists() or (target / "tasks" / task).is_symlink()
                   for task in selected - present):
                raise ValueError("Recovery omitted an existing selected task")
        additions = {}
        snapshots = {}
        stage_limits = {task["id"]: task["stages"] for task in base["tasks"]}
        for task in incoming:
            if not task.is_dir() or task.name not in selected:
                raise ValueError('Unexpected shard task receipt')
            contents = files_under(task)
            snapshots[task.name] = contents
            destination = target/'tasks'/task.name
            if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
                raise ValueError(f'Overlapping or changed task receipt: {task.name}')
            existing = {}
            if destination.exists():
                existing = files_under(destination)
                if not append_recovery and existing != contents:
                    raise ValueError(f'Overlapping or changed task receipt: {task.name}')
            if destination.exists() and append_recovery:
                additions[task.name] = recovery_files(destination, task.name, contents, existing)
            validate_completed_receipts(target, shard, task.name, contents, existing if append_recovery else {}, stage_limits[task.name])
            if task.name in additions:
                additions[task.name] = sorted(additions[task.name], key=lambda path: (path.name == "result.json",
                    int(path.parts[0]) if path.name == "result.json" else 0, path.parts))
        # Copy judges first; a completed task must never appear without its vote.
        for source, destination in individual:
            if not destination.exists():
                copy_receipt(source, destination, target)
        for task in incoming:
            destination = target/'tasks'/task.name
            if task.name in additions:
                # The prefix is immutable. Publish supporting receipts before
                # any new result marker, using atomic exclusive writes.
                for path in additions[task.name]:
                    copy_receipt(task / path, destination / path, target)
            elif not destination.exists():
                destination.parent.mkdir(exist_ok=True)
                with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
                    copied=Path(temp)/'task'
                    shutil.copytree(task,copied)
                    copied.rename(destination)
        digest = hashlib.sha256((shard/'manifest.json').read_bytes()).hexdigest()
        marker = {'manifest_sha256': digest, 'task_filter': sorted(selected),
                  'copied_tasks': [task.name for task in incoming]}
        filename = f'{digest}.json'
        if append_recovery:
            snapshot = hashlib.sha256()
            for task, contents in sorted(snapshots.items()):
                for path, file_digest in sorted(contents.items()):
                    snapshot.update(f'{task}/{path.as_posix()} {file_digest}\n'.encode())
            for source, _ in sorted(individual):
                snapshot.update(f'{source.relative_to(shard).as_posix()} {hashlib.sha256(source.read_bytes()).hexdigest()}\n'.encode())
            marker['recovery_sha256'] = snapshot.hexdigest()
            filename = f"{digest}-recovery-{marker['recovery_sha256']}.json"
        record(target/'merged-shards'/filename, marker)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--initialize', action='store_true', help='create a private full-scope destination from the first shard')
    parser.add_argument('--append-recovery', action='store_true', help='allow an unchanged task receipt prefix to gain new files')
    parser.add_argument('target',type=Path)
    parser.add_argument('shards',type=Path,nargs='+')
    args=parser.parse_args()
    if args.initialize:
        initialize(args.target, args.shards[0])
    for shard in args.shards:
        merge(args.target, shard, append_recovery=args.append_recovery)


if __name__=='__main__':
    main()
