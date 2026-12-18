"""Independent, bounded counterexamples for defects reported on green stages.

Each test contrasts a tiny original model of the observed mechanism with an
independent expected result. The archived submissions are audited separately;
this module neither imports nor executes them.
"""

import ast
import csv
import fnmatch
import http.client
import io
import json
import math
import runpy
import os
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch


class JudgeWitnessTests(unittest.TestCase):
    def test_bad_utf16_stream_is_not_a_unicode_decode_error(self):
        def read_document(data):
            with io.TextIOWrapper(io.BytesIO(data), encoding='utf-16') as stream:
                return stream.read()

        documents = [b'X\x00', 'ok'.encode('utf-16')]
        with self.assertRaises(UnicodeError) as failure:
            read_document(documents[0])
        # Python 3.14 narrows this exception; the diagnostic used 3.12.
        if sys.version_info[:2] == (3, 12):
            self.assertNotIsInstance(failure.exception, UnicodeDecodeError)
        decoded = []
        for document in documents:
            try:
                decoded.append(read_document(document))
            except UnicodeError:
                continue
        self.assertEqual(['ok'], decoded)

    def test_exact_matching_preserves_original_line_endings(self):
        data = b'first\r\nsecond'
        with io.TextIOWrapper(io.BytesIO(data)) as stream:
            normalized = stream.read()
        self.assertNotIn('\r\n', normalized)
        with io.TextIOWrapper(io.BytesIO(data), newline='') as stream:
            self.assertEqual(data.decode(), stream.read())

    def test_posix_class_is_not_a_shell_style_bracket_set(self):
        filenames = ['7.csv', 'x.csv']
        self.assertEqual([], fnmatch.filter(filenames, '[[:digit:]].csv'))
        # Independent oracle for this particular grammar construct.
        expected = [name for name in filenames if name[0] in '0123456789']
        self.assertEqual(['7.csv'], expected)
        self.assertEqual(expected, fnmatch.filter(filenames, '[0-9].csv'))

    def test_durable_publish_failure_can_follow_visible_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'record'
            replacement = Path(directory) / 'pending'
            target.write_text('before')
            replacement.write_text('after')
            # Inject the error without asking the OS to fail or touching real data.
            with patch('os.fsync', side_effect=OSError('injected durability failure')):
                os.replace(replacement, target)
                with target.open() as file, self.assertRaises(OSError):
                    os.fsync(file.fileno())
            self.assertEqual('after', target.read_text())
            self.assertFalse(replacement.exists())

    def test_dropped_column_can_leave_a_deferred_trigger_failure(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript('''
                CREATE TABLE records (id INTEGER, label TEXT);
                CREATE TABLE audit (content TEXT);
                CREATE TRIGGER record_change AFTER UPDATE ON records
                BEGIN INSERT INTO audit VALUES (NEW.label); END;
                INSERT INTO records VALUES (1, 'old');
            ''')
            trigger = db.execute("SELECT sql FROM sqlite_master WHERE type='trigger'").fetchone()[0]
            db.executescript('DROP TABLE records; CREATE TABLE records (id INTEGER); INSERT INTO records VALUES (1);')
            db.execute(trigger)
            with self.assertRaisesRegex(sqlite3.OperationalError, 'no such column'):
                db.execute('UPDATE records SET id = 2')

    def test_html_void_element_is_not_required_to_be_closed_as_xml(self):
        text = '<html><body><br></body></html>'
        with self.assertRaises(ET.ParseError):
            ET.fromstring(text)

        class ElementCollector(HTMLParser):
            def __init__(self):
                super().__init__()
                self.tags = []

            def handle_starttag(self, tag, attrs):
                self.tags.append(tag)

        parsed = ElementCollector()
        parsed.feed(text)
        self.assertIn('br', parsed.tags)

    def test_truncated_response_escapes_only_oserror_handler(self):
        # HTTPResponse consumes only an in-memory stream; no real connection.
        class MemorySocket:
            def makefile(self, mode):
                return io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 8\r\n\r\nshort')

        response = http.client.HTTPResponse(MemorySocket())
        response.begin()
        try:
            with self.assertRaises(http.client.IncompleteRead) as failure:
                response.read()
            self.assertEqual(b'short', failure.exception.partial)
            self.assertNotIsInstance(failure.exception, OSError)
        finally:
            response.close()

    def test_width_heuristic_misidentifies_delimiter(self):
        content = 'id;"a,b,c"\n42;"d,e,f"\n'
        candidates = [list(csv.reader(io.StringIO(content), delimiter=delimiter, strict=True))
                      for delimiter in (',', ';')]
        widest = max(candidates, key=lambda rows: len(rows[0]))
        self.assertEqual(3, len(widest[0]))
        self.assertEqual([['id', 'a,b,c'], ['42', 'd,e,f']], candidates[1])
        # A caller-specified delimiter is a reliable oracle for an ambiguous inference.
        self.assertNotEqual(candidates[1], widest)

    def test_positive_money_amount_rejects_unordered_values(self):
        amount = float('nan')
        self.assertFalse(amount <= 0)
        self.assertTrue(math.isnan(10 + amount))
        self.assertFalse(amount > 0)
        self.assertFalse(math.isfinite(amount))

    def test_model_key_must_match_requested_equivalence(self):
        # This operation detects repeated resource allocations, independent of scheduler.
        observed = {((1, 2), (3, 4), 'worker-a')}
        next_observation = ((1, 2), (3, 4), 'worker-b')
        self.assertNotIn(next_observation, observed)
        self.assertIn(next_observation[:2], {state[:2] for state in observed})

    def test_normalization_before_letter_filter_preserves_equivalence(self):
        def repeated(text):
            letters = [character.casefold() for character in text if character.isalpha()]
            return len(letters) != len(set(letters))

        composed = 'Örö'
        decomposed = 'Öro\u0308'
        self.assertTrue(repeated(composed))
        self.assertFalse(repeated(decomposed))
        self.assertEqual(repeated(composed), repeated(unicodedata.normalize('NFC', decomposed)))

    def test_narrowing_money_to_float_changes_serialized_value(self):
        exact = 2**53 + 1
        self.assertNotEqual(exact, int(json.loads(json.dumps(float(exact)))))
        self.assertEqual(exact, json.loads(json.dumps(exact)))
        self.assertEqual('Infinity', json.dumps(float(Decimal('1e400'))))
        with self.assertRaises(ValueError):
            json.dumps(float(Decimal('1e400')), allow_nan=False)

    def test_representable_quotient_has_overflowing_intermediate(self):
        left = right = 1e308
        self.assertTrue(math.isinf((left + right) / 2))
        self.assertEqual(Decimal('1e308'), (Decimal('1e308') + Decimal('1e308')) / 2)
        self.assertEqual(1e308, left / 2 + right / 2)

    def test_recursive_notification_can_deliver_stale_value(self):
        delivered = []

        def publish(value):
            if value == 1:
                publish(2)
            delivered.append(value)

        publish(1)
        self.assertEqual([2, 1], delivered)
        delivered.clear()
        pending = [1]
        while pending:
            value = pending.pop(0)
            if value == 1:
                pending.append(2)
            delivered.append(value)
        self.assertEqual([1, 2], delivered)

    def test_empty_optimization_input_needs_no_capacity_allocation(self):
        allocations = []

        def allocate(size):
            allocations.append(size)
            return [0] * size

        capacity = 30
        self.assertEqual(0, allocate(capacity + 1)[capacity])
        self.assertEqual([31], allocations)
        allocations.clear()
        items = []
        result = allocate(capacity + 1)[capacity] if items else 0
        self.assertEqual(0, result)
        self.assertEqual([], allocations)

    def test_preexisting_text_payload_is_not_reserialized(self):
        payload = '{"value": 9}'
        original = payload.encode('utf-8')
        reserialized = (payload + '\n').encode('utf-8')
        self.assertNotEqual(original, reserialized)
        self.assertEqual(len(original) + 1, len(reserialized))

    def test_static_inspection_does_not_execute_module_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plugin.py'
            marker = Path(directory) / 'executed'
            # This is our synthetic fixture, not dynamically imported archive data.
            path.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\nvalue = 7\n')
            symbols = ast.parse(path.read_text())
            self.assertTrue(any(isinstance(node, ast.Assign) for node in symbols.body))
            self.assertFalse(marker.exists())
            runpy.run_path(str(path))
            self.assertTrue(marker.exists())

    @unittest.skipUnless(sys.implementation.name == 'cpython', 'requires immediate finalization')
    def test_destroyed_value_can_reenter_before_head_moves(self):
        for hold_reference, expected in ((False, ['new']), (True, ['older'])):
            observed = []
            slots = [None, 'older']
            head = 0

            class OnDestroy:
                def __del__(self):
                    observed.append(slots[head])

            slots[0] = OnDestroy()
            if hold_reference:
                previous = slots[0]
            slots[0] = 'new'
            head = 1
            if hold_reference:
                del previous
            self.assertEqual(expected, observed)

    def test_starting_resource_is_not_ready_even_without_transition_flag(self):
        conditions = {'healthy': True, 'prechecks': True}
        starting_count = 1
        stable_by_flags = all(conditions.values()) and not conditions.get('scaling', False)
        self.assertTrue(stable_by_flags)
        stable_after_work = stable_by_flags and starting_count == 0
        self.assertFalse(stable_after_work)


class JudgeWitnessIndexTests(unittest.TestCase):
    def test_every_judge_only_finding_has_an_evidence_record(self):
        directory = Path(__file__).parent
        corpus = json.loads((directory / 'corpus.json').read_text())
        index = json.loads((directory / 'judge_witnesses.json').read_text())
        expected = {
            (stage['task'], stage['checkpoint'], review, finding['ordinal'], finding['sha256'])
            for stage in corpus['stages'] if stage['regression'] == 'judge_only'
            for review in ('primary', 'secondary') for finding in stage[review]
        }
        actual = {
            (entry['task'], entry['checkpoint'], entry['review'], entry['ordinal'], entry['finding_sha256'])
            for entry in index['annotations']
        }
        self.assertEqual(len(expected), len(index['annotations']))
        self.assertEqual(expected, actual)
        verified = [entry for entry in index['annotations'] if entry['status'] != 'unreproduced']
        self.assertEqual(19, len(verified))
        self.assertEqual(11, sum(entry['status'] == 'confirmed' for entry in verified))
        for entry in verified:
            self.assertTrue(hasattr(JudgeWitnessTests, entry['test']))
            self.assertEqual('minimized_original_witness_and_static_candidate_trace', entry['reproduction_scope'])
        self.assertNotIn('/' + 'Users/', json.dumps(index))


if __name__ == '__main__':
    unittest.main()
