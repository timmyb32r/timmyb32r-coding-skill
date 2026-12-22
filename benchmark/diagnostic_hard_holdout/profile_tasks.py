"""Frozen independent pilot tasks and deterministic executable assertions."""

from itertools import product
import random


TASKS = (
    {"id": "expression_compiler", "stages": (
        {"requirement": """Implement solution.py with compile_expr(tree) -> Python source defining evaluate(env).
The returned source must run via exec in a fresh namespace, using only the standard library, independently of solution.py. Trees are lists: ['int', integer], ['var', name], ['add', left, right], ['sub', left, right], ['mul', left, right], ['div', left, right], ['lt', left, right], ['and', left, right], ['or', left, right], ['if', condition, true_branch, false_branch]. Values are Python ints (booleans are represented as 0 or 1). div is floor division. lt, and, or return 0/1; and/or short-circuit, if evaluates only the selected branch. A missing variable raises KeyError, division by zero raises ZeroDivisionError. Names are arbitrary strings, not necessarily Python identifiers. evaluate must not change env. All trees are well-formed."""},
        {"requirement": """Preserve all stage 1 behavior. Add ['let', name, value, body], where value executes before binding name and body sees a temporary binding, with lexical shadowing. Add ['sum', name, start, stop, body], summing body for each integer in range(start, stop), with name bound only inside body. Bounds evaluate once in the surrounding environment, empty range returns zero. Nested bindings may shadow one another and environmental variables. Errors propagate only from executed branches. Repeated evaluation of the same compiled source must be independent."""},
    )},
    {"id": "normalizer_inference", "stages": (
        {"requirement": """Implement solution.py with infer(examples) -> tuple of operation names, normalize(program, rows) -> list of strings. examples is a list of (rows, expected) pairs. Rows are lists of ASCII strings. Programs are exactly three ordered operations selected with repetition from ('lower', 'reverse', 'strip', 'upper', 'words'). Apply each operation elementwise in order: lower/upper are ASCII case conversions, reverse reverses characters, strip strips whitespace at both ends, words replaces each nonempty whitespace run with one space (leading/trailing runs are removed). infer chooses the lexicographically smallest matching tuple; raises ValueError when no program matches. An empty example list is valid. Neither function modifies inputs."""},
        {"requirement": """Preserve stage 1: infer(examples, version=1) and normalize(program, rows, version=1). Version 2 uses the same three-operation grammar extended by 'compact' (remove all ASCII whitespace), 'dedup' (remove duplicate entire strings, keeping first occurrence), 'sort' (lexicographically sort the current list), and 'drop' (remove empty strings). Operations run sequentially on the whole current list. infer applies version-specific grammar and the same tie-break. In version 1 the new operations remain unavailable; unknown versions raise ValueError in both functions."""},
    )},
    {"id": "reservation_ledger", "stages": (
        {"requirement": """Implement solution.py with class Ledger(stock). stock maps item names to nonnegative integer stock. apply(request_id, operations) returns True on success, False on insufficient available stock or invalid operation. Operations are tuples ('take' or 'return', item, positive integer units); unknown item, nonpositive units or unknown operation are invalid. Apply a batch sequentially and atomically. 'take' decreases available stock, 'return' increases it but must not exceed initial stock, even temporarily. A previously unseen request_id is recorded along with its exact operations and outcome, including failed requests. Repeating identical operations returns the original outcome with no effect, even if stock has changed. Reusing the ID with different operations raises ValueError. available() returns a fresh snapshot dict. Input dict and list ownership remain with callers."""},
        {"requirement": """Preserve stage 1. Add repr-independent persistence: export_state() returns a JSON-compatible dict; Ledger.restore(state) creates an independent ledger preserving initial stock, available stock, and all idempotency records, including failed batches and operation order. No particular internal snapshot schema is required; state is round-tripped using json.loads(json.dumps(...)). Returned snapshot and restored ledger do not share mutable state. Add 'move' operation ('move', source, destination, positive integer units), atomically take from source and return to destination, checking both constraints. When source equals destination the operation succeeds only if enough units were initially available at that step; stock is unchanged. Include move operations in exact replay identity. Unknown or invalid operations still fail atomically."""},
    )},
    {"id": "versioned_register", "stages": (
        {"requirement": """Implement solution.py with Register(). Each key is a string. update(key, version, value) where version is (nonnegative integer, string writer) and value is a string or None (deletion). Keep the record with lexicographically greatest version per key; identical version and value is an idempotent no-op; equal version with a different value raises ValueError if that version is the currently stored one. Older updates are ignored. read() returns a fresh dict of live keys to string values. merge(other) imports all records including deletions, using the same update semantics, and is atomic if a conflicting equal-version record is found. Neither merge input nor any returned snapshot may be mutated by later operations."""},
        {"requirement": """Preserve stage 1. Add compact(cutoffs) where cutoffs maps writer to a nonnegative integer watermark. Watermarks only increase (lower repeated watermarks have no effect). Forget a deleted key only if its version counter is <= its writer's watermark. Crucially, after compaction, future updates at or below a known writer watermark are ignored, including when a key is absent. Existing live records remain readable. merge(other) first atomically combines both watermark maps by per-writer max. It must not remove live records solely because of the watermark; live records actually present on either side are merge candidates even below watermark, except where the other replica has no record for the key and its own watermark BEFORE merge covers that version. Resolve remaining candidate records as in stage 1, then remove covered tombstones. A conflict rolls back both records and watermarks. All replicas are independent after merge."""},
    )},
)


def expression_check(tree, env, expected):
    return f"namespace = {{}}\nexec(compile_expr({tree!r}), namespace)\nenv = {env!r}\nassert namespace['evaluate'](env) == {expected!r}\nassert namespace['evaluate'](env) == {expected!r}\nassert env == {env!r}"


def expression(rng, env, depth, stage):
    if depth <= 0:
        if rng.randrange(2):
            name = rng.choice(list(env))
            return ['var', name], env[name]
        value = rng.randint(-7, 7)
        return ['int', value], value
    op = rng.choice(('add', 'sub', 'mul', 'div', 'lt', 'and', 'or', 'if') + (('let', 'sum') if stage == 2 else ()))
    if op in ('let', 'sum'):
        name = rng.choice(list(env) + ['new: name'])
        value, number = expression(rng, env, depth - 1, stage)
        if op == 'let':
            body, result = expression(rng, {**env, name: number}, depth - 1, stage)
            return [op, name, value, body], result
        start, stop = rng.randint(-3, 1), rng.randint(0, 4)
        # A sum body with a known polynomial avoids evaluating a second copy
        # of the compiler's arbitrary tree interpreter in the oracle.
        body = ['add', ['mul', ['var', name], ['var', name]], ['int', number]] if name not in env else ['mul', ['var', name], ['int', number]]
        result = sum(i * i + number if name not in env else i * number for i in range(start, stop))
        return [op, name, ['int', start], ['int', stop], body], result
    left, a = expression(rng, env, depth - 1, stage)
    right, b = expression(rng, env, depth - 1, stage)
    if op == 'if':
        third, c = expression(rng, env, depth - 1, stage)
        return [op, left, right, third], b if a else c
    if op == 'div' and b == 0:
        right, b = ['int', 1], 1
    result = {'add': lambda: a + b, 'sub': lambda: a - b, 'mul': lambda: a * b, 'div': lambda: a // b, 'lt': lambda: int(a < b), 'and': lambda: int(bool(a and b)), 'or': lambda: int(bool(a or b))}[op]()
    return [op, left, right], result


def expression_cases(stage, rng):
    public = [expression_check(['add', ['var', 'a b'], ['int', -3]], {'a b': 7}, 4), expression_check(['and', ['int', 0], ['div', ['int', 1], ['int', 0]]], {}, 0)]
    holdout = [expression_check(*expression_with_env(rng, stage)) for _ in range(18)]
    holdout.append(expression_check(['if', ['int', 1], ['int', 42], ['var', 'absent']], {}, 42))
    holdout.append("ns = {}\nexec(compile_expr(['div', ['int', 1], ['int', 0]]), ns)\ntry:\n    ns['evaluate']({})\nexcept ZeroDivisionError:\n    pass\nelse:\n    raise AssertionError('expected zero division')")
    if stage == 2:
        public.append(expression_check(['let', 'x', ['int', 4], ['sum', 'x', ['int', 0], ['var', 'x'], ['var', 'x']]], {'x': 8}, 6))
        holdout.append(expression_check(['let', 'x', ['int', 2], ['add', ['sum', 'x', ['int', 1], ['var', 'x'], ['let', 'x', ['int', 9], ['var', 'x']]], ['var', 'x']]], {'x': 8}, 11))
        holdout += [expression_check(*expression_with_env(rng, 1)) for _ in range(8)]
    return public, holdout


def expression_with_env(rng, stage):
    env = {'a': rng.randint(-4, 4), 'sp ace': rng.randint(-5, 5), "x'": rng.randint(-3, 3)}
    tree, answer = expression(rng, env, 4, stage)
    return tree, env, answer


OPERATIONS = ('lower', 'reverse', 'strip', 'upper', 'words')
EXTENDED_OPERATIONS = ('compact', 'dedup', 'sort', 'drop')


def normalizer_oracle(program, rows):
    result = list(rows)
    for op in program:
        if op == 'dedup':
            result = list(dict.fromkeys(result))
        elif op == 'sort':
            result = sorted(result)
        elif op == 'drop':
            result = [text for text in result if text]
        else:
            transform = {'lower': str.lower, 'upper': str.upper, 'strip': str.strip, 'reverse': lambda s: s[::-1], 'words': lambda s: ' '.join(s.split()), 'compact': lambda s: ''.join(s.split())}[op]
            result = list(map(transform, result))
    return result


def infer_check(examples, rows, stage):
    ops = OPERATIONS + (EXTENDED_OPERATIONS if stage == 2 else ())
    expected = next((p for p in product(sorted(ops), repeat=3) if all(normalizer_oracle(p, x) == y for x, y in examples)), None)
    suffix = ', version=2' if stage == 2 else ''
    call = f'infer({examples!r}{suffix})'
    if expected is None:
        return f'expect_error(lambda: {call})'
    return f'p = {call}\nassert p == {expected!r}\nassert normalize(p, {rows!r}{suffix}) == {normalizer_oracle(expected, rows)!r}'


def normalizer_cases(stage, rng):
    public = [infer_check([([' A ', 'b C'], ['a', 'b c'])], [' Ab '], 1), infer_check([], ['a', 'A'], 1)]
    holdout = []
    for version in range(1, stage + 1):
        ops = OPERATIONS + (EXTENDED_OPERATIONS if version == 2 else ())
        for _ in range(12):
            program = tuple(rng.choices(ops, k=3))
            rows = [''.join(rng.choices('aAbB xY\t', k=rng.randrange(9))) for _ in range(9)]
            examples = [(rows[:4], normalizer_oracle(program, rows[:4])), (rows[4:7], normalizer_oracle(program, rows[4:7]))]
            holdout.append(infer_check(examples, rows[2:] + [' x ', ' x ', 'A', ''], version))
        holdout.append(infer_check([(['x'], ['impossible'])], [], version))
    if stage == 2:
        public.append(infer_check([([' A ', 'a', ''], ['a'])], ['B', ' B ', ''], 2))
        holdout.append("expect_error(lambda: infer([], version=99))\nexpect_error(lambda: normalize(('lower',)*3, [], version=99))")
    return public, holdout


def ledger_trace(rng, stage):
    stock = {'a': 12, 'b': 15, 'c': 8}
    available = stock.copy()
    history = {}
    lines = [f'l = Ledger({stock!r})']
    for i in range(35):
        if history and rng.random() < .25:
            request_id = rng.choice(list(history))
            operations, result = history[request_id]
        else:
            request_id = f'request-{i}'
            operations = []
            for _ in range(rng.randint(1, 3)):
                item, units = rng.choice(list(stock)), rng.randint(1, 5)
                op = rng.choice(('take', 'return') + (('move',) if stage == 2 else ()))
                operations.append((op, item, rng.choice(list(stock)), units) if op == 'move' else (op, item, units))
            candidate = available.copy()
            result = True
            for operation in operations:
                op, item, *tail = operation
                units = tail[-1]
                if op in ('take', 'move'):
                    candidate[item] -= units
                    if candidate[item] < 0:
                        result = False
                if op in ('return', 'move'):
                    destination = tail[0] if op == 'move' else item
                    candidate[destination] += units
                    if candidate[destination] > stock[destination]:
                        result = False
            if result:
                available = candidate
            history[request_id] = (operations, result)
        lines += [f'assert l.apply({request_id!r}, {operations!r}) is {result!r}', f'assert l.available() == {available!r}']
        if stage == 2 and i in (9, 21):
            lines.append('l = Ledger.restore(json.loads(json.dumps(l.export_state())))')
    return '\n'.join(lines)


def ledger_cases(stage, rng):
    public = ["l = Ledger({'a': 5})\nassert l.apply('r', [('take', 'a', 2)]) is True\nassert l.apply('r', [('take', 'a', 2)]) is True\nassert l.available() == {'a': 3}\nassert l.apply('s', [('take', 'a', 1), ('take', 'a', 3)]) is False\nassert l.available() == {'a': 3}"]
    holdout = [ledger_trace(rng, v) for v in range(1, stage + 1) for _ in range(8)]
    holdout.append("stock = {'a': 2}\nl = Ledger(stock)\nstock['a'] = 99\nops = [('take', 'a', 3)]\nassert l.apply('failed', ops) is False\nops[0] = ('take', 'a', 1)\nexpect_error(lambda: l.apply('failed', ops))\nassert l.apply('failed', [('take', 'a', 3)]) is False\nsnapshot = l.available()\nsnapshot['a'] = 0\nassert l.available() == {'a': 2}")
    if stage == 2:
        public.append("l = Ledger({'a': 2, 'b': 2})\nassert l.apply('take', [('take', 'b', 1)])\nassert l.apply('move', [('move', 'a', 'b', 1)])\nr = Ledger.restore(json.loads(json.dumps(l.export_state())))\nassert r.available() == {'a': 1, 'b': 2}\nassert r.apply('move', [('move', 'a', 'b', 1)])\nassert r.available() == {'a': 1, 'b': 2}")
        holdout.append("l = Ledger({'a': 4})\nassert not l.apply('bad', [('take', 'a', 7)])\nstate = l.export_state()\nr = Ledger.restore(state)\nassert not r.apply('bad', [('take', 'a', 7)])\nassert r.apply('same', [('move', 'a', 'a', 4)])\nassert not r.apply('over', [('move', 'a', 'a', 5)])\nassert r.apply('take', [('take', 'a', 1)])\nassert l.available() == {'a': 4}\nassert Ledger.restore(state).available() == {'a': 4}")
    return public, holdout


def register_trace(rng):
    records = {}
    lines = ['r = Register()']
    for i in range(35):
        key = rng.choice(['a', 'b', 'c', 'd'])
        version = (rng.randrange(10), rng.choice(['A', 'B']))
        value = rng.choice([None, 'first', 'second'])
        if key in records and records[key][0] == version and records[key][1] != value:
            lines.append(f'expect_error(lambda: r.update({key!r}, {version!r}, {value!r}))')
        else:
            lines.append(f'r.update({key!r}, {version!r}, {value!r})')
            if key not in records or version > records[key][0]:
                records[key] = (version, value)
        visible = {key: value for key, (_, value) in records.items() if value is not None}
        lines.append(f'assert r.read() == {visible!r}')
    return '\n'.join(lines)


def register_cases(stage, rng):
    public = ["a = Register()\nb = Register()\na.update('x', (1, 'A'), 'old')\nb.update('x', (2, 'B'), None)\na.merge(b)\nassert a.read() == {}\na.update('x', (1, 'A'), 'stale')\nassert a.read() == {}"]
    holdout = [register_trace(rng) for _ in range(10)]
    holdout.append("a = Register()\nb = Register()\na.update('x', (5, 'A'), 'value')\nb.update('y', (7, 'B'), 'new')\nb.update('x', (5, 'A'), 'wrong')\nexpect_error(lambda: a.merge(b))\nassert a.read() == {'x': 'value'}\nassert b.read() == {'x': 'wrong', 'y': 'new'}")
    if stage == 2:
        public.append("a = Register()\na.update('x', (3, 'A'), None)\na.compact({'A': 3})\na.update('x', (2, 'A'), 'stale')\nassert a.read() == {}\na.update('x', (4, 'A'), 'new')\nassert a.read() == {'x': 'new'}")
        for _ in range(12):
            n = rng.randint(3, 12)
            holdout.append(f"a = Register()\nb = Register()\na.update('gone', ({n}, 'A'), None)\na.update('live', (1, 'A'), 'keep')\na.compact({{'A': {n}}})\nb.update('gone', ({n-1}, 'A'), 'obsolete')\nb.update('other', (1, 'B'), 'alive')\na.merge(b)\nassert a.read() == {{'live': 'keep', 'other': 'alive'}}\na.compact({{'A': 0}})\na.update('ghost', (1, 'A'), 'stale')\nassert a.read() == {{'live': 'keep', 'other': 'alive'}}\nb.merge(a)\nassert b.read() == {{'live': 'keep', 'other': 'alive'}}\nb.update('ghost', (1, 'A'), 'stale')\nassert b.read() == {{'live': 'keep', 'other': 'alive'}}")
        holdout.append("a = Register()\nb = Register()\na.update('x', (8, 'A'), 'original')\nb.update('x', (8, 'A'), 'conflict')\nb.compact({'B': 7})\nexpect_error(lambda: a.merge(b))\na.update('new', (1, 'B'), 'works')\nassert a.read() == {'x': 'original', 'new': 'works'}")
    return public, holdout


CASE_BUILDERS = {
    'expression_compiler': expression_cases,
    'normalizer_inference': normalizer_cases,
    'reservation_ledger': ledger_cases,
    'versioned_register': register_cases,
}


def task_cases(task_id, stage, repeat):
    if stage not in (1, 2) or repeat not in (1, 2, 3):
        raise ValueError('stage must be 1 or 2; repeat must be 1, 2 or 3')
    # Separate frozen seeds make repetitions independent while all arms see
    # identical cases within a repetition.
    rng = random.Random(36031 + stage * 1009 + repeat * 7919)
    public, holdout = CASE_BUILDERS[task_id](stage, rng)
    return {'public': public, 'holdout': holdout}
