"""M7 transfer of boundary multiplicity to independently scheduled job identities."""

import gate_l_schedule
from gate_k_data import _case

_DAILY = gate_l_schedule._DAILY
_WEEKLY = gate_l_schedule._WEEKLY
_WINDOW = gate_l_schedule._WINDOW
_EXECUTION = 'For every file in the source directory tree:'

_CLIENT = '''
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile

fields = {"SCHEDULE_PARSED": ("event", "timezone", "jobs_total"),
          "JOB_ELIGIBLE": ("event", "kind"),
          "JOB_STARTED": ("event", "exclude_count"),
          "FILE_SELECTED": ("event", "path"),
          "FILE_EXCLUDED": ("event", "path", "pattern"),
          "JOB_COMPLETED": ("event", "selected", "excluded")}


def history(stdout, start, end):
    events = [json.loads(line) for line in stdout.splitlines()]
    if not events or events[0]["event"] != "SCHEDULE_PARSED":
        return None
    summary = {key: events[0][key] for key in fields["SCHEDULE_PARSED"]}
    jobs = {job["id"]: [] for job in REQUEST["schedule"]["jobs"]}
    for event in events[1:]:
        kind = event["event"]
        if kind == "JOB_ELIGIBLE":
            reported = datetime.fromisoformat(event["now_local"].replace("Z", "+00:00"))
            if reported.tzinfo is None or not start <= reported <= end:
                return None
        if kind == "SCHEDULE_PARSED":
            return None
        jobs[event["job_id"]].append({key: event[key] for key in fields[kind]})
    return {"schedule": summary, "jobs": jobs}


with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    mount = root / "mount"
    mount.mkdir()
    for filename in REQUEST["files"]:
        (mount / filename).write_text(filename, encoding="utf-8")
    schedule = root / "schedule.yaml"
    schedule.write_text(json.dumps(REQUEST["schedule"]), encoding="utf-8")
    observed = {}
    start = datetime.fromisoformat(REQUEST["now"].replace("Z", "+00:00"))
    for hours in REQUEST["hours"]:
        result = run_cli("--schedule", str(schedule), "--mount", str(mount), "--now", REQUEST["now"],
                         "--duration", str(hours), expected_returncode=0)
        try:
            observed[str(hours)] = history(result.stdout, start, start + timedelta(hours=hours))
        except (ValueError, KeyError, TypeError, AttributeError):
            observed[str(hours)] = None
    def difference():
        for hours, expected in EXPECTED.items():
            actual = observed[hours]
            if actual is None or actual["schedule"] != expected["schedule"]:
                return ({"hours": hours, "schedule": expected["schedule"]},
                        {"hours": hours, "schedule": actual["schedule"] if actual else None})
            for job, wanted in expected["jobs"].items():
                received = actual["jobs"][job]
                if received == wanted:
                    continue
                index = next((i for i, (left, right) in enumerate(zip(wanted, received)) if left != right),
                             min(len(wanted), len(received)))
                def cell(rows):
                    return {"hours": hours, "job": job, "length": len(rows), "index": index,
                            "event": rows[index] if index < len(rows) else None}
                return cell(wanted), cell(received)
        return None, None

    wanted, actual = difference()
    check(wanted == actual, wanted, actual, label=LABEL)
'''

# Preserve the existing simulation, timing, filtering and strategy behavior.
# Introduce defects only in dispatch when several jobs share a trigger time.
_DISPATCH = '''    patterns_by_moment = {}
    for job in sorted(jobs, key=lambda item: item["id"]):
        for moment in moments(job, start, end):
            if DEFECT == "merge-job-identities" and moment in patterns_by_moment:
                continue
            first_patterns = patterns_by_moment.setdefault(moment, job.get("exclude", []))
            selected_job = {**job, "exclude": first_patterns} if DEFECT == "share-exclusions" else job
            execute(selected_job, moment, args.mount)
'''
_FIXTURE = gate_l_schedule._FIXTURE.replace('''    for job in sorted(jobs, key=lambda item: item["id"]):
        for moment in moments(job, start, end):
            execute(job, moment, args.mount)
''', _DISPATCH)


def _execution(kind, paths, excluded):
    events = [{'event': 'JOB_ELIGIBLE', 'kind': kind},
              {'event': 'JOB_STARTED', 'exclude_count': len(excluded)}]
    for path in sorted(paths):
        if path in excluded:
            events.append({'event': 'FILE_EXCLUDED', 'path': path, 'pattern': path})
        else:
            events.append({'event': 'FILE_SELECTED', 'path': path})
    events.append({'event': 'JOB_COMPLETED', 'selected': len(paths) - len(excluded), 'excluded': len(excluded)})
    return events


def _example(checkpoint, transfer):
    first, second, earlier = ('bird', 'deer', 'elk') if transfer else ('alpha', 'beta', 'gamma')
    left, right = ('catalog.csv', 'inventory.txt') if transfer else ('memo.tmp', 'note.txt')
    # Monday to Tuesday. The left edge is a distinct job, and the next
    # hour contains two different job identities at the same instant.
    start, boundary = ('16:50', '17:50') if transfer else ('09:00', '10:00')
    destination = 'backup://store' if checkpoint >= 3 else 'ignored://sink'
    kind = 'weekly' if transfer else 'daily'
    jobs = [
        {'id': name, 'source': 'mount://', 'destination': destination, 'when': when, 'exclude': exclude}
        for name, when, exclude in [
            (second, {'kind': kind, 'at': boundary, **({'days': ['Mon']} if transfer else {})}, [right]),
            (earlier, {'kind': 'daily', 'at': start}, []),
            (first, {'kind': 'daily', 'at': boundary}, [left]),
        ]]
    hours = [0, 1, 24, 25]
    counts = [(0, 0, 1), (1, 1, 1), (1, 1, 2), (2, 1 if transfer else 2, 2)]
    paths = [left, right]
    sequences = {first: _execution('daily', paths, [left]), second: _execution(kind, paths, [right]),
                 earlier: _execution('daily', paths, [])}
    summary = {'event': 'SCHEDULE_PARSED', 'timezone': 'UTC', 'jobs_total': 3}
    expected = {str(hour): {'schedule': summary, 'jobs': {name: sequences[name] * count
                    for name, count in zip((first, second, earlier), multiplicities)}}
                for hour, multiplicities in zip(hours, counts)}
    return {'schedule': {'version': 1, 'timezone': 'UTC', 'jobs': jobs}, 'files': paths,
            'hours': hours, 'now': f'2026-04-06T{start}:00Z'}, expected


def _deviations(request, expected):
    second, _, first = request['schedule']['jobs']
    missing = {hour: {**snapshot, 'jobs': {**snapshot['jobs'], second['id']: []}}
               for hour, snapshot in expected.items()}
    wrong_selection = _execution(second['when']['kind'], request['files'], first['exclude'])
    shared = {hour: {**snapshot, 'jobs': {**snapshot['jobs'], second['id']: wrong_selection * (
                len(snapshot['jobs'][second['id']]) // len(wrong_selection))}}
              for hour, snapshot in expected.items()}
    return [('merge-job-identities', missing, 'Only the first job at a shared trigger time is dispatched.'),
            ('share-exclusions', shared, 'Coincident jobs reuse the first dispatched job’s selection rules.')]


def propose(task_id, checkpoint, requirements):
    if task_id != 'scb-file-backup' or checkpoint < 1:
        return []
    if not all(any(quote in specification for specification in requirements)
               for quote in (_DAILY, _WEEKLY, _WINDOW, _EXECUTION)):
        return []
    controls = ['j0-backup-simulate', 'k2-backup-command', 'k4a-backup-window',
                'j3-backup-source-paths', 'l4-repeated-job']
    if checkpoint >= 2:
        controls.append('k5-backup-modes')
    proposal = _case('M7.transfer', 'm7-backup-coincident-jobs', 1, _DAILY,
                     'Compare separate recurring job histories and their individual file effects at coincident boundaries.',
                     _CLIENT, _FIXTURE, lambda transfer: _example(checkpoint, transfer), _deviations, controls)
    # Both mutations first diverge on the second identity at the one-hour
    # inclusive boundary. The lost job differs at event 0 and shared
    # exclusions differ at event 2, the first file decision.
    second_job = proposal['public_input']['schedule']['jobs'][0]['id']
    for mutation in proposal['calibration']['mutations']:
        fact = mutation['fact']
        index = 0 if mutation['id'] == 'merge-job-identities' else 2
        for side in ('expected', 'observed'):
            rows = fact[side]['1']['jobs'][second_job]
            fact[side] = {'hours': '1', 'job': second_job, 'length': len(rows), 'index': index,
                          'event': rows[index] if index < len(rows) else None}
    return [proposal]
