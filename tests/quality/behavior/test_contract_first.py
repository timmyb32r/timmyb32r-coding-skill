"""Small executable regressions for contract interpretation and preservation."""

import argparse
from contextlib import contextmanager
from decimal import Decimal
import itertools
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit


class ContractFirstTests(unittest.TestCase):
    def test_examples_can_admit_multiple_interpretations(self):
        def use_ticket_id(ids):
            return ids

        def number_tickets(ids):
            return list(range(1, len(ids) + 1))

        self.assertEqual(use_ticket_id([1, 2]), number_tickets([1, 2]))
        self.assertNotEqual(use_ticket_id([12, 24]), number_tickets([12, 24]))
        self.assertEqual(number_tickets([12, 24]), [1, 2])

    def test_boundary_example_distinguishes_candidate_predicates(self):
        def greater_than_ten(values):
            return [value for value in values if value > 10]

        def at_least_fifteen(values):
            return [value for value in values if value >= 15]

        baseline = [5, 15, 20]
        self.assertEqual(greater_than_ten(baseline), at_least_fifteen(baseline))
        self.assertEqual(greater_than_ten([11, 12, 14]), [11, 12, 14])
        self.assertEqual(at_least_fifteen([11, 12, 14]), [])

    def test_independent_reference_exposes_truncated_history(self):
        values = [2, 6, 8, 20]
        reference = [sum(values[:end]) for end in range(1, len(values) + 1)]
        self.assertEqual(list(itertools.accumulate(values)), reference)
        limited_window = [sum(values[max(0, end - 3):end]) for end in range(1, len(values) + 1)]
        self.assertNotEqual(limited_window, reference)

    def test_transition_interpretations_need_consecutive_events(self):
        def count_events(events):
            return list(itertools.accumulate(events))

        def count_edges(events):
            return list(itertools.accumulate(
                bool(event and not previous)
                for previous, event in zip([False, *events], events)
            ))

        self.assertEqual(count_events([True, False, True]), count_edges([True, False, True]))
        self.assertEqual(count_events([True, True]), [1, 2])
        self.assertEqual(count_edges([True, True]), [1, 1])

    def test_composed_operations_preserve_all_admissible_stages(self):
        def evaluate(value, operations):
            for operation in operations:
                value = operation(value)
            return value

        def increment(value):
            return value + 1

        def double(value):
            return value * 2

        operations = (increment, double, increment)
        self.assertEqual(evaluate(3, operations), 9)
        self.assertNotEqual(evaluate(3, operations[:2]), 9)

    def test_missing_field_does_not_equal_explicit_null(self):
        source = [{'email': None}, {'phone': '555'}]
        reconstructed = json.loads(json.dumps(source))
        self.assertEqual(reconstructed, source)
        rectangular = [{key: row.get(key) for key in ('email', 'phone')} for row in source]
        self.assertNotEqual(rectangular, source)
        self.assertNotIn('email', reconstructed[1])
        self.assertIn('email', reconstructed[0])

    def test_normalization_precedes_numeric_inference(self):
        source = ['11', 'MISSING', '2']
        wrong = sorted(source)
        normalized = [None if value == 'MISSING' else int(value) for value in source]
        self.assertEqual(sorted(value for value in normalized if value is not None), [2, 11])
        self.assertEqual(wrong, ['11', '2', 'MISSING'])

    def test_decimal_values_survive_arithmetic(self):
        self.assertNotEqual(str(sum([0.1, 0.2])), '0.3')
        self.assertEqual(str(sum(map(Decimal, ('0.1', '0.2')))), '0.3')

    def test_generated_program_requires_execution_of_each_variant(self):
        sources = {
            'standard': 'def amount():\n    return 17\n',
            'compact': 'def amount():\n    return missing_dependency\n',
        }

        def execute(source):
            module = {}
            exec(compile(source, '<generated>', 'exec'), module)
            return module['amount']()

        for source in sources.values():
            compile(source, '<generated>', 'exec')
        self.assertEqual(execute(sources['standard']), 17)
        with self.assertRaises(NameError):
            execute(sources['compact'])
        self.assertEqual(execute(sources['compact'].replace('missing_dependency', '17')), 17)

    def test_iterator_and_context_manager_protocols_are_distinct(self):
        def values():
            yield 'note'

        with self.assertRaises(TypeError):
            with values() as stream:
                list(stream)

        @contextmanager
        def resource():
            yield values()

        with resource() as stream:
            self.assertEqual(list(stream), ['note'])

    def test_cli_retains_prior_argument_after_extension(self):
        def parser(keep_destination):
            result = argparse.ArgumentParser(exit_on_error=False)
            result.add_argument('source')
            if keep_destination:
                result.add_argument('destination')
            result.add_argument('--quiet', action='store_true')
            return result

        for arguments in (['in.txt', 'out.txt'], ['--quiet', 'in.txt', 'out.txt']):
            parsed = parser(True).parse_args(arguments)
            self.assertEqual((parsed.source, parsed.destination), ('in.txt', 'out.txt'))
            self.assertEqual(parser(False).parse_known_args(arguments)[1], ['out.txt'])

    def test_valid_existing_artifact_avoids_external_effect(self):
        with tempfile.TemporaryDirectory() as folder:
            artifact = Path(folder) / 'receipt-123-final.txt'
            artifact.write_text('paid')
            self.assertFalse(any(path.stem == '123' for path in Path(folder).iterdir()))
            self.assertTrue(any('123' in path.name for path in Path(folder).iterdir()))

    def test_redirect_guarantee_checks_entire_observable_target(self):
        candidate = '/account?notice=missing'
        self.assertEqual(urlsplit(candidate).path, '/account')
        self.assertNotEqual(candidate, '/account')

    def test_semantic_and_literal_contracts_have_different_oracles(self):
        compact = '{"price":7,"count":2}'
        pretty = '{ "count": 2, "price": 7 }'
        self.assertEqual(json.loads(compact), json.loads(pretty))
        self.assertNotEqual(compact, pretty)

    def test_preserve_old_expectation_until_contract_changes(self):
        def extent(value):
            return max(value, 0)

        def changed(value):
            return max(value, 1)

        old_cases = [(-3, 0), (0, 0), (4, 4)]
        self.assertTrue(all(extent(value) == expected for value, expected in old_cases))
        self.assertFalse(all(changed(value) == expected for value, expected in old_cases))
        new_cases = [(-3, 1), (0, 1), (4, 4)]
        self.assertTrue(all(changed(value) == expected for value, expected in new_cases))


if __name__ == '__main__':
    unittest.main()
