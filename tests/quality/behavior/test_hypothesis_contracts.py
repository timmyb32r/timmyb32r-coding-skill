"""Small executable counterexamples for inference and representation contracts."""
from itertools import product
import json
import random
import unittest


def observations(program, rows):
    return [program(row) for row in rows]


class HypothesisContractsTest(unittest.TestCase):
    def test_equal_observations_do_not_imply_equal_programs(self):
        programs = [lambda row: row["distance"] * 3,
                    lambda row: row["ticket"] * 12]
        training = [{"distance": 4 * index, "ticket": index}
                    for index in range(1, 4)]
        self.assertEqual(observations(programs[0], training),
                         observations(programs[1], training))
        held_out = [{"distance": 7, "ticket": 42}]
        self.assertEqual(observations(programs[0], held_out), [21])
        self.assertNotEqual(observations(programs[0], held_out),
                            observations(programs[1], held_out))

    def test_new_matching_family_does_not_hide_existing_sequence_hypothesis(self):
        def running_total(values):
            total = 0
            results = []
            for value in values:
                total += value
                results.append(total)
            return results

        def scaled_value(values):
            return [value * 2 for value in values]

        # On this sample a row-local expression and a stateful calculation agree.
        def previous_plus_current(values):
            return [sum(values[max(0, i - 1):i + 1]) for i in range(len(values))]

        samples = [([0, 3, 3], [0, 3, 6])]
        families = {"cumulative": [running_total], "local": [scaled_value],
                    "window": [previous_plus_current]}

        def compatible(programs, observations):
            return [program for program in programs
                    if all(program(values) == expected for values, expected in observations)]

        old = compatible(families["cumulative"], samples)
        added = compatible(families["local"] + families["window"], samples)
        self.assertEqual(old, [running_total])
        self.assertEqual(added, [previous_plus_current])
        candidates = compatible([program for family in families.values() for program in family], samples)
        self.assertEqual(candidates, [running_total, previous_plus_current])
        distinguishing = ([2, 4, 1, 7], [2, 6, 7, 14])
        self.assertEqual(compatible(candidates, samples + [distinguishing]), old)
        # A first-fit rule that prioritizes the new family cannot recover the
        # existing behavior even after the contract supplies further evidence.
        self.assertEqual(compatible(added, samples + [distinguishing]), [])

    def test_known_program_yields_identifying_training_and_fresh_inputs(self):
        rng = random.Random(819)
        hypotheses = [(factor, offset) for factor, offset in
                      product(range(-2, 4), range(-3, 5))]
        for factor, offset in hypotheses:
            training = [(x, factor * x + offset) for x in (-7, 2)]
            compatible = [(a, b) for a, b in hypotheses
                          if all(a * x + b == y for x, y in training)]
            self.assertEqual(compatible, [(factor, offset)])
            # A different range and length tests extrapolation, not memorization.
            inputs = rng.sample(range(20, 200), 7)
            expected = [sum([x] * abs(factor)) *
                        (-1 if factor < 0 else 1) + offset for x in inputs]
            actual = [factor * x + offset for x in inputs]
            self.assertEqual(actual, expected)
            self.assertNotEqual([dict(training).get(x) for x in inputs], expected)

    def test_example_literals_are_not_field_specific_exceptions(self):
        def transform(row, field, limit):
            return row[field] > limit

        def example_special_case(row, field, limit):
            return transform(row, field, 12 if field == "size" else limit)

        for field in ("size", "weight", "temperature"):
            for limit in (4, 18):
                with self.subTest(field=field, limit=limit):
                    self.assertEqual([transform({field: value}, field, limit)
                                      for value in (limit - 1, limit, limit + 1)],
                                     [False, False, True])
        self.assertFalse(example_special_case({"size": 5}, "size", 4))
        self.assertTrue(transform({"size": 5}, "size", 4))

    def test_absence_marker_is_bound_to_source_contract(self):
        def decode(value, marker):
            if value == marker:
                return None
            return value

        raw = ["?", "17", ""]
        normalized = [decode(value, "?") for value in raw]
        self.assertEqual(normalized, [None, "17", ""])
        self.assertEqual(decode("?", "-"), "?")
        self.assertEqual(sum(int(v) for v in normalized if v not in (None, "")), 17)
        with self.assertRaises(ValueError):
            int(raw[0])

    def test_text_content_and_structured_serialization_are_distinct(self):
        def encode(content, mode):
            if mode == "verbatim":
                return content.encode()
            return json.dumps(content, ensure_ascii=False).encode()

        self.assertEqual(encode("blue", "verbatim"), b"blue")
        self.assertEqual(encode("blue", "structured"), b'"blue"')
        self.assertNotEqual(json.dumps("blue").encode(),
                            encode("blue", "verbatim"))

    def test_element_separator_preserves_empty_records_and_whitespace(self):
        records = ["", "  ", "one", "", "two"]
        self.assertEqual("\n".join(records), "\n  \none\n\ntwo")
        self.assertNotEqual("".join(records), "\n".join(records))
        self.assertNotEqual("\n".join(record.strip() for record in records),
                            "\n".join(records))

    def test_state_is_updated_before_output_selection_with_group_reset(self):
        def evaluate(events, skip_hidden=False):
            totals = {}
            emitted = []
            for group, value, visible, reset in events:
                if skip_hidden and not visible:
                    continue
                if reset:
                    totals[group] = 0
                totals[group] = totals.get(group, 0) + value
                if visible:
                    emitted.append(totals[group])
            return emitted

        events = [("north", 7, True, False), ("south", 3, True, False),
                  ("north", 5, False, False), ("north", 4, True, False),
                  ("south", 1, False, True), ("south", 2, True, False)]
        self.assertEqual(evaluate(events), [7, 3, 16, 3])
        self.assertNotEqual(evaluate(events, skip_hidden=True), [7, 3, 16, 3])


if __name__ == "__main__":
    unittest.main()
