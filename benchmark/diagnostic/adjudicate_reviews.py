"""Recalculate a frozen review experiment after independently checking rubric gaps."""

import argparse
import copy
import hashlib
import json
from pathlib import Path

from review_eval import ARMS, holdout


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def corrected(cases, assessments, adjudication):
    cases = copy.deepcopy(cases)
    assessments = copy.deepcopy(assessments)
    for case, additions in adjudication['rubric_additions'].items():
        if set(additions) & cases[case]['defects'].keys():
            raise ValueError(f'Adjudication repeats an existing defect in {case}')
        cases[case]['defects'].update(additions)
    for decision in adjudication['claims']:
        arm, case, index = decision['arm'], decision['case'], decision['index']
        finding = assessments[arm][case][index - 1]
        if finding['defect'] is not None or digest(finding) != decision['finding_sha256']:
            raise ValueError(f'Adjudication does not match the saved claim: {arm}/{case}/{index}')
        defect = decision['defect']
        if defect not in cases[case]['defects']:
            raise ValueError(f'Unknown adjudicated defect: {defect}')
        finding['defect'] = defect
    return {arm: holdout.score(cases, assessments[arm]) for arm in ARMS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('assessments', type=Path)
    parser.add_argument('--cases', type=Path, required=True)
    parser.add_argument('--adjudication', type=Path, default=Path(__file__).with_name('review_adjudications.json'))
    args = parser.parse_args()
    cases = holdout.load_cases(args.cases)
    assessments = holdout.load_object(args.assessments)
    adjudication = holdout.load_object(args.adjudication)
    if hashlib.sha256(args.cases.read_bytes()).hexdigest() != adjudication['cases_sha256']:
        parser.error('Different frozen task file')
    print(json.dumps(corrected(cases, assessments, adjudication), indent=2))


if __name__ == '__main__':
    main()
