"""Small, independent label/graph scorer for the portfolio regression set.

Gold regex aliases are human annotations, not answers from the runtime verifier.
The metric is intentionally limited: labels outside the annotated vocabulary need
manual inspection. A structurally valid XML is reported separately from meaning.
"""

import re
from dataclasses import dataclass, field

from app.bpmn.outline import ProcessOutline, compile_outline
from app.bpmn.planning import ProcessPlan, compile_plan
from app.bpmn.xml_export import export_semantic_xml
from app.bpmn.xsd import validate_xsd


def normalize(text):
    return re.sub(r"\s+", " ", text.casefold().replace("ё", "е")).strip()


@dataclass
class Diagram:
    nodes: dict[str, dict] = field(default_factory=dict)
    flows: list[tuple[str, str]] = field(default_factory=list)
    status: str = "completed"

    def reachable(self, start, blocked=()):
        visited = set()
        pending = [start] if start not in blocked else []
        while pending:
            node = pending.pop()
            if node in visited:
                continue
            visited.add(node)
            pending.extend(
                b
                for a, b in self.flows
                if a == node and b not in visited and b not in blocked
            )
        return visited


def outline_diagram(outline):
    """Read a raw tree without invoking normalization or the BPMN compiler."""
    diagram = Diagram(
        status=(
            "no_process"
            if not outline.process
            else "needs_clarification"
            if outline.questions
            else "completed"
        )
    )
    diagram.nodes["start"] = {"kind": "startEvent", "name": "Start", "actor": None}
    stages = {s.key: s for s in outline.stages}

    def node(kind, name="", actor=None):
        key = "__" + str(len(diagram.nodes))
        diagram.nodes[key] = dict(kind=kind, name=name, actor=actor)
        return key

    def link(frontier, target):
        diagram.flows.extend((source, target) for source in frontier)

    def sequence(blocks, frontier):
        for block in blocks:
            if block.kind == "action":
                stage = stages[block.stage]
                diagram.nodes[stage.key] = dict(
                    kind="task", name=stage.name, actor=stage.actor
                )
                link(frontier, stage.key)
                frontier = [stage.key]
            elif block.kind == "sequence":
                frontier = sequence(block.blocks, frontier)
            elif block.kind == "outcome":
                ending = node("endEvent", block.name)
                link(frontier, ending)
                frontier = []
            elif block.kind in {"parallel", "decision"}:
                kind = (
                    "parallelGateway"
                    if block.kind == "parallel"
                    else "exclusiveGateway"
                )
                split = node(kind)
                link(frontier, split)
                exits = [
                    key
                    for branch in block.branches
                    for key in sequence(branch.blocks, [split])
                ]
                if exits:
                    merge = node(kind)
                    link(exits, merge)
                    frontier = [merge]
                else:
                    frontier = []
            elif block.kind == "repeat":
                target = stages[block.target_stage]
                if target.key not in diagram.nodes:
                    diagram.nodes[target.key] = dict(
                        kind="task", name=target.name, actor=target.actor
                    )
                    link(frontier, target.key)
                    frontier = [target.key]
                decision = node("exclusiveGateway")
                link(frontier, decision)
                link(sequence(block.blocks, [decision]), target.key)
                exit_node = node("exclusiveGateway")
                link([decision], exit_node)
                frontier = [exit_node]
        return frontier

    if outline.process:
        sequence(outline.blocks, ["start"])
    return diagram


def plan_diagram(plan, status="completed"):
    return Diagram(
        nodes={
            "start": dict(kind="startEvent", name=plan.start_event, actor=None),
            **{n.id: dict(kind=n.kind, name=n.name, actor=n.actor) for n in plan.nodes},
        },
        flows=[(f.source, f.target) for f in plan.flows],
        status=status,
    )


def separated(diagram, left, right, kind):
    for key, node in diagram.nodes.items():
        exits = [b for a, b in diagram.flows if a == key]
        if node["kind"] != kind or len(exits) < 2:
            continue
        paths = [diagram.reachable(exit_node, blocked={key}) for exit_node in exits]
        for i, first in enumerate(paths):
            for second in paths[i + 1 :]:
                if (
                    left & (first - second)
                    and right & (second - first)
                    or right & (first - second)
                    and left & (second - first)
                ):
                    return True
    return False


def score(diagram, gold):
    activities = {
        key: node
        for key, node in diagram.nodes.items()
        if node["kind"] in {"task", "userTask", "scriptTask"}
    }
    matches = {
        a["id"]: {
            key
            for key, node in activities.items()
            if re.search(a["pattern"], normalize(node["name"]))
        }
        for a in gold["actions"]
    }
    matched_nodes = set().union(*matches.values()) if matches else set()
    missing = [a["id"] for a in gold["actions"] if not matches[a["id"]]]
    unmatched = [key for key in activities if key not in matched_nodes]
    actor_checks = []
    for action in gold["actions"]:
        candidates = matches[action["id"]]
        if candidates:
            expected = normalize(action["actor"] or "")
            actor_checks.append(
                all(
                    normalize(activities[key]["actor"] or "") == expected
                    for key in candidates
                )
            )
    relations = []
    for relation in gold["relations"]:
        groups = [matches.get(key, set()) for key in relation["actions"]]
        ok = bool(groups) and all(groups)
        if ok and relation["kind"] == "order":
            left, right = groups
            ok = any(
                a != b
                and b in diagram.reachable(a)
                and b not in diagram.reachable("start", blocked=left)
                for a in left
                for b in right
            )
        elif ok and relation["kind"] in {"parallel", "choice"}:
            kind = (
                "parallelGateway"
                if relation["kind"] == "parallel"
                else "exclusiveGateway"
            )
            ok = separated(diagram, groups[0], groups[1], kind)
        elif ok and relation["kind"] == "loop":
            ok = any(
                key in diagram.reachable(b)
                for key in groups[0]
                for a, b in diagram.flows
                if a == key
            )
        relations.append({**relation, "passed": bool(ok)})
    covered = len(gold["actions"]) - len(missing)
    return dict(
        covered=covered,
        expected_actions=len(gold["actions"]),
        missing=missing,
        unmatched_nodes=unmatched,
        label_coverage=covered / len(gold["actions"]) if gold["actions"] else None,
        actor_correct=sum(actor_checks),
        actor_compared=len(actor_checks),
        relations=relations,
        relations_passed=sum(r["passed"] for r in relations),
        status=diagram.status,
        status_correct=diagram.status == gold["expected_status"],
    )


def evaluate_replay(replay, gold):
    outline = ProcessOutline.model_validate(replay["outline"])
    raw = score(outline_diagram(outline), gold)
    if not outline.process:
        return dict(raw=raw, processed=raw, xml_valid=None, warnings=0)
    try:
        if replay.get("final_plan"):
            plan = ProcessPlan.model_validate(replay["final_plan"])
            warnings = []
        else:
            compiled = compile_outline(outline, replay["sources"])
            plan, warnings = compiled.plan, compiled.warnings
    except ValueError as error:
        # A rejected candidate is a measured pipeline failure, not a missing case.
        return dict(
            raw=raw,
            processed=score(Diagram(status="invalid"), gold),
            xml_valid=False,
            warnings=None,
            pipeline_error=type(error).__name__,
        )
    xml = export_semantic_xml(compile_plan(plan))
    processed = score(plan_diagram(plan, raw["status"]), gold)
    return dict(
        raw=raw,
        processed=processed,
        xml_valid=validate_xsd(xml)["valid"],
        warnings=len(warnings),
    )
