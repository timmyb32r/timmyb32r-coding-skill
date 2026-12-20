"""Measure public diagnostic coverage without exposing official test identities."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from feedback_report import compare_pair, KNOWN_FAILURES
from feedback_run import pair_directory, read_rows as read_grade_rows
from grade_result import is_green


def _read_optional(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _has_signal(feedback):
    if not feedback:
        return False
    if feedback.get("entry") == "missing" or feedback.get("submission", {}).get("valid") is False:
        return True
    checks = [feedback.get("syntax", {}), feedback.get("import", {}),
              *feedback.get("commands", []), *feedback.get("semantic_witnesses", [])]
    return any(check.get("status") == "caught" for check in checks)


def _red(grade):
    status = grade.get("status")
    if status in KNOWN_FAILURES:
        return True
    if status == "tested":
        return not is_green(grade)
    return None


def summarize(rows):
    coverage = defaultdict(Counter)
    statuses = defaultdict(lambda: defaultdict(Counter))
    transitions = defaultdict(lambda: defaultdict(Counter))
    for row in rows:
        feedback = row["feedback"]
        signal = _has_signal(feedback)
        draft = row["D"]
        red = _red(draft["grade"]) if draft else None
        for profile in (row["profile"], "all"):
            counts = coverage[profile]
            counts["planned"] += 1
            if feedback is None:
                counts["feedback_missing"] += 1
            else:
                counts["feedback_present"] += 1
                counts["signal"] += signal
                for field in ("commands", "semantic_witnesses"):
                    for check in feedback.get(field, []):
                        statuses[profile][field][check["status"]] += 1
            if red is None:
                counts["unknown_draft"] += 1
            elif red:
                counts["red_draft"] += 1
                counts["red_with_signal"] += signal
            else:
                counts["green_draft"] += 1
                counts["green_with_signal"] += signal
            if feedback is not None:
                delta = compare_pair(row["A"], row["B"])
                bucket = transitions[profile]["signal" if signal else "no_signal"]
                bucket[delta["outcome"]] += 1
                bucket["gained_checks"] += len(delta["gained"])
                bucket["lost_checks"] += len(delta["lost"])
                bucket["incomplete_identities"] += not delta["identities_complete"]
    result = {}
    for profile, counts in coverage.items():
        red_count = counts["red_draft"]
        result[profile] = {
            "coverage": dict(counts),
            "red_signal_fraction": counts["red_with_signal"] / red_count if red_count else None,
            "check_statuses": {kind: dict(values) for kind, values in statuses[profile].items()},
            "A_to_B": {kind: dict(values) for kind, values in transitions[profile].items()},
        }
    return result


def read_rows(output):
    for row in read_grade_rows(output):
        key = {field: row[field] for field in ("task_id", "checkpoint", "profile", "repeat")}
        yield {**row, "feedback": _read_optional(pair_directory(output, key) / "feedback.json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(read_rows(args.output)), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
