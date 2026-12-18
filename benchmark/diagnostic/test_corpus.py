import copy
from pathlib import Path

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from collections import Counter

import corpus


class CorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = corpus.read_json(corpus.MANIFEST)

    def test_archive_import_rejects_escaping_symlink(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "archive"
            stage = archive / "host/tasks/example/1"
            stage.mkdir(parents=True)
            outside = root / "outside.json"
            outside.write_text("{}")
            (stage / "input.json").symlink_to(outside)
            row = {"task": "example", "checkpoint": 1, "grade": {"status": "tested", "passed": 1, "total": 1},
                   "initial_review": None, "second_review": None,
                   "files": {"outcome": str(stage / "result.json"), "input": str(stage / "input.json")}}
            # Outcome has not been read yet if input comes first.
            row["files"] = {"input": row["files"]["input"], "outcome": row["files"]["outcome"]}
            with self.assertRaisesRegex(ValueError, "escapes archive"):
                corpus.stage_index(row, archive)

    def test_all_failures_and_chain_predecessors_retained(self):
        counts = corpus.validate(self.manifest)
        self.assertEqual(205, counts['official_failure'])
        self.assertEqual(2, counts['invalid_submission'])
        self.assertEqual(85, counts['judge_only'])
        self.assertEqual(174, counts[None])

    def test_omitting_a_failed_stage_is_detected(self):
        modified = copy.deepcopy(self.manifest)
        failed = next(row for row in modified['stages'] if row['regression'] == 'official_failure')
        modified['stages'].remove(failed)
        with self.assertRaisesRegex(ValueError, 'checkpoint sequence'):
            corpus.validate(modified)

    def test_swapping_failure_labels_is_detected(self):
        modified = copy.deepcopy(self.manifest)
        failed = next(row for row in modified['stages'] if row['regression'] == 'official_failure')
        green = next(row for row in modified['stages'] if row['regression'] is None)
        failed['regression'], green['regression'] = green['regression'], failed['regression']
        with self.assertRaises(ValueError):
            corpus.validate(modified)

    def test_verdicts_are_hypotheses_until_verified(self):
        findings = [finding for row in self.manifest['stages']
                    for key in ('primary', 'secondary') for finding in row[key]]
        self.assertEqual(912, len(findings))
        self.assertEqual({'pending': 912}, Counter(finding['verification'] for finding in findings))
        for finding in findings:
            self.assertRegex(finding['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(set(finding['suggested_topics']) <= corpus.TOPICS.keys())

    def test_all_findings_have_traceable_topic_assignment(self):
        findings = [finding for row in self.manifest['stages']
                    for key in ('primary', 'secondary') for finding in row[key]]
        self.assertEqual({'category': 627, 'scenario_and_consequence': 264,
                          'manual_witness_triage': 21}, Counter(f['topic_basis'] for f in findings))
        for finding in findings:
            self.assertTrue(finding['suggested_topics'])
            if finding['topic_basis'] == 'manual_witness_triage':
                self.assertEqual(corpus.WITNESS_TOPICS[finding['sha256']],
                                 (finding['suggested_topics'], finding['topic_rationale']))

    def test_official_failures_without_findings_remain_visible(self):
        self.assertEqual({'python_runtime_mismatch', 'fixture_asserts_recursion_limit'},
                         {row['disposition'] for row in self.manifest['stages']
                          if 'no_judge_finding_for_official_failure' in row['caveats']})
        self.assertEqual(207, sum(row['disposition'] is not None for row in self.manifest['stages']))

    def test_initial_and_second_verdicts_are_separate(self):
        self.assertEqual(847, sum(len(row['primary']) for row in self.manifest['stages']))
        self.assertEqual(65, sum(len(row['secondary']) for row in self.manifest['stages']))

    def test_public_index_contains_no_raw_payloads_or_absolute_home_paths(self):
        serialized = json.dumps(self.manifest, ensure_ascii=False)
        self.assertNotIn('/' + 'Users/', serialized)
        self.assertNotIn(str(Path('/private', 'tmp')) + '/', serialized)
        for row in self.manifest['stages']:
            self.assertEqual({'input', 'candidate', 'test_evidence', 'outcome', 'blind_review'},
                             set(row['artifact_sha256']))
            for key in ('primary', 'secondary'):
                for finding in row[key]:
                    self.assertEqual({'ordinal', 'sha256', 'severity', 'category',
                                      'suggested_topics', 'verification', 'topic_basis', 'topic_rationale'}, set(finding))


if __name__ == '__main__':
    unittest.main()
