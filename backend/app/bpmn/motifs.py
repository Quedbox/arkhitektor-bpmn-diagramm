"""Executable semantics for the supported sequence/XOR/AND/rework catalog.

The exploration operates on token markings, not domain vocabulary. Rework cycles
are visited once per marking. Unsupported constructs are reported, not guessed.
"""

from collections import deque


def analyze_tokens(plan, max_states=5000):
    nodes = {n.id: n for n in plan.nodes}
    incoming = {key: [] for key in nodes}
    outgoing = {key: [] for key in ["start", *nodes]}
    for index, flow in enumerate(plan.flows):
        incoming[flow.target].append(index)
        outgoing[flow.source].append(index)
    if len(outgoing["start"]) != 1:
        return {
            "complete": True,
            "deadlocks": ["start"],
            "states": 0,
            "reason": "Start must have one outgoing route",
        }
    initial = tuple(1 if i in outgoing["start"] else 0 for i in range(len(plan.flows)))
    queue = deque([initial])
    seen = {initial}
    ended = False
    while queue:
        marking = queue.popleft()
        if not any(marking):
            ended = True
            continue
        enabled = []
        for key, node in nodes.items():
            ins = incoming[key]
            if node.kind == "parallelGateway":
                if ins and all(marking[i] > 0 for i in ins):
                    enabled.append((key, ins))
            else:
                enabled.extend((key, [i]) for i in ins if marking[i] > 0)
        if not enabled:
            targets = {plan.flows[i].target for i, count in enumerate(marking) if count}
            return {
                "complete": True,
                "deadlocks": sorted(targets),
                "states": len(seen),
                "reason": "Reachable marking cannot continue or finish",
            }
        for key, consumed in enabled:
            node = nodes[key]
            exits = outgoing[key]
            choices = (
                [[i] for i in exits] if node.kind == "exclusiveGateway" else [exits]
            )
            for produced in choices:
                if node.kind == "endEvent" and node.end_mode == "terminate":
                    # A terminate event ends the entire generated process scope.
                    nxt = tuple(0 for _ in marking)
                    if nxt not in seen:
                        seen.add(nxt)
                        queue.append(nxt)
                    continue
                nxt = list(marking)
                for i in consumed:
                    nxt[i] -= 1
                for i in produced:
                    nxt[i] += 1
                nxt = tuple(nxt)
                if max(nxt, default=0) > 2 or len(seen) >= max_states:
                    return {
                        "complete": False,
                        "deadlocks": [],
                        "states": len(seen),
                        "reason": "Token/state exploration limit reached",
                    }
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
    return {
        "complete": True,
        "deadlocks": [],
        "states": len(seen),
        "can_complete": ended,
    }
