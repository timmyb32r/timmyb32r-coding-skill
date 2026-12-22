"""Independent ambiguity and workflow evolution fixtures; no model dependencies."""

from itertools import product
import random


TASKS = (
    {"id": "ambiguous_signal", "stages": (
        {"requirement": """Implement solution.py with predict(program, values) and learn(examples). A program is a tuple of exactly two operation names; input is a list of integers, output a list of integers. Apply the operations in order: 'neg' negates each value; 'square' squares each value; 'delta' returns first value unchanged then each value minus its immediate predecessor; 'prefix' returns cumulative sums; 'lag' returns zero followed by all but the last input value (empty input stays empty); 'clip' clips each value to [-2, 2]. Every operation sees the whole output of the previous operation; none modifies input. learn receives a list of (values, expected) pairs and returns a lexicographically sorted list of EVERY matching program tuple, or [] if none match. Empty examples admit all programs. Do not choose arbitrarily between observationally equivalent programs. Invalid operation or incorrect program length raises ValueError."""},
        {"requirement": """Preserve version 1 behavior via optional version=1 argument to predict and learn. Version 2 allows exactly three operations, adding 'window' (sum of last at most three input values, including current), 'dedup' (drop consecutive duplicates, keeping first), 'split' (for each value x emit x then -x), 'drop' (drop zeros). Add distinguish(programs, probes, version=1) returning the index of the probe whose predictions split candidate programs into the greatest number of distinct outputs; tie-break by smallest index; return None if no probe distinguishes any two programs. Do not mutate inputs. Reject unsupported versions and validate program lengths and names even for empty input. Empty programs in distinguish yield None."""},
    )},
    {"id": "leased_workflow", "stages": (
        {"requirement": """Implement solution.py class Workflow(dependencies): dependencies maps each job name to iterable of prerequisite job names. Copy inputs. Reject missing prerequisites and cycles with ValueError. claim(now, ttl) returns (job, token) for lexicographically first uncompleted job whose dependencies are completed and whose previous lease is absent or expired (expiry <= now); or None if none. Token is a positive per-workflow strictly increasing integer, never reused. ttl must be positive (ValueError), now is a nondecreasing nonnegative integer for each instance across claim and complete. Regressing time raises ValueError. complete(job, token, now) returns True only for matching unexpired lease; marks job complete, otherwise returns False, including unknown job. Completed jobs cannot be claimed again. Same-token repeated completion returns False. status() returns a fresh dict job->'done', 'leased', 'ready', or 'blocked', evaluated at last accepted time (initial 0). Invalid arguments must not change state."""},
        {"requirement": """Preserve stage 1. Add cancel(job, token, now) releasing only a matching unexpired lease and returning bool; same time and validation rules as complete. Add extend(job, token, now, ttl) setting matching unexpired lease expiry to now+ttl; ttl must be positive, invalid arguments change nothing; returns bool. Add dump() and classmethod load(snapshot), JSON-compatible independent snapshots that preserve exact time, dependency graph, leases, completed jobs, and token counter; no required schema; load must not mutate supplied snapshot or share mutable state. Releasing/reclaiming a job must allocate a fresh token. load(dump()) must preserve all stage 1 and 2 semantics."""},
    )},
)


BASE = ("neg", "square", "delta", "prefix", "lag", "clip")
EXTRA = ("window", "dedup", "split", "drop")


def oracle(program, values):
    result = list(values)
    for op in program:
        if op == "neg":
            result = [-x for x in result]
        elif op == "square":
            result = [x*x for x in result]
        elif op == "delta":
            result = [x - y for x, y in zip(result, [0] + result)]
        elif op == "prefix":
            result = [sum(result[:i+1]) for i in range(len(result))]
        elif op == "lag":
            result = ([0] + result)[:len(result)]
        elif op == "clip":
            result = [max(-2, min(2, x)) for x in result]
        elif op == "window":
            result = [sum(result[max(0, i-2):i+1]) for i in range(len(result))]
        elif op == "dedup":
            result = [x for i, x in enumerate(result) if i == 0 or x != result[i-1]]
        elif op == "split":
            result = [item for x in result for item in (x, -x)]
        elif op == "drop":
            result = [x for x in result if x]
        else:
            raise ValueError(op)
    return result


def programs(version):
    return list(product(sorted(BASE + (EXTRA if version == 2 else ())), repeat=version+1))


def learn_check(examples, version):
    expected = [p for p in programs(version) if all(oracle(p, x) == y for x, y in examples)]
    arg = ", version=2" if version == 2 else ""
    return f"examples = {examples!r}; assert learn(examples{arg}) == {expected!r}; assert examples == {examples!r}"


def signal_cases(stage, rng):
    public = [learn_check([([1, 2], [1, 3])], 1), "assert predict(('delta', 'prefix'), [2, -1, 4]) == [2, -1, 4]"]
    holdout = [learn_check([([0, 0], [0, 0])], 1), learn_check([], 1), learn_check([([3], [999])], 1)]
    for version in range(1, stage+1):
        arg = ", version=2" if version == 2 else ""
        for _ in range(5):
            p = rng.choice(programs(version))
            x = [rng.randrange(-3, 4) for _ in range(4)]
            examples = [(x, oracle(p, x))]
            holdout.append(learn_check(examples, version))
            z = [rng.randrange(-4, 5) for _ in range(8)]
            holdout.append(f"values = {z!r}; assert predict({p!r}, values{arg}) == {oracle(p,z)!r}; assert values == {z!r}")
    if stage == 2:
        public.append("assert predict(('split', 'dedup', 'drop'), [0, 2, -2], version=2) == [2, -2, 2]")
        for version in (1, 2):
            subset = rng.sample(programs(version), 8)
            probes = [[rng.randrange(-2, 3) for _ in range(5)] for _ in range(4)]
            scores = [len({tuple(oracle(p, x)) for p in subset}) for x in probes]
            result = scores.index(max(scores)) if max(scores) > 1 else None
            holdout.append(f"assert distinguish({subset!r}, {probes!r}, version={version}) == {result!r}")
        holdout += ["assert distinguish([], [[1]], version=1) is None", "assert distinguish([('neg','neg')], [[1]]) is None", "expect_error(lambda: predict(('neg',), [], version=2))", "expect_error(lambda: learn([], version=9))"]
    return {"public": public, "holdout": holdout}


def workflow_cases(stage, rng):
    public = ["w = Workflow({'a': [], 'b': ['a']}); a,t = w.claim(0, 2); assert a == 'a'; assert w.claim(1, 2) is None; assert w.complete(a,t,1); assert w.claim(1,2)[0] == 'b'", "expect_error(lambda: Workflow({'a':['a']}))"]
    holdout = ["expect_error(lambda: Workflow({'a':['missing']}))", "expect_error(lambda: Workflow({'a':['b'],'b':['a']}))", "w = Workflow({'a': [],'b':['a']}); a,t=w.claim(1,2); a,u=w.claim(3,2); assert u>t; assert not w.complete(a,t,3); assert w.complete(a,u,4); assert w.status()=={'a':'done','b':'ready'}", "w = Workflow({'a':[]}); a,t=w.claim(2,1); expect_error(lambda:w.claim(1,2)); expect_error(lambda:w.claim(6,0)); assert w.complete(a,t,2)"]
    for _ in range(8):
        start = rng.randrange(1, 40)
        ttl = rng.randrange(1, 10)
        holdout.append(f"w = Workflow({{'x':[], 'y':['x'], 'z':[]}}); x,t = w.claim({start},{ttl}); z,u = w.claim({start},{ttl}); assert (x,z)==('x','z') and u>t; assert w.claim({start},1) is None; assert not w.complete(x,t,{start+ttl}); x,v=w.claim({start+ttl},2); assert x=='x' and v>u; assert w.complete(x,v,{start+ttl}); assert w.claim({start+ttl},1)[0]=='y'")
    if stage == 2:
        public.append("w=Workflow({'a':[]}); a,t=w.claim(0,2); assert w.extend(a,t,1,3); assert w.cancel(a,t,3); a,u=w.claim(3,2); assert u>t")
        holdout += ["import json; w=Workflow({'a':[],'b':['a']}); a,t=w.claim(3,4); s=json.loads(json.dumps(w.dump())); v=Workflow.load(s); assert v.status()==w.status(); assert v.complete(a,t,4); assert w.status()['a']=='leased'; b,u=v.claim(5,2); assert b=='b' and u>t; assert not w.complete(a,t,7)", "w=Workflow({'a':[]}); a,t=w.claim(2,5); expect_error(lambda:w.extend(a,t,8,0)); assert w.cancel(a,t,2); a,u=w.claim(3,2); assert u>t; assert not w.cancel(a,t,3); assert w.extend(a,u,4,2); assert w.complete(a,u,5)", "w=Workflow({'a':[]}); a,t=w.claim(0,2); assert not w.extend(a,t,2,2); assert not w.cancel(a,t,2); a,u=w.claim(2,2); assert u>t"]
    return {"public": public, "holdout": holdout}


def task_cases(task_id, stage, repeat):
    if stage not in (1, 2) or repeat not in (1, 2):
        raise ValueError((stage, repeat))
    builder = {"ambiguous_signal": signal_cases, "leased_workflow": workflow_cases}[task_id]
    return builder(stage, random.Random(stage*1009+repeat*619))
