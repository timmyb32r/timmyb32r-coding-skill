"""Generate review prompts and score validated findings from external runs."""

import argparse
import json
from pathlib import Path
import sys


def parse_object(text, source):
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{source}: duplicate field {key}")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=unique_fields)


def load_object(path):
    return parse_object(path.read_text(encoding="utf-8"), path)


def load_cases(path):
    cases = load_object(path)
    if not isinstance(cases, dict) or not cases:
        raise ValueError("the case manifest must be a nonempty object")
    for case_id, case in cases.items():
        if set(case) != {"task", "defects"} or not case["task"].strip():
            raise ValueError(f"{case_id}: expected a task and defect rubric")
        if not isinstance(case["defects"], dict):
            raise ValueError(f"{case_id}: defects must be an object")
        if any(not isinstance(value, str) or not value.strip() for value in case["defects"].values()):
            raise ValueError(f"{case_id}: each defect needs a nonempty explanation")
    if all(case["defects"] for case in cases.values()):
        raise ValueError("include a case with no defects to measure false alarms")
    return cases


def score(cases, assessments):
    if not isinstance(assessments, dict) or assessments.keys() != cases.keys():
        raise ValueError("provide exactly one assessment per case")
    report = {
        "findings": 0,
        "true_positives": 0,
        "false_positives": 0,
        "duplicate_findings": 0,
        "missed_defects": 0,
        "clean_cases": 0,
        "clean_cases_with_false_alarms": 0,
        "cases": {},
    }
    for case_id, case in cases.items():
        expected = set(case["defects"])
        matched = set()
        false_claims = set()
        duplicates = 0
        findings = assessments[case_id]
        if not isinstance(findings, list):
            raise ValueError(f"{case_id}: findings must be an array, even if empty")
        for finding in findings:
            if not isinstance(finding, dict) or set(finding) != {"finding", "defect", "reason"}:
                raise ValueError(f"{case_id}: every finding needs finding, defect, reason")
            if any(not isinstance(finding[key], str) or not finding[key].strip() for key in ("finding", "reason")):
                raise ValueError(f"{case_id}: each finding and reason must be nonempty")
            defect = finding["defect"]
            if defect is None:
                claim = finding["finding"].strip()
                if claim in false_claims:
                    duplicates += 1
                false_claims.add(claim)
            elif not isinstance(defect, str) or defect not in expected:
                raise ValueError(f"{case_id}: unknown defect {defect!r}")
            elif defect in matched:
                duplicates += 1
            else:
                matched.add(defect)
        report["findings"] += len(findings)
        report["true_positives"] += len(matched)
        false_positives = len(false_claims)
        report["false_positives"] += false_positives
        report["duplicate_findings"] += duplicates
        report["missed_defects"] += len(expected - matched)
        report["clean_cases"] += int(not expected)
        report["clean_cases_with_false_alarms"] += int(not expected and false_positives > 0)
        report["cases"][case_id] = {
            "missed": sorted(expected - matched),
            "false_positives": false_positives,
            "duplicates": duplicates,
        }
    judged_claims = report["findings"] - report["duplicate_findings"]
    defects = report["true_positives"] + report["missed_defects"]
    report["false_discovery_rate"] = report["false_positives"] / judged_claims if judged_claims else None
    report["recall"] = report["true_positives"] / defects if defects else None
    report["clean_case_false_alarm_rate"] = report["clean_cases_with_false_alarms"] / report["clean_cases"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path(__file__).with_name("holdout_cases.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    prompt = commands.add_parser("prompt")
    prompt.add_argument("case")
    scoring = commands.add_parser("score")
    scoring.add_argument("assessment", type=Path)
    args = parser.parse_args()
    try:
        cases = load_cases(args.cases)
        if args.command == "list":
            print("\n".join(cases))
        elif args.command == "prompt":
            if args.case not in cases:
                raise ValueError(f"unknown case {args.case!r}")
            print("Review the change under the stated contract. Report only actionable defects.")
            print("For each finding give the scenario, expected behavior, and observed behavior.")
            print("If there are no defects, respond with an empty list.\n")
            print(cases[args.case]["task"])
        else:
            print(json.dumps(score(cases, load_object(args.assessment)), indent=2))
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
