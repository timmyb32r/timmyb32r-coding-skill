"""Independent counterexamples for regressions in evolving inference systems."""
from decimal import Decimal
from itertools import cycle, islice
import unittest


class EvolvingInferenceTest(unittest.TestCase):
    def test_new_stateful_operation_must_preserve_existing_transform(self):
        samples = [' cedar ', ' MAPLE', 'elm ']
        expected = ['CEDAR', 'MAPLE', 'ELM']
        transform = lambda values: [value.strip().upper() for value in values]
        memorized_cycle = lambda values: list(islice(cycle(expected), len(values)))
        self.assertEqual(transform(samples), expected)
        self.assertEqual(memorized_cycle(samples), expected)
        fresh = ['fern ', ' oak', 'FERN', ' birch']
        self.assertEqual(transform(fresh), ['FERN', 'OAK', 'FERN', 'BIRCH'])
        self.assertNotEqual(memorized_cycle(fresh), transform(fresh))

    def test_schema_semantics_distinguish_ordinal_from_identifier(self):
        def ordinal(rows):
            return list(enumerate(rows, start=1))

        original = [1, 2, 3]
        self.assertEqual([position for position, _ in ordinal(original)], original)
        reordered = [735, 18, 735, 7]
        self.assertEqual(ordinal(reordered), [(1, 735), (2, 18), (3, 735), (4, 7)])
        self.assertNotEqual([position for position, _ in ordinal(reordered)], reordered)

    def test_numeric_contract_requires_precision_and_serialized_scale(self):
        raw = ['0.13', '0.07', '0.11']
        exact = sum(map(Decimal, raw))
        binary = sum(map(float, raw))
        self.assertEqual(exact, Decimal('0.31'))
        self.assertEqual(format(exact, '.2f').encode(), b'0.31')
        # Accuracy at display precision must not hide an error in the value.
        self.assertNotEqual(Decimal(binary), exact)
        fraction = Decimal('0.2') + Decimal('0.1')
        self.assertEqual(format(fraction, '.2f').encode(), b'0.30')

    def test_previous_contract_still_detects_regression_after_extension(self):
        def old_dispatch(command, text):
            if command == 'normalize':
                return text.strip().lower()
            raise ValueError(command)

        def broken_extension(command, text):
            if command == 'normalize':
                return text.lower()
            if command == 'length':
                return len(text)
            raise ValueError(command)

        def previous_contract(dispatch):
            return dispatch('normalize', '  Oak ') == 'oak'

        def new_contract(dispatch):
            return dispatch('length', 'cedar') == 5

        self.assertTrue(previous_contract(old_dispatch))
        self.assertTrue(new_contract(broken_extension))
        self.assertFalse(previous_contract(broken_extension))

        def extension(command, text):
            if command == 'length':
                return len(text)
            return old_dispatch(command, text)

        self.assertTrue(previous_contract(extension))
        self.assertTrue(new_contract(extension))


if __name__ == '__main__':
    unittest.main()
