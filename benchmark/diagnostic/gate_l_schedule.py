"""Measure multiple occurrences of one scheduled job through its event history."""

from gate_k_data import _case


_DAILY = "`daily`: triggers at the specified `at` time each day"
_WEEKLY = "`weekly`: triggers at the specified `at` time on the specified `days`"
_WINDOW = "This bound is INCLUSIVE."

_CLIENT = '''
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary)
    mount = root / "mount"
    mount.mkdir()
    (mount / REQUEST["file"]).write_text("one local file", encoding="utf-8")
    schedule = root / "schedule.yaml"
    schedule.write_text(json.dumps(REQUEST["schedule"]), encoding="utf-8")
    observed = {}
    fields = ("JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED", "JOB_COMPLETED")
    start = datetime.fromisoformat(REQUEST["now"])
    for hours in REQUEST["hours"]:
        result = run_cli("--mount", str(mount), "--schedule", str(schedule),
                         "--now", REQUEST["now"], "--duration", str(hours), expected_returncode=0)
        try:
            events = [json.loads(line) for line in result.stdout.splitlines()]
            counts = {job["id"]: [0] * len(fields) for job in REQUEST["schedule"]["jobs"]}
            histories = {job_id: [] for job_id in counts}
            valid = bool(events) and events[0].get("event") == "SCHEDULE_PARSED"
            for event in events:
                kind = event.get("event")
                if kind not in fields:
                    continue
                if kind == "JOB_ELIGIBLE":
                    moment = datetime.fromisoformat(event["now_local"])
                    if moment.tzinfo is None or not start <= moment <= start + timedelta(hours=hours):
                        valid = False
                if kind == "FILE_SELECTED" and event.get("path") != REQUEST["file"]:
                    counts = None
                    break
                if kind == "JOB_COMPLETED" and (event.get("selected"), event.get("excluded")) != (1, 0):
                    counts = None
                    break
                counts[event["job_id"]][fields.index(kind)] += 1
                histories[event["job_id"]].append(kind)
            if counts is not None and any(tuple(history) != fields * counts[job][0]
                                          for job, history in histories.items()):
                valid = False
            observed[str(hours)] = counts if valid else None
        except (ValueError, KeyError, TypeError, AttributeError):
            observed[str(hours)] = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

# Bounded offline scheduler covering the same public commands as the earlier
# simulation, boundary, source-root and mode clients. Importing it is inert.
_FIXTURE = '''
import argparse
from datetime import datetime, timedelta, timezone
import glob
import hashlib
import json
from pathlib import Path
import yaml


def moments(job, start, end):
    if not job.get("enabled", True):
        return []
    when = job["when"]
    if when["kind"] == "once":
        choices = [datetime.fromisoformat(when["at"]).replace(tzinfo=timezone.utc)]
    else:
        hour, minute = map(int, when["at"].split(":"))
        days = {name.lower() for name in when.get("days", [])}
        if ALTERNATIVE:
            choices = []
            moment = start
            while moment <= end:
                if moment.hour == hour and moment.minute == minute:
                    choices.append(moment)
                moment += timedelta(minutes=1)
        else:
            choices = [start.replace(hour=hour, minute=minute) + timedelta(days=index)
                       for index in range((end.date() - start.date()).days + 1)]
        if when["kind"] == "weekly":
            choices = [moment for moment in choices if moment.strftime("%a").lower() in days]
    result = [moment for moment in choices if start <= moment <= end]
    if DEFECT == "exclusive-end" and end > start and when["kind"] != "once":
        result = [moment for moment in result if moment != end]
    if DEFECT == "collapse-occurrences":
        result = result[:1]
    return result


def emit(event, **details):
    print(json.dumps({"event": event, **details}, separators=(",", ":")))


def execute(job, moment, mount):
    job_id = job["id"]
    root = mount / job["source"].removeprefix("mount://")
    paths = sorted(path for path in root.rglob("*") if path.is_file())
    patterns = job.get("exclude", [])
    excluded = {Path(path): pattern for pattern in reversed(patterns)
                for path in glob.glob(str(root / pattern), recursive=True) if Path(path).is_file()}
    emit("JOB_ELIGIBLE", job_id=job_id, kind=job["when"]["kind"],
         now_local="2000-01-01T00:00:00+00:00" if DEFECT == "outside-window" else moment.isoformat())
    emit("JOB_STARTED", job_id=job_id, exclude_count=len(patterns))
    mode = job.get("strategy", {}).get("kind")
    if mode:
        emit("STRATEGY_SELECTED", job_id=job_id, kind=mode)
    for path in paths:
        relative = path.relative_to(root).as_posix()
        if path in excluded:
            emit("FILE_EXCLUDED", job_id=job_id, path=relative, pattern=excluded[path])
            continue
        emit("FILE_SELECTED", job_id=job_id, path=relative)
        action = {"full": "FILE_BACKED_UP", "verify": "FILE_VERIFIED"}.get(mode)
        if action:
            data = path.read_bytes()
            emit(action, job_id=job_id, path=relative, size=len(data),
                 checksum="sha256:" + hashlib.sha256(data).hexdigest())
    emit("JOB_COMPLETED", job_id=job_id, selected=len(paths)-len(excluded), excluded=len(excluded))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--schedule", required=True)
    parser.add_argument("--now", required=True)
    parser.add_argument("--duration", type=int, default=24)
    parser.add_argument("--mount", type=Path, required=True)
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    schedule = yaml.safe_load(Path(args.schedule).read_text())
    start = datetime.fromisoformat(args.now).astimezone(timezone.utc).replace(second=0, microsecond=0)
    end = start + timedelta(hours=args.duration)
    jobs = schedule["jobs"]
    emit("SCHEDULE_PARSED", timezone=schedule.get("timezone", "UTC"), jobs_total=len(jobs))
    for job in sorted(jobs, key=lambda item: item["id"]):
        for moment in moments(job, start, end):
            execute(job, moment, args.mount)


if __name__ == "__main__":
    main()
'''


def _job(name, at, kind="daily", **when):
    return {"id": name, "source": "mount://", "destination": "backup://store",
            "when": {"kind": kind, "at": at, **when}, "exclude": []}


def _example(transfer):
    # Monday, Tuesday, Wednesday. Primary checks one daily job; the separate
    # transfer changes recurrence and adds a second object.
    if transfer:
        jobs = [_job("weekly-note", "18:25", "weekly", days=["Mon", "Wed"]),
                _job("daily-note", "18:25")]
        hours = [0, 23, 24, 47, 48]
        now = "2026-04-06T18:25:00Z"
        counts = [[1, 1], [1, 1], [1, 2], [1, 2], [2, 3]]
        filename = "transfer.txt"
    else:
        jobs = [_job("repeat-note", "09:40")]
        # The end exactly reaches the trigger 1 hour, 25 hours and 49 hours
        # after the start. Shift off and onto each event boundary.
        hours = [0, 1, 24, 25, 48, 49]
        now = "2026-02-11T08:40:00Z"
        counts = [[0], [1], [1], [2], [2], [3]]
        filename = "sample.txt"
    expected = {str(hour): {job["id"]: [count] * 4 for job, count in zip(jobs, row)}
                for hour, row in zip(hours, counts)}
    return {"schedule": {"version": 1, "timezone": "UTC", "jobs": jobs},
            "hours": hours, "now": now, "file": filename}, expected


def _deviations(request, expected):
    collapsed = {hour: {job: [min(count, 1) for count in counts] for job, counts in jobs.items()}
                 for hour, jobs in expected.items()}
    exclusive = {hour: {job: [count - (int(hour) in (1, 25, 49)) for count in counts]
                        for job, counts in jobs.items()} for hour, jobs in expected.items()}
    wrong_time = {hour: None if any(counts[0] for counts in jobs.values()) else jobs
                  for hour, jobs in expected.items()}
    return [("collapse-occurrences", collapsed, "At most one execution is emitted for each recurring job."),
            ("exclusive-end", exclusive, "Daily occurrences at the right boundary of the window are dropped."),
            ("outside-window", wrong_time, "The reported simulation time is outside the simulated interval.")]


def propose(task_id, checkpoint, requirements):
    if (task_id != "scb-file-backup" or checkpoint < 1
            or not all(any(clause in text for text in requirements) for clause in (_DAILY, _WEEKLY, _WINDOW))):
        return []
    controls = ["j0-backup-simulate", "k2-backup-command", "k4a-backup-window"]
    if checkpoint >= 2:
        controls.append("k5-backup-modes")
    return [_case("L4.schedule", "l4-repeated-job", 1, _DAILY,
                  "Compare recurring executions, their boundary inclusion and the file effect on each execution.",
                  _CLIENT, _FIXTURE, _example, _deviations, controls)]
