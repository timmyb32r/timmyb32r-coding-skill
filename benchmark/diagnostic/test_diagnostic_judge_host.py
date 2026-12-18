"""Bounded original witnesses for host-exercise findings on green checkpoints."""

import calendar
import math
import re
import sys
import unicodedata
import unittest
from collections import Counter, deque
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
import json


class HostWitnessTests(unittest.TestCase):
    def test_hyphen_character_has_structural_meaning(self):
        text = 'North\u2010west passage'
        self.assertEqual('HYPHEN', unicodedata.name(text[5]))
        filtered = ''.join(c for c in text if not unicodedata.category(c).startswith('P'))
        self.assertEqual('Northwest passage', filtered)
        self.assertEqual(['North', 'west', 'passage'], text.replace('\u2010', ' ').split())

    def test_carry_must_cross_word_boundary(self):
        # A small 8-bit word makes the same boundary visible without native overflow.
        word_size = 8
        mask = (1 << word_size) - 1
        product = 127 * 2
        digit = 2
        high, low = divmod(product, 1 << word_size)
        carry, remainder = divmod(low + digit, 1 << word_size)
        self.assertEqual(0, ((high << word_size) | (remainder & mask)) // 4)
        self.assertEqual(64, (((high + carry) << word_size) | remainder) // 4)
        self.assertEqual(64, (product + digit) // 4)

    def test_byte_multiset_is_not_a_unicode_letter_multiset(self):
        # Exactly equal UTF-8 bytes but different Unicode code points.
        first, second = 'áģ', 'ãġ'
        self.assertEqual(Counter(first.encode()), Counter(second.encode()))
        self.assertNotEqual(Counter(first), Counter(second))
        # Different bytes cannot demonstrate that erroneous equivalence.
        self.assertNotEqual(Counter('ñó'.encode()), Counter('Ã±'.encode()))

    def test_unreachable_integer_sum_has_simple_divisibility_certificate(self):
        values, goal = [6, 12], 61
        self.assertNotEqual(0, goal % math.gcd(*values))
        reached = {0}
        pending = deque([0])
        while pending:
            total = pending.popleft()
            for value in values:
                new_total = total + value
                if new_total <= goal and new_total not in reached:
                    reached.add(new_total)
                    pending.append(new_total)
        self.assertNotIn(goal, reached)
        self.assertEqual(goal // 6 + 1, len(reached))

    def test_point_comparison_at_exact_radius_boundary(self):
        x, y = 1.0, 2.0**-27
        self.assertEqual(1.0, x*x + y*y)
        self.assertGreater(Fraction(x)**2 + Fraction(y)**2, 1)

    def test_cancellation_precedes_fixed_width_product(self):
        count = 2_200_000
        numerator = count * (count + 1) * (2 * count + 1)
        self.assertGreater(numerator, 2**64 - 1)
        self.assertLessEqual(numerator // 6, 2**63 - 1)
        self.assertNotEqual(numerator // 6, (numerator % 2**64) // 6)

    def test_independent_random_draws_need_more_than_range_assertions(self):
        requested_draws = []
        def draw():
            requested_draws.append(None)
            return 12

        reused = [draw()] * 6
        self.assertTrue(all(3 <= score <= 18 for score in reused))
        self.assertEqual(1, len(requested_draws))
        requested_draws.clear()
        independent = [draw() for _ in range(6)]
        self.assertEqual(reused, independent)
        self.assertEqual(6, len(requested_draws))

    def test_decimal_debts_cannot_keep_a_residue_after_full_repayment(self):
        self.assertNotEqual(0, 0.1 + 0.2 - 0.3)
        self.assertEqual(0, Decimal('0.1') + Decimal('0.2') - Decimal('0.3'))

    def test_finite_individual_values_can_overflow_their_total(self):
        amount = sys.float_info.max
        self.assertTrue(math.isfinite(amount))
        self.assertTrue(math.isinf(amount + amount))
        with self.assertRaises(ValueError):
            json.dumps({'balance': amount + amount}, allow_nan=False)

    def test_floating_exponential_has_finite_scaled_component(self):
        with self.assertRaises(OverflowError):
            math.exp(710)
        with localcontext() as context:
            context.prec = 80
            expected = Decimal(710).exp() / Decimal(2).sqrt()
        self.assertTrue(math.isfinite(float(expected)))

    def test_product_before_subtraction_can_overflow(self):
        actual = 1e308 * 1.8 - 5e307 * 0.5
        expected = Decimal('1e308') * Decimal('1.8') - Decimal('5e307') * Decimal('0.5')
        self.assertTrue(math.isinf(actual))
        self.assertTrue(math.isfinite(float(expected)))

    def test_rounding_power_before_evaluation_can_cross_float_ceiling(self):
        denominator = 2**52 - 1
        numerator = 1024 * denominator - 256
        self.assertEqual(1024.0, float(numerator) / float(denominator))
        with self.assertRaises(OverflowError):
            math.pow(2, 1024.0)
        with localcontext() as context:
            context.prec = 80
            exact = Decimal(2) ** (Decimal(numerator) / Decimal(denominator))
        self.assertTrue(math.isfinite(float(exact)))

    def test_wrapped_elapsed_time_can_become_negative(self):
        # The reported 200,000 hours twice does not overflow. A larger valid input does.
        reported = 200_000 * 3600 * 10**9
        self.assertLess(reported * 2, 2**63)
        elapsed_ns = 2_000_000 * 3600 * 10**9
        self.assertLess(elapsed_ns, 2**63)
        total = elapsed_ns * 2
        wrapped = ((total + 2**63) % 2**64) - 2**63
        self.assertLess(wrapped, 0)
        self.assertGreater(total, 0)

    def test_numbers_separated_by_noncontraction_apostrophe_are_two_tokens(self):
        phrase = "A height of 6'2."
        insensitive = re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z0-9]+)*", phrase)
        self.assertIn("6'2", insensitive)
        contraction_only = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)*|[0-9]+", phrase)
        self.assertEqual(['A', 'height', 'of', '6', '2'], contraction_only)

    def test_exact_text_assertion_catches_punctuation_change(self):
        expected = ['Start.', 'Continue!', 'Finish.']
        changed = ['Start.', 'Continue.', 'Finish.']
        self.assertEqual(len(expected), len(changed))
        self.assertEqual(expected[0], changed[0])
        self.assertEqual(expected[-1], changed[-1])
        self.assertNotEqual(expected, changed)

    def test_last_weekday_need_not_equal_last_calendar_day(self):
        year, month = 2022, 11
        last_day = calendar.monthrange(year, month)[1]
        thursdays = [day for day in range(1, last_day+1) if date(year, month, day).weekday() == 3]
        self.assertEqual(24, max(thursdays))
        self.assertNotEqual(last_day, max(thursdays))

    def test_valid_integer_can_exceed_decimal_conversion_limit(self):
        original_limit = sys.get_int_max_str_digits()
        try:
            sys.set_int_max_str_digits(4300)
            integer = 10**4400
            with self.assertRaises(ValueError):
                str(integer)
            # The number is not a palindrome by arithmetic alone.
            self.assertEqual(0, integer % 10)
            self.assertGreater(integer, 0)
        finally:
            sys.set_int_max_str_digits(original_limit)

    def test_unordered_pair_contract_accepts_different_order(self):
        first = [[0, 0], [0, 1], [0, 2]]
        second = [(0, 2), (0, 1), (0, 0)]
        self.assertNotEqual(first, second)
        self.assertCountEqual([tuple(pair) for pair in first], second)

    def test_accepted_numeric_coordinates_must_interoperate(self):
        first, second = 2.0, Decimal('3')
        self.assertIn(first, range(8))
        self.assertIn(second, range(8))
        with self.assertRaises(TypeError):
            _ = first - second
        self.assertEqual(1, abs(int(first) - int(second)))

    def test_complex_number_has_no_ordered_coordinate_comparison(self):
        with self.assertRaises(TypeError):
            _ = (1+2j) < 0
        self.assertNotIn(1+2j, range(8))

    def test_underflow_before_root_hides_representable_result(self):
        self.assertEqual(0.0, (1 / 10**400) ** 0.5)
        exact = (Decimal(1) / Decimal(10**400)).sqrt()
        self.assertEqual(1e-200, float(exact))

    def test_constant_base_does_not_need_unrepresentable_exponent(self):
        with self.assertRaises(OverflowError):
            _ = 10**400 / 1
        self.assertEqual(1, 1 ** (10**400))

    def test_independent_resistor_oracle(self):
        # A fixed color-to-digit example, no implementation-dependent expected value.
        self.assertEqual(580_000, (5*10 + 8) * 10**4)
        self.assertEqual(580, 580_000 // 1000)
        self.assertNotEqual(680, 580_000 // 1000)

    def test_random_fallback_needs_nonzero_controlled_choice(self):
        available = ['id-1', 'id-2', 'id-3']
        def select_free(draw, mutant=False):
            rank = 0 if mutant else draw(len(available))
            return available[rank]

        self.assertEqual(select_free(lambda count: 0), select_free(lambda count: 0, mutant=True))
        self.assertEqual('id-3', select_free(lambda count: count - 1))
        self.assertNotEqual('id-3', select_free(lambda count: count - 1, mutant=True))

    def test_division_by_zero_needs_explicit_public_error_mapping(self):
        with self.assertRaises(ZeroDivisionError):
            _ = 8 // 0
        with self.assertRaises(ValueError):
            try:
                _ = 8 // 0
            except ZeroDivisionError as cause:
                raise ValueError('invalid arithmetic input') from cause

    def test_public_failure_must_propagate_pool_exhaustion(self):
        def public_allocate(pool, swallow_failure=False):
            if not pool:
                if swallow_failure:
                    return '', None
                return '', ValueError('exhausted')
            return pool.pop(), None

        self.assertEqual(('one', None), public_allocate(['one'], True))
        self.assertEqual(('one', None), public_allocate(['one'], False))
        self.assertIsNone(public_allocate([], True)[1])
        self.assertIsInstance(public_allocate([], False)[1], ValueError)

    def test_eager_table_setup_can_fail_before_case_context(self):
        observed_cases = []
        def calculate():
            raise OverflowError('controlled defect')
        with self.assertRaises(OverflowError):
            cases = [('failing computation', calculate())]
            for name, result in cases:
                observed_cases.append(name)
        self.assertEqual([], observed_cases)
        for name, operation in [('failing computation', calculate)]:
            observed_cases.append(name)
            with self.assertRaises(OverflowError):
                operation()
        self.assertEqual(['failing computation'], observed_cases)


class HostAuditIndexTests(unittest.TestCase):
    def test_all_remaining_host_findings_are_individually_accounted_for(self):
        directory = Path(__file__).parent
        prior = json.loads((directory / 'judge_witnesses.json').read_text())['annotations']
        remaining = [entry for entry in prior
                     if entry['task'].startswith('ex-') and entry['status'] == 'unreproduced']
        audited = json.loads((directory / 'judge_host_annotations.json').read_text())['annotations']
        identity = ('task', 'checkpoint', 'review', 'ordinal', 'finding_sha256')
        expected = {tuple(entry[key] for key in identity) for entry in remaining}
        actual = {tuple(entry[key] for key in identity) for entry in audited}
        self.assertEqual(60, len(expected))
        self.assertEqual(expected, actual)
        self.assertEqual(len(expected), len(audited))
        self.assertEqual({'confirmed': 27, 'ambiguous': 29, 'false_positive': 4},
                         dict(Counter(entry['status'] for entry in audited)))
        for entry in audited:
            self.assertTrue(entry['method_inspected'])
            self.assertTrue(entry['rationale'])
            if 'test' in entry:
                self.assertTrue(hasattr(HostWitnessTests, entry['test']))
                self.assertEqual('minimized_original_witness_and_static_candidate_trace',
                                 entry['reproduction_scope'])
            else:
                self.assertEqual('static_candidate_and_requirement_trace', entry['reproduction_scope'])
        self.assertNotIn('/' + 'Users/', json.dumps(audited))


if __name__ == '__main__':
    unittest.main()
