import json
import sys
from contextlib import contextmanager

tasks=[]
def task(name, *stages):
    tasks.append(dict(id=name, stages=[dict(requirement=r, checks=c.strip().split('\n')) for r,c in stages]))
@contextmanager
def expect_error(typ):
    try:
        yield
    except typ:
        pass
    else:
        raise AssertionError('missing exception')

task('seat_inventory',
('''Implement solution.py with class SeatInventory(capacities), a mapping of leg names to nonnegative integer capacity. Each booking(id, legs, units) atomically reserves units on every distinct leg in legs; return True if booked, False for insufficient inventory. Invalid input (duplicate booking ID, repeated legs, empty legs, unknown leg, nonpositive units) raises ValueError without changing anything. Use method book(id, legs, units). cancel(id) frees every leg and returns True, or False if ID absent. available() returns a fresh mapping of remaining capacities. Booking IDs may be reused after cancellation.''',
'''
i=SeatInventory({'A':4,'B':3,'C':5})
assert i.book('one',['A','B'],2)
assert not i.book('too',['B','C'],2)
assert i.available()=={'A':2,'B':1,'C':5}
with expect_error(ValueError): i.book('one',['C'],1)
with expect_error(ValueError): i.book('bad',['C','C'],1)
with expect_error(ValueError): i.book('bad',['C','Z'],1)
assert i.book('too',['C','A'],2)
assert i.cancel('one') and not i.cancel('one')
assert i.book('one',['B'],3)
a=i.available(); a['A']=999
assert i.available()=={'A':2,'B':0,'C':3}
'''),
('''Extend SeatInventory with change(id, legs, units): atomically replace an existing booking, considering its own reservations available during the feasibility test. Same leg/unit validation as book; missing id raises ValueError. Return False if infeasible and retain the old booking. Add exchange(changes), mapping existing IDs to (legs, units), to replace multiple bookings atomically using the combined released inventory. Empty exchange succeeds; malformed entries or missing IDs raise ValueError before assessing available capacity. Return True or False with no partial changes. Existing methods retain behavior.''',
'''
j=SeatInventory({'A':3,'B':3,'C':2})
assert j.book('a',['A'],3) and j.book('b',['B'],3)
assert not j.change('a',['B'],3)
assert j.exchange({'a':(['B'],3),'b':(['A'],3)})
assert not j.exchange({'a':(['A','C'],2),'b':(['A','C'],2)})
assert j.available()=={'A':0,'B':0,'C':2}
with expect_error(ValueError): j.exchange({'a':(['A'],99),'ghost':(['C'],1)})
assert j.change('a',['B','C'],2)
assert j.available()=={'A':0,'B':1,'C':0}
assert j.cancel('a') and j.available()=={'A':0,'B':3,'C':2}
assert j.exchange({})
'''))

task('timeline_labels',
('''Implement solution.py function overlay(records, start, end). Each record is (left,right,label,priority), integer bounds with left<right, string label, integer priority. On half-open query interval [start,end), return a list of (left,right,label) maximal contiguous spans, using active record greatest priority and on ties the later record in the input. Gaps have label None. Clip to query. Merge adjacent spans with identical label even if winning record changes. Empty query returns []; inverted query or an invalid record (including outside query) raises ValueError.''',
'''
r=[(-3,4,'a',1),(2,6,'b',2),(3,5,'c',2),(5,8,'b',2),(8,9,'b',0),(0,10,'z',-1)]
assert overlay(r,-5,12)==[(-5,-3,None),(-3,2,'a'),(2,3,'b'),(3,5,'c'),(5,9,'b'),(9,10,'z'),(10,12,None)]
assert overlay(r,3,7)==[(3,5,'c'),(5,7,'b')]
assert overlay([],2,2)==[]
with expect_error(ValueError): overlay([(9,9,'x',0)],0,1)
with expect_error(ValueError): overlay([],2,1)
'''),
('''Add overlay_diff(before, after, start, end), output (left,right,previous_label,new_label) only where the visible labels differ, merging adjacent segments only when both labels match. None denotes a gap. Apply overlay validation to both record lists. All existing behavior persists. The functions must work efficiently in endpoints rather than time units, including coordinates of magnitude 10**12.''',
'''
b=[(0,6,'a',4),(6,10,'b',0)]
a=[(1,8,'c',1),(3,5,'a',2),(9,11,'b',3)]
assert overlay_diff(b,a,-1,12)==[(0,1,'a',None),(1,3,'a','c'),(5,6,'a','c'),(6,8,'b','c'),(8,9,'b',None),(10,11,None,'b')]
assert overlay_diff([(0,3,'x',1),(3,8,'x',2)],[(1,9,'x',0)],0,10)==[(0,1,'x',None),(8,9,None,'x')]
assert overlay_diff([],[(0,10**12,'x',1)],-10**12,10**12)==[(0,10**12,None,'x')]
with expect_error(ValueError): overlay_diff([],[(5,4,'z',9)],0,0)
'''))

task('replica_reconcile',
('''Implement solution.py function merge_snapshots(base, left, right), each argument mapping string paths to string contents. An absent path means deletion. Per path, if both branches agree choose that value; otherwise if exactly one changed relative to base choose the changed value; otherwise report conflict. Return (result, conflicts) with result containing resolved present paths only and conflicts mapping unresolved path to tuple (base_value,left_value,right_value) using None for absence. Inputs must be left intact. Then implement resolve(result, conflicts, choices), choices mapping conflict paths to one of 'base','left','right', with all and only conflict paths required; unknown choice or missing/extra path raises ValueError. Return a new fully resolved dictionary.''',
'''
b={'a':'old','d':'gone','z':'keep','q':'q'}
l={'a':'new','z':'keep','q':'ql','n':'nl','s':'same'}
r={'a':'old','d':'modified','z':'keep','q':'qr','n':'nr','s':'same'}
m,c=merge_snapshots(b,l,r)
assert m=={'a':'new','z':'keep','s':'same'}
assert c=={'d':('gone',None,'modified'),'q':('q','ql','qr'),'n':(None,'nl','nr')}
assert resolve(m,c,{'d':'left','q':'right','n':'base'})=={'a':'new','z':'keep','s':'same','q':'qr'}
assert resolve(m,c,{'d':'right','q':'base','n':'left'})=={'a':'new','z':'keep','s':'same','d':'modified','q':'q','n':'nl'}
with expect_error(ValueError): resolve(m,c,{'d':'left','q':'left','n':'bad'})
with expect_error(ValueError): resolve(m,c,{'d':'left','q':'left'})
assert b=={'a':'old','d':'gone','z':'keep','q':'q'} and len(m)==3
'''),
('''Extend with merge_lines(base,left,right), three lists of unique string line IDs each appearing at most once in any list. Presence of an ID uses merge_snapshots rules as though content equals ID. For order, build directed edges for every pair of surviving IDs co-occurring in each branch, except if pair exists in base and only one branch reverses base order, choose the reversed order (discard the unchanged branch edge). For pairs co-occurring in only one branch use that branch's order. No edge is derived solely from base. Return a topological ordering choosing lexicographically smallest currently available ID; return None if edges cycle. Duplicate IDs in any input raises ValueError. Inputs not mutated.''',
'''
assert merge_lines(['a','b','c'],['b','a','c','d'],['a','b','c','e'])==['b','a','c','d','e']
assert merge_lines(['a','b','c'],['a','c','b'],['b','a','c']) is None
assert merge_lines(['a','b','c'],['a','b','x','c'],['a','c','y'])==['a','x','c','y']
assert merge_lines([],['b','a'],['a','b']) is None
assert merge_lines([],['z'],['x'])==['x','z']
with expect_error(ValueError): merge_lines(['a','a'],[],[])
'''))

task('work_calendar',
('''Implement solution.py class WorkCalendar(windows). windows maps resource names to lists of (start,end) half-open integer availability intervals. Input windows may be unsorted, adjacent, or overlapping; normalize union. Inverted or empty windows raise ValueError. Method earliest(resources, release, duration) finds smallest integer t>=release where every named resource is continuously available on [t,t+duration), or None. Method reserve(resources, start, duration) removes that interval simultaneously from all named resources; returns True on success, False without effects otherwise. Empty resource list, repeated names, unknown names, or nonpositive duration raises ValueError.''',
'''
w=WorkCalendar({'x':[(4,9),(0,4),(12,20)],'y':[(2,6),(8,15),(14,22)]})
assert w.earliest(['x','y'],0,4)==2
assert not w.reserve(['x','y'],5,3)
assert w.reserve(['x','y'],2,4)
assert w.earliest(['x','y'],0,2)==12
assert w.reserve(['y'],13,3)
assert w.earliest(['x','y'],0,3)==16
with expect_error(ValueError): w.reserve(['x','x'],0,1)
assert w.earliest(['x'],0,2)==0
'''),
('''Add schedule(jobs), an iterable of (id,resources,release,duration). Jobs are considered in given order, each reserved at current earliest feasible time. Return mapping job IDs to scheduled start times, or None if any cannot be scheduled, restoring entire calendar state in that case. Validate all jobs first (same resource and duration rules, unique IDs), raising ValueError before any reservations. Add free(resource) returning sorted disjoint maximal availability windows as a fresh list; unknown resource raises ValueError.''',
'''
w=WorkCalendar({'m':[(0,10),(10,15)],'n':[(4,12)]})
assert w.schedule([('first',['m'],0,3),('second',['m','n'],0,4),('last',['n'],0,5)]) is None
assert w.free('m')==[(0,15)] and w.free('n')==[(4,12)]
with expect_error(ValueError): w.schedule([('x',['m'],0,16),('x',['n'],0,1)])
assert w.schedule([('a',['m','n'],0,4),('b',['m'],1,4),('c',['n'],5,2)])=={'a':4,'b':8,'c':8}
assert w.free('m')==[(0,4),(12,15)] and w.free('n')==[(10,12)]
f=w.free('m'); f.clear()
assert w.earliest(['m'],0,4)==0
'''))

task('resource_routes',
('''Implement solution.py function best_route(edges, source, target, capacity, initial). edges is iterable of (origin,destination,time,fuel), with unique directed endpoint pairs, nonnegative integer time/fuel and distinct origin and destination. Further implement a charging option via an optional keyword argument chargers, a mapping node -> positive integer time to gain one fuel unit (may repeat up to capacity). Fuel must never drop below zero. Find a feasible route minimizing total time (edge times plus charge actions), then number of actions, then lexicographic action sequence. Encode each travel action as ('go',destination), each fuel unit charged as ('charge',current_node). Return (total_time, remaining_fuel, action_list), or None if no route. A zero-action route is allowed when source==target. capacity and initial must be integers with 0<=initial<=capacity. All node names are strings. Invalid bounds, duplicate directed pairs or invalid edge/charger data raise ValueError. Must handle zero-time and zero-fuel cycles.''',
'''
e=[('A','B',2,2),('A','C',1,1),('C','B',1,1),('B','D',1,2),('C','D',8,1),('B','A',0,0)]
assert best_route(e,'A','D',4,4)==(3,0,[('go','B'),('go','D')])
assert best_route(e,'A','D',3,2,chargers={'B':1})==(5,0,[('go','B'),('charge','B'),('charge','B'),('go','D')])
assert best_route(e,'A','D',2,1,chargers={'C':2})==(11,0,[('go','C'),('charge','C'),('go','D')])
assert best_route(e,'A','D',2,0) is None
assert best_route([('S','Y',0,0),('S','X',0,0),('Y','T',0,0),('X','T',0,0),('X','S',0,0)],'S','T',0,0)==(0,0,[('go','X'),('go','T')])
assert best_route(e,'B','B',3,1,chargers={'B':1})==(0,1,[])
with expect_error(ValueError): best_route(e+e[:1],'A','A',2,0)
with expect_error(ValueError): best_route([],'a','b',3,4)
'''))

task('invoice_netting',
('''Implement solution.py function settle(transfers, balances=None, limits=None), where transfers are (id, payer, payee, amount), amounts positive integer cents, payer/payee distinct string accounts, IDs unique. balances optional mapping account -> integer opening balance (missing accounts zero), which may be negative; limits optional mapping account -> nonnegative integer overdraft limit (missing zero). Each round scans pending transfers in original input order; executes each if payer's resulting balance >= -limit, immediately updating both accounts; skipped transfers can be retried next round. Stop when a round executes no transfer. Return (executed_ids, pending_ids, final_balances) where all supplied or mentioned accounts appear. Inputs unchanged; invalid transfer (even pending) or negative limit raises ValueError.''',
'''
t=[('a','X','Y',8),('b','Y','Z',4),('c','Z','X',8),('d','X','Z',5)]
assert settle(t,{'X':1,'Y':4,'Z':4},{'X':7})==(['a','b','c','d'],[],{'X':-4,'Y':8,'Z':5})
assert settle([('a','A','B',2),('b','B','C',1),('c','C','A',2)],{'C':2})==(['c','a','b'],[],{'A':0,'B':1,'C':1})
assert settle([('a','A','B',1),('b','B','A',1)])==([],['a','b'],{'A':0,'B':0})
with expect_error(ValueError): settle([('x','a','b',1),('x','b','c',1)])
'''),
('''Add settle_atomic(groups, balances=None, limits=None). groups contains (group_id, transfers), transfer tuples have same form and IDs are globally unique across groups; group IDs unique, each group nonempty. A group is executable if every account's net balance after simultaneous application respects its overdraft limit for accounts with negative net change (zero or positive net change never blocks even if already overdrawn). Retry skipped groups in successive scans using the same round rule. Return (executed_group_ids, pending_group_ids, final_balances). Same validation and missing-account rules. Preserve settle behavior.''',
'''
g=[('g1',[('a','A','B',8),('b','B','C',8)]),('g2',[('c','C','A',4),('d','A','C',4)]),('g3',[('e','C','A',8)])]
assert settle_atomic(g,{'C':8})==(['g2','g3','g1'],[],{'A':0,'B':0,'C':8})
assert settle_atomic([('g',[('a','A','B',3),('b','B','A',3)])],{'A':-5})==(['g'],[],{'A':-5,'B':0})
assert settle_atomic([('g',[('a','A','B',3),('b','B','C',1)])],limits={'A':2})==([],['g'],{'A':0,'B':0,'C':0})
with expect_error(ValueError): settle_atomic([('a',[('id','A','B',1)]),('b',[('id','B','C',1)])])
'''))

def generate_tasks_bytes():
    return (json.dumps(tasks, indent=2) + '\n').encode('utf-8')


if __name__ == '__main__':
    sys.stdout.buffer.write(generate_tasks_bytes())
