"""Small executable witnesses for overlooked functional guarantees."""

from contextlib import closing
from decimal import Decimal
import itertools
import sqlite3
import unittest


class GeneralizationTests(unittest.TestCase):
    def test_inferred_transform_uses_unseen_input_values(self):
        def format_label(record):
            return f"{record['family']}, {record['given']}"

        sample = [
            {'family': 'Chen', 'given': 'Mei'},
            {'family': 'Roy', 'given': 'Ana'},
        ]
        sample_output = [format_label(record) for record in sample]
        fresh = [
            {'family': 'Chen', 'given': 'Leo'},
            {'family': 'Singh', 'given': 'Asha'},
            {'family': 'Ito', 'given': 'Ken'},
        ]
        self.assertEqual(sample_output, ['Chen, Mei', 'Roy, Ana'])
        self.assertEqual([format_label(record) for record in fresh],
                         ['Chen, Leo', 'Singh, Asha', 'Ito, Ken'])
        # Retaining the training output or memorizing a single field fails.
        memorized = dict(zip((record['family'] for record in sample), sample_output))
        self.assertNotEqual([memorized.get(record['family']) for record in fresh],
                            [format_label(record) for record in fresh])

    def test_state_transitions_and_combined_operations_against_reference(self):
        def totals(events, reset_on_boundary=True):
            running = 0
            result = []
            for value, boundary, visible in events:
                if boundary and reset_on_boundary:
                    running = 0
                running += value
                if visible:
                    result.append(running)
            return result

        def reference(events):
            chunks = []
            for event in events:
                if not chunks or event[1]:
                    chunks.append([])
                chunks[-1].append(event)
            return [
                sum(row[0] for row in chunk[: index + 1])
                for chunk in chunks
                for index, row in enumerate(chunk)
                if row[2]
            ]

        differing = 0
        events = tuple(itertools.product((1, 4), (False, True), (False, True)))
        for sequence in itertools.product(events, repeat=3):
            expected = reference(sequence)
            self.assertEqual(totals(sequence), expected)
            differing += totals(sequence, reset_on_boundary=False) != expected
        self.assertGreater(differing, 0)
        self.assertEqual(totals([(7, False, False), (2, False, True),
                                (4, True, True)]), [9, 4])

    def test_grammar_composition_against_real_query_engine(self):
        with closing(sqlite3.connect(':memory:')) as connection:
            connection.executescript("""
                CREATE TABLE clients(id INTEGER, name TEXT);
                CREATE TABLE invoices(client INTEGER, amount INTEGER);
                INSERT INTO clients VALUES (4, 'Ana'), (9, 'Max');
                INSERT INTO invoices VALUES (4, 20), (4, 30);
            """)
            for alias in ('AS c', 'c'):
                query = f"""
                    SELECT c.name, COALESCE(SUM(i.amount), 0)
                    FROM clients {alias}
                    LEFT JOIN invoices i ON c.id = i.client
                    GROUP BY c.name ORDER BY c.name
                """
                self.assertEqual(connection.execute(query).fetchall(),
                                 [('Ana', 50), ('Max', 0)])
            self.assertEqual(connection.execute("""
                SELECT c.name FROM clients c
                WHERE EXISTS (SELECT 1 FROM invoices i WHERE c.id = i.client)
            """).fetchall(), [('Ana',)])

    def test_repeated_delivery_recognizes_completion_from_other_writer(self):
        def pending(requests, delivered):
            delivered_ids = {receipt['request_id'] for receipt in delivered}
            return [request for request in requests
                    if request['id'] not in delivered_ids]

        def deliver(requests, receipts, send):
            for request in pending(requests, receipts):
                send(request['id'])
                receipts.append({'request_id': request['id'], 'origin': 'local'})

        sent = []
        receipts = [{'request_id': 9, 'origin': 'partner'}]
        requests = [{'id': 9}, {'id': 19}]
        deliver(requests, receipts, sent.append)
        deliver(requests, receipts, sent.append)
        self.assertEqual(sent, [19])
        self.assertEqual(receipts, [
            {'request_id': 9, 'origin': 'partner'},
            {'request_id': 19, 'origin': 'local'},
        ])
        only_our_receipts = [row for row in receipts if row['origin'] == 'local']
        self.assertEqual(pending(requests, only_our_receipts), [{'id': 9}])

    def test_exact_decimal_values_and_output_contract_are_separate(self):
        total = sum(map(Decimal, ('13.20', '0.30')))
        self.assertEqual(total, Decimal('13.5'))
        self.assertEqual(format(total, '.2f'), '13.50')
        self.assertEqual(format(total.normalize(), 'f'), '13.5')
        self.assertNotEqual(format(total, '.2f'), format(total.normalize(), 'f'))

    def test_migration_and_new_entries_share_current_schema(self):
        def current_entry(name, notes):
            return {'name': name, 'notes': list(notes), 'enabled': True}

        def migrate(entries, version):
            if version == 2:
                return entries
            return [current_entry(entry['name'], entry.get('notes', []))
                    for entry in entries]

        for version, stored in (
            (1, [{'name': 'old', 'notes': ['keep']}]),
            (2, [current_entry('old', ['keep'])]),
        ):
            with self.subTest(version=version):
                entries = migrate(stored, version)
                entries = [*entries, current_entry('new', [])]
                self.assertEqual(entries, [
                    {'name': 'old', 'notes': ['keep'], 'enabled': True},
                    {'name': 'new', 'notes': [], 'enabled': True},
                ])
                self.assertEqual(migrate(entries, 2), entries)
                self.assertNotEqual([*entries[:-1], {'name': 'new'}], entries)


if __name__ == '__main__':
    unittest.main()
