"""Exercise the same import and calculation at different public boundaries."""

import unittest


def calculate(invoice):
    return [invoice["region"], invoice["currency"], invoice["amount"]]


def import_invoice(document, calculate_total=calculate):
    return calculate_total(dict(document))


def legacy_import(document, calculate_total=calculate):
    return calculate_total({**document, "currency": "USD"})


def import_with_option(document, *, preserve_currency):
    if preserve_currency:
        return import_invoice(document)
    return legacy_import(document)


class PublicBoundary(unittest.TestCase):
    def test_prior_guarantee_and_changed_order_have_independent_observations(self):
        def observe(register):
            events = []
            register(events.append)
            return sorted(events), events

        def original(send):
            send("notice")
            send("receipt")

        def revised(send):
            send("receipt")
            send("notice")

        def missing_event(send):
            send("receipt")

        before, after = observe(original), observe(revised)
        self.assertEqual(before[0], after[0])
        self.assertEqual(before[0], ["notice", "receipt"])
        self.assertNotEqual(before[1], after[1])
        self.assertEqual(after[1], ["receipt", "notice"])
        self.assertNotEqual(observe(missing_event)[0], before[0])

    def setUp(self):
        self.documents = [
            {"region": "west", "currency": "USD", "amount": 7},
            {"region": "east", "currency": "EUR", "amount": 9},
        ]
        self.expected = [["west", "USD", 7], ["east", "EUR", 9]]

    def test_import_must_deliver_both_currencies(self):
        self.assertEqual(list(map(import_invoice, self.documents)), self.expected)
        self.assertEqual(list(map(legacy_import, self.documents)), [["west", "USD", 7], ["east", "USD", 9]])

    def test_calculation_accepts_prepared_input_independently_of_optional_import(self):
        self.assertEqual(list(map(calculate, self.documents)), self.expected)
        self.assertNotEqual(list(map(legacy_import, self.documents)), self.expected)

    def test_new_option_is_observable_through_the_existing_entry(self):
        def observe(entry):
            return [entry(document, preserve_currency=True) for document in self.documents]

        def ignores_option(document, *, preserve_currency):
            return legacy_import(document)

        self.assertEqual(observe(import_with_option), self.expected)
        self.assertEqual(observe(ignores_option), [["west", "USD", 7], ["east", "USD", 9]])
        self.assertEqual(import_with_option(self.documents[1], preserve_currency=False), ["east", "USD", 9])

    def test_factory_and_result_ownership(self):
        def observe(factory):
            process = factory()
            first = process(self.documents[0])
            batch = [process(document) for document in self.documents]
            first[0] = "changed"
            return batch, process(self.documents[0])

        def stale_factory():
            return legacy_import

        def shared_result():
            row = []

            def process(document):
                row[:] = calculate(document)
                return row

            return process

        self.assertEqual(observe(lambda: import_invoice), (self.expected, self.expected[0]))
        self.assertEqual(observe(stale_factory), ([["west", "USD", 7], ["east", "USD", 9]], self.expected[0]))
        self.assertEqual(observe(shared_result), ([self.expected[0], self.expected[0]], self.expected[0]))
