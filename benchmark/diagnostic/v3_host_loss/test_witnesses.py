"""Original, independent witnesses for V3 self-test defects."""

from collections import deque
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


def shortest_legal_measurement(capacities, goal, starts_with):
    first, second = capacities
    initial = (first, 0) if starts_with == 0 else (0, second)
    prohibited = (0, second) if starts_with == 0 else (first, 0)
    queue = deque([(initial, 1)])
    visited = {initial}
    while queue:
        (one, two), steps = queue.popleft()
        if goal in (one, two):
            return steps, two if one == goal else one
        to_second = min(one, second - two)
        to_first = min(two, first - one)
        successors = (
            (first, two), (one, second), (0, two), (one, 0),
            (one - to_second, two + to_second),
            (one + to_first, two - to_first),
        )
        for state in successors:
            if state not in visited and state != prohibited:
                visited.add(state)
                queue.append((state, steps + 1))
    raise ValueError("No legal goal state")


class IndependentOracleTests(unittest.TestCase):
    def test_exclusive_union_sum(self):
        actual = sum(number for number in range(12) if number % 3 == 0 or number % 4 == 0)
        self.assertEqual(actual, 30)
        self.assertNotEqual(actual, 26)

    def test_legal_state_minimum(self):
        actual = shortest_legal_measurement((4, 9), 3, starts_with=1)
        self.assertEqual(actual, (16, 4))
        self.assertNotEqual(actual, (7, 0))

    def test_substitution_fixture(self):
        letters = "abcdefghijklmnopqrstuvwxyz"
        reflection = str.maketrans(letters, letters[::-1])
        def decode(ciphertext):
            return "".join(ciphertext.lower().split()).translate(reflection)

        self.assertEqual(decode("SVOOL DLIOD"), "helloworlw")
        self.assertEqual(decode("SVOOL DLIOW"), "helloworld")

    def test_stop_marker_must_align_with_codon_boundary(self):
        stop = {"UAA", "UAG", "UGA"}
        weak_input = "UCUAUG"
        cross_boundary_input = "UUAAUG"
        self.assertFalse(any(marker in weak_input for marker in stop))
        self.assertIn("UAA", cross_boundary_input)
        aligned = [cross_boundary_input[index:index + 3] for index in range(0, len(cross_boundary_input), 3)]
        self.assertEqual(aligned, ["UUA", "AUG"])
        self.assertTrue(stop.isdisjoint(aligned))

    def test_large_integer_type_is_not_a_value_oracle(self):
        number = 10 ** 20
        exact = number * (number + 1) * (2 * number + 1) // 6
        rounded = int(number * (number + 1) * (2 * number + 1) / 6)
        self.assertIsInstance(rounded, int)
        self.assertNotEqual(rounded, exact)

    def test_sibling_group_does_not_require_a_materialized_clique(self):
        children = 10_000
        symmetric_edges = children * (children - 1)
        memberships = children
        self.assertEqual(symmetric_edges, 99_990_000)
        self.assertEqual(memberships, 10_000)

    def test_impossible_triangle_range_is_proven_without_search(self):
        minimum, maximum = 90, 100
        self.assertGreater(2 * minimum * minimum, maximum * maximum)
        self.assertFalse(any(
            a * a + b * b == c * c
            for a in range(minimum, maximum + 1)
            for b in range(a, maximum + 1)
            for c in range(b, maximum + 1)
        ))

    @unittest.skipUnless(shutil.which("go"), "Go toolchain required for compiler witness")
    def test_go_complement_syntax(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            source = folder / "mask.go"
            output = folder / "mask.o"
            command = ["go", "tool", "compile", "-o", str(output), str(source)]
            source.write_text("package mask\nvar MaxMask = ~uint(0)\n")
            rejected = subprocess.run(command, capture_output=True, timeout=30, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            source.write_text("package mask\nvar MaxMask = ^uint(0)\n")
            accepted = subprocess.run(command, capture_output=True, timeout=30, text=True)
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            self.assertTrue(output.exists())


if __name__ == "__main__":
    unittest.main()
