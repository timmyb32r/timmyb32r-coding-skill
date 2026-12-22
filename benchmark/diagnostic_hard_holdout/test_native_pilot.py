import json
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "diagnostic"), *sys.path]):
    import native_pilot as pilot
import native_tasks as tasks
import native_confirmation as confirmation


class ReferenceDispatcher:
    def __init__(self):
        self.listeners = {}

    def subscribe(self, topic, listener, priority):
        if not isinstance(topic, str) or not isinstance(listener, str) or type(priority) is not int:
            raise ValueError("bad subscription")
        self.listeners.setdefault(topic, {})[listener] = priority

    def unsubscribe(self, topic, listener):
        return self.listeners.get(topic, {}).pop(listener, None) is not None

    def publish(self, topic, payload):
        names = self.listeners.get(topic, {})
        return [(name, deepcopy(payload)) for name in sorted(names, key=lambda key: -names[key])]

    def publish_batch(self, events):
        before = deepcopy(self.listeners)
        reports = []
        try:
            for kind, *args in events:
                if kind not in {"subscribe", "unsubscribe", "publish"}:
                    raise ValueError(kind)
                result = getattr(self, kind)(*args)
                if kind == "publish":
                    reports.append(result)
        except (ValueError, TypeError) as error:
            self.listeners = before
            raise ValueError("bad event") from error
        return reports


def expect_error(operation):
    try:
        operation()
    except ValueError:
        return
    raise AssertionError("expected ValueError")


class NativeFixtureTest(unittest.TestCase):
    def test_public_and_holdout_are_distinct_and_frozen(self):
        for task in tasks.TASKS:
            for stage in (1, 2):
                for repeat in (1, 2):
                    bank = tasks.task_cases(task['id'], stage, repeat)
                    self.assertEqual(bank, tasks.task_cases(task['id'], stage, repeat))
                    self.assertTrue(bank['public'] and bank['holdout'])
                    self.assertFalse(set(bank['public']) & set(bank['holdout']))
                    for entry in bank['public'] + bank['holdout']:
                        compile(entry, '<fixture>', 'exec')

    def test_ambiguity_can_be_resolved_by_sequence_probe(self):
        identity = ('neg', 'neg')
        stateful = ('prefix', 'clip')
        self.assertEqual(tasks.oracle(identity, [0, 0]), tasks.oracle(stateful, [0, 0]))
        self.assertNotEqual(tasks.oracle(identity, [1, 1, 1]), tasks.oracle(stateful, [1, 1, 1]))
        self.assertEqual(len(tasks.programs(1)), 36)
        self.assertEqual(len(tasks.programs(2)), 1000)

    def test_fresh_confirmation_reference_and_mutant(self):
        class WrongDispatcher(ReferenceDispatcher):
            def publish(self, topic, payload):
                return list(reversed(super().publish(topic, payload)))

        for stage in (1, 2):
            for repeat in (1, 2):
                bank = confirmation.task_cases('priority_dispatch', stage, repeat)
                self.assertFalse(set(bank['public']) & set(bank['holdout']))
                for check in bank['public'] + bank['holdout']:
                    exec(check, {"Dispatcher": ReferenceDispatcher, "expect_error": expect_error})
                with self.assertRaises(AssertionError):
                    exec(bank['public'][0], {"Dispatcher": WrongDispatcher, "expect_error": expect_error})

    def test_resume_rejects_changed_grader_source(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            plan = {'tasks': pilot.fixtures.TASKS}
            first = pilot.register(path, plan)
            self.assertEqual(pilot.register(path, plan), first)
            self.assertIn('run.py', first['sources'])
            with patch.object(pilot.provenance, 'source_hashes',
                              return_value={**first['sources'], 'run.py': 'changed'}):
                with self.assertRaisesRegex(ValueError, 'conflicts'):
                    pilot.register(path, plan)

    def test_native_author_sees_only_public_checks_and_prior(self):
        def fake(work, prompt, root, login, timeout):
            self.assertEqual({p.name for p in work.iterdir()}, {'solution.py','public_test.py'})
            self.assertEqual((work/'solution.py').read_text(), 'old')
            self.assertNotIn('secret', prompt)
            self.assertIn('assert True', (work/'public_test.py').read_text())
            (work/'solution.py').write_text('new')
            return {'usage': {}, 'tools': ['command_execution']}
        code, result = pilot.author('old', ['contract'], ['assert True'], 'guide', Path('/unused'), 3, execute=fake)
        self.assertEqual(code, 'new')
        self.assertEqual(result['tools'], ['command_execution'])

    def test_rejects_modified_public_test(self):
        def fake(work, *_):
            (work/'public_test.py').write_text('pass')
            return {}
        with self.assertRaisesRegex(RuntimeError, 'changed the public'):
            pilot.author('', ['contract'], ['assert True'], '', Path('/unused'), 3, execute=fake)

    def test_chain_carries_code_and_grades_hidden_outside_author(self):
        stages = confirmation.TASKS[0]
        grade = {'passed': 1, 'total': 1, 'checks': [{'pass': True}]}
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(pilot.run, 'quota'), \
             patch.object(pilot, 'author', side_effect=[('first', {}), ('second', {})]) as author, \
             patch.object(pilot, 'independent_reviews', return_value={}) as reviewer, \
             patch.object(pilot.holdout, 'grade', return_value=grade) as grader:
            rows = pilot.chain(Path(tmp), stages, 'vanilla', '', 1, 'image', Path('/unused'), 3)
            self.assertEqual(author.call_args_list[1].args[0], 'first')
            for call in author.call_args_list:
                self.assertEqual(call.args[2], confirmation.task_cases(stages['id'], len(call.args[1]), 1)['public'])
            self.assertEqual(grader.call_count, 4)
            self.assertEqual(reviewer.call_count, 2)
            self.assertEqual(rows[-1]['code'], 'second')
            self.assertEqual(pilot.chain(Path(tmp), stages,'vanilla','',1,'image',Path('/unused'),3), rows)
            self.assertEqual(author.call_count, 2)

    def test_repair_requires_verified_improvement(self):
        def checks(*flags):
            return {"checks": [{"pass": flag} for flag in flags]}
        self.assertTrue(pilot.confirmed_improvement(checks(True, False), checks(True, True)))
        self.assertFalse(pilot.confirmed_improvement(checks(True, False), checks(False, True)))
        self.assertFalse(pilot.confirmed_improvement(checks(True, False), checks(True, False)))

    def test_sandbox_blocks_other_user_and_scratch_trees(self):
        root = Path(tempfile.gettempdir()) / "isolated"
        login = Path.home() / "fake-auth.json"
        policy = pilot.permission_overrides(root, login)
        self.assertIn(json.dumps(str(login.resolve())) + '="deny"', policy[-1])
        self.assertIn(json.dumps(str((root / "home").resolve())) + '="deny"', policy[-1])


if __name__ == '__main__':
    unittest.main()
