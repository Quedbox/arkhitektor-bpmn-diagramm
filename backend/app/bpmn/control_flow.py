"""Control contexts for the existing graph IR, including nested decisions."""


def exclusive_branch_groups(plan):
    adjacency = {"start": [], **{n.id: [] for n in plan.nodes}}
    for flow in plan.flows:
        adjacency[flow.source].append(flow.target)

    def reachable(origin, blocked=()):
        seen, pending = set(), [origin]
        while pending:
            node = pending.pop()
            if node in seen or node in blocked:
                continue
            seen.add(node)
            pending.extend(adjacency.get(node, []))
        return seen

    groups = []
    for node in plan.nodes:
        if node.kind != "exclusiveGateway" or len(adjacency[node.id]) < 2:
            continue
        # A back edge to a stage before this decision must not turn that stage
        # into a branch-specific action.
        dominators = {
            key
            for key in adjacency
            if key != node.id and node.id not in reachable("start", {key})
        }
        branches = [
            reachable(target, {node.id, *dominators}) for target in adjacency[node.id]
        ]
        unique = [
            branch - set.union(*(other for j, other in enumerate(branches) if j != i))
            for i, branch in enumerate(branches)
        ]
        groups.append((node.id, list(zip(adjacency[node.id], unique))))
    return groups


def order_origin(plan, preceding):
    contexts = [
        (len(branch), target)
        for _, branches in exclusive_branch_groups(plan)
        for target, branch in branches
        if preceding in branch
    ]
    return min(contexts)[1] if contexts else "start"


def deduplicate_findings(findings):
    seen, result = set(), []
    for finding in findings:
        key = (
            finding.kind,
            tuple(sorted(set(finding.requirement_ids))),
            tuple(sorted(set(finding.node_ids))),
            finding.confirmation,
        )
        if not finding.requirement_ids and not finding.node_ids:
            key += (
                finding.source_id,
                " ".join(finding.quote.split()).casefold(),
                finding.explanation,
            )
        if key not in seen:
            seen.add(key)
            result.append(finding)
    return result
