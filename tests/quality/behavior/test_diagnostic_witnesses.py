"""Independent, small witnesses for classes of diagnostic failures."""

import ast
import decimal
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager


class DiagnosticWitnesses(unittest.TestCase):
    def test_unicode_identity_is_not_byte_identity(self):
        first, second = 'áģ', 'ãġ'
        self.assertEqual(sorted(first.encode()), sorted(second.encode()))
        self.assertNotEqual(sorted(first), sorted(second))

    def test_old_and_new_filters_compose(self):
        rows = [('east', True), ('east', False), ('west', True)]
        expected = [('east', True)]
        self.assertNotEqual([r for r in rows if r[1]], expected)
        self.assertEqual([r for r in rows if r[0] == 'east' and r[1]], expected)

    def test_entrypoint_has_to_bind_handler(self):
        def handler():
            return 42

        def request(routes):
            return routes.get('/value', lambda: 404)()

        self.assertEqual(handler(), 42)
        self.assertNotEqual(request({}), 42)
        self.assertEqual(request({'/value': handler}), 42)

    def test_decimal_order_independent_of_storage(self):
        values = ['2.00', '10.00']
        self.assertEqual(min(values), '10.00')
        self.assertEqual(min(map(decimal.Decimal, values)), decimal.Decimal('2.00'))

    def test_valid_signed_adjustment(self):
        initial = 5
        delta = -2
        self.assertFalse(delta >= 0)
        self.assertTrue(initial + delta >= 0)
        self.assertEqual(initial + delta, 3)

    def test_startup_and_reload_accept_same_value(self):
        def validate(data):
            limit = json.loads(data)['limit']
            if limit <= 0:
                raise ValueError('limit')
            return limit

        def reload_unchecked(data):
            return json.loads(data)['limit']

        def check_contract(startup, reload):
            for entry in (startup, reload):
                for data in ('{"limit": 0}', '{"limit": -1}'):
                    with self.assertRaises(ValueError):
                        entry(data)
                self.assertEqual(entry('{"limit": 7}'), 7)

        with self.assertRaises(AssertionError):
            check_contract(validate, reload_unchecked)
        check_contract(validate, validate)

    def test_substring_is_not_subexpression(self):
        source, expression = 'a + b * c', 'a + b'
        self.assertIn(expression, source)
        wanted = ast.dump(ast.parse(expression, mode='eval').body)
        self.assertNotIn(wanted, {ast.dump(node) for node in ast.walk(ast.parse(source))})

    def test_finite_result_with_overflowing_intermediate(self):
        a, b = 1e308, 1e308
        self.assertEqual((a + b) / 2, float('inf'))
        self.assertEqual(a / 2 + b / 2, a)

    def test_context_manager_protocol_preserves_exception(self):
        @contextmanager
        def underlying():
            try:
                yield io.StringIO()
            except ValueError:
                pass

        with underlying() as stream:
            stream.write('hello')
            raise ValueError('suppressed')
        with self.assertRaises(ValueError):
            with io.StringIO():
                raise ValueError('not suppressed')

    def test_callback_observes_committed_state(self):
        def run(remove_first):
            items = [1, 2]
            observed = []
            item = items[0]
            if remove_first:
                items.pop(0)
            observed.append((item, items[0]))
            if not remove_first:
                items.pop(0)
            return observed

        self.assertEqual(run(False), [(1, 1)])
        self.assertEqual(run(True), [(1, 2)])

    def test_cache_identity_includes_currency_not_trace(self):
        requests = [('book', 'USD', 1), ('book', 'USD', 2), ('book', 'EUR', 3)]
        self.assertEqual(len(set(requests)), 3)
        self.assertEqual(len({product for product, _, _ in requests}), 1)
        self.assertEqual(len({(product, currency) for product, currency, _ in requests}), 2)

    def test_edit_preserves_stopped_state(self):
        def update(running, *, limit, replicas=None):
            return (running if replicas is None else replicas > 0, limit)

        def update_wrong(running, *, limit, replicas=None):
            return (True if replicas is None else replicas > 0, limit)

        self.assertNotEqual(update_wrong(False, limit=20), (False, 20))
        self.assertEqual(update(False, limit=20), (False, 20))
        self.assertEqual(update(True, limit=20), (True, 20))
        self.assertEqual(update(False, limit=20, replicas=2), (True, 20))

    def test_independent_results_survive_one_failure(self):
        def produce(fail_fast):
            written = []
            for name in ('unavailable', 'available'):
                try:
                    if name == 'unavailable':
                        raise OSError('disk unavailable')
                    written.append(name)
                except OSError:
                    if fail_fast:
                        break
            return written

        self.assertEqual(produce(True), [])
        self.assertEqual(produce(False), ['available'])

    def test_existing_table_requires_unique_constraint(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE items (id TEXT, value TEXT)')
            self.assertEqual(db.execute('SELECT 1').fetchone(), (1,))
            statement = 'INSERT INTO items VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET value=excluded.value'
            with self.assertRaises(sqlite3.OperationalError):
                db.execute(statement, ('a', 'first'))
            db.execute('CREATE UNIQUE INDEX ids ON items(id)')
            db.execute(statement, ('a', 'first'))
            db.execute(statement, ('a', 'second'))
            self.assertEqual(db.execute('SELECT * FROM items').fetchall(), [('a', 'second')])

    def test_retry_after_visible_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'data.json'
            def attempt(deduplicate):
                rows = json.loads(path.read_text()) if path.exists() else []
                operation = {'request': 'same', 'value': 42}
                if not deduplicate or not any(row['request'] == operation['request'] for row in rows):
                    rows.append(operation)
                path.write_text(json.dumps(rows))
                raise TimeoutError('response lost after publication')

            for deduplicate, count in ((False, 2), (True, 1)):
                path.unlink(missing_ok=True)
                for _ in range(2):
                    with self.assertRaises(TimeoutError):
                        attempt(deduplicate)
                self.assertEqual(len(json.loads(path.read_text())), count)

    def test_small_view_retains_large_backing_storage(self):
        source = bytearray(100_000)
        view = memoryview(source)[:3]
        self.assertIs(view.obj, source)
        copied = bytes(view)
        self.assertEqual(len(copied), 3)
        self.assertIsNot(copied, source)

    def test_machine_error_kind_survives_message_change(self):
        old = {'kind': 'not_found', 'message': 'Cannot find item'}
        new = {'kind': 'not_found', 'message': 'Item missing'}
        self.assertNotEqual(old['message'], new['message'])
        self.assertEqual(old['kind'], new['kind'])

    def test_export_and_read_share_access_policy(self):
        def authorize(user, owner):
            if user != owner:
                raise PermissionError('denied')

        def read(user, owner):
            authorize(user, owner)
            return 'document'

        def export(user, owner):
            return read(user, owner).encode()

        def export_unchecked(user, owner):
            return b'document'

        self.assertEqual(export_unchecked('other', 'owner'), b'document')
        for entry in (read, export):
            with self.assertRaises(PermissionError):
                entry('other', 'owner')
        self.assertEqual(export('owner', 'owner'), b'document')
