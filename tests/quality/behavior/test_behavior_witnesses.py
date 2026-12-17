"""Small independent oracles for the observed wrong answers and missed checks."""

from collections import deque
from dataclasses import dataclass
from math import ceil
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest


@dataclass
class Inventory:
    stock: int

    def take(self, count):
        if count <= 0 or count > self.stock:
            raise ValueError("invalid withdrawal")
        self.stock -= count


class WithdrawBeforeChecking(Inventory):
    def take(self, count):
        self.stock -= count
        if self.stock < 0:
            raise ValueError("invalid withdrawal")


def install_order(requirements, finish_round):
    remaining = set(requirements)
    order = []
    while remaining:
        ready = sorted(name for name in remaining if not requirements[name] & remaining)
        finish_round(ready)
        order.extend(ready)
        remaining.difference_update(ready)
    return order


def reject_stalled_round(ready):
    if not ready:
        raise ValueError("dependency cycle")


def winning_marks(board):
    lines = [*board, *zip(*board)]
    lines.append([board[i][i] for i in range(3)])
    lines.append([board[i][2 - i] for i in range(3)])
    return {line[0] for line in lines if line[0] != " " and len(set(line)) == 1}


def bucket_trace(capacity, target):
    """Enumerate legal states in increasing move count after filling A."""
    first = (capacity[0], 0)
    forbidden = (0, capacity[1])
    paths = deque([[first]])
    visited = {first, forbidden}
    while paths:
        path = paths.popleft()
        a, b = path[-1]
        if target in (a, b):
            return path
        a_to_b = min(a, capacity[1] - b)
        b_to_a = min(b, capacity[0] - a)
        for state in (
            (capacity[0], b), (a, capacity[1]), (0, b), (a, 0),
            (a - a_to_b, b + a_to_b), (a + b_to_a, b - b_to_a),
        ):
            if state not in visited:
                visited.add(state)
                paths.append([*path, state])
    raise ValueError("unreachable target")


def count_rows_and_values(values):
    counted_values = sum(value is not None for value in values) if values else None
    return {"rows": len(values), "values": counted_values}


def aggregate_then_replace(prices, products):
    total = sum(prices)
    prices[:] = [len(product) for product in products]
    return total


def format_minutes(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def respects_schedule(schedule, requirements):
    if len(schedule) != len(requirements) or set(schedule) != set(requirements):
        return False
    positions = {job: index for index, job in enumerate(schedule)}
    return all(
        positions[prerequisite] < positions[job]
        for job, prerequisites in requirements.items()
        for prerequisite in prerequisites
    )


class ReadFailure(Exception):
    pass


class CacheMiss(ReadFailure):
    pass


def read_cached_value(read):
    try:
        return read()
    except CacheMiss:
        return "use default"
    except ReadFailure:
        return "retry"


def read_cached_value_with_general_handler_first(read):
    try:
        return read()
    except ReadFailure:
        return "retry"
    except CacheMiss:
        return "use default"


class BehaviorWitnessTest(unittest.TestCase):
    def test_failed_withdrawal_must_preserve_stock_and_allow_retry(self):
        for inventory, expected_stock in ((Inventory(5), 5), (WithdrawBeforeChecking(5), -1)):
            with self.subTest(implementation=type(inventory).__name__):
                # The ordinary path passes with either implementation.
                ordinary = type(inventory)(5)
                ordinary.take(2)
                self.assertEqual(ordinary.stock, 3)

                with self.assertRaisesRegex(ValueError, "invalid withdrawal"):
                    inventory.take(6)
                self.assertEqual(inventory.stock, expected_stock)
                if expected_stock == 5:
                    inventory.take(5)
                    self.assertEqual(inventory.stock, 0)
                else:
                    with self.assertRaisesRegex(ValueError, "invalid withdrawal"):
                        inventory.take(5)

    def test_valid_python_implementation_can_have_an_unloadable_test_suite(self):
        suite = dedent("""\
            import unittest
            from inventory import initial_stock

            class InventoryTest(unittest.TestCase):
                def test_initial_stock(self):
                    self.assertEqual(initial_stock(), 0)
        """)
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "inventory.py").write_text("def initial_stock():\n    return 0\n")
            broken = suite.replace("from inventory import initial_stock", "from inventory import starting_stock")
            (workspace / "test_inventory.py").write_text(broken, encoding="utf-8")
            def run_suite():
                return subprocess.run(
                    [sys.executable, "-IB", "-m", "unittest", "discover", "-s", ".", "-p",
                     "test_inventory.py"],
                    cwd=workspace,
                    env=os.environ | {"PYTHONSAFEPATH": "1"},
                    capture_output=True,
                    encoding="utf-8",
                    timeout=15,
                )

            result = run_suite()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cannot import name 'starting_stock'", result.stderr)

            (workspace / "test_inventory.py").write_text(suite, encoding="utf-8")
            result = run_suite()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Ran 1 test", result.stderr)

    def test_cyclic_installation_reports_failure_instead_of_waiting_for_work(self):
        requirements = {"catalog": {"store"}, "store": set()}
        self.assertEqual(install_order(requirements, reject_stalled_round), ["store", "catalog"])
        cycle = {"catalog": {"store"}, "store": {"catalog"}}
        with self.assertRaisesRegex(ValueError, "dependency cycle"):
            install_order(cycle, reject_stalled_round)

        observations = []

        def stop_after_repeating_stalled_state(ready):
            observations.append(ready)
            if len(observations) == 2:
                raise RuntimeError("no node selected in two rounds")

        # Bound the missing-progress witness independently of the clock.
        with self.assertRaisesRegex(RuntimeError, "no node selected in two rounds"):
            install_order(cycle, stop_after_repeating_stalled_state)
        self.assertEqual(observations, [[], []])

    def test_final_legal_move_changes_game_result(self):
        board = [[" "] * 3 for _ in range(3)]
        for mark, row, column in (
            ("X", 0, 1),
            ("O", 1, 2),
            ("X", 1, 1),
            ("O", 2, 0),
        ):
            board[row][column] = mark
        self.assertEqual(winning_marks(board), set())

        board[2][1] = "X"
        self.assertEqual(["".join(row) for row in board], [" X ", " XO", "OX "])
        self.assertEqual(winning_marks(board), {"X"})

    def test_two_rail_oracle_preserves_nul_and_punctuation(self):
        message = "a\x00.b."
        encoded = message[::2] + message[1::2]
        self.assertEqual(encoded, "a..\x00b")
        self.assertNotEqual(encoded, "a.\x00b.")

    def test_bucket_oracle_counts_moves_and_actual_other_volume(self):
        path = bucket_trace((3, 5), 4)
        self.assertEqual(
            path,
            [(3, 0), (0, 3), (3, 3), (1, 5), (1, 0), (0, 1), (3, 1), (0, 4)],
        )
        self.assertEqual((len(path), path[-1]), (8, (0, 4)))

    def test_empty_input_is_distinct_from_nonempty_all_null_input(self):
        self.assertEqual(count_rows_and_values([]), {"rows": 0, "values": None})
        self.assertEqual(count_rows_and_values([None]), {"rows": 1, "values": 0})
        self.assertEqual(count_rows_and_values([0]), {"rows": 1, "values": 1})
        self.assertNotEqual(count_rows_and_values([]), {"rows": 0, "values": 0})

    def test_later_update_does_not_change_earlier_aggregate(self):
        prices = [3]
        self.assertEqual(aggregate_then_replace(prices, ["pear"]), 3)
        self.assertEqual(prices, [4])
        self.assertNotEqual(sum(prices), 3)

    def test_three_trip_duration_is_rounded_on_the_cumulative_clock(self):
        # A reduced timeline with the same 00:03 vs 00:04 discrepancy as EVE.
        trips_seconds = (46, 60, 74)
        self.assertEqual(format_minutes(ceil(sum(trips_seconds) / 60)), "00:03")
        self.assertEqual(format_minutes(sum(ceil(seconds / 60) for seconds in trips_seconds)), "00:04")


    def test_schedule_contract_accepts_each_valid_independent_order(self):
        requirements = {"prepare": set(), "lint": set(), "package": {"prepare", "lint"}}
        for schedule in (
            ("prepare", "lint", "package"),
            ("lint", "prepare", "package"),
        ):
            with self.subTest(schedule=schedule):
                self.assertTrue(respects_schedule(schedule, requirements))

        for schedule in (
            ("package", "lint", "prepare"),
            ("prepare", "prepare", "package"),
            ("lint", "package"),
        ):
            with self.subTest(schedule=schedule):
                self.assertFalse(respects_schedule(schedule, requirements))

    def test_cache_miss_reaches_specific_handler_before_read_failure(self):
        def read_missing():
            raise CacheMiss("entry missing")

        def read_unavailable():
            raise ReadFailure("cache unavailable")

        self.assertEqual(read_cached_value(lambda: "cached"), "cached")
        self.assertEqual(read_cached_value(read_missing), "use default")
        self.assertEqual(read_cached_value(read_unavailable), "retry")
        self.assertEqual(read_cached_value_with_general_handler_first(read_missing), "retry")
