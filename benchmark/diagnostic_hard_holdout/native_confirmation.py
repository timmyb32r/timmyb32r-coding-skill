"""Fresh independent confirmation: transactional priority dispatch evolution."""

import random

TASKS = ({"id": "priority_dispatch", "stages": (
    {"requirement": """Implement solution.py class Dispatcher(). subscribe(topic, listener, priority) adds or updates a listener on a topic, preserving original registration order for updates. unsubscribe(topic, listener) returns bool. publish(topic, payload) returns a list of (listener, payload) pairs in descending priority, then ascending registration order, including all subscribed listeners exactly once. Payload is a JSON-compatible value; each result owns a deep copy; input values remain unchanged. Listeners/topics are strings, priorities integers. Publishing never mutates subscriptions. Resubscribing after removal gets a new registration order."""},
    {"requirement": """Preserve stage 1. Add publish_batch(events) taking a sequence of ('subscribe',topic,listener,priority), ('unsubscribe',topic,listener), or ('publish',topic,payload) tuples. Execute sequentially and return a list of the individual publish results in event order (one nested list per publish). Subscription changes are atomic for the whole batch: any invalid event (unknown kind, wrong arity, non-string topic/listener, noninteger priority; publish payload is JSON-compatible) raises ValueError and restores subscriptions AND registration order counter. Prior published results remain snapshots. Neither events nor returned data share mutable state with subscriptions or other publications."""},
)},)


def task_cases(task_id, stage, repeat):
    if task_id != TASKS[0]['id'] or stage not in (1, 2) or repeat not in (1, 2):
        raise ValueError((task_id, stage, repeat))
    public = ["d=Dispatcher(); d.subscribe('a','x',1); d.subscribe('a','y',2); assert d.publish('a',0)==[('y',0),('x',0)]"]
    holdout = ["d=Dispatcher(); d.subscribe('a','x',0); d.subscribe('a','y',0); d.subscribe('a','x',2); d.subscribe('a','x',0); assert d.publish('a',1)==[('x',1),('y',1)]; assert d.unsubscribe('a','x'); d.subscribe('a','x',0); assert d.publish('a',1)==[('y',1),('x',1)]", "d=Dispatcher(); d.subscribe('a','x',0); d.subscribe('a','y',0); p={'data':[1]}; r=d.publish('a',p); r[0][1]['data'].append(2); assert p=={'data':[1]} and r[1][1]==p; assert d.publish('missing',p)==[]"]
    rng = random.Random(70013+repeat*711)
    for _ in range(6):
        priorities = [rng.randrange(-2, 3) for _ in range(7)]
        listeners = [str(i) for i in range(len(priorities))]
        expected = sorted(zip(listeners, priorities), key=lambda x:-x[1])
        lines = ['d=Dispatcher()'] + [f"d.subscribe('a',{listener!r},{priority})" for listener,priority in zip(listeners,priorities)]
        lines.append(f"assert d.publish('a',99)=={[(listener,99) for listener,_ in expected]!r}")
        holdout.append('\n'.join(lines))
    if stage == 2:
        public.append("d=Dispatcher(); assert d.publish_batch([('subscribe','a','x',1),('publish','a',2)])==[[('x',2)]]")
        holdout += ["d=Dispatcher(); d.subscribe('a','x',0); expect_error(lambda:d.publish_batch([('subscribe','a','y',1),('publish','a',0),('bad',)])); assert d.publish('a',1)==[('x',1)]", "d=Dispatcher(); p={'x':[1]}; events=[('subscribe','a','x',0),('publish','a',p),('subscribe','a','y',1),('publish','a',p)]; r=d.publish_batch(events); assert r==[[('x',p)],[('y',p),('x',p)]]; r[0][0][1]['x'].append(2); assert r[1][0][1]==p and p=={'x':[1]}", "d=Dispatcher(); d.subscribe('a','x',0); expect_error(lambda:d.publish_batch([('unsubscribe','a','x'),('subscribe','a','y','bad')])); assert d.publish('a',None)==[('x',None)]"]
    return {"public": public, "holdout": holdout}
