"""Independent executable witnesses for recurrent functional defects."""

from contextlib import closing
import csv
from decimal import Decimal
import gzip
from html.parser import HTMLParser
import importlib.util
import itertools
import json
from pathlib import Path
import shutil
import sqlite3
import statistics
import subprocess
import tempfile
import unittest


def filtered_prefix(values, keep):
    total = 0
    result = []
    for value, visible in zip(values, keep):
        total += value
        if visible:
            result.append(total)
    return result


def segment_positions(samples, max_gap):
    group, previous, position = None, None, 0
    result = []
    for owner, time in samples:
        if owner != group or time - previous > max_gap:
            position = 0
        position += 1
        result.append(position)
        group, previous = owner, time
    return result


class FunctionalContractTests(unittest.TestCase):
    def test_neighbor_inequality_distinguishes_previous_and_next(self):
        points = [3, 3, 8, 8, 1]
        previous_changes = [index for index in range(1, len(points))
                            if points[index] != points[index - 1]]
        next_changes = [index for index in range(len(points) - 1)
                        if points[index] != points[index + 1]]
        self.assertEqual(previous_changes, [2, 4])
        self.assertEqual(next_changes, [1, 3])
        self.assertNotEqual(previous_changes, next_changes)

    def test_filtered_prefix_preserves_rows_that_contribute_without_output(self):
        values = [5, 11, 2, 7]
        keep = [True, False, True, True]
        expected = [5, 18, 25]
        self.assertEqual(filtered_prefix(values, keep), expected)
        self.assertEqual([total for total, visible in
                          zip(itertools.accumulate(values), keep) if visible], expected)
        self.assertEqual(list(itertools.accumulate(
            value for value, visible in zip(values, keep) if visible)), [5, 7, 14])

    def test_segments_reset_on_group_or_gap_and_measure_distance(self):
        samples = [('a', 1), ('a', 4), ('a', 7), ('a', 11), ('b', 12)]
        self.assertEqual(segment_positions(samples, max_gap=3), [1, 2, 3, 1, 1])
        self.assertEqual(segment_positions(samples, max_gap=2), [1, 1, 1, 1, 1])
        self.assertNotEqual(segment_positions(samples, max_gap=100),
                            segment_positions(samples, max_gap=3))

    def test_window_is_bounded_by_segment(self):
        segments = [[4, 20, 6], [101, 105, 103]]
        values = [value for segment in segments for value in segment]
        bounded = [statistics.median(segment[max(0, i - 1):i + 2])
                   for segment in segments for i in range(len(segment))]
        unbounded = [statistics.median(values[max(0, i - 1):i + 2])
                     for i in range(len(values))]
        self.assertEqual(bounded, [12, 6, 13, 103, 103, 104])
        self.assertNotEqual(unbounded, bounded)

    def test_restart_preserves_threshold_history_and_pending_state(self):
        def consume(state, values):
            result = []
            for value in values:
                # The transition takes effect on the rising edge, including
                # across restarts. A held high input must not advance twice.
                if value >= 10 and state['last'] < 10:
                    state['cycle'] += 1
                state['last'] = value
                result.append(state['cycle'])
            return result

        values = [7, 11, 15, 2, 12, 13]
        empty = {'cycle': 0, 'last': 0}
        expected = consume(empty.copy(), values)
        self.assertEqual(expected, [0, 1, 1, 1, 2, 2])
        for cut in range(1, len(values)):
            state = empty.copy()
            first = consume(state, values[:cut])
            recovered = json.loads(json.dumps(state))
            self.assertEqual(first + consume(recovered, values[cut:]), expected)
        state = empty.copy()
        first = consume(state, values[:2])
        self.assertNotEqual(first + consume({'cycle': state['cycle'], 'last': 0},
                                            values[2:]), expected)

    def test_state_bands_cross_each_boundary_in_both_directions(self):
        def advance(state, temperature):
            if temperature < 5:
                return 'idle'
            if temperature >= 25:
                return 'alarm'
            if 10 <= temperature < 20:
                return 'working'
            return state

        temperatures = [2, 10, 20, 25, 24, 19, 9, 4]
        expected = ['idle', 'working', 'working', 'alarm',
                    'alarm', 'working', 'working', 'idle']
        states = list(itertools.accumulate(temperatures, advance, initial='idle'))[1:]
        self.assertEqual(states, expected)
        self.assertNotEqual([advance('idle', value) for value in temperatures], expected)

    def test_prefix_transform_uses_new_value_not_training_literal(self):
        sample = ['red', 'blue']
        expected = ['label:red', 'label:blue']
        self.assertEqual(['label:' + value for value in sample], expected)
        fresh = ['green', 'red', '']
        self.assertEqual(['label:' + value for value in fresh],
                         ['label:green', 'label:red', 'label:'])
        self.assertNotEqual(['label:red'] * len(fresh),
                            ['label:' + value for value in fresh])

    def test_numeric_transform_generalizes_beyond_training_range(self):
        training = [(-2, -3), (0, 5), (1, 9)]
        self.assertTrue(all(4 * source + 5 == expected for source, expected in training))
        new = [-9, 6, 222]
        expected = [-31, 29, 893]
        self.assertEqual([4 * value + 5 for value in new], expected)
        self.assertNotEqual([dict(training).get(value) for value in new], expected)

    def test_literal_serialization_and_compressed_output(self):
        # This application's documented wire format uses unquoted safe keys
        # and values, so the exact bytes form part of the public contract.
        expected = b'location: north\nquantity: 7\n'
        alternate = b'"location": "north"\n"quantity": 7\n'
        self.assertEqual(gzip.decompress(gzip.compress(expected)), expected)
        self.assertNotEqual(gzip.decompress(gzip.compress(alternate)), expected)
        if importlib.util.find_spec('yaml'):
            import yaml
            self.assertEqual(yaml.safe_load(alternate), yaml.safe_load(expected))
            self.assertEqual(yaml.safe_dump({'location': 'north', 'quantity': 7}).encode(),
                             expected)

    def test_multiple_shards_join_exact_numeric_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '02.jsonl').write_text('{"client": 2, "amount": "7.05"}\n')
            (root / '01.csv').write_text('client,amount\n1,0.10\n2,0.20\n')
            rows = []
            with (root / '01.csv').open(newline='') as source:
                rows.extend(csv.DictReader(source))
            with (root / '02.jsonl').open() as source:
                rows.extend(json.loads(line) for line in source)
            totals = {}
            for row in rows:
                client = int(row['client'])
                totals[client] = totals.get(client, Decimal(0)) + Decimal(row['amount'])
            self.assertEqual(totals, {1: Decimal('0.10'), 2: Decimal('7.25')})
            self.assertNotEqual(sum(Decimal(row['amount']) for row in rows
                                   if row['client'] == '2'), totals[2])

    def test_parquet_preserves_decimal_and_nullable_types(self):
        if not importlib.util.find_spec('pyarrow'):
            self.skipTest('optional real Parquet adapter pyarrow is unavailable')
        import pyarrow as pa
        import pyarrow.parquet as pq

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sales.parquet'
            expected = [Decimal('9007199254740993.01'), None, Decimal('0.02')]
            table = pa.table({'price': pa.array(expected, type=pa.decimal128(20, 2))})
            pq.write_table(table, path)
            observed = pq.read_table(path)['price'].to_pylist()
            self.assertEqual(observed, expected)
            self.assertNotEqual([Decimal(float(price)) if price is not None else None
                                 for price in observed], expected)

    def test_recursive_query_and_correlated_exists_compose(self):
        with closing(sqlite3.connect(':memory:')) as connection:
            connection.executescript("""
                CREATE TABLE boxes(id INTEGER, parent INTEGER);
                CREATE TABLE labels(box INTEGER, name TEXT);
                INSERT INTO boxes VALUES (10, NULL), (20, 10), (30, 20), (40, 10);
                INSERT INTO labels VALUES (10, 'top'), (30, 'inside');
            """)
            query = """
                WITH RECURSIVE tree(id, depth) AS (
                    SELECT id, 0 FROM boxes WHERE parent IS NULL
                    UNION ALL
                    SELECT b.id, t.depth + 1 FROM boxes b
                    JOIN tree t ON t.id = b.parent
                )
                SELECT t.id, t.depth FROM tree t
                WHERE EXISTS (SELECT 1 FROM labels l WHERE l.box = t.id)
                ORDER BY t.id
            """
            self.assertEqual(connection.execute(query).fetchall(), [(10, 0), (30, 2)])


class ListItemParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = []

    def handle_starttag(self, tag, attrs):
        if tag == 'li':
            self.items.append(dict(attrs))


class StoredStateTests(unittest.TestCase):
    def test_all_supported_schema_versions_and_new_records(self):
        def normalize(version, entries):
            result = []
            for entry in entries:
                result.append({
                    'name': entry['title'] if version == 1 else entry['name'],
                    'notes': entry.get('notes', []),
                    'active': entry.get('active', True),
                })
            return result

        versions = (
            (1, [{'title': 'old'}], [{'name': 'old', 'notes': [], 'active': True}]),
            (2, [{'name': 'old', 'notes': ['retain']}],
             [{'name': 'old', 'notes': ['retain'], 'active': True}]),
            (3, [{'name': 'old', 'notes': ['retain'], 'active': False}],
             [{'name': 'old', 'notes': ['retain'], 'active': False}]),
        )
        for version, stored, expected in versions:
            with self.subTest(version=version):
                current = normalize(version, stored)
                self.assertEqual(current, expected)
                new = {'name': 'new', 'notes': [], 'active': True}
                self.assertEqual(normalize(3, [*current, new]), [*expected, new])
                self.assertNotEqual([*current, {'name': 'new'}], [*expected, new])

    def test_external_filename_contract_includes_prefix_and_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / 'archive-batch-q84-complete.dat').touch()
            (path / 'unrelated.dat').touch()
            names = [entry.name for entry in path.iterdir()]
            self.assertTrue(any('q84' in name for name in names))
            self.assertFalse(any(Path(name).stem == 'q84' for name in names))
            self.assertFalse(any('q91' in name for name in names))

    def test_html_list_contract_preserves_status_and_identity(self):
        # A public DOM consumer requires li nodes with both item identity
        # and state markers; paint-equivalent markup does not meet that API.
        parser = ListItemParser()
        parser.feed('<ul><li data-id="r2" class="ready">Report</li>'
                    '<li data-id="r7" class="removed">Draft</li></ul>')
        self.assertEqual(parser.items, [
            {'data-id': 'r2', 'class': 'ready'},
            {'data-id': 'r7', 'class': 'removed'},
        ])
        wrong = ListItemParser()
        wrong.feed('<article data-id="r2" class="ready">Report</article>')
        self.assertNotEqual(wrong.items, parser.items)


class GeneratedParityTests(unittest.TestCase):
    def test_javascript_generated_result_on_novel_input(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js unavailable')
        script = """
            const values = JSON.parse(process.argv[1]);
            console.log(JSON.stringify(values.map(x => 3 * x + 7)));
        """
        values = [4, -2, 101]
        result = subprocess.run([node, '-e', script, json.dumps(values)],
                                check=True, capture_output=True, text=True, timeout=15)
        self.assertEqual(json.loads(result.stdout), [3 * value + 7 for value in values])

    def test_cpp_generated_result_on_novel_input(self):
        compiler = shutil.which('c++')
        if not compiler:
            self.skipTest('C++ compiler unavailable')
        source = """
            #include <iostream>
            int main() {
                int value;
                while (std::cin >> value) std::cout << 3 * value + 7 << '\\n';
            }
        """
        values = [4, -2, 101]
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / 'main.cpp'
            executable = Path(directory) / 'main'
            src.write_text(source)
            subprocess.run([compiler, str(src), '-o', str(executable)], check=True,
                           capture_output=True, timeout=30)
            result = subprocess.run([str(executable)], input=' '.join(map(str, values)),
                                    text=True, check=True, capture_output=True, timeout=15)
        self.assertEqual(list(map(int, result.stdout.split())),
                         [3 * value + 7 for value in values])


    def test_rust_generated_result_on_novel_input(self):
        compiler = shutil.which('rustc')
        if not compiler:
            self.skipTest('Rust compiler unavailable')
        source = """
            use std::io::{self, Read};
            fn main() {
                let mut input = String::new();
                io::stdin().read_to_string(&mut input).unwrap();
                for number in input.split_whitespace() {
                    let value: i64 = number.parse().unwrap();
                    println!("{}", 3 * value + 7);
                }
            }
        """
        values = [4, -2, 101]
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / 'main.rs'
            executable = Path(directory) / 'main'
            src.write_text(source)
            subprocess.run([compiler, str(src), '-o', str(executable)], check=True,
                           capture_output=True, timeout=30)
            result = subprocess.run([str(executable)], input=' '.join(map(str, values)),
                                    text=True, check=True, capture_output=True, timeout=15)
        self.assertEqual(list(map(int, result.stdout.split())),
                         [3 * value + 7 for value in values])


if __name__ == '__main__':
    unittest.main()
