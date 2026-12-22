"""Independent examples of regressions caused by underdetermined inference."""
import unittest
from itertools import product


def selected(rows, predicate):
    return [row['serial'] for row in rows if predicate(row)]


def summarize_batches(events, *, window=None):
    batch_number = 0
    running = []
    summaries = []
    for starts_batch, amount in events:
        if starts_batch or not running:
            batch_number += 1
            running = []
        running.append(amount)
        summaries.append((batch_number, sum(running), sum(running[-window:]) if window else sum(running)))
    return summaries


class InferenceGeneralizationTest(unittest.TestCase):
    def test_numeric_interval_preserves_distinct_hypotheses(self):
        observations = [(2, False), (9, True)]
        predicates = [
            lambda reading: reading > 2,
            lambda reading: reading > 5,
            lambda reading: reading >= 9,
        ]
        for predicate in predicates:
            self.assertEqual([predicate(x) for x, _ in observations],
                             [label for _, label in observations])
        # Fresh examples distinguish both boundary and comparator.
        self.assertEqual(len({tuple(p(x) for x in (3, 7)) for p in predicates}), 3)

    def test_incidental_identity_filter_is_exposed_by_independent_features(self):
        correct = lambda row: row['inspected']
        incidental = lambda row: row['serial'] != 'X2'
        training = [{'serial': 'X1', 'inspected': True}, {'serial': 'X2', 'inspected': False}]
        self.assertEqual(selected(training, correct), selected(training, incidental))
        fresh = [{'serial': serial, 'inspected': flag}
                 for serial, flag in product(('X2', 'Y9'), (False, True))]
        self.assertEqual(selected(fresh, correct), ['X2', 'Y9'])
        self.assertNotEqual(selected(fresh, incidental), selected(fresh, correct))

    def test_lookup_of_training_results_is_not_a_calculation(self):
        training = {2: 17, 7: 42}
        transform = lambda weight: 5 * weight + 7
        self.assertEqual({x: transform(x) for x in training}, training)
        novel_weights = (-9, 0, 3, 101)
        self.assertEqual([transform(x) for x in novel_weights], [-38, 7, 22, 512])
        self.assertNotEqual([training.get(x) for x in novel_weights],
                            [transform(x) for x in novel_weights])

    def test_batch_boundary_drives_every_dependent_result(self):
        events = [(True, 8), (False, 13), (True, 5), (False, 17)]
        actual = summarize_batches(events, window=2)
        self.assertEqual(actual, [(1, 8, 8), (1, 21, 21), (2, 5, 5), (2, 22, 22)])
        # Mutant: retain old total after resetting group index.
        stale_totals = [8, 21, 26, 43]
        self.assertNotEqual([total for _, total, _ in actual], stale_totals)

    def test_sequence_beyond_training_horizon_separates_windows(self):
        training = [(True, 3), (False, 7)]
        self.assertEqual(summarize_batches(training, window=2), summarize_batches(training))
        longer = training + [(False, 11), (True, 17), (False, 23), (False, 29)]
        self.assertEqual([recent for _, _, recent in summarize_batches(longer, window=2)],
                         [3, 10, 18, 17, 40, 52])
        self.assertNotEqual(summarize_batches(longer, window=2), summarize_batches(longer))


if __name__ == '__main__':
    unittest.main()
