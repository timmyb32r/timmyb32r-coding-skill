"""Independent straightforward reference used only to validate the frozen checks."""

from itertools import permutations


def allocate(requests):
    occupied_until = []
    result = {}
    for request_id, start, end in sorted(
        requests, key=lambda request: (request[1], request[2], request[0])
    ):
        available = next(
            (
                index
                for index, occupied in enumerate(occupied_until)
                if occupied <= start
            ),
            len(occupied_until),
        )
        if available == len(occupied_until):
            occupied_until.append(end)
        else:
            occupied_until[available] = end
        result[request_id] = available
    return result


class Stock:
    def __init__(self):
        self.lots = {}

    def put(self, lot, quantity):
        if lot in self.lots:
            raise ValueError
        self.lots[lot] = quantity

    def remaining(self):
        return sum(self.lots.values())

    def take(self, quantity):
        if quantity > self.remaining():
            raise ValueError
        result = []
        for lot, value in self.lots.items():
            used = min(value, quantity)
            if used:
                result.append((lot, used))
                self.lots[lot] -= used
                quantity -= used
        return result


def gaps(bounds, covered):
    remaining = set(range(*bounds))
    for interval in covered:
        remaining.difference_update(range(*interval))
    result = []
    for position in sorted(remaining):
        if result and result[-1][1] == position:
            result[-1] = (result[-1][0], position + 1)
        else:
            result.append((position, position + 1))
    return result


def assign(workers, shifts):
    # The fixtures are tiny, so an exhaustive oracle is clearer than a second
    # implementation of the expected augmenting-path algorithm.
    best = {}
    choices = [*workers, *([None] * len(shifts))]
    for assignment in permutations(choices, len(shifts)):
        candidate = {
            shift_id: worker
            for (shift_id, skill), worker in zip(shifts, assignment)
            if worker is not None and skill in workers[worker]
        }
        if len(candidate) > len(best):
            best = candidate
    return best


class Meter:
    def __init__(self, window):
        self.window = window
        self.measurements = []

    def add(self, timestamp, value):
        if self.measurements and timestamp < self.measurements[-1][0]:
            raise ValueError
        self.measurements = [
            (time, measurement)
            for time, measurement in self.measurements
            if time > timestamp - self.window
        ]
        self.measurements.append((timestamp, value))
        return self.total()

    def total(self):
        return sum(value for _, value in self.measurements)


class Jobs:
    def __init__(self):
        self.pending = {}

    def enqueue(self, job_id, priority):
        if job_id in self.pending:
            raise ValueError
        self.pending[job_id] = priority

    def cancel(self, job_id):
        if job_id not in self.pending:
            return False
        del self.pending[job_id]
        return True

    def pop(self):
        if not self.pending:
            return None
        job_id = max(self.pending, key=self.pending.get)
        del self.pending[job_id]
        return job_id

    def reprioritize(self, job_id, priority):
        if job_id not in self.pending:
            return False
        self.pending[job_id] = priority
        return True
