"""Independent straightforward reference oracles for the new holdout."""

from copy import deepcopy
from itertools import combinations


def redact(records, paths, replacement="[redacted]"):
    def walk(node, location):
        if any(
            len(path) == len(location)
            and all(
                expected is None
                or (type(expected) == type(actual) and expected == actual)
                for expected, actual in zip(path, location)
            )
            for path in paths
        ):
            return replacement
        if isinstance(node, dict):
            return {key: walk(value, (*location, key)) for key, value in node.items()}
        if isinstance(node, list):
            return [walk(value, (*location, index)) for index, value in enumerate(node)]
        return node

    return walk(records, ())


def choose(windows):
    ordered = sorted(windows, key=lambda w: (w[1], w[2], w[0]))
    if all(left[2] <= right[1] for left, right in zip(ordered, ordered[1:])):
        return [w[0] for w in ordered]
    best = ()
    best_rank = (0, 0, ())
    for count in range(len(ordered) + 1):
        for subset in combinations(ordered, count):
            if any(left[2] > right[1] for left, right in zip(subset, subset[1:])):
                continue
            rank = (
                -sum(w[3] for w in subset),
                count,
                tuple(sorted(w[0] for w in subset)),
            )
            if rank < best_rank:
                best_rank = rank
                best = subset
    return [w[0] for w in best]


def aging(invoices, payments, as_of):
    outstanding = {}
    credit = 0
    days = sorted(
        {day for _, day, _, _ in invoices if day <= as_of}
        | {day for day, _ in payments if day <= as_of}
    )
    due = {id_: due for id_, _, due, _ in invoices}
    for day in days:
        for id_, issue, _, amount in invoices:
            if issue == day:
                outstanding[id_] = amount
        credit += sum(amount for payment_day, amount in payments if payment_day == day)
        for id_ in sorted(outstanding, key=lambda id_: (due[id_], id_)):
            paid = min(credit, outstanding[id_])
            outstanding[id_] -= paid
            credit -= paid
    return outstanding, credit


class Store:
    def __init__(self):
        self.live = {}
        self.snapshots = {}
        self.next_id = 0

    def put(self, key, value):
        self.live[key] = deepcopy(value)

    def delete(self, key):
        if key not in self.live:
            return False
        del self.live[key]
        return True

    def open(self):
        id_ = self.next_id
        self.next_id += 1
        self.snapshots[id_] = deepcopy(sorted(self.live.items()))
        return id_

    def close(self, id_):
        if id_ not in self.snapshots:
            return False
        del self.snapshots[id_]
        return True

    def page(self, id_, offset, limit):
        if id_ not in self.snapshots:
            raise ValueError
        rows = self.snapshots[id_]
        start = offset or 0
        result = deepcopy(rows[start : start + limit])
        end = start + len(result)
        return result, end if end < len(rows) else None
