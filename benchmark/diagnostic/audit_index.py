"""Join independent audit decisions to the original immutable diagnostic index."""

from collections import Counter
import json
from pathlib import Path


ROOT = Path(__file__).parent


def load(name):
    return json.loads((ROOT / name).read_text())


def stage_key(row):
    return row['task'], row['checkpoint']


def finding_key(row):
    return (*stage_key(row), row['review'], row['ordinal'])


def checked_join():
    corpus = load('corpus.json')
    expected_findings = {
        (*stage_key(stage), review, finding['ordinal']): finding['sha256']
        for stage in corpus['stages'] if stage['regression'] == 'judge_only'
        for review in ('primary', 'secondary') for finding in stage[review]
    }
    decisions = {}
    for name in ('judge_witnesses.json', 'judge_host_annotations.json', 'judge_slop_annotations.json'):
        for row in load(name)['annotations']:
            key = finding_key(row)
            if expected_findings.get(key) != row['finding_sha256']:
                raise ValueError(f'Finding does not match the archived index: {key}')
            previous = decisions.get(key)
            if previous is not None and previous['reproduction_scope'] != 'not_independently_reviewed':
                raise ValueError(f'Finding was audited twice: {key}')
            decisions[key] = row
    if decisions.keys() != expected_findings.keys() or any(row['reproduction_scope'] == 'not_independently_reviewed' for row in decisions.values()):
        raise ValueError('Some judge-only findings still lack an independent audit disposition')

    expected_failures = {stage_key(row): row for row in corpus['stages'] if row['regression'] in ('official_failure', 'invalid_submission')}
    failures = {}
    sources = (load('host_audit/annotations.json'), load('failed_slop_annotations.json')['annotations'],
               [{**row, 'status': row['disposition']} for row in load('failed_slop_group1_annotations.json')['stages']])
    for rows in sources:
        for row in rows:
            key = stage_key(row)
            if key in failures or key not in expected_failures:
                raise ValueError(f'Duplicate or unknown failed stage: {key}')
            if row['grade_sha256'] != expected_failures[key]['artifact_sha256']['test_evidence']:
                raise ValueError(f'Grade does not match the archived index: {key}')
            failures[key] = row
    if failures.keys() != expected_failures.keys():
        raise ValueError('Failed-stage audit is incomplete')
    unresolved = {key for key, row in failures.items() if row['status'] == 'official_mismatch'}
    refined = set()
    for name in ('deep_slop_audit_a.json', 'deep_slop_audit_b.json'):
        for row in load(name)['annotations']:
            key = stage_key(row)
            if (key not in unresolved or key in refined
                    or row.get('original_status', row.get('prior_status')) != 'official_mismatch'
                    or row['grade_sha256'] != expected_failures[key]['artifact_sha256']['test_evidence']):
                raise ValueError(f'Invalid deep-audit evidence: {key}')
            if row.get('candidate_sha256') is not None and row['candidate_sha256'] != expected_failures[key]['artifact_sha256']['candidate']:
                raise ValueError(f'Deep audit inspected a different candidate: {key}')
            failures[key] = {**failures[key], 'initial_status': failures[key]['status'], **row}
            refined.add(key)
    if refined != unresolved:
        raise ValueError('Deep audit has omissions')
    return decisions, failures


# Preserve original audit dispositions while aggregating comparable evidence classes.
FAILURE_CLASSES = {
    'confirmed_candidate_defect': {'implementation_defect', 'candidate_defect_confirmed', 'candidate_failure_confirmed'},
    'mixed_candidate_or_contract': {
        'mixed', 'mixed_candidate_and_fixture', 'candidate_failure_with_possible_error_precedence_ambiguity',
        'mixed_candidate_and_force_flag_contract_ambiguity', 'mixed_possible_fixture_and_diagnostic_contract',
        'mixed_fixture_and_confirmed_candidate_failure', 'mixed_candidate_classification_and_representation_ambiguity',
        'candidate_failure_with_possible_contract_ambiguity', 'candidate_failure_with_possible_startup_policy_and_fixture_ambiguity',
        'mixed_candidate_and_contract_ambiguity', 'mixed_runtime_fixture_and_candidate_failure',
        'mixed_candidate_and_diagnostic_contract_ambiguity', 'candidate_failure_with_possible_discovery_fixture_ambiguity',
    },
    'contract_or_fixture_uncertainty': {'underspecified_contract', 'contradictory_contract', 'contract_or_fixture_conflict',
        'fixture_storage_assumption', 'possible_source_contract_conflict', 'possible_diagnostic_fixture_contract_conflict'},
    'environment': {'runner_environment', 'environment_interference'},
    'submission_boundary': {'submission_boundary'},
    'unresolved_official_mismatch': {'official_mismatch'},
}


def grouped_failures(failures):
    by_status = {status: category for category, statuses in FAILURE_CLASSES.items() for status in statuses}
    if len(by_status) != sum(map(len, FAILURE_CLASSES.values())):
        raise ValueError('Audit status belongs to several evidence classes')
    return Counter(by_status[row['status']] for row in failures.values())


def main():
    decisions, failures = checked_join()
    print(json.dumps({
        'judge_only_findings': len(decisions), 'judge_status': Counter(row['status'] for row in decisions.values()),
        'failed_stages': len(failures), 'failed_status': Counter(row['status'] for row in failures.values()),
        'failed_evidence_classes': grouped_failures(failures),
    }, indent=2))


if __name__ == '__main__':
    main()
