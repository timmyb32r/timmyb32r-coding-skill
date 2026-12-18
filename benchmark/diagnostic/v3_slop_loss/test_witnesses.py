"""Independent, minimized witnesses derived from failure mechanisms, not task fixtures."""

import argparse
import ast
import csv
import io
import json
import operator
import unittest
from contextlib import redirect_stderr
from dataclasses import dataclass


def evaluate_expression(operation, left, right):
    operations = {'add': operator.add, 'xor': operator.xor}
    return operations[operation](left, right)


def read_table(text):
    records = list(csv.reader(io.StringIO(text)))
    if len(records) < 2 or not records[0]:
        raise ValueError('table requires a header and data')
    width = len(records[0])
    if any(len(record) != width for record in records[1:]):
        raise ValueError('inconsistent width')
    return records


def encode_records(records):
    return '\n'.join(json.dumps(record) for record in records)


def extract_section(text):
    beginning, separator, remainder = text.partition('[begin]')
    if not separator:
        return beginning
    section, _, _ = remainder.partition('[end]')
    return section


def parse_command(arguments):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='operation', required=True)
    initialize = commands.add_parser('initialize')
    initialize.add_argument('directory')
    initialize.add_argument('source')
    commands.add_parser('upgrade').add_argument('directory')
    return parser.parse_args(arguments)


@dataclass(frozen=True)
class Definition:
    line: int
    value: str


def definition_at(definitions, line):
    visible = [definition for definition in definitions if definition.line <= line]
    return max(visible, key=lambda definition: definition.line).value


class RegressionWitnesses(unittest.TestCase):
    def test_startup_dispatch(self):
        self.assertEqual(evaluate_expression('add', 2, 1), 3)
        self.assertEqual(evaluate_expression('xor', 3, 1), 2)

    def test_single_column_table(self):
        self.assertEqual(read_table('name\nAlice\n'), [['name'], ['Alice']])
        self.assertEqual(read_table('name,age\nAlice,41\n'), [['name', 'age'], ['Alice', '41']])
        with self.assertRaises(ValueError):
            read_table('name,age\nAlice\n')

    def test_sparse_records(self):
        records = [{'present': None}, {'other': 2}]
        roundtrip = [json.loads(line) for line in encode_records(records).splitlines()]
        self.assertEqual(roundtrip, records)
        self.assertNotIn('other', roundtrip[0])
        self.assertNotIn('present', roundtrip[1])

    def test_zero_indent_serialization(self):
        data = [{'name': 'Alice'}, {'name': 'Bob'}]
        pretty = json.dumps(data, indent=2)
        zero_indent = json.dumps(data, indent=0)
        self.assertEqual(json.loads(zero_indent), json.loads(pretty))
        self.assertGreater(len(zero_indent.splitlines()), 1)
        self.assertTrue(all(line == line.lstrip() for line in zero_indent.splitlines()))
        self.assertNotEqual(zero_indent, json.dumps(data, indent=None))

    def test_boundary_whitespace(self):
        self.assertEqual(extract_section('outside[begin]\nbody\n[end]outside'), '\nbody\n')
        self.assertEqual(extract_section('outside[begin]body[end]outside'), 'body')

    def test_subcommand_arguments(self):
        arguments = parse_command(['initialize', 'archive', 'remote'])
        self.assertEqual(arguments.source, 'remote')
        self.assertEqual(arguments.directory, 'archive')
        self.assertEqual(parse_command(['upgrade', 'archive']).directory, 'archive')
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as missing:
            parse_command(['initialize', 'archive'])
        self.assertEqual(missing.exception.code, 2)

    def test_single_source_extension(self):
        def resolve_sources(configured_sources, bindings, join_requested):
            if join_requested and not bindings:
                raise ValueError('join requires explicit bindings')
            if bindings:
                return [configured_sources[name] for name in bindings]
            if len(configured_sources) != 1:
                raise ValueError('ambiguous source')
            return list(configured_sources.values())

        self.assertEqual(resolve_sources({'primary': 'local.csv'}, [], False), ['local.csv'])
        sources = {'primary': 'local.csv', 'secondary': 'remote.csv'}
        self.assertEqual(resolve_sources(sources, ['primary', 'secondary'], True),
                         ['local.csv', 'remote.csv'])
        with self.assertRaises(ValueError):
            resolve_sources(sources, [], True)

    def test_graph_postcondition(self):
        def expand(expression, definitions):
            if isinstance(expression, str):
                return (expand(definitions[expression], definitions)
                        if expression in definitions else expression)
            operation, *operands = expression
            return (operation, *(expand(operand, definitions) for operand in operands))

        named = {'intermediate': ('and', 'a', 'b')}
        expression = ('or', 'a', 'intermediate')
        resolved = expand(expression, named)
        self.assertEqual(resolved, ('or', 'a', ('and', 'a', 'b')))
        self.assertIn(resolved[1], resolved[2][1:])

    def test_semantic_file_discovery(self):
        sources = {
            'checks.py': 'assert add(1, 2) == 3',
            'implementation.py': 'def add(a, b):\n    assert a >= 0\n    return a + b',
            'nested/extra.py': 'def check():\n    assert add(2, 3) == 5',
        }
        declared_test_files = ('checks.py', 'nested/extra.py')
        discovered = {name: ast.parse(sources[name]) for name in declared_test_files}
        self.assertEqual(list(discovered), list(declared_test_files))
        self.assertTrue(all(any(isinstance(node, ast.Assert) for node in ast.walk(tree))
                            for tree in discovered.values()))
        self.assertNotIn('implementation.py', discovered)

    def test_record_element_roles(self):
        definitions = [Definition(1, 'initial'), Definition(4, 'changed')]
        self.assertEqual(definition_at(definitions, 3), 'initial')
        self.assertEqual(definition_at(definitions, 4), 'changed')


if __name__ == '__main__':
    unittest.main()
