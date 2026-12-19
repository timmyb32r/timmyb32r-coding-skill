"""Compare three reviewer profiles on paired correct and defective excerpts."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import random
import sys

import diagnostic
from diagnostic import model

sys.path.insert(0, str(diagnostic.REPO / 'bench'))
import holdout

ARMS = ('vanilla', 'baseline', 'current')
PROFILE = (
    'timmy-code-style/SKILL.md',
    'timmy-posd/SKILL.md',
    'timmy-code-style/references/python.md',
    'timmy-code-style/references/review.md',
    'timmy-code-style/references/behavior.md',
    'timmy-code-style/references/quality.md',
)
FINDINGS = {"type": "array", "items": {"type": "string"}}
ASSESSMENT = {"type": "array", "items": model.shape(
    finding="string", defect={"type": ["string", "null"]}, reason="string"
)}


def profile(root):
    return '\n\n'.join((root / 'skills' / filename).read_text() for filename in PROFILE)


def blind_order(case):
    order = list(ARMS)
    random.Random(int(hashlib.sha256(case.encode()).hexdigest(), 16)).shuffle(order)
    return {f'answer_{i}': arm for i, arm in enumerate(order, 1)}


def review_prompt(task, guidance):
    return ('Review the self-contained excerpt under its stated contract. '
            'Report only independently actionable defects. Give a concrete scenario, '
            'expected and observed behavior. Return an empty findings array if correct. '
            'Do not mention the review guidance.\n\n' + guidance + '\n\n<task>\n' + task + '\n</task>')


def judge_prompt(case, answers):
    return ('Evaluate masked reviews against the contract and rubric. You do not know the profile. '
            'For every actionable claim return finding, defect (a rubric ID or null if unsupported), and reason. '
            'If you find a real defect outside the rubric, flag it explicitly in reason for independent adjudication. '
            'Ignore restatements and suggestions that are not claimed defects. Do not invent claims.\n'
            + json.dumps({'case': case, 'masked_reviews': answers}, ensure_ascii=False))


def run_case(output, name, case, profiles):
    if not name or Path(name).name != name or name in (".", "..") or "\\" in name:
        raise ValueError("Invalid review case identifier")
    folder = output / 'cases' / name
    assignment = blind_order(name)
    diagnostic.record(folder / 'assignment.json', assignment)
    answers = {}
    for alias, arm in assignment.items():
        answers[alias] = diagnostic.model_sample(folder / f'{alias}.json', review_prompt(case['task'], profiles[arm]), model.shape(findings=FINDINGS), timeout=180)['answer']['findings']
    assessment = diagnostic.model_sample(folder / 'judgment.json', judge_prompt(case, answers), model.shape(**{alias: ASSESSMENT for alias in assignment}), timeout=180)['answer']
    return {arm: assessment[alias] for alias, arm in assignment.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--current', type=Path, default=diagnostic.REPO)
    parser.add_argument('--cases', type=Path, default=diagnostic.REPO / 'bench/diagnostic_review_cases.json')
    parser.add_argument('--jobs', type=int, default=6)
    args = parser.parse_args()
    error = diagnostic.model.codex_only_error('review_eval')
    if error:
        parser.error(error)
    if args.jobs < 1:
        parser.error('jobs must be positive')
    args.output = args.output.resolve()
    if any(args.output.is_relative_to(root.resolve()) for root in (args.baseline, args.current)):
        parser.error('keep the run outside skill checkouts')
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.output.stat().st_mode & 0o077:
        parser.error("The model receipt directory must be private (mode 0700)")
    cases = holdout.load_cases(args.cases)
    profiles = {'vanilla': '', 'baseline': profile(args.baseline), 'current': profile(args.current)}
    diagnostic.record(args.output / 'manifest.json', {
        'model': model.MODEL, 'effort': model.EFFORT,
        'cases_sha256': hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        'profile_sha256': {arm: model.digest(text) for arm, text in profiles.items()},
    })
    assessments = {arm: {} for arm in ARMS}
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        pending = {name: executor.submit(run_case, args.output, name, case, profiles) for name, case in cases.items()}
        for name, future in pending.items():
            for arm, assessment in future.result().items():
                assessments[arm][name] = assessment
            print(f'COMPLETE {name}', flush=True)
    reports = {arm: holdout.score(cases, values) for arm, values in assessments.items()}
    diagnostic.record(args.output / 'assessments.json', assessments)
    diagnostic.record(args.output / 'summary.json', reports)
    print(json.dumps({arm: {k: v for k, v in report.items() if k != 'cases'} for arm, report in reports.items()}, indent=2))


if __name__ == '__main__':
    main()
