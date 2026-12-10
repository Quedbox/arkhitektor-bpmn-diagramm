"""Source-grounded contracts shared by every inference provider."""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .bpmn.planning import PlanNode, ProcessPlan

VERSION = "outline-v1"
PIPELINE_VERSION = "semantic-outline-1"
COMBINED_ACTION_EXPLANATION = (
    "Aggregation evidence or semantic stage boundaries are unconfirmed"
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Requirement(StrictModel):
    id: str = Field(pattern=r"^r[0-9]+$")
    kind: Literal[
        "action",
        "trigger",
        "outcome",
        "order",
        "parallel",
        "loop",
        "choice",
        "duration",
        "condition",
        "state",
        "fact",
    ]
    text: str = Field(min_length=1, max_length=300)
    actor: str | None = None
    actor_id: str | None = None
    repeat_of: str | None = None
    quote: str = Field(default="", max_length=4000)
    source_id: str = "description"
    source_ids: list[str] = Field(default_factory=list)
    source_action_ids: list[str] = Field(default_factory=list, max_length=12)
    refs: list[str] = Field(default_factory=list, max_length=30)
    value: str | None = None


class Requirements(StrictModel):
    process: bool
    reason: str | None = None
    participants: list[str] = Field(default_factory=list, max_length=8)
    items: list[Requirement] = Field(max_length=160)
    questions: list["Question"] = Field(default_factory=list, max_length=3)

    @field_validator("participants", mode="before")
    @classmethod
    def trim_participant_names(cls, value):
        if isinstance(value, list):
            return [name.strip() if isinstance(name, str) else name for name in value]
        return value

    @model_validator(mode="after")
    def references(self):
        ids = {r.id for r in self.items}
        if len({name.casefold() for name in self.participants}) != len(
            self.participants
        ) or any(
            not name.strip() or name != name.strip() for name in self.participants
        ):
            raise ValueError("Canonical participants must have unique nonempty names")
        if len(ids) != len(self.items):
            raise ValueError("Duplicate requirement ID")
        for r in self.items:
            if set(r.refs) - ids:
                raise ValueError(f"Unknown requirement reference: {r.id}")
            if r.repeat_of is not None and (
                r.kind != "action" or r.repeat_of == r.id or r.repeat_of not in ids
            ):
                raise ValueError(f"Invalid repeated action reference: {r.id}")
        by_id = {r.id: r for r in self.items}
        for r in self.items:
            if r.repeat_of is not None and (
                by_id[r.repeat_of].kind != "action"
                or by_id[r.repeat_of].repeat_of is not None
            ):
                raise ValueError(
                    f"Repeated action must reference an original action: {r.id}"
                )
        parallel_groups = [set(r.refs) for r in self.items if r.kind == "parallel"]
        for r in self.items:
            if (
                r.kind == "order"
                and len(r.refs) >= 2
                and any(set(r.refs).issubset(group) for group in parallel_groups)
            ):
                raise ValueError(
                    f"Order relation sequences explicitly parallel actions: {r.id}"
                )
        return self


class Finding(StrictModel):
    kind: Literal[
        "missing_action",
        "unsupported_action",
        "wrong_actor",
        "wrong_order",
        "wrong_branch",
        "wrong_parallelism",
        "wrong_loop",
        "missing_evidence",
        "missing_requirement",
        "weak_task_label",
        "duplicate_trigger",
        "incomplete_process",
    ]
    explanation: str = Field(max_length=4000)
    requirement_ids: list[str] = Field(default_factory=list)
    node_ids: list[str] = Field(default_factory=list)
    quote: str = Field(min_length=1, max_length=4000)
    source_id: str = "description"
    confirmation: Literal["confirmed", "unconfirmed"] | None = None


class Question(StrictModel):
    requirement_id: str
    field: Literal["actor", "condition", "next_action", "outcome", "order"]
    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(min_length=2, max_length=5)
    quote: str = Field(min_length=1, max_length=700)
    impact: str = Field(min_length=1, max_length=300)
    fact_key: str = ""

    @property
    def key(self):
        return self.fact_key or f"{self.requirement_id}:{self.field}"

    def public(self):
        return {
            "id": "q_" + hashlib.sha256(self.key.encode()).hexdigest()[:16],
            "question": self.question,
            "options": self.options,
            "related_evidence": self.quote,
            "reason": self.impact,
        }


class Audit(StrictModel):
    findings: list[Finding] = Field(default_factory=list, max_length=30)
    questions: list[Question] = Field(default_factory=list, max_length=3)


class AuditDecision(StrictModel):
    finding_indexes: list[int] = Field(default_factory=list)
    question_keys: list[str] = Field(default_factory=list)
    rationale: str = Field(max_length=4000)


Requirements.model_rebuild()


def validate_plan_bindings(plan, reqs):
    known = {r.id for r in reqs.items}
    if set(plan.start_requirement_ids) - known:
        raise ValueError("PLAN_UNKNOWN_REQUIREMENT")
    if any(
        set(n.requirement_ids) - known
        or set(n.action_evidence) - set(n.requirement_ids)
        for n in plan.nodes
    ):
        raise ValueError("PLAN_UNKNOWN_REQUIREMENT")
    if any(set(f.requirement_ids) - known for f in plan.flows):
        raise ValueError("PLAN_UNKNOWN_REQUIREMENT")


def supported(quote: str, source: str) -> bool:
    fragment = " ".join(quote.split()).casefold()
    return bool(fragment) and fragment in " ".join(source.split()).casefold()


def verify_requirements(requirements: Requirements, sources: dict[str, str]):
    issues = []
    for r in requirements.items:
        if not supported(r.quote, sources.get(r.source_id, "")):
            issues.append(f"{r.id}: evidence is not a verbatim source fragment")
        if any(key not in sources for key in r.source_ids):
            issues.append(f"{r.id}: unknown additional source reference")
    return issues


def resolve_evidence(
    requirements: Requirements, sources: dict[str, str]
) -> Requirements:
    """Sentence identifiers are the authority; citations are supplied by code."""
    result = []
    for r in requirements.items:
        if r.source_id != "description" and r.source_id in sources:
            r = r.model_copy(update={"quote": sources[r.source_id]})
        result.append(r)
    return requirements.model_copy(update={"items": result})


def canonicalize_participants(plan: ProcessPlan, reqs: Requirements) -> ProcessPlan:
    """Use source participant spelling for case-only variants in a typed plan."""
    if not reqs.participants:
        return plan
    canonical = {name.casefold(): name for name in reqs.participants}
    remap = {lane: canonical.get(lane.casefold(), lane) for lane in plan.lanes}
    if all(old == new for old, new in remap.items()):
        return plan
    raw = plan.model_dump()
    raw["lanes"] = [remap[lane] for lane in plan.lanes]
    raw["actor_aliases"] = {
        role: remap.get(lane, lane) for role, lane in plan.actor_aliases.items()
    }
    for node in raw["nodes"]:
        if node["actor"] in remap:
            node["actor"] = remap[node["actor"]]
    return ProcessPlan.model_validate(raw)


def parallel_branch_groups(plan: ProcessPlan):
    """Find explicit AND splits whose branches stay separate until one AND join."""
    adjacency = {node.id: [] for node in plan.nodes}
    for flow in plan.flows:
        adjacency.setdefault(flow.source, []).append(flow.target)
    joins = [
        node.id
        for node in plan.nodes
        if node.kind == "parallelGateway"
        and sum(flow.target == node.id for flow in plan.flows) >= 2
    ]
    groups = []
    for split in (
        node.id
        for node in plan.nodes
        if node.kind == "parallelGateway" and len(adjacency[node.id]) >= 2
    ):
        for join in joins:
            if split == join:
                continue
            branches = []
            for target in adjacency[split]:
                seen = set()
                pending = [target]
                while pending:
                    current = pending.pop()
                    if current == join or current in seen:
                        continue
                    seen.add(current)
                    pending.extend(adjacency.get(current, ()))
                branches.append(seen)
            if all(
                branch
                and split not in branch
                and any(join in adjacency.get(node, ()) for node in branch)
                for branch in branches
            ) and not any(
                branches[i] & branches[j]
                for i in range(len(branches))
                for j in range(i + 1, len(branches))
            ):
                groups.append((split, join, branches))
    return groups


def verify_plan(plan: ProcessPlan, reqs: Requirements) -> list[Finding]:
    """Language-independent coverage and motif checks; no business keywords."""
    from .bpmn.control_flow import (
        deduplicate_findings,
        exclusive_branch_groups,
        order_origin,
    )
    from .bpmn.coverage import aggregation_supported

    findings = []
    requirements = {r.id: r for r in reqs.items}
    owners: dict[str, list[PlanNode]] = {}
    start = PlanNode(
        id="start",
        name=plan.start_event,
        kind="startEvent",
        evidence=[plan.start_evidence],
        requirement_ids=plan.start_requirement_ids,
    )
    for rid in plan.start_requirement_ids:
        if requirements.get(rid) and requirements[rid].kind == "trigger":
            owners.setdefault(rid, []).append(start)
    adjacency = {n.id: [] for n in plan.nodes}
    adjacency["start"] = []
    for f in plan.flows:
        adjacency[f.source].append(f.target)

    def reaches(a, b, blocked=None):
        seen = set(blocked or [])
        stack = [a]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            if cur == b:
                return True
            seen.add(cur)
            stack.extend(adjacency.get(cur, []))
        return False

    parallel_groups = parallel_branch_groups(plan)

    def without_required(required):
        blocked = {required}
        for split, join, branches in parallel_groups:
            containing = [branch for branch in branches if required in branch]
            if len(containing) != 1:
                continue
            entries = [entry for entry in adjacency[split] if entry in containing[0]]
            # A sibling token reaching AND join cannot complete without this
            # branch's required token. A true bypass inside this branch must
            # keep the join traversable so it is still reported.
            if entries and all(
                not reaches(entry, join, {required}) for entry in entries
            ):
                blocked.add(join)
        return blocked

    def report(kind, text, r, nodes=(), confirmation=None):
        findings.append(
            Finding(
                kind=kind,
                explanation=text,
                requirement_ids=[r.id],
                node_ids=list(nodes),
                quote=r.quote,
                source_id=r.source_id,
                confirmation=confirmation,
            )
        )

    for rid in plan.start_requirement_ids:
        r = requirements.get(rid)
        if r and r.kind != "trigger":
            report(
                "missing_action",
                "Only a trigger requirement can be bound to the start event",
                r,
                ["start"],
            )

    if reqs.participants and set(plan.lanes) != set(reqs.participants):
        basis = next((r for r in reqs.items if r.kind == "action"), None)
        if basis:
            report("wrong_actor", "Plan lanes differ from declared participants", basis)

    for n in plan.nodes:
        for rid in n.requirement_ids:
            # A gateway may cite action requirements as evidence for the choice,
            # but only activities/outcomes can claim coverage of actual work.
            requirement = requirements.get(rid)
            if requirement and (
                (
                    requirement.kind == "action"
                    and n.kind in {"task", "userTask", "scriptTask"}
                )
                or (requirement.kind == "outcome" and n.kind == "endEvent")
                or requirement.kind not in {"action", "outcome"}
            ):
                owners.setdefault(rid, []).append(n)
        action_refs = [
            rid
            for rid in n.requirement_ids
            if rid in requirements and requirements[rid].kind == "action"
        ]
        originals = {requirements[rid].repeat_of or rid for rid in action_refs}
        if (
            n.kind in {"task", "userTask", "scriptTask"}
            and len(originals) > 1
            and not aggregation_supported(n, reqs, plan)
        ):
            for rid in action_refs:
                report(
                    "missing_action",
                    COMBINED_ACTION_EXPLANATION,
                    requirements[rid],
                    [n.id],
                )
        if n.kind in {"task", "userTask", "scriptTask"} and not any(
            requirements.get(rid) and requirements[rid].kind == "action"
            for rid in n.requirement_ids
        ):
            # Audit must decide whether this is a missing requirement or invented work.
            r = next(iter(requirements.values()), None)
            if r:
                report(
                    "unsupported_action", "Task has no action requirement", r, [n.id]
                )
    for r in reqs.items:
        nodes = owners.get(r.id, [])
        if r.kind in {"action", "outcome", "trigger"}:
            if not nodes:
                report("missing_action", "Requirement has no matching element", r)
            elif (
                r.kind == "action"
                and r.actor is not None
                and any(
                    (
                        n.actor_id != r.actor_id
                        if n.actor_id and r.actor_id
                        else n.actor != plan.actor_aliases.get(r.actor, r.actor)
                    )
                    for n in nodes
                )
            ):
                report(
                    "wrong_actor",
                    "Actor differs from source requirement",
                    r,
                    [
                        n.id
                        for n in nodes
                        if n.actor != plan.actor_aliases.get(r.actor, r.actor)
                    ],
                    confirmation=(
                        "unconfirmed"
                        if any(n.actor is None for n in nodes)
                        else "confirmed"
                    ),
                )
            if (
                r.kind == "action"
                and nodes
                and nodes[0].kind not in {"task", "userTask", "scriptTask"}
            ):
                report(
                    "missing_action",
                    "Explicit work must be represented as an activity",
                    r,
                    [nodes[0].id],
                )
            if r.kind == "trigger" and nodes and nodes[0].kind != "startEvent":
                report(
                    "missing_action",
                    "A trigger must map to the start event",
                    r,
                    [nodes[0].id],
                )
            if r.kind == "outcome" and len(nodes) == 1:
                import re

                global_close = bool(
                    re.search(r"\b(?:процесс\w*|process)\b", r.quote, re.I)
                    and re.search(
                        r"\b(?:закры\w*|заверш\w*|прекра\w*|terminat\w*|clos\w*|ends?|stop\w*)\b",
                        r.quote,
                        re.I,
                    )
                )
                if nodes[0].end_mode == "terminate" and not global_close:
                    report(
                        "unsupported_action",
                        "Whole-process termination is not supported by source evidence",
                        r,
                        [nodes[0].id],
                    )
                if r.value == "terminate" and nodes[0].end_mode != "terminate":
                    report(
                        "wrong_parallelism",
                        "The explicit whole-process outcome requires terminate end mode",
                        r,
                        [nodes[0].id],
                    )
            if r.repeat_of and len(nodes) == 1:
                original = owners.get(r.repeat_of, [])
                if len(original) != 1 or original[0].id != nodes[0].id:
                    report(
                        "wrong_loop",
                        "Repeated work must return to the original activity",
                        r,
                        [original[0].id] if original else [],
                    )
                elif not any(
                    reaches(target, nodes[0].id) for target in adjacency[nodes[0].id]
                ):
                    report(
                        "wrong_loop",
                        "Repeated activity has no return route",
                        r,
                        [nodes[0].id],
                    )
            if r.kind == "action" and nodes:
                import re

                conditional = re.match(
                    r"^\s*(?:если|if|unless)\s+(.+?),\s*", r.quote, re.I
                )
                if conditional:
                    branches = exclusive_branch_groups(plan)
                    misplaced = [
                        n.id
                        for n in nodes
                        if not any(
                            n.id in branch
                            for _, alternatives in branches
                            for _, branch in alternatives
                        )
                    ]
                    if misplaced:
                        report(
                            "wrong_branch",
                            "Conditional source action is placed outside an alternative branch",
                            r,
                            misplaced,
                            confirmation="confirmed",
                        )
                    # Being inside an unrelated XOR (or the exit of an earlier
                    # loop) does not prove the source condition. Compiled stages
                    # retain verbatim guard evidence; use that trace first.
                    unproven = [
                        n.id
                        for n in nodes
                        if n.semantic_stage_id
                        and n.id not in misplaced
                        and not any(
                            n.id in branch
                            and any(
                                f.source == split
                                and f.target == target
                                and supported(r.quote, f.evidence)
                                for f in plan.flows
                            )
                            for split, alternatives in branches
                            for target, branch in alternatives
                        )
                    ]
                    if unproven:
                        report(
                            "wrong_branch",
                            "Source condition of this action is unconfirmed by the branch evidence",
                            r,
                            unproven,
                            confirmation="unconfirmed",
                        )
                    for n in nodes:
                        # A stated conditional action is mandatory once its
                        # source-backed alternative has been entered. Merely
                        # appearing somewhere in that branch is insufficient.
                        matching = [
                            (len(branch), target)
                            for split, alternatives in branches
                            for target, branch in alternatives
                            if n.id in branch
                            and any(
                                f.source == split
                                and f.target == target
                                and supported(r.quote, f.evidence)
                                for f in plan.flows
                            )
                        ]
                        if matching:
                            entry = min(matching)[1]
                            if any(
                                reaches(entry, end.id, without_required(n.id))
                                for end in plan.nodes
                                if end.kind == "endEvent"
                            ):
                                report(
                                    "wrong_order",
                                    "A route bypasses a mandatory action in its source-conditioned branch",
                                    r,
                                    [n.id],
                                    confirmation="confirmed",
                                )
        refs = [owners.get(ref, []) for ref in r.refs]
        if any(len(items) != 1 for items in refs):
            if r.kind in {"order", "loop", "choice", "parallel"} and any(
                len(items) > 1 for items in refs
            ):
                report(
                    "missing_evidence",
                    "Control-flow context of multiple mapped activities is unconfirmed",
                    r,
                    [n.id for items in refs for n in items],
                    confirmation="unconfirmed",
                )
            continue
        ids = [items[0].id for items in refs]
        if r.kind == "choice":
            alternatives = exclusive_branch_groups(plan)
            if len(ids) < 2 or not any(
                all(any(node in branch for _, branch in branches) for node in ids)
                and len(
                    {
                        next(
                            i
                            for i, (_, branch) in enumerate(branches)
                            if node in branch
                        )
                        for node in ids
                    }
                )
                == len(ids)
                for _, branches in alternatives
            ):
                report(
                    "wrong_branch",
                    "Не удалось подтвердить отдельные взаимоисключающие ветви для альтернатив требований",
                    r,
                    ids,
                )
        if r.kind in {"order", "loop"} and len(ids) >= 2:
            missing_route = any(not reaches(a, b) for a, b in zip(ids, ids[1:]))
            if missing_route:
                report(
                    "wrong_order" if r.kind == "order" else "wrong_loop",
                    "Required route is absent",
                    r,
                    ids,
                )
            elif r.kind == "order" and any(
                a != b and reaches(order_origin(plan, a), b, {a})
                for a, b in zip(ids, ids[1:])
            ):
                report(
                    "wrong_order",
                    "A route bypasses the required preceding action",
                    r,
                    ids,
                )
            if r.kind == "loop" and not reaches(ids[-1], ids[0]):
                report(
                    "wrong_loop",
                    "Repetition does not return to the original action",
                    r,
                    ids,
                )
            if r.kind == "loop":
                review, correction = ids[0], ids[-1]
                blocked = without_required(review)
                for gateway in plan.nodes:
                    if gateway.kind != "exclusiveGateway" or not reaches(
                        review, gateway.id
                    ):
                        continue
                    for entry in adjacency[gateway.id]:
                        if entry == review or not reaches(entry, correction, {review}):
                            continue
                        if any(
                            reaches(entry, end.id, blocked)
                            for end in plan.nodes
                            if end.kind == "endEvent"
                        ):
                            report(
                                "wrong_loop",
                                "The rework route can reach completion without repeating the required review",
                                r,
                                [gateway.id, review, correction],
                                confirmation="confirmed",
                            )
        if r.kind == "parallel" and len(ids) >= 2:
            if not any(
                len(
                    {
                        next(
                            (
                                index
                                for index, branch in enumerate(branches)
                                if node in branch
                            ),
                            -1,
                        )
                        for node in ids
                    }
                )
                == len(ids)
                and all(any(node in branch for branch in branches) for node in ids)
                for _, _, branches in parallel_branch_groups(plan)
            ):
                report(
                    "wrong_parallelism",
                    "Parallel actions require distinct branches of one AND split and join",
                    r,
                    ids,
                )
        if r.kind == "duration" and ids and r.value:
            node = owners[r.refs[0]][0]
            if r.value not in (node.documentation or "") and r.value not in node.name:
                report(
                    "missing_action",
                    "Duration must be preserved in documentation",
                    r,
                    ids,
                )
    return deduplicate_findings(findings)


def gate_questions(
    audit: Audit, reqs: Requirements, sources: dict[str, str], resolved: dict
) -> list[Question]:
    by_id = {r.id: r for r in reqs.items}
    chosen = {}
    for q in audit.questions:
        r = by_id.get(q.requirement_id)
        if not r or not supported(q.quote, sources.get(r.source_id, "")):
            continue
        # The backend derives identity; model wording and mutable requirement IDs
        # cannot reopen a resolved fact. The action text separates facts within
        # a compound sentence when an exact inventory anchor is not available.
        from .bpmn.coverage import _lemmas

        action = ",".join(sorted(r.source_action_ids)) or " ".join(
            sorted(_lemmas(r.text))
        )
        anchor = "|".join(
            (r.source_id, " ".join(r.quote.split()).casefold(), action, q.field)
        )
        q = q.model_copy(
            update={
                "fact_key": "fact_" + hashlib.sha256(anchor.encode()).hexdigest()[:24]
            }
        )
        if q.key in resolved or f"{r.id}:{q.field}" in resolved:
            continue  # Read old v4 sessions too.
        if q.field == "actor" and r.actor is not None:
            continue
        # Relations already fixed by the source cannot be reopened as questions.
        if q.field == "order" and any(
            x.kind in {"order", "parallel", "loop"} and r.id in x.refs
            for x in reqs.items
        ):
            continue
        if q.field == "outcome" and r.kind == "outcome":
            continue
        import re

        if re.search(
            r"\b(?:XOR|AND|ID|gateway|node|idempotent|шлюз\w*|узел|узл\w*|идемпотент\w*|идентификатор\w*)\b|точн\w* (?:имена|назван)|по умолчанию|ветвь.*перв",
            q.question,
            re.I,
        ):
            continue
        if len(set(q.options)) != len(q.options):
            continue
        chosen.setdefault(q.key, q)
    return list(chosen.values())[:3]
