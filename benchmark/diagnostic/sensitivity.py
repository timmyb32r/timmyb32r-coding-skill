"""Secondary comparison excluding original independently flagged contract/environment cases."""

import argparse
import json
from pathlib import Path

import audit_index
from review_eval import ARMS


def summarize(report, failures):
    uncertain = audit_index.FAILURE_CLASSES['contract_or_fixture_uncertainty'] | audit_index.FAILURE_CLASSES['environment']
    excluded = {key for key, row in failures.items() if row.get('initial_status', row['status']) in uncertain}
    if report['dag_correction_applied']:
        excluded -= {key for key in excluded if key[0] == 'scb-dag-execution'}
    matched = [row for row in report['stage_status'] if all(
        isinstance(row['arms'].get(arm), dict) and row['arms'][arm]['status'] in ('tested', 'invalid_submission') for arm in ARMS)]
    retained = [row for row in matched if (row['task'], row['checkpoint']) not in excluded]
    return {
        'fixed_excluded_stages': len(excluded), 'matched_before': len(matched), 'matched_after': len(retained),
        'excluded_matched': len(matched)-len(retained),
        'green_before': {arm: sum(row['arms'][arm]['green'] is True for row in matched) for arm in ARMS},
        'green_after': {arm: sum(row['arms'][arm]['green'] is True for row in retained) for arm in ARMS},
        'excluded_ids': sorted([list(key) for key in excluded]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('comparison', type=Path)
    args = parser.parse_args()
    _, failures = audit_index.checked_join()
    print(json.dumps(summarize(json.loads(args.comparison.read_text()), failures), indent=2))


if __name__ == '__main__':
    main()
