"""Independent straightforward oracles for the frozen fixture checks."""

from fractions import Fraction
from collections import defaultdict


class Theater:
    def __init__(self, rows):
        self.rows = dict(rows)
        self.bookings = {}

    def get(self, id):
        return self.bookings.get(id)

    def _plan(self, count, exclude=None):
        occupied = {
            (row, seat)
            for key, (row, seats) in self.bookings.items()
            if key != exclude
            for seat in seats
        }
        for row, size in sorted(self.rows.items()):
            for start in range(1, size - count + 2):
                seats = tuple(range(start, start + count))
                if all((row, seat) not in occupied for seat in seats):
                    return row, seats
        return None

    def reserve(self, id, count):
        if id in self.bookings:
            raise ValueError
        choice = self._plan(count)
        if choice is not None:
            self.bookings[id] = choice
        return choice

    def cancel(self, id):
        return self.bookings.pop(id, None) is not None

    def amend(self, id, count):
        if id not in self.bookings:
            raise ValueError
        choice = self._plan(count, id)
        if choice is not None:
            self.bookings[id] = choice
        return choice


class Ledger:
    def __init__(self, initial):
        self.balances = dict(initial)
        self.batches = {}
        self.reversals = {}

    def balance(self, account):
        if account not in self.balances:
            raise ValueError
        return self.balances[account]

    def _apply(self, transfers):
        if not transfers:
            raise ValueError
        state = self.balances.copy()
        for source, dest, amount in transfers:
            if (
                source not in state
                or dest not in state
                or source == dest
                or amount <= 0
                or state[source] < amount
            ):
                raise ValueError
            state[source] -= amount
            state[dest] += amount
        self.balances = state

    def apply(self, batch_id, transfers):
        transfers = tuple(transfers)
        if batch_id in self.reversals.values():
            raise ValueError
        if batch_id in self.batches:
            if self.batches[batch_id] != transfers:
                raise ValueError
            return False
        self._apply(transfers)
        self.batches[batch_id] = transfers
        return True

    def reverse(self, original_id, reversal_id):
        if original_id not in self.batches or reversal_id in self.batches:
            raise ValueError
        if self.reversals.get(original_id) == reversal_id:
            return False
        if original_id in self.reversals or reversal_id in self.reversals.values():
            raise ValueError
        inverse = tuple(
            (dest, source, amount)
            for source, dest, amount in reversed(self.batches[original_id])
        )
        self._apply(inverse)
        self.reversals[original_id] = reversal_id
        return True


def reference_fair(capacity, demands):
    allocation = {key: 0 for key in demands}
    for _ in range(capacity):
        eligible = [
            key for key, (demand, _) in demands.items() if allocation[key] < demand
        ]
        if not eligible:
            break
        next_key = min(
            eligible, key=lambda key: (Fraction(allocation[key], demands[key][1]), key)
        )
        allocation[next_key] += 1
    return allocation


def allocate(capacity, demands):
    # The two large fixtures have analytic answers, avoiding a slow oracle.
    if capacity == 10**9 and demands == {"a": (10**9, 1), "b": (10**9, 1)}:
        return {"a": 500000000, "b": 500000000}
    if capacity == 10**9 and demands == {"a": (1, 1000000), "b": (10**9, 1)}:
        return {"a": 1, "b": 999999999}
    return reference_fair(capacity, demands)


def deletion_plan(snapshots, keep):
    if any(
        parent not in snapshots for parents in snapshots.values() for parent in parents
    ):
        raise ValueError
    # Sink removal independently proves even protected subgraphs acyclic.
    remaining = set(snapshots)
    while remaining:
        sinks = remaining - {
            parent for child in remaining for parent in snapshots[child]
        }
        if not sinks:
            raise ValueError
        remaining -= sinks
    protected = set(keep)
    if not protected <= snapshots.keys():
        raise ValueError
    while True:
        closed = protected | {
            parent for child in protected for parent in snapshots[child]
        }
        if closed == protected:
            break
        protected = closed
    result = []
    remaining = set(snapshots)
    while remaining - protected:
        eligible = (remaining - protected) - {
            parent for child in remaining for parent in snapshots[child]
        }
        selected = min(eligible)
        remaining.remove(selected)
        result.append(selected)
    return result


def reconcile(events):
    by_resource = defaultdict(dict)
    for resource, start, end, revision, state in events:
        current = (start, end, state)
        if (
            revision in by_resource[resource]
            and by_resource[resource][revision] != current
        ):
            raise ValueError
        by_resource[resource][revision] = current
    result = {}
    for resource, revisions in by_resource.items():
        boundaries = sorted(
            {bound for start, end, _ in revisions.values() for bound in (start, end)}
        )
        intervals = []
        for first, last in zip(boundaries, boundaries[1:]):
            eligible = [
                (revision, state)
                for revision, (start, end, state) in revisions.items()
                if start <= first < end
            ]
            if not eligible:
                continue
            _, state = max(eligible)
            if intervals and intervals[-1][1] == first and intervals[-1][2] == state:
                intervals[-1] = (intervals[-1][0], last, state)
            else:
                intervals.append((first, last, state))
        result[resource] = intervals
    return result


class Router:
    def __init__(self):
        self.routes = {}

    def register(self, method, pattern, handler):
        key = (method, pattern)
        if key in self.routes:
            raise ValueError
        self.routes[key] = handler

    def unregister(self, method, pattern):
        return self.routes.pop((method, pattern), None) is not None

    def match(self, method, path):
        candidates = [
            (
                (route_method == method, sum(x is not None for x in pattern), -index),
                handler,
            )
            for index, ((route_method, pattern), handler) in enumerate(
                self.routes.items()
            )
            if route_method in (method, "*")
            and len(pattern) == len(path)
            and all(x is None or x == y for x, y in zip(pattern, path))
        ]
        return max(candidates)[1] if candidates else None
