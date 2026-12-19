import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import diagnostic
import repair_replay


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def make_corpus():
    task = {'id': 'chain', 'group': 'slop', 'name': 'small', 'lang': 'python', 'stages': 3}
    return {'tasks': [task], 'model': 'model', 'effort': 'medium', 'stages': [
        {'task': 'chain', 'checkpoint': number, 'source': 'slop',
         'regression': kind, 'grade': {'total': 4}}
        for number, kind in [(1, None), (2, 'official_failure'), (3, 'official_failure')]
    ]}


def make_run(root, corpus):
    manifest = {'arm': 'baseline', 'skill_sha': 'sha', 'skill_digest': 'digest',
                'tasks': corpus['tasks'], 'model': corpus['model'], 'effort': corpus['effort'],
                'scope': 'slop'}
    write(root / 'manifest.json', manifest)
    previous = {'main.py': 'starter'}
    for number, passed in [(1, 4), (2, 1), (3, 4)]:
        folder = root / 'tasks' / 'chain' / str(number)
        write(folder / 'input.json', {'requirement': f'contract {number}', 'files': previous})
        previous = {'main.py': f'candidate {number}'}
        write(folder / 'candidate.json', {'files': previous, 'invalid': None})
        write(folder / 'grade.json', {'status': 'tested', 'passed': passed, 'total': 4,
                                      'log': 'HIDDEN TEST DETAIL', 'environment': 'image'})


class FakeAdapter:
    def __init__(self):
        self.grades = []

    def stage(self, task, number):
        return {'requirement': f'contract {number}', 'files': {}}

    def grade(self, task, number, files):
        self.grades.append(files)
        return {'status': 'tested', 'passed': 2 if files['main.py'] == 'repair one' else 4,
                'total': 4, 'log': 'HIDDEN TEST DETAIL', 'environment': 'image'}


class RepairReplayTests(unittest.TestCase):
    def setUp(self):
        self._client = patch.object(diagnostic.model, "CLIENT", "codex")
        self._client.start()
        self.addCleanup(self._client.stop)
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'source'
        self.output = self.root / 'output'
        self.output.mkdir(mode=0o700)
        self.corpus = make_corpus()
        make_run(self.source, self.corpus)
        self.selection = repair_replay.source_selection(self.corpus, [self.source])
        self.entry = self.selection['stages'][0]
        self.task = self.corpus['tasks'][0]
        self.adapter = FakeAdapter()
        self.guard = repair_replay.QuotaGuard(100, usage=lambda: 0)

    def test_selects_saved_failures_with_full_ancestry(self):
        self.assertEqual(['repair', 'source_green'], [stage['selection'] for stage in self.selection['stages']])
        self.assertEqual(2, len(self.entry['lineage']))
        self.assertEqual(2, self.entry['checkpoint'])
        material = repair_replay.public_material(self.adapter, self.task, self.entry)
        self.assertIn('contract 1', material['requirement'])
        self.assertIn('contract 2', material['requirement'])
        self.assertEqual({'main.py': 'candidate 2'}, material['files'])
        self.assertNotIn('HIDDEN', json.dumps(material))

    def test_partial_source_selection_does_not_expand_on_resume(self):
        path = self.source / 'tasks/chain/3/grade.json'
        grade = diagnostic.read(path)
        path.unlink()
        frozen = repair_replay.source_selection(self.corpus, [self.source])
        self.assertEqual('source_missing', frozen['stages'][1]['selection'])
        write(path, grade)
        expanded = repair_replay.source_selection(self.corpus, [self.source])
        self.assertEqual('source_green', expanded['stages'][1]['selection'])
        self.assertEqual(frozen, repair_replay.preserve_selection(expanded, frozen))
        first = self.source / 'tasks/chain/2/grade.json'
        changed = diagnostic.read(first)
        changed['log'] = 'edited'
        write(first, changed)
        with self.assertRaisesRegex(ValueError, 'Source receipt changed'):
            repair_replay.preserve_selection(repair_replay.source_selection(self.corpus, [self.source]), frozen)

    def test_detects_tampered_source_receipt(self):
        path = self.source / 'tasks/chain/1/candidate.json'
        write(path, {'files': {'main.py': 'different'}, 'invalid': None})
        with self.assertRaisesRegex(ValueError, 'ancestry changed'):
            repair_replay.public_material(self.adapter, self.task, self.entry)
        new = repair_replay.source_selection(self.corpus, [self.source])
        self.assertEqual('source_missing', new['stages'][0]['selection'])

    def test_detects_tampered_grade_receipt(self):
        path = self.source / 'tasks/chain/2/grade.json'
        grade = diagnostic.read(path)
        grade['log'] = 'updated'
        write(path, grade)
        with self.assertRaisesRegex(ValueError, 'grade receipt changed'):
            repair_replay.public_material(self.adapter, self.task, self.entry)

    def test_explicit_all_failed_considers_regressions_outside_historical_subset(self):
        path = self.source / 'tasks/chain/1/grade.json'
        grade = diagnostic.read(path)
        grade['passed'] = 1
        write(path, grade)
        default = repair_replay.source_selection(self.corpus, [self.source])
        expanded = repair_replay.source_selection(self.corpus, [self.source], ['chain'], all_failed=True)
        self.assertEqual([2, 3], [stage['checkpoint'] for stage in default['stages']])
        self.assertEqual([1, 2, 3], [stage['checkpoint'] for stage in expanded['stages']])
        self.assertEqual('repair', expanded['stages'][0]['selection'])
        with self.assertRaisesRegex(ValueError, 'Unknown task'):
            repair_replay.selected_targets(self.corpus, ['other'])

    def test_empty_invalid_candidate_is_not_counted_as_repair(self):
        folder = self.source / 'tasks/chain/2'
        write(folder / 'candidate.json', {'files': {}, 'invalid': 'invalid'})
        write(folder / 'grade.json', {'status': 'invalid_submission', 'log': 'invalid'})
        selected = repair_replay.source_selection(self.corpus, [self.source])
        self.assertEqual('source_no_candidate', selected['stages'][0]['selection'])

    def test_review_round_uses_public_feedback_only_and_never_mutates_source(self):
        original = {path: path.read_bytes() for path in self.source.rglob('*.json')}
        verdict = {'findings': [{'severity': 'major', 'category': 'contract', 'location': 'main.py',
                                 'scenario': 'input is empty', 'consequence': 'incorrect output',
                                 'minimal_change': 'untrusted proposed patch'}], 'strength': 'simple'}
        empty = {'findings': [], 'strength': ''}
        author_materials = []
        reviewer_grades = []

        def writer(folder, task, material):
            author_materials.append(material)
            return {'main.py': 'repair one' if len(author_materials) == 1 else 'repair two'}, None

        def reviewer(path, material, files, grade, second=False):
            reviewer_grades.append(grade)
            answer = verdict if second else empty
            diagnostic.record(path, {'answer': answer})
            return answer

        with patch.object(diagnostic, 'write', side_effect=writer), patch.object(diagnostic, 'review', side_effect=reviewer):
            repair_replay.repair_stage(self.adapter, self.task, self.entry, self.output, self.guard, 1)
            repair_replay.repair_stage(self.adapter, self.task, self.entry, self.output, self.guard, 1)
        self.assertEqual(2, len(author_materials))
        self.assertEqual({'main.py': 'candidate 2'}, author_materials[0]['files'])
        self.assertEqual({'main.py': 'repair one'}, author_materials[1]['files'])
        self.assertNotIn('independent_feedback', author_materials[0])
        self.assertEqual('input is empty', author_materials[1]['independent_feedback']['findings'][0]['scenario'])
        self.assertNotIn('minimal_change', author_materials[1]['independent_feedback']['findings'][0])
        self.assertNotIn('HIDDEN', json.dumps(author_materials))
        self.assertEqual({'status': 'withheld'}, reviewer_grades[1])
        self.assertIn('HIDDEN', reviewer_grades[0]['log'])
        self.assertEqual(original, {path: path.read_bytes() for path in self.source.rglob('*.json')})
        folder = self.output / 'tasks/chain/2'
        self.assertEqual('failed', diagnostic.read(folder / 'round-0/evaluation.json')['outcome'])
        self.assertEqual('passed', diagnostic.read(folder / 'result.json')['outcome'])
        write(self.output / 'manifest.json', {'source': self.selection, 'repair_arm': 'current',
                                             'mode': 'independent_per_stage_repair', 'review_rounds': 1})
        report = repair_replay.report(self.output)
        self.assertEqual({'failed': 1}, report['first_repair'])
        self.assertEqual({'passed': 1}, report['final_after_optional_review'])
        self.assertEqual({'failed->passed': 1}, report['transitions'])

        final_path = folder / 'result.json'
        final = diagnostic.read(final_path)
        final_path.unlink()
        self.assertEqual({'pending': 1}, repair_replay.report(self.output)['final_after_optional_review'])
        write(final_path, final)

        grade_path = folder / 'round-1/grade.json'
        original_grade = diagnostic.read(grade_path)
        write(grade_path, {**original_grade, 'passed': 0})
        with self.assertRaisesRegex(ValueError, 'evaluation differs from official grade'):
            repair_replay.report(self.output)
        write(grade_path, original_grade)

        alias = diagnostic.read(folder / 'round-1/anonymous.json')['id']
        blind_path = self.output / 'blind' / f'{alias}-audit.json'
        original_blind = diagnostic.read(blind_path)
        write(blind_path, {'answer': verdict})
        with self.assertRaisesRegex(ValueError, 'audit differs from blind receipt'):
            repair_replay.report(self.output)
        write(blind_path, original_blind)

        write(final_path, {**final, 'outcome': 'failed'})
        with self.assertRaisesRegex(ValueError, 'Final repair outcome differs'):
            repair_replay.report(self.output)

    def test_report_rejects_grades_claimed_only_by_summary_markers(self):
        write(self.output / 'manifest.json', {'source': self.selection, 'repair_arm': 'current',
                                             'mode': 'independent_per_stage_repair', 'review_rounds': 0})
        folder = self.output / 'tasks/chain/2'
        write(folder / 'round-0/evaluation.json', {'outcome': 'passed'})
        write(folder / 'result.json', {'outcome': 'passed', 'last_round': 0})
        with self.assertRaisesRegex(ValueError, 'Incomplete repair evidence'):
            repair_replay.report(self.output)

    def test_manual_client_skips_the_codex_quota(self):
        manual = repair_replay.QuotaGuard(100, usage=lambda: (_ for _ in ()).throw(AssertionError()))
        with patch.object(diagnostic.model, 'quota_managed', return_value=False):
            self.assertTrue(manual.available())
            self.assertTrue(manual.available())

    def test_source_roots_reject_another_client_or_endpoint(self):
        import regressions
        from tempfile import TemporaryDirectory
        corpus = make_corpus()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            make_run(root, corpus)
            with patch.object(diagnostic.model, 'CLIENT', 'deepclaude'), \
                    patch.object(diagnostic.model, 'client_endpoint', return_value='https://a.test/anthropic'):
                with self.assertRaisesRegex(ValueError, 'client'):
                    regressions.roots_by_task(corpus, [root])
            (root / 'manifest.json').write_text(json.dumps({
                'arm': 'baseline', 'skill_sha': 'sha', 'skill_digest': 'digest',
                'tasks': corpus['tasks'], 'model': corpus['model'], 'effort': corpus['effort'],
                'scope': 'slop', 'client': 'deepclaude',
                'provenance': {'endpoint': 'https://b.test/anthropic'}}))
            with patch.object(diagnostic.model, 'CLIENT', 'deepclaude'), \
                    patch.object(diagnostic.model, 'client_endpoint', return_value='https://a.test/anthropic'):
                with self.assertRaisesRegex(ValueError, 'endpoint'):
                    regressions.roots_by_task(corpus, [root])

    def test_run_rejects_model_mismatch_with_corpus(self):
        with patch.object(diagnostic.model, "MODEL", "other"):
            with self.assertRaisesRegex(ValueError, "pinned corpus"):
                repair_replay.run(make_corpus(), {"stages": []}, [self.source], object())

    def test_rate_limit_stops_only_manual_clients(self):
        queue = [(self.adapter, self.task, self.entry)]
        for managed, expected in ((True, 1), (False, 2)):
            guard = repair_replay.QuotaGuard(100, usage=lambda: 0)
            with self.subTest(managed=managed), \
                    patch.object(repair_replay, 'repair_stage',
                                 side_effect=RuntimeError('HTTP 429 rate limit exceeded')), \
                    patch.object(diagnostic, 'record', return_value=None), \
                    patch.object(diagnostic.model, 'quota_managed', return_value=managed):
                status = repair_replay.schedule(queue, self.output, guard, 2, 0)
            self.assertEqual(expected, status)

    def test_quota_block_prevents_paid_call_and_saved_candidate_resumes(self):
        blocked = repair_replay.QuotaGuard(100, usage=lambda: None)
        with patch.object(diagnostic.model, 'quota_managed', return_value=True), \
                patch.object(diagnostic, 'write') as writer, patch.object(diagnostic, 'review') as reviewer:
            repair_replay.repair_stage(self.adapter, self.task, self.entry, self.output, blocked, 0)
            writer.assert_not_called()
            reviewer.assert_not_called()
        folder = self.output / 'tasks/chain/2/round-0'
        write(folder / 'candidate.json', {'files': {'main.py': 'repair two'}, 'invalid': None})
        with patch.object(diagnostic, 'write') as writer, patch.object(diagnostic, 'review', return_value={'findings': [], 'strength': ''}):
            repair_replay.repair_stage(self.adapter, self.task, self.entry, self.output, self.guard, 0)
            writer.assert_not_called()
        self.assertEqual('passed', diagnostic.read(folder.parent / 'result.json')['outcome'])

    def test_mismatched_environment_or_check_count_cannot_count_as_pass(self):
        for key, value in [('environment', 'different image'), ('total', 3)]:
            grade = {'status': 'tested', 'passed': 4, 'total': 4, 'environment': 'image'}
            grade[key] = value
            if key == 'total':
                grade['passed'] = value
            self.assertEqual('incomparable', repair_replay.grade_outcome(grade, self.entry))

    def test_output_must_not_overlap_source(self):
        with self.assertRaisesRegex(ValueError, 'separate private directory'):
            repair_replay.prepare_output(self.source / 'repairs', [self.source])
        self.assertEqual(self.output.resolve(), repair_replay.prepare_output(self.output, [self.source]))


class SkippedRepairTest(unittest.TestCase):
    def test_skip_or_failed_process_does_not_count_as_repaired(self):
        entry = {'total': 4, 'source_environment': None}
        self.assertEqual('failed', repair_replay.grade_outcome({'status': 'tested', 'passed': 3, 'total': 3, 'skipped': 1}, entry))
        self.assertEqual('failed', repair_replay.grade_outcome({'status': 'tested', 'passed': 4, 'total': 4, 'suite_ok': False}, entry))
        self.assertEqual('passed', repair_replay.grade_outcome({'status': 'tested', 'passed': 4, 'total': 4}, entry))


if __name__ == '__main__':
    unittest.main()
