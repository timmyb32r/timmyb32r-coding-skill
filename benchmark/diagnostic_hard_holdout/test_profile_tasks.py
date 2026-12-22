"""Exercise every frozen assertion against small independent reference models."""

import copy
from itertools import product
import json
import inspect
import operator
import unittest

from profile_tasks import TASKS, task_cases


def eval_tree(tree, env):
    op, *args = tree
    if op == 'int':
        return args[0]
    if op == 'var':
        return env[args[0]]
    if op == 'let':
        name, value, body = args
        return eval_tree(body, dict(env, **{name: eval_tree(value, env)}))
    if op == 'sum':
        name, start, stop, body = args
        return sum(eval_tree(body, dict(env, **{name: n})) for n in range(eval_tree(start, env), eval_tree(stop, env)))
    if op == 'if':
        return eval_tree(args[1 if eval_tree(args[0], env) else 2], env)
    left = eval_tree(args[0], env)
    if op == 'and':
        return int(bool(left and eval_tree(args[1], env)))
    if op == 'or':
        return int(bool(left or eval_tree(args[1], env)))
    arithmetic = {'add': operator.add, 'sub': operator.sub, 'mul': operator.mul, 'div': operator.floordiv, 'lt': operator.lt}
    return int(arithmetic[op](left, eval_tree(args[1], env)))


def compile_expr(tree):
    return 'import operator\n' + inspect.getsource(eval_tree) + f'\ndef evaluate(env):\n    return eval_tree({tree!r}, env)'


def normalize(program, rows, version=1):
    if version not in (1, 2):
        raise ValueError(version)
    output = list(rows)
    for op in program:
        if op == 'lower':
            output = [row.lower() for row in output]
        elif op == 'upper':
            output = [row.upper() for row in output]
        elif op == 'strip':
            output = [row.strip() for row in output]
        elif op == 'words':
            output = [' '.join(row.split()) for row in output]
        elif op == 'reverse':
            output = [row[::-1] for row in output]
        elif version == 2 and op == 'compact':
            output = [''.join(char for char in row if not char.isspace()) for row in output]
        elif version == 2 and op == 'dedup':
            output = [row for i, row in enumerate(output) if row not in output[:i]]
        elif version == 2 and op == 'sort':
            output.sort()
        elif version == 2 and op == 'drop':
            output = list(filter(None, output))
        else:
            raise ValueError(op)
    return output


def infer(examples, version=1):
    if version not in (1, 2):
        raise ValueError(version)
    names = ['lower', 'reverse', 'strip', 'upper', 'words']
    if version == 2:
        names.extend(['compact', 'dedup', 'sort', 'drop'])
    for program in product(sorted(names), repeat=3):
        if all(normalize(program, rows, version) == expected for rows, expected in examples):
            return program
    raise ValueError('no matching program')


class Ledger:
    def __init__(self, stock):
        self.stock = dict(stock)
        self.current = dict(stock)
        self.history = {}

    def apply(self, request_id, operations):
        signature = tuple(map(tuple, operations))
        if request_id in self.history:
            old, result = self.history[request_id]
            if old != signature:
                raise ValueError(request_id)
            return result
        result = self._apply(operations)
        self.history[request_id] = signature, result
        return result

    def _apply(self, operations):
        next_stock = self.current.copy()
        for op, item, *args in operations:
            units = args[-1]
            if item not in next_stock or units <= 0:
                return False
            if op in ('take', 'move'):
                if next_stock[item] < units:
                    return False
                next_stock[item] -= units
            if op in ('return', 'move'):
                destination = item if op == 'return' else args[0]
                if destination not in next_stock or next_stock[destination] + units > self.stock[destination]:
                    return False
                next_stock[destination] += units
            if op not in ('take', 'return', 'move'):
                return False
        self.current = next_stock
        return True

    def available(self):
        return self.current.copy()

    def export_state(self):
        return copy.deepcopy({'stock': self.stock, 'current': self.current, 'history': self.history})

    @classmethod
    def restore(cls, state):
        ledger = cls(state['stock'])
        ledger.current = state['current'].copy()
        ledger.history = {key: (tuple(map(tuple, record[0])), record[1]) for key, record in state['history'].items()}
        return ledger


class Register:
    def __init__(self):
        self.records = {}
        self.cutoffs = {}

    def update(self, key, version, value):
        if self._covered(version):
            return
        self._merge_record(key, version, value)

    def _merge_record(self, key, version, value):
        if key not in self.records or self.records[key][0] < version:
            self.records[key] = (version, value)
        elif self.records[key][0] == version and self.records[key][1] != value:
            raise ValueError(key)

    def _covered(self, version):
        return version[0] <= self.cutoffs.get(version[1], -1)

    def read(self):
        return {key: value for key, (_, value) in self.records.items() if value is not None}

    def compact(self, cutoffs):
        for writer, cutoff in cutoffs.items():
            self.cutoffs[writer] = max(cutoff, self.cutoffs.get(writer, -1))
        self.records = {key: (version, value) for key, (version, value) in self.records.items() if value is not None or not self._covered(version)}

    def merge(self, other):
        result = Register()
        for source, opposite in ((self, other), (other, self)):
            for key, (version, value) in source.records.items():
                if key not in opposite.records and opposite._covered(version):
                    continue
                result._merge_record(key, version, value)
        result.compact(self.cutoffs)
        result.compact(other.cutoffs)
        self.records, self.cutoffs = result.records, result.cutoffs


def expect_error(operation):
    with unittest.TestCase().assertRaises(ValueError):
        operation()


class FixturesTest(unittest.TestCase):
    def test_frozen_assertions_against_reference(self):
        for task in TASKS:
            for stage in (1, 2):
                for repeat in (1, 2, 3):
                    cases = task_cases(task['id'], stage, repeat)
                    for purpose, checks in cases.items():
                        for index, check in enumerate(checks):
                            with self.subTest(task=task['id'], stage=stage, repeat=repeat, purpose=purpose, index=index):
                                exec(check, dict(globals()))

    def test_holdout_rejects_representative_mutations(self):
        def leaked_compiler(tree):
            return compile_expr(tree).replace('    return eval_tree(', '    env["leaked"] = 1\n    return eval_tree(')

        class ForgottenReplay(Ledger):
            def apply(self, request_id, operations):
                return self._apply(operations)

        class ForgottenWatermarks(Register):
            def compact(self, cutoffs):
                super().compact(cutoffs)
                self.cutoffs.clear()

        mutations = (
            ('expression_compiler', {'compile_expr': leaked_compiler}),
            ('normalizer_inference', {'infer': lambda examples, version=1: ('upper',) * 3}),
            ('reservation_ledger', {'Ledger': ForgottenReplay}),
            ('versioned_register', {'Register': ForgottenWatermarks}),
        )
        for task_id, changes in mutations:
            with self.subTest(task=task_id):
                failures = 0
                for check in task_cases(task_id, 2, 3)['holdout']:
                    try:
                        exec(check, dict(globals(), **changes))
                    except Exception:
                        failures += 1
                self.assertGreater(failures, 0)

    def test_repetitions_are_independent_and_reproducible(self):
        self.assertEqual(len({task['id'] for task in TASKS}), 4)
        for task in TASKS:
            self.assertEqual(len(task['stages']), 2)
            for stage in (1, 2):
                first, second, third = [task_cases(task['id'], stage, repeat) for repeat in (1, 2, 3)]
                self.assertEqual(first, task_cases(task['id'], stage, 1))
                self.assertEqual(first['public'], second['public'])
                self.assertEqual(first['public'], third['public'])
                self.assertNotEqual(first['holdout'], second['holdout'])
                self.assertNotEqual(first['holdout'], third['holdout'])
                self.assertNotEqual(second['holdout'], third['holdout'])
                self.assertTrue(set(first['public']).isdisjoint(first['holdout']))


if __name__ == '__main__':
    unittest.main()
