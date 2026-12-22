import json
from hashlib import sha256
from pathlib import Path
from collections import Counter
from itertools import combinations
from heapq import heappush, heappop
from copy import deepcopy
from build import expect_error, generate_tasks_bytes

class SeatInventory:
    def __init__(self, capacities):
        self.cap=capacities.copy()
        self.res={}
    def available(self):
        return {k:v-sum(n for ls,n in self.res.values() if k in ls) for k,v in self.cap.items()}
    def validate(self,legs,n):
        if not legs or len(set(legs))!=len(legs) or set(legs)-self.cap.keys() or n<=0: raise ValueError
    def apply(self,new):
        old=self.res
        self.res=new
        if min(self.available().values(),default=0)<0:
            self.res=old
            return False
        return True
    def book(self,id,legs,units):
        self.validate(legs,units)
        if id in self.res: raise ValueError
        return self.apply(self.res|{id:(list(legs),units)})
    def cancel(self,id):
        return self.res.pop(id,None) is not None
    def change(self,id,legs,units):
        return self.exchange({id:(legs,units)})
    def exchange(self,changes):
        for id,(legs,n) in changes.items():
            if id not in self.res: raise ValueError
            self.validate(legs,n)
        return self.apply(self.res|changes)

def spans(lists,start,end):
    if start>end or any(l>=r for rs in lists for l,r,_,_ in rs): raise ValueError
    points=sorted({start,end}|{x for rs in lists for l,r,_,_ in rs for x in (l,r) if start<x<end})
    for l,r in zip(points,points[1:]):
        labels=tuple(max(((p,i,label) for i,(a,b,label,p) in enumerate(rs) if a<=l<b),default=(0,-1,None))[2] for rs in lists)
        yield l,r,labels

def consolidate(rows):
    out=[]
    for l,r,*labels in rows:
        if out and out[-1][1]==l and out[-1][2:]==tuple(labels):
            out[-1]=(out[-1][0],r,*labels)
        else:
            out.append((l,r,*labels))
    return out

def overlay(records,start,end):
    return consolidate((l,r,*labels) for l,r,labels in spans([records],start,end))
def overlay_diff(before,after,start,end):
    return consolidate((l,r,*labels) for l,r,labels in spans([before,after],start,end) if labels[0]!=labels[1])

def merge_snapshots(base,left,right):
    m,c={},{}
    for k in set(base)|set(left)|set(right):
        b,l,r=(d.get(k) for d in (base,left,right))
        if l==r: chosen=l
        elif l==b: chosen=r
        elif r==b: chosen=l
        else:
            c[k]=(b,l,r)
            continue
        if chosen is not None: m[k]=chosen
    return m,c
def resolve(result,conflicts,choices):
    if set(conflicts)!=set(choices) or set(choices.values())-{'base','left','right'}: raise ValueError
    out=result.copy()
    for k,choice in choices.items():
        v=conflicts[k][('base','left','right').index(choice)]
        if v is not None: out[k]=v
    return out
def merge_lines(base,left,right):
    if any(len(set(xs))!=len(xs) for xs in (base,left,right)): raise ValueError
    keep=set(merge_snapshots(*({v:v for v in x} for x in (base,left,right)))[0])
    pred={v:set() for v in keep}
    for a,b in combinations(sorted(keep),2):
        orders=[xs.index(a)<xs.index(b) if a in xs and b in xs else None for xs in (base,left,right)]
        old,l,r=orders
        edges={x for x in (l,r) if x is not None}
        if old is not None and len(edges)==2: edges.remove(old)
        if True in edges: pred[b].add(a)
        if False in edges: pred[a].add(b)
    result=[]
    while pred:
        avail=sorted(k for k,v in pred.items() if not v)
        if not avail: return None
        a=avail[0]
        result.append(a)
        del pred[a]
        for v in pred.values(): v.discard(a)
    return result

class WorkCalendar:
    def __init__(self,windows):
        self.d={}
        for k,ranges in windows.items():
            if any(l>=r for l,r in ranges): raise ValueError
            self.d[k]=set().union(*(set(range(l,r)) for l,r in ranges))
    def validate(self,rs,n):
        if not rs or len(rs)!=len(set(rs)) or set(rs)-self.d.keys() or n<=0: raise ValueError
    def earliest(self,resources,release,duration):
        self.validate(resources,duration)
        common=set.intersection(*(self.d[r] for r in resources))
        return next((t for t in sorted(common) if t>=release and set(range(t,t+duration))<=common),None)
    def reserve(self,resources,start,duration):
        if self.earliest(resources,start,duration)!=start:return False
        for r in resources:self.d[r]-=set(range(start,start+duration))
        return True
    def schedule(self,jobs):
        ids=set()
        for id,rs,t,n in jobs:
            self.validate(rs,n)
            if id in ids: raise ValueError
            ids.add(id)
        prev=deepcopy(self.d)
        result={}
        for id,rs,t,n in jobs:
            start=self.earliest(rs,t,n)
            if start is None:
                self.d=prev
                return None
            self.reserve(rs,start,n)
            result[id]=start
        return result
    def free(self,r):
        if r not in self.d: raise ValueError
        return [(l,k+1) for l in sorted(self.d[r]) if l-1 not in self.d[r] for k in [next(k for k in range(l,max(self.d[r])+1) if k+1 not in self.d[r])]]

def best_route(edges,source,target,capacity,initial,chargers=None):
    chargers=chargers or {}
    pairs=[(u,v) for u,v,_,_ in edges]
    if not 0<=initial<=capacity or len(set(pairs))!=len(pairs) or any(t<0 or f<0 or u==v for u,v,t,f in edges) or any(t<=0 for t in chargers.values()): raise ValueError
    q=[(0,0,(),source,initial)]
    seen=set()
    while q:
        t,n,actions,node,fuel=heappop(q)
        if (node,fuel) in seen:continue
        seen.add((node,fuel))
        if node==target:return t,fuel,list(actions)
        for u,v,dt,df in edges:
            if node==u and fuel>=df: heappush(q,(t+dt,n+1,actions+(('go',v),),v,fuel-df))
        if node in chargers and fuel<capacity:heappush(q,(t+chargers[node],n+1,actions+(('charge',node),),node,fuel+1))
    return None

def settle_atomic(groups,balances=None,limits=None):
    balances=dict(balances or {})
    limits=limits or {}
    for k,l in limits.items():
        if l<0: raise ValueError
        balances.setdefault(k,0)
    ids=set(); pending={}
    for gid,ts in groups:
        if gid in pending or not ts: raise ValueError
        delta=Counter()
        for id,p,q,n in ts:
            if id in ids or p==q or n<=0: raise ValueError
            ids.add(id)
            balances.setdefault(p,0)
            balances.setdefault(q,0)
            delta[p]-=n;delta[q]+=n
        pending[gid]=delta
    done=[]
    while True:
        before=len(done)
        for gid,delta in list(pending.items()):
            if all(balances[k]+v>=-limits.get(k,0) for k,v in delta.items() if v<0):
                for k,v in delta.items(): balances[k]+=v
                del pending[gid]
                done.append(gid)
        if len(done)==before: return done,list(pending),balances

def settle(transfers,balances=None,limits=None):
    return settle_atomic([(t[0],[t]) for t in transfers],balances,limits)

def load_frozen_tasks():
    directory = Path(__file__).resolve().parent
    manifest = json.loads((directory.parent / 'frozen_inputs.json').read_text())
    expected_digest = manifest['fixtures_sha256']['confirmation']
    frozen_data = (directory / 'tasks.json').read_bytes()
    if sha256(frozen_data).hexdigest() != expected_digest:
        raise ValueError('confirmation tasks.json does not match frozen SHA-256')
    if generate_tasks_bytes() != frozen_data:
        raise ValueError('generated confirmation tasks differ from tasks.json')
    return json.loads(frozen_data)


if __name__=='__main__':
    tasks=load_frozen_tasks()
    for task in tasks:
        env=globals().copy()
        for i,stage in enumerate(task['stages']):
            for check in stage['checks']:
                try:exec(check,env)
                except Exception:
                    print('FAIL',task['id'],i+1,check)
                    raise
            print(task['id'],i+1,len(stage['checks']),'passed')
