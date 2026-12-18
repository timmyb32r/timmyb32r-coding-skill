"""Validate and export repair tasks. Never execute submitted code."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "tests" / "practice"


def case_id(task):
    return sha256(task["input"].encode()).hexdigest()[:10]


def load_unique(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"{path.name}: duplicate {key}")
            result[key] = value
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def validate_cases(cases, rule_ids, *, full=True):
    if not cases or set(cases) - rule_ids or (full and rule_ids - set(cases)):
        raise ValueError("Check coverage against tools/rules.toml")
    indexed = {}
    seen = set()
    for rule_id, tasks in cases.items():
        if (
            not isinstance(tasks, list)
            or not 1 <= len(tasks) <= 4
            or (full and len(tasks) != 4)
        ):
            raise ValueError(f"{rule_id}: check task count")
        for task in tasks:
            if set(task) != {"input", "expect"} or not all(
                isinstance(value, str) and value.strip() for value in task.values()
            ):
                raise ValueError(f"{rule_id}: expected context and criterion")
            normalized = " ".join(task["input"].split())
            key = case_id(task)
            if normalized in seen or key in indexed:
                raise ValueError(f"{rule_id}: duplicate task {key}")
            if "\n" not in task["input"] or task["expect"] in task["input"]:
                raise ValueError(f"{rule_id}: separate the code from the rubric")
            seen.add(normalized)
            indexed[key] = (rule_id, task)
    return indexed


def loss_cases():
    manifest = load_unique(ROOT / "bench/losses.json")
    cases = manifest["examples"]
    for suite in ("synthetic", "history"):
        tasks = load_unique(SUITE / f"{suite}.json")
        for reference in manifest[suite]:
            rule, _, number = reference.partition(".")
            position = int(number)
            if rule not in tasks or not 1 <= position <= len(tasks[rule]):
                raise ValueError(f"{suite}: unknown task {reference}")
            cases.setdefault(rule, []).append(tasks[rule][position - 1])
    return cases


def blind(indexed):
    return {key: task["input"] for key, (_, task) in sorted(indexed.items())}


def judging_packet(indexed, answers):
    if answers.keys() != indexed.keys():
        raise ValueError("Provide exactly one answer per task")
    packet = {}
    for key, (_, task) in indexed.items():
        if not isinstance(answers[key], str) or not answers[key].strip():
            raise ValueError(f"{key}: empty solution")
        packet[key] = {**task, "answer": answers[key]}
    return packet


def score(indexed, results):
    if results.keys() != indexed.keys():
        raise ValueError("Provide exactly one judgment per task")
    failures = []
    for key, item in results.items():
        if (
            set(item) != {"pass", "reason"}
            or type(item["pass"]) is not bool
            or not isinstance(item["reason"], str)
            or not item["reason"].strip()
        ):
            raise ValueError(f"{key}: invalid judgment")
        if not item["pass"]:
            failures.append(key)
    return {
        "total": len(results),
        "passed": len(results) - len(failures),
        "failed": failures,
    }


def revisions(indexed, answers, judgments):
    packets = judging_packet(indexed, answers)
    failures = score(indexed, judgments)["failed"]
    return {
        key: {
            "input": packets[key]["input"],
            "answer": packets[key]["answer"],
            "feedback": judgments[key]["reason"],
        }
        for key in failures
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "blind", "judge", "score", "retry"))
    parser.add_argument("--rule")
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument(
        "--losses", action="store_true", help="repeat the 43 repair regressions"
    )
    suite.add_argument(
        "--regressions", action="store_true", help="use additional repair regressions"
    )
    suite.add_argument(
        "--archive", action="store_true", help="use anonymized historical scenarios"
    )
    parser.add_argument(
        "--file", type=Path, help="answers for judge, judgments for score"
    )
    parser.add_argument("--judgments", type=Path, help="review results for retry")
    args = parser.parse_args()
    rules = tomllib.loads((ROOT / "tools/rules.toml").read_text(encoding="utf-8"))
    if args.losses:
        cases = loss_cases()
    elif args.regressions:
        cases = load_unique(SUITE / "regressions.json")
    else:
        filename = "history.json" if args.archive else "synthetic.json"
        cases = load_unique(SUITE / filename)
    indexed = validate_cases(cases, rules.keys(), full=not (args.losses or args.regressions))
    if args.rule:
        indexed = {key: pair for key, pair in indexed.items() if pair[0] == args.rule}
        if not indexed:
            parser.error("no tasks for this rule")
    if args.action == "check":
        result = {
            "rules": len({pair[0] for pair in indexed.values()}),
            "tasks": len(indexed),
        }
    elif args.action == "blind":
        result = blind(indexed)
    elif args.action == "retry":
        if not args.file or not args.judgments:
            parser.error("retry needs --file with answers and --judgments")
        result = revisions(indexed, load_unique(args.file), load_unique(args.judgments))
    elif not args.file:
        parser.error("--file is required for judge and score")
    elif args.action == "judge":
        result = judging_packet(indexed, load_unique(args.file))
    else:
        result = score(indexed, load_unique(args.file))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.action == "score" and result["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
