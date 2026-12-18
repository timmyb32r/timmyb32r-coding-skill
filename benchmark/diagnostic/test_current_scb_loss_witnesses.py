import argparse
import ast
import json
import importlib.util
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory


def parse_group(tokens, position=0):
    values = []
    while position < len(tokens):
        token = tokens[position]
        position += 1
        if token == '(':
            nested, position = parse_group(tokens, position)
            values.append(nested)
        elif token == ')':
            return values, position
        else:
            values.append(token)
    return values, position


def optional_id(raw):
    if raw in (None, '', 'None'):
        return None
    return int(raw)


def syntax_errors(directory):
    invalid_modules = []
    for module in sorted(directory.glob('*.py')):
        try:
            ast.parse(module.read_text(), filename=module.name)
        except SyntaxError:
            invalid_modules.append(module.name)
    return invalid_modules


class CurrentSlopLossWitnesses(unittest.TestCase):
    def test_nested_expression_preserves_following_argument(self):
        tokens = ['select', '(', 'split', '(', 'lower', 'name', ')', 'separator', ')', '0']
        values, next_position = parse_group(tokens)
        self.assertEqual(values, ['select', ['split', ['lower', 'name'], 'separator'], '0'])
        self.assertEqual(next_position, len(tokens))

    def test_nullable_foreign_key_is_normalized_at_input_boundary(self):
        for raw in (None, '', 'None'):
            with self.subTest(raw=raw):
                self.assertIsNone(optional_id(raw))
        self.assertEqual(optional_id('42'), 42)
        with self.assertRaises(ValueError):
            optional_id('malformed-id')

    def test_required_metadata_is_verified_at_dispatch_boundary(self):
        parser = argparse.ArgumentParser()
        parser.add_argument('--destination', required=True)
        self.assertEqual(parser.parse_args(['--destination', 'archive']).destination, 'archive')
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as failure:
            parser.parse_args([])
        self.assertEqual(failure.exception.code, 2)

    def test_parse_failure_and_semantic_failure_are_distinct(self):
        def load_policy(serialized):
            try:
                policy = json.loads(serialized)
            except json.JSONDecodeError:
                return 'parse_error', 2
            if not isinstance(policy, dict) or type(policy.get('limit')) is not int:
                return 'invalid_policy', 3
            return 'ok', 0

        self.assertEqual(load_policy('{'), ('parse_error', 2))
        self.assertEqual(load_policy('{"limit": "many"}'), ('invalid_policy', 3))
        self.assertEqual(load_policy('{"limit": 4}'), ('ok', 0))

    def test_live_update_uses_same_priority_as_initial_resolution(self):
        observations = {'cache': 'initial-cache', 'override': 'explicit-value'}

        def selected_value():
            for source in ('override', 'cache'):
                if source in observations:
                    return observations[source]
            return None

        previous = selected_value()
        observations['cache'] = 'updated-cache'
        self.assertEqual(selected_value(), previous)
        del observations['override']
        self.assertEqual(selected_value(), 'updated-cache')

    def test_wire_map_representation_preserves_key_types(self):
        data = {7: 'numeric', '7': 'text'}
        lossy = json.loads(json.dumps(data))
        self.assertEqual(len(lossy), 1)

        encoded = json.dumps([[key, value] for key, value in data.items()])
        restored = dict(json.loads(encoded))
        self.assertEqual(restored, data)

    def test_reject_incomplete_snapshot_before_replacing_previous_tree(self):
        previous = {'launcher.py': 'print("ready")', 'helper.py': 'VALUE = 1'}

        def accept_snapshot(candidate):
            if 'launcher.py' not in candidate:
                raise ValueError('Missing public entrypoint')
            return candidate

        with self.assertRaises(ValueError):
            accept_snapshot({})
        self.assertIn('helper.py', previous)
        changed = {'launcher.py': 'print("updated")'}
        self.assertEqual(accept_snapshot(changed), changed)

    def test_default_detail_view_does_not_expose_secret(self):
        item = {'label': 'Demo account', 'login': 'example'}
        item['secret'] = '-'.join(('synthetic', 'demo', 'field'))

        def render_details(entry):
            return f"{entry['label']} — {entry['login']}"

        self.assertIn(item['label'], render_details(item))
        self.assertIn(item['login'], render_details(item))
        self.assertNotIn(item['secret'], render_details(item))

    def test_inferred_filter_generalizes_beyond_example_identifiers(self):
        training = [('north', True), ('east', False), ('south', True)]
        desired = [True, False, True]
        hypotheses = [lambda row: row[0] != 'east', lambda row: row[1]]
        self.assertEqual([[predicate(row) for row in training] for predicate in hypotheses], [desired, desired])
        unseen = [('west', False), ('central', True)]
        self.assertEqual([hypotheses[1](row) for row in unseen], [False, True])
        self.assertNotEqual([hypotheses[0](row) for row in unseen], [False, True])

    def test_custom_null_markers_preserve_mandatory_empty_token(self):
        def normalize_markers(configured):
            return frozenset(configured) | {''}

        markers = normalize_markers(['MISSING'])
        self.assertIn('', markers)
        self.assertIn('MISSING', markers)
        self.assertNotIn('NULL', markers)

    def test_cache_artifact_identity_independent_of_freshness_policy(self):
        artifacts = {('render', 'chapter-1'): {'created_at': 10, 'value': 'result'}}

        def lookup(task, argument, now, max_age):
            record = artifacts.get((task, argument))
            if record and (max_age is None or now - record['created_at'] < max_age):
                return record['value']
            return None

        self.assertEqual(lookup('render', 'chapter-1', now=40, max_age=None), 'result')
        self.assertIsNone(lookup('render', 'chapter-1', now=40, max_age=30))
        self.assertIsNone(lookup('render', 'chapter-2', now=40, max_age=None))

    def test_empty_external_command_result_cannot_become_root_path(self):
        def plugin_directory(root_output):
            root = root_output.strip()
            if not root or not Path(root).is_absolute():
                raise ValueError('Missing installation root')
            return Path(root) / 'plugins'

        for invalid in ('', '  ', 'relative'):
            with self.subTest(root=invalid), self.assertRaises(ValueError):
                plugin_directory(invalid)
        self.assertEqual(plugin_directory('/opt/example\n'), Path('/opt/example/plugins'))

    def test_optional_feature_dependency_preflight(self):
        def missing_modules(enabled, modules):
            if not enabled:
                return []
            return [name for name in modules if importlib.util.find_spec(name) is None]

        feature_modules = ['json', 'nonexistent_synthetic_package_for_witness']
        self.assertEqual(missing_modules(False, feature_modules), [])
        self.assertEqual(missing_modules(True, feature_modules), [feature_modules[1]])

    def test_help_and_invalid_arguments_do_not_require_backend(self):
        calls = []

        def load_backend():
            calls.append('backend')
            raise RuntimeError('Unavailable backend')

        def dispatch(arguments):
            if arguments == ['help']:
                return 'usage'
            if len(arguments) != 2 or arguments[0] != 'inspect':
                return 'invalid arguments'
            return load_backend()

        self.assertEqual(dispatch(['help']), 'usage')
        self.assertEqual(dispatch(['inspect']), 'invalid arguments')
        self.assertEqual(calls, [])
        with self.assertRaises(RuntimeError):
            dispatch(['inspect', 'demo'])
        self.assertEqual(calls, ['backend'])

    def test_syntax_gate_checks_modules_not_loaded_by_smoke_entrypoint(self):
        with TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            (directory / 'entrypoint.py').write_text('print("ready")\n')
            (directory / 'adapter.py').write_text('def convert(:\n')
            self.assertEqual(syntax_errors(directory), ['adapter.py'])
            (directory / 'adapter.py').write_text('def convert():\n    return 42\n')
            self.assertEqual(syntax_errors(directory), [])


if __name__ == '__main__':
    unittest.main()
