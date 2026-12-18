"""Bounded independent witnesses for eight failed SlopCodeBench chains.

The tests exercise original miniature scenarios and library behavior. No benchmark
submission is imported or executed, and no network request is performed.
"""

import argparse
import ast
import csv
import io
import json
import sqlite3
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs


class FailedSlopGroup1WitnessTests(unittest.TestCase):
    def test_syntax_error_can_mask_earlier_redefinition(self):
        definitions = [('out', 'valid'), ('out', 'malformed')]

        def parse_expression(expression):
            if expression == 'malformed':
                raise SyntaxError('invalid expression')
            return expression

        with self.assertRaises(SyntaxError):
            [(name, parse_expression(value)) for name, value in definitions]

        class RedefinitionError(Exception):
            pass

        seen = set()
        with self.assertRaises(RedefinitionError):
            for name, value in definitions:
                if name in seen:
                    raise RedefinitionError(name)
                seen.add(name)
                parse_expression(value)

    def test_inverted_operator_prefix_is_not_a_general_mapping(self):
        truth_tables = {'AND': lambda a, b: a and b,
                        'OR': lambda a, b: a or b,
                        'XOR': lambda a, b: a != b,
                        'NOR': lambda a, b: not (a or b)}
        a, b = False, True
        required = not truth_tables['XOR'](a, b)
        derived = not truth_tables['XNOR'[1:]](a, b)
        self.assertNotEqual(required, derived)
        mapping = {'NAND': 'AND', 'NOR': 'OR', 'XNOR': 'XOR'}
        for left in (False, True):
            for right in (False, True):
                self.assertEqual(left == right, not truth_tables[mapping['XNOR']](left, right))

    def test_storage_contract_can_hold_without_a_particular_private_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with closing(sqlite3.connect(root / 'state.sqlite')) as db:
                db.execute('CREATE TABLE records (id INTEGER PRIMARY KEY, label TEXT)')
                db.execute('INSERT INTO records VALUES (1, ?)', ('value',))
                db.commit()
            with closing(sqlite3.connect(root / 'state.sqlite')) as db:
                self.assertEqual([(1, 'value')], db.execute('SELECT * FROM records').fetchall())
            self.assertFalse((root / 'records.json').exists())

    def test_repeatable_argument_requires_mutable_accumulator(self):
        broken = argparse.ArgumentParser()
        broken.add_argument('--item', action='append', default=())
        with self.assertRaises(AttributeError):
            broken.parse_args(['--item', 'one'])
        working = argparse.ArgumentParser()
        working.add_argument('--item', action='append', default=[])
        self.assertEqual(['one', 'two'], working.parse_args(['--item', 'one', '--item', 'two']).item)

    def test_noop_operation_can_have_independent_metadata_effect(self):
        record = {'state': 'inactive', 'owner': None}
        patch = {'operation': 'remove', 'owner': 'tenant'}
        unchanged = record.copy()
        if unchanged['state'] != 'inactive':
            unchanged.update(state='inactive', owner=patch['owner'])
        expected = record.copy()
        expected['state'] = 'inactive'
        expected['owner'] = patch['owner']
        self.assertEqual('inactive', unchanged['state'])
        self.assertNotEqual(expected, unchanged)

    def test_check_new_configuration_before_discarding_old_fields(self):
        old = {'mode': 'first', 'port': 80}
        patch = {'mode': 'second'}
        allowed = {'mode'}
        filtered = {field: value for field, value in old.items() if field in allowed}
        self.assertEqual(set(), (filtered | patch).keys() - allowed)
        self.assertEqual({'port'}, (old | patch).keys() - allowed)

    def test_omitted_update_does_not_request_resume(self):
        stored = {'instances': 0, 'memory': 10}
        update = {'memory': 20}
        remembered_instances = 3
        merged = stored | update
        if update.get('instances') is None:
            merged['instances'] = remembered_instances
        self.assertNotEqual(0, merged['instances'])
        self.assertEqual({'instances': 0, 'memory': 20}, stored | update)

    def test_null_store_is_not_a_configured_required_resource(self):
        config = {'mode': 'secure', 'store': None}
        def classify(check_null):
            if 'store' not in config or (check_null and config['store'] is None):
                return 'required'
            if not isinstance(config['store'], dict):
                return 'invalid'
            return 'valid'
        self.assertEqual('invalid', classify(False))
        self.assertEqual('required', classify(True))

    def test_validation_failure_must_not_publish_partial_configuration(self):
        definitions = [{'name': 'old', 'replies': 1}, {'name': 'new', 'replies': 2}]

        def validate(definition):
            if definition['replies'] > 1:
                raise ValueError('duplicate reply')
            return definition['name']

        partial = []
        for definition in definitions:
            try:
                partial.append(validate(definition))
            except ValueError:
                continue
        self.assertEqual(['old'], partial)
        # Materialize the complete valid set before publishing any of it.
        active = ['prior']
        with self.assertRaises(ValueError):
            active = [validate(definition) for definition in definitions]
        self.assertEqual(['prior'], active)

    def test_render_all_template_fields_which_are_declared_dynamic(self):
        configuration = {'destination': '{team}', 'body': 'event for {team}'}
        context = {'team': 'operations'}
        partial = configuration | {'body': configuration['body'].format_map(context)}
        complete = {name: template.format_map(context) for name, template in configuration.items()}
        self.assertEqual('event for operations', partial['body'])
        self.assertEqual('operations', complete['destination'])
        self.assertNotEqual(complete, partial)

    def test_optional_cli_parameter_must_have_default_before_use(self):
        args = {}
        with self.assertRaises(KeyError):
            _ = args['format']
        self.assertEqual('table', args.get('format', 'table'))

    def test_existing_database_connection_does_not_guarantee_upsert(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE settings (key TEXT, value TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)')
            self.assertEqual([], db.execute('SELECT * FROM settings').fetchall())
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('name', 'value'))

    def test_version_number_does_not_demonstrate_operational_health(self):
        def version_only(command):
            return 0, '2.0'
        def complete(command):
            return (0, '2.0') if command == '--version' else (0, 'healthy')
        self.assertEqual(version_only('--version'), complete('--version'))
        self.assertNotEqual(version_only('status'), complete('status'))

    def test_source_discovery_should_distinguish_tests_from_implementation(self):
        implementation = ast.parse('def transform(x):\n    return x + 1\n')
        test = ast.parse('assert transform(1) == 2\n')
        def translate(tree):
            if any(isinstance(node, ast.Return) for node in ast.walk(tree)):
                raise ValueError('unsupported statement')
            return sum(isinstance(node, ast.Assert) for node in ast.walk(tree))
        with self.assertRaises(ValueError):
            sum(translate(tree) for tree in (implementation, test))
        discovered = [tree for tree in (implementation, test)
                      if any(isinstance(node, ast.Assert) for node in ast.walk(tree))]
        self.assertEqual(1, sum(translate(tree) for tree in discovered))

    def test_source_file_row_numbers_survive_sorting_and_filtering(self):
        source = io.StringIO('name\nz\na\n')
        rows = list(csv.reader(source))
        numbered = list(enumerate(rows[1:], 2))
        expected = sorted(numbered, key=lambda pair: pair[1])
        incorrectly_numbered = sorted(enumerate(rows[1:], 1), key=lambda pair: pair[1])
        self.assertEqual([(3, ['a']), (2, ['z'])], expected)
        self.assertNotEqual(expected, incorrectly_numbered)

    def test_presence_flag_and_bare_flag_are_distinct_contracts(self):
        bare = parse_qs('refresh', keep_blank_values=True)
        explicit = parse_qs('refresh=true', keep_blank_values=True)
        self.assertIn('refresh', bare)
        self.assertIn('refresh', explicit)
        self.assertEqual([''], bare['refresh'])
        self.assertNotEqual([''], explicit['refresh'])

    def test_cache_key_must_include_interpretation_context(self):
        data = b'\xe9'
        cached = {'source': data.decode('latin-1')}
        self.assertEqual('é', cached['source'])
        with self.assertRaises(UnicodeDecodeError):
            data.decode('utf-8')
        scoped_cache = {('source', 'latin-1'): cached['source']}
        self.assertNotIn(('source', 'utf-8'), scoped_cache)

    def test_check_missing_path_before_opening_another_resource(self):
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / 'not-a-zip'
            missing = Path(directory) / 'missing'
            existing.write_text('broken')
            with self.assertRaises(zipfile.BadZipFile):
                with zipfile.ZipFile(existing), zipfile.ZipFile(missing):
                    pass
            with self.assertRaises(FileNotFoundError) as failure:
                if not missing.is_file():
                    raise FileNotFoundError(missing)
            self.assertIn(str(missing), str(failure.exception))

    def test_associativity_changes_expression_meaning(self):
        left_associative = (2**3)**2
        right_associative = 2**(3**2)
        self.assertEqual(64, left_associative)
        self.assertEqual(512, right_associative)
        self.assertNotEqual(left_associative, right_associative)

    def test_invalid_key_expression_does_not_justify_penalizing_student(self):
        def mark(is_answer_key_valid, answer_matches):
            if not is_answer_key_valid:
                return 0
            return 0 if answer_matches else -4
        outcome_without_key_check = -4
        self.assertEqual(0, mark(False, False))
        self.assertNotEqual(outcome_without_key_check, mark(False, False))
        self.assertEqual(-4, mark(True, False))

    def test_fatal_unmet_dependency_blocks_following_rules(self):
        rules = [('fatal', False), ('award', True)]
        def score(stop_on_fatal):
            earned = 0
            for kind, accepted in rules:
                if kind == 'fatal' and not accepted and stop_on_fatal:
                    break
                if kind == 'award' and accepted:
                    earned += 3
            return earned
        self.assertEqual(3, score(False))
        self.assertEqual(0, score(True))

    @unittest.skipUnless(shutil.which('rustc'), 'optional Rust compiler witness')
    def test_generated_rust_closure_must_convert_the_return_type(self):
        original = """
            struct WireValue(i32);
            fn capture(f: impl FnOnce() -> WireValue) -> WireValue { f() }
            fn target() -> i32 { 7 }
        """
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'witness.rs'
            command = [shutil.which('rustc'), '--emit=metadata', '--crate-name', 'witness',
                       '--out-dir', directory, str(source)]
            source.write_text(original + 'fn main() { let _ = capture(|| target()); }')
            wrong = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(0, wrong.returncode)
            self.assertIn('mismatched types', wrong.stderr)
            source.write_text(original + 'fn main() { let _ = capture(|| WireValue(target())); }')
            right = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assertEqual(0, right.returncode, right.stderr)


class FailedSlopGroup1IndexTests(unittest.TestCase):
    def test_all_failed_checkpoints_in_assigned_chains_are_accounted_for(self):
        directory = Path(__file__).parent
        corpus = json.loads((directory / 'corpus.json').read_text())
        index = json.loads((directory / 'failed_slop_group1_annotations.json').read_text())
        chains = {'scb-circuit-eval', 'scb-forge', 'scb-meshctl', 'scb-mocked-http',
                  'scb-recli', 'scb-test-translator', 'scb-datagate', 'scb-sheeteval'}
        expected = {(row['task'], row['checkpoint']): row for row in corpus['stages']
                    if row['task'] in chains and row['regression'] == 'official_failure'}
        self.assertEqual(56, len(expected))
        self.assertEqual(56, len(index['stages']))
        actual = {(row['task'], row['checkpoint']): row for row in index['stages']}
        self.assertEqual(set(expected), set(actual))
        for key, row in actual.items():
            original = expected[key]
            self.assertEqual(row['passed'], original['grade']['passed'])
            self.assertEqual(row['total'], original['grade']['total'])
            self.assertEqual(row['grade_sha256'], original['artifact_sha256']['test_evidence'])
            self.assertEqual(row['candidate_sha256'], original['artifact_sha256']['candidate'])
            self.assertTrue(row['representative_official_checks'])
            self.assertTrue(row['rationale'])
            self.assertEqual('not_individually_adjudicated', row['remaining_failures'])
            for name in row['witnesses']:
                self.assertTrue(hasattr(FailedSlopGroup1WitnessTests, name))
        self.assertNotIn('/' + 'Users/', json.dumps(index))


if __name__ == '__main__':
    unittest.main()
