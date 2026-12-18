import json
from pathlib import Path

tasks = []
def add(id, *stages):
    tasks.append(dict(id=id, stages=[dict(requirement=req.strip(),checks=checks.strip().split('\n---\n')) for req,checks in stages]))

add("quota-calendar", (
"""
Implement in solution.py a class Calendar(capacity) for a single integer-capacity resource. All supplied arguments satisfy their declared types: capacity, start, end, units are integers; ids are nonempty strings. A booking is (id,start,end,units) with half-open interval [start,end), start<end, units>0. Capacity must be positive. book(id,start,end,units) returns None and stores it if valid and at every time the sum of overlapping units is <= capacity. Reject duplicate ids, invalid intervals/units or overload with ValueError and no state change. cancel(id) returns None and removes an existing booking; missing id raises ValueError. load(start,end) returns a list of (left,right,total_units) covering the query window [start,end), including zero load, partitioned into maximal adjacent constant-load intervals; invalid query raises ValueError. Time can be negative and endpoints can be huge. Do not iterate over time ticks.
""", """
c = Calendar(4); c.book('a',-3,4,2); c.book('b',1,5,1); c.book('c',4,8,2)
assert c.load(-5,10) == [(-5,-3,0),(-3,1,2),(1,5,3),(5,8,2),(8,10,0)]
---
with expect_error(ValueError):
    c.book('d',3,6,2)
assert c.load(3,6) == [(3,5,3),(5,6,2)]
---
with expect_error(ValueError):
    c.book('a',7,9,1)
c.cancel('b')
assert c.load(0,9) == [(0,8,2),(8,9,0)]
---
with expect_error(ValueError):
    c.cancel('b')
with expect_error(ValueError):
    c.book('d',2,2,1)
c.book('b',10**12,10**12+5,4)
assert c.load(10**12-1,10**12+6) == [(10**12-1,10**12,0),(10**12,10**12+5,4),(10**12+5,10**12+6,0)]
"""),(
"""
Extend Calendar while preserving stage 1. reschedule(changes) takes a list of tuples (existing_id,new_start,new_end,new_units), possibly empty, and atomically replaces exactly the listed bookings. Duplicate ids in changes, missing bookings, invalid interval/units, or capacity overload in the final state raise ValueError and leave all bookings unchanged. Assess the final combined state, allowing swaps. Add earliest(start,end,duration,units), returning the smallest integer t>=start with t+duration<=end such that an additional booking of units over [t,t+duration) fits, or None if impossible. Invalid start>=end, nonpositive duration or units raises ValueError; units greater than capacity and durations longer than the query window simply return None. Use event boundaries rather than scanning time ticks.
""","""
d=Calendar(3); d.book('a',0,5,3); d.book('b',5,9,3)
d.reschedule([('a',5,9,3),('b',0,5,3)])
d.cancel('a')
assert d.load(0,10)==[(0,5,3),(5,10,0)]
---
d.book('c',7,11,2); d.book('e',13,17,2)
assert d.earliest(0,30,3,2)==17
assert d.earliest(0,30,4,1)==5
assert d.earliest(0,12,3,2) is None
---
before=d.load(-1,20)
with expect_error(ValueError):
    d.reschedule([('b',6,10,3),('c',0,1,1),('e',2,8,3)])
assert d.load(-1,20)==before
---
with expect_error(ValueError):
    d.reschedule([('b',0,1,1),('b',2,3,1)])
d.reschedule([])
assert d.earliest(10**12,10**12+50,4,2)==10**12
assert d.earliest(0,10,11,1) is None
"""))

add("provenance-routing",(
"""
Implement route(edges, origin, destination, required) returning the optimal route through a directed multigraph or None. edges is a list of (edge_id,source,target,minutes,tag), with unique nonempty string edge ids, nonempty string node/tag names and positive integer minutes. origin/destination are nonempty strings, required is an ordered list of tag strings, possibly empty. A walk can repeat nodes and edges. Required tags must occur as an ordered subsequence of traversed tags; each traversal can consume at most one required tag, other tags may be skipped. Choose by smallest total minutes, then smallest number of traversed edges, then lexicographically smallest tuple of edge ids (ordinary Python tuple comparison). Return (total_minutes, tuple_of_edge_ids). The empty walk is allowed when origin==destination and requirements are empty. All input data valid; do not mutate inputs. Your algorithm must terminate even when no path can satisfy requirements in a cyclic graph.
""","""
g=[('f','A','B',1,'x'),('a','A','B',1,'x'),('r','B','A',1,'y'),('b','B','C',3,'z'),('d','A','C',2,'z')]
assert route(g,'A','C',['x','y','x','z'])==(6,('a','r','a','b'))
assert route(g,'A','C',[])==(2,('d',))
---
assert route(g,'A','A',['x','x'])==(4,('a','r','a','r'))
assert route(g,'A','A',[])==(0,())
assert route(g,'A','C',['missing']) is None
---
h=[('a','A','B',1,'x'),('z','B','C',1,'y'),('b','A','C',2,'x')]
assert route(h,'A','C',['x'])==(2,('b',))
assert route(h,'A','C',['y','x']) is None
"""),(
"""
Keep route API and behavior. Add route_with_budget(edges, origin, destination, required, max_cost, forbidden_pairs). Here edges have six fields (edge_id,source,target,minutes,tag,cost) with nonnegative integer costs. max_cost is a nonnegative integer. forbidden_pairs is a set of (previous_tag,next_tag) tuples, prohibiting adjacent traversals with those tag combinations; the first edge has no previous tag restriction. All data valid. Optimize using the exact same criteria as route (cost is only a constraint), with total edge cost <= max_cost. Return the same output format or None. Multiple partial paths to the same node may differ in cost, collected requirements and last tag. Avoid enumerating unrestricted walks; inputs can contain cycles and zero-cost edges.
""","""
g=[('a','A','B',1,'x',4),('b','A','B',4,'x',0),('c','B','C',1,'y',2),('d','B','D',1,'z',0),('e','D','C',1,'y',1),('f','A','B',2,'z',1)]
assert route_with_budget(g,'A','C',['x','y'],3,set())==(5,('b','c'))
assert route_with_budget(g,'A','C',['y'],3,{('z','y')})==(5,('b','c'))
---
assert route_with_budget(g,'A','C',['x','y'],5,{('x','y')})==(3,('a','d','e'))
assert route_with_budget(g,'A','C',['x','y'],0,set()) is None
---
h=[('a','A','B',1,'x',0),('r','B','A',1,'x',0),('b','B','C',1,'y',0),('d','A','C',2,'y',0)]
assert route_with_budget(h,'A','C',['x','x','x','y'],0,set())==(4,('a','r','a','b'))
assert route_with_budget(h,'A','C',['x','x','x','y'],0,{('x','x')}) is None
"""))

add("layered-configuration",(
"""
Implement resolve(layers) taking a sequence of dictionaries with JSON-like values (dicts with string keys, lists, and scalar strings, integers, bools, None). Process layers in order starting from {}. When a dict is used as a value, recursively merge keys into the prior dict at that key (or into a new empty dict if the prior value is missing/non-dict). A dict exactly {'$delete': True} at a key removes that key if present; absent removal is a no-op. Other values, including lists and None, replace the prior value in full. Directives are interpreted only in dictionary value positions, never within lists; top-level layers are always ordinary dictionaries. Return a deep-independent resulting dictionary; neither input mutations afterward nor result mutations may change the other. Assume valid input, and that no literal dict exactly like the directive is intended at a dictionary value position.
""","""
a={'service':{'port':80,'debug':True,'limits':{'cpu':2,'ram':4}},'jobs':[{'$delete':True}],'env':'dev'}
b={'service':{'debug':None,'limits':{'cpu':{'$delete':True},'disk':8}},'env':{'name':'prod'},'absent':{'$delete':True}}
assert resolve([a,b])=={'service':{'port':80,'debug':None,'limits':{'ram':4,'disk':8}},'jobs':[{'$delete':True}],'env':{'name':'prod'}}
---
r=resolve([a,b]); r['jobs'][0]['$delete']=False; r['service']['limits']['disk']=100
assert a['jobs']==[{'$delete':True}] and b['service']['limits']['disk']==8
---
assert resolve([{'x':1},{'x':{'a':{'$delete':True}}},{'x':{'z':[None,1]}}])=={'x':{'z':[None,1]}}
assert resolve([{'$delete':True},{}])=={'$delete':True}
"""),(
"""
Extend resolve with two exact-dictionary directives at dictionary value positions. {'$append': [items...]} appends a deep copy of that list to the existing list, or creates a new list if the key is missing. Prior non-list, or non-list directive argument, raises ValueError. {'$ref': [key,...]} defers a reference to a nonempty absolute path of string dictionary keys. Process all layers and merges first; refs are opaque replacing values during merge (a subsequent ordinary nested dictionary starts from empty, a subsequent append to a ref is invalid). After merging, recursively replace reference directives inside dictionaries with the fully resolved value of their targets, even if an intermediate path element is itself a ref to a dictionary. Deep-copy per reference. Missing paths, empty path, non-list or non-string key elements, traversing a non-dictionary, or reference cycles raise ValueError. References inside lists remain literal, and a referenced list is copied as-is. Unrecognized or multi-key dicts are ordinary dicts. All errors leave input data unchanged.
""","""
l=[{'target':{'vals':[1]},'alias':{'$ref':['target']},'x':{'$ref':['alias','vals']}},{'target':{'vals':{'$append':[2,{'$ref':['target']}]}}}]
r=resolve(l)
assert r=={'target':{'vals':[1,2,{'$ref':['target']}]},'alias':{'vals':[1,2,{'$ref':['target']}]},'x':[1,2,{'$ref':['target']}]}
r['x'].append(3); r['alias']['vals'].append(4)
assert r['target']['vals']==[1,2,{'$ref':['target']}]
---
assert resolve([{'a':{'$ref':['missing']}},{'a':{'nested':1},'b':{'$append':[5]}}])=={'a':{'nested':1},'b':[5]}
---
with expect_error(ValueError):
    resolve([{'a':{'b':{'$ref':['a']}}}])
with expect_error(ValueError):
    resolve([{'a':{'$ref':['b','x']},'b':{'$ref':['a']}}])
with expect_error(ValueError):
    resolve([{'a':1},{'a':{'$append':[]}}])
---
with expect_error(ValueError):
    resolve([{'a':{'$ref':['z']},'z':[]},{'a':{'$append':[1]}}])
assert resolve([{'a':{'$append':[{'$ref':['missing']}]} }])=={'a':[{'$ref':['missing']}]}
"""))

add("inventory-fulfillment",(
"""
Implement Warehouse() representing units of one SKU, partitioned into lots. All arguments have valid declared types: lot/order ids are nonempty strings; expiry and now integer days; qty positive integer (invalid nonpositive values raise ValueError). receive(lot,expiry,qty) registers a globally unique lot id (including exhausted lots) or raises ValueError for duplicate id. reserve(order,now,qty) atomically reserves qty from unreserved stock with expiry>now, choosing earliest expiry then lexicographically smallest lot id, exhausting each chosen lot before next. Return tuple of (lot,qty) in selection order. An order id already used successfully is globally unavailable for new reserve. Invalid qty, duplicate id or insufficient eligible units raises ValueError with no change. release(order) releases all reserved units, including expired ones, and closes the active order. ship(order) removes all its reserved units permanently and closes the order. Both return None; missing/closed orders raise ValueError. stock() returns dict mapping ALL received lots to tuple (expiry,unreserved,reserved), including fully exhausted lots. It must be an independent snapshot. Time can move backwards between calls; no implicit destruction of expired stock.
""","""
w=Warehouse(); w.receive('b',10,4); w.receive('a',10,3); w.receive('c',8,2)
assert w.reserve('one',7,6)==(('c',2),('a',3),('b',1))
assert w.reserve('two',9,2)==(('b',2),)
---
with expect_error(ValueError):
    w.reserve('three',9,3)
assert w.stock()=={'a':(10,0,3),'b':(10,1,3),'c':(8,0,2)}
w.release('one'); w.ship('two')
assert w.stock()=={'a':(10,3,0),'b':(10,2,0),'c':(8,2,0)}
---
with expect_error(ValueError):
    w.reserve('one',0,1)
with expect_error(ValueError):
    w.receive('a',20,8)
assert w.reserve('three',8,4)==(('a',3),('b',1))
"""),(
"""
Add revise(order,now,qty) and transfer(source,target,qty). revise changes an existing active order's total quantity by provisionally releasing all its reservations then rerunning allocation using current stock and supplied now (including newly received and newly available lots). If invalid or insufficient, roll back fully. Return the new allocation tuple; order remains active under same id. transfer moves qty of reserved units from active source to a distinct active target without checking expiry, keeping the global reserved and unreserved counts unchanged. Transfer in ascending (expiry,lot id) order from source allocations, accumulating allocations at target. Source must retain at least one unit, or raise ValueError. Invalid orders/nonpositive qty/move to self all raise ValueError with no change. Return None. Add allocation(order) returning current nonzero allocations for an active order in ascending (expiry,lot id) order, closed/missing raises ValueError.
""","""
p=Warehouse(); p.receive('a',12,4); p.receive('b',9,5); p.receive('c',15,6)
assert p.reserve('x',8,6)==(('b',5),('a',1))
assert p.reserve('y',8,4)==(('a',3),('c',1))
---
p.transfer('x','y',3)
assert p.allocation('x') == (('b',2),('a',1))
assert p.allocation('y') == (('b',3),('a',3),('c',1))
assert p.stock()=={'a':(12,0,4),'b':(9,0,5),'c':(15,5,1)}
---
with expect_error(ValueError):
    p.revise('y',10,10)
assert p.allocation('y') == (('b',3),('a',3),('c',1))
assert p.revise('x',9,4)==(('a',1),('c',3))
---
p.release('y')
assert p.revise('x',0,4)==(('b',4),)
with expect_error(ValueError):
    p.transfer('x','y',1)
p.ship('x')
assert p.stock()=={'a':(12,4,0),'b':(9,1,0),'c':(15,6,0)}
"""))

add("transaction-reconciliation",(
"""
Implement reconcile(expected, actual, tolerance), returning an optimal one-to-one matching of transactions. Each input is a list of (id,account,amount,day), where id and account are nonempty strings, ids are unique within each list, amount and day are integers, tolerance is nonnegative integer. Match only equal account and amount with absolute difference in day <= tolerance. Optimize first maximum number of matched pairs, then minimum total absolute day difference over pairs, then lexicographically smallest tuple of pairs (expected_id,actual_id) sorted lexicographically. Return that tuple; input may be empty; ids can coincide across the two sides. Do not mutate inputs. Solution should support at least 40 transactions per side, including identical dates, without exponential enumeration.
""","""
e=[('e2','x',100,2),('e1','x',100,0),('e3','y',-5,0)]
a=[('a2','x',100,3),('a1','x',100,1),('a3','y',-5,1)]
assert reconcile(e,a,1)==(('e1','a1'),('e2','a2'),('e3','a3'))
---
assert reconcile([('e1','x',1,1),('e2','x',1,4)],[('a1','x',1,3),('a2','x',1,0)],2)==(('e1','a2'),('e2','a1'))
---
assert reconcile([('e1','x',1,4),('e2','x',1,0)],[('a1','x',1,1),('a2','x',1,3)],4)==(('e1','a2'),('e2','a1'))
---
assert reconcile([('z','x',1,0),('a','x',1,0)],[('n','x',1,0)],0)==(('a','n'),)
---
n=40
e=[(f'e{i:02}','x',1,0) for i in reversed(range(n))]; a=[(f'a{i:02}','x',1,0) for i in reversed(range(n))]
assert reconcile(e,a,0)==tuple((f'e{i:02}',f'a{i:02}') for i in range(n))
"""))

add("dependency-execution",(
"""
Implement schedule(tasks, workers), where tasks is a dictionary mapping each unique nonempty task name to (duration, resources, dependencies). duration is a positive integer; resources a set of strings representing exclusive resources (concurrent tasks cannot share any resource); dependencies a set of task names. workers is a positive integer. At time zero and each completion time, first mark ALL tasks completing at that time as finished and release their resources. Then repeatedly start the lexicographically smallest pending task whose dependencies are all finished and whose resources are all free, until no worker is free or no eligible task exists. All tasks run to completion without preemption and each occupies one worker. Advance to the next completion if tasks remain. Raise ValueError for nonpositive worker count/duration, undefined dependencies, or any dependency cycle; empty tasks return {}. Return a dictionary task name -> (start,end). Do not mutate inputs or advance time by integer ticks.
""","""
t={'A':(3,{'disk'},set()),'B':(5,{'disk'},set()),'C':(3,{'net'},set()),'D':(2,{'net'},{'A','C'}),'E':(1,set(),{'B'}),'F':(2,{'gpu'},set())}
assert schedule(t,2)=={'A':(0,3),'C':(0,3),'B':(3,8),'D':(3,5),'F':(5,7),'E':(8,9)}
---
assert schedule({'z':(10**12,set(),set()),'a':(1,set(),{'z'})},1)=={'z':(0,10**12),'a':(10**12,10**12+1)}
---
with expect_error(ValueError):
    schedule({'a':(1,set(),{'b'}),'b':(1,set(),{'a'}),'z':(1,set(),set())},2)
with expect_error(ValueError):
    schedule({'a':(1,set(),{'b'})},2)
"""))

Path(__file__).with_name('tasks.json').write_text(json.dumps(tasks,indent=2))
