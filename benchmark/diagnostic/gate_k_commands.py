"""Prepare documented CLI examples using independent, local public inputs."""

import copy

import gate
import gate_j_baseline as baseline


_BACKUP_ARGV = ["--now", "2025-09-10T03:30:00Z", "--schedule", "schedule.yaml",
                "--duration", "1", "--mount", "files"]
_MIGRATE_ARGV = ["rules.json", "/path/to/configs"]
_BACKUP_REQUIREMENT = "Paths relative to"
_MIGRATE_REQUIREMENT = baseline._MIGRATE

_BACKUP_CLIENT = '''
from datetime import datetime
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory(dir=".") as temporary:
    root = Path(temporary).resolve()
    mount = root / "mount"
    mount.mkdir()
    for name in REQUEST["files"]:
        path = mount / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    schedule = root / "schedule.yaml"
    schedule.write_text(json.dumps(REQUEST["schedule"]), encoding="utf-8")
    result = run_cli("--now", REQUEST["now"], "--schedule", str(schedule),
                     "--duration", "1", "--mount", str(mount),
                     expected_returncode=0, report_invocation=True, fixture_root=root)
    try:
        fields = {"SCHEDULE_PARSED": ["event", "timezone", "jobs_total"],
                  "JOB_ELIGIBLE": ["event", "job_id", "kind", "now_local"],
                  "JOB_STARTED": ["event", "job_id", "exclude_count"],
                  "FILE_SELECTED": ["event", "job_id", "path"],
                  "FILE_EXCLUDED": ["event", "job_id", "path", "pattern"],
                  "JOB_COMPLETED": ["event", "job_id", "selected", "excluded"]}
        events = [json.loads(line) for line in result.stdout.splitlines()]
        observed = [{key: event[key] for key in fields[event["event"]]}
                    for event in events if event["event"] in fields]
        for event in observed:
            if event["event"] == "JOB_ELIGIBLE":
                event["now_local"] = datetime.fromisoformat(event["now_local"]).isoformat()
    except (ValueError, KeyError, TypeError):
        observed = None
    check(observed == EXPECTED, EXPECTED, observed, label=LABEL)
'''

_BACKUP_FIXTURE = '''
import argparse
import glob
import json
from pathlib import Path
parser = argparse.ArgumentParser()
for flag in ("now", "schedule", "duration", "mount"):
    parser.add_argument("--" + flag, required=True)
args = parser.parse_args()
mount = Path(args.mount)
schedule = json.loads(Path(args.schedule).read_text())

def emit(event, **details):
    print(json.dumps({"event": event, **details}))

emit("SCHEDULE_PARSED", timezone=schedule["timezone"], jobs_total=len(schedule["jobs"]))
for job in sorted(schedule["jobs"], key=lambda job: job["id"]):
    job_id = job["id"]
    root = mount / job["source"].removeprefix("mount://")
    paths = sorted(path for path in root.rglob("*") if path.is_file())
    emit("JOB_ELIGIBLE", job_id=job_id, kind=job["when"]["kind"], now_local=args.now)
    emit("JOB_STARTED", job_id=job_id, exclude_count=len(job["exclude"]))
    if ALTERNATIVE:
        excluded = {path: pattern for pattern in reversed(job["exclude"]) for path in root.glob(pattern)
                    if path.is_file()}
    else:
        excluded = {Path(path): pattern for pattern in reversed(job["exclude"])
                    for path in glob.glob(str(root / pattern), recursive=True) if Path(path).is_file()}
    for path in paths:
        relative = path.relative_to(root).as_posix()
        shown = path.relative_to(mount).as_posix() if DEFECT == "mount-relative" else relative
        if path in excluded:
            if DEFECT != "omit-excluded":
                emit("FILE_EXCLUDED", job_id=job_id, path=shown, pattern=excluded[path])
        else:
            emit("FILE_SELECTED", job_id=job_id, path=shown)
    emit("JOB_COMPLETED", job_id=job_id, selected=len(paths)-len(excluded), excluded=len(excluded))
'''


def _backup_example(checkpoint, transfer):
    directory, retained, excluded, root_only = ("region", "leaf/catalog.csv", "leaf/cache.dat", "top.md") if transfer else (
        "nested", "leaf/keep.txt", "leaf/skip.tmp", "root.txt")
    excluded_at_root = f"{directory}/{excluded}"
    kept_at_root = f"{directory}/{retained}"
    direct = "direct.cfg"
    direct_at_root = f"{directory}/{direct}"
    recursive_pattern = "**/*." + excluded.rsplit(".", 1)[1]
    destination = "backup://store" if checkpoint >= 3 else "ignored://sink"
    jobs = [{"id": job, "source": source, "exclude": patterns, "destination": destination,
             "when": {"kind": "daily", "at": "03:30"}}
            for job, source, patterns in (("sub", "mount://" + directory, [recursive_pattern]),
                                          ("root", "mount://", [directory + "/*", recursive_pattern]))]
    request = {"files": [root_only, excluded_at_root, kept_at_root, direct_at_root], "now": _BACKUP_ARGV[1],
               "schedule": {"version": 1, "timezone": "UTC", "jobs": jobs}}
    expected = [{"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 2}]
    for job, kept, omitted, count in (
        ("root", [kept_at_root, root_only], {excluded_at_root: recursive_pattern, direct_at_root: directory + "/*"}, 2),
        ("sub", [retained, direct], {excluded: recursive_pattern}, 1),
    ):
        expected.extend([
            {"event": "JOB_ELIGIBLE", "job_id": job, "kind": "daily",
             "now_local": request["now"].replace("Z", "+00:00")},
            {"event": "JOB_STARTED", "job_id": job, "exclude_count": count},
        ])
        for path in sorted([*kept, *omitted]):
            record = {"event": "FILE_SELECTED", "job_id": job, "path": path}
            if path in omitted:
                record.update(event="FILE_EXCLUDED", pattern=omitted[path])
            expected.append(record)
        expected.append({"event": "JOB_COMPLETED", "job_id": job, "selected": len(kept), "excluded": len(omitted)})
    return request, expected


def _backup_deviations(request, expected):
    directory = request["schedule"]["jobs"][0]["source"].removeprefix("mount://")
    mount_paths = copy.deepcopy(expected)
    for event in mount_paths:
        if event.get("job_id") == "sub" and "path" in event:
            event["path"] = directory + "/" + event["path"]
    return [("mount-relative", mount_paths, "Subdirectory paths are incorrectly reported relative to the mount."),
            ("omit-excluded", [event for event in expected if event["event"] != "FILE_EXCLUDED"],
             "Excluded files disappear from the public history.")]


def _backup(checkpoint):
    return baseline._case("k2-backup-command", _BACKUP_REQUIREMENT,
                          "Run the documented backup invocation on two local source roots and compare relative paths and counts.",
                          _BACKUP_CLIENT, _BACKUP_FIXTURE,
                          lambda transfer: _backup_example(checkpoint, transfer), _backup_deviations)


def _migrate():
    client = baseline._MIGRATE_CLIENT.replace("Path(temporary)", "Path(temporary).resolve()").replace(
        "expected_returncode=0", "expected_returncode=0, report_invocation=True, fixture_root=root")
    return baseline._case("k2-migrate-command", _MIGRATE_REQUIREMENT,
                          "Apply the documented positional rules-file and config-directory invocation, checking persisted content and the update event.",
                          client, baseline._MIGRATE_FIXTURE, baseline._migrate_example, baseline._migrate_deviations)


def prepare(task_id, checkpoint, requirements, *, stages=None):
    """Bind documented commands to exact independently prepared replacements.

    Prepared means there is an equivalent client to calibrate. Unresolved rows remain
    visible; they cannot be covered by any other successful scenario.
    """
    if stages is None:
        stages = list(range(1, len(requirements) + 1))
    if (len(stages) != len(requirements) or not stages or stages[-1] != checkpoint
            or list(stages) != sorted(set(stages)) or any(type(stage) is not int or stage < 1 for stage in stages)):
        raise ValueError("Command preparation requires the active public stage history")
    commands, proposals = [], []
    invocations = []
    for rank, spec in enumerate(requirements):
        origin = "current" if rank == len(requirements) - 1 else "prior"
        for entry in gate.extract_invocations(spec):
            gate._merge_invocation(invocations, entry, origin, rank)
    for entry in invocations:
        command = {key: entry[key] for key in ("argv", "origin", "expect", "source")}
        command["checkpoint"] = checkpoint
        command["origin_stage"] = stages[entry["origin_rank"]]
        command["source_stage"] = stages[entry["source_rank"]]
        command["expectation_stage"] = stages[entry["rank"]] if entry["expect"] is not None else None
        commands.append(command)
        if entry["expect"] not in (None, 0):
            command.update(status="unresolved", reason="No prepared equivalent for this exit expectation")
            continue
        if task_id == "scb-file-backup" and entry["argv"] == _BACKUP_ARGV and any(
            _BACKUP_REQUIREMENT in text for text in requirements
        ):
            proposal = _backup(checkpoint)
            replacement = ["--now", _BACKUP_ARGV[1], "--schedule", "${workdir}/schedule.yaml",
                           "--duration", "1", "--mount", "${workdir}/mount"]
            equivalent = "Preserve the documented clock, duration and two source roots; replace the schedule and mount inputs with private local fixtures."
        elif task_id == "scb-migrate-configs" and entry["argv"] == _MIGRATE_ARGV and any(
            _MIGRATE_REQUIREMENT in text for text in requirements
        ):
            proposal = _migrate()
            replacement = ["${workdir}/rules.json", "${workdir}/configs"]
            equivalent = "Supply the required positional paths with a fresh rules file and a config directory; check the resulting file and event."
        else:
            command.update(status="unresolved", reason="No prepared equivalent for this documented argv and requirement")
            continue
        command.update(status="prepared", witness_id=proposal["witness"]["id"],
                       replacement_argv=replacement, expected_returncode=0, equivalence=equivalent)
        proposals.append({**proposal, "improvement": "K2.baseline", "command_binding": dict(command)})
    return {"commands": commands, "proposals": proposals}


def propose(task_id, checkpoint, requirements):
    return prepare(task_id, checkpoint, requirements)["proposals"]
