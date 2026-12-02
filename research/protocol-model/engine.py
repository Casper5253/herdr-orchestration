"""Breadth-first enumeration with shortest witnesses and optional backward recovery checks."""
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Callable

@dataclass
class Case:
    name: str
    initial: object
    moves: Callable
    properties: dict
    goals: dict = field(default_factory=dict)
    recovery_edge: Callable = lambda action: True

def explore(case, limit=200000):
    pred = {case.initial: None}
    work = deque(pred)
    incoming = defaultdict(set)
    failures = {}
    edges = 0

    def trace(state):
        path = []
        while pred[state] is not None:
            state, action = pred[state]
            path.append(action)
        return path[::-1]

    while work:
        state = work.popleft()
        for prop, holds in case.properties.items():
            if prop not in failures and not holds(state):
                failures[prop] = trace(state)
        for action, child in case.moves(state):
            edges += 1
            if case.goals and case.recovery_edge(action):
                incoming[child].add(state)
            if child not in pred:
                if len(pred) >= limit:
                    raise RuntimeError(f"{case.name} exceeded {limit} states; incomplete")
                pred[child] = state, action
                work.append(child)

    recovery = {}
    recovery_traces = {}
    for prop, goal in case.goals.items():
        winning = set(filter(goal, pred))
        work = deque(winning)
        while work:
            for state in incoming[work.popleft()]:
                if state not in winning:
                    winning.add(state)
                    work.append(state)
        recovery[prop] = len(pred) - len(winning)
        if recovery[prop]:
            first = next(state for state in pred if state not in winning)
            recovery_traces[prop] = trace(first)

    return dict(model=case.name, states=len(pred), edges=edges, shortest=failures,
                verdict={p: "FAIL" if p in failures else "PASS" for p in case.properties},
                states_without_recovery=recovery, shortest_without_recovery=recovery_traces)
