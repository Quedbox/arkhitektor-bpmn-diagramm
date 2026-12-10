"""Typed process plans returned by the language model and compiled to BPMN."""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .graph import Flow, Lane, Node, ProcessGraph

PlanNodeKind = Literal[
    "startEvent",
    "task",
    "userTask",
    "scriptTask",
    "exclusiveGateway",
    "parallelGateway",
    "endEvent",
]

_CYRILLIC_TO_LATIN = str.maketrans(
    {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "e",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "y",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "h",
        "ц": "ts",
        "ч": "ch",
        "ш": "sh",
        "щ": "sch",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "yu",
        "я": "ya",
    }
)


class PlanNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    name: str = Field(min_length=1, max_length=120)
    kind: PlanNodeKind
    actor: str | None = Field(default=None, max_length=80)
    actor_id: str | None = None
    semantic_stage_id: str | None = None
    source_action_ids: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(min_length=1, max_length=3)
    requirement_ids: list[str] = Field(default_factory=list)
    documentation: str | None = None
    action_evidence: dict[str, str] = Field(default_factory=dict)
    end_mode: Literal["normal", "terminate"] = "normal"

    @model_validator(mode="after")
    def validate_end_mode(self):
        if self.end_mode != "normal" and self.kind != "endEvent":
            raise ValueError("Terminate mode is only supported on end events")
        return self


class PlanFlow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=40)
    target: str = Field(min_length=1, max_length=40)
    condition: str | None = Field(default=None, max_length=160)
    evidence: str = Field(min_length=1, max_length=500)
    requirement_ids: list[str] = Field(default_factory=list)

    @field_validator("evidence", mode="before")
    @classmethod
    def first_flow_citation(cls, value):
        # A flow has one citation in the contract. Some models return a list of
        # source fragments; keeping its first item changes no graph semantics.
        if (
            isinstance(value, list)
            and value
            and all(isinstance(item, str) and item for item in value)
        ):
            return value[0]
        return value


class ProcessPlan(BaseModel):
    """A semantic process graph with source evidence; it contains no BPMN XML."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    start_event: str = Field(min_length=1, max_length=120)
    start_evidence: str = Field(min_length=1, max_length=500)
    start_requirement_ids: list[str] = Field(default_factory=list)
    lanes: list[str] = Field(default_factory=list, max_length=8)
    actor_aliases: dict[str, str] = Field(default_factory=dict)
    nodes: list[PlanNode] = Field(min_length=1, max_length=80)
    flows: list[PlanFlow] = Field(min_length=1, max_length=160)

    @model_validator(mode="before")
    @classmethod
    def normalize_internal_node_ids(cls, value):
        """Normalize model-generated IDs without changing human-readable names."""
        if not isinstance(value, dict) or not isinstance(value.get("nodes"), list):
            return value
        value = deepcopy(value)
        # Accept either explicit BPMN start-event syntax or the compact reserved
        # start representation. This only folds an existing event; no new edge
        # or work is inferred. Multiple starts stay unsupported for generation.
        starts = [
            n
            for n in value["nodes"]
            if isinstance(n, dict) and n.get("kind") == "startEvent"
        ]
        if len(starts) > 1:
            raise ValueError("Generated plan supports exactly one start event")
        if starts:
            start = starts[0]
            old_id = start.get("id")
            if any(f.get("target") == old_id for f in value.get("flows", [])):
                raise ValueError("Start event cannot have incoming flows")
            value["start_event"] = start.get("name", value.get("start_event"))
            if start.get("evidence"):
                value["start_evidence"] = start["evidence"][0]
            value["start_requirement_ids"] = list(
                dict.fromkeys(
                    [
                        *value.get("start_requirement_ids", []),
                        *start.get("requirement_ids", []),
                    ]
                )
            )
            value["nodes"] = [n for n in value["nodes"] if n is not start]
            for flow in value.get("flows", []):
                if flow.get("source") == old_id:
                    flow["source"] = "start"
        nodes = value["nodes"]
        valid_reserved = {
            node.get("id")
            for node in nodes
            if isinstance(node, dict)
            and isinstance(node.get("id"), str)
            and re.fullmatch(r"^[a-z][a-z0-9_]{0,39}$", node["id"])
            and node["id"] != "start"
        }
        used = set(valid_reserved)
        remapped: dict[str, str] = {}
        seen_original: set[str] = set()
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str):
                continue
            original = node["id"]
            if original in seen_original:
                continue  # Keep exact duplicate IDs visible to the validator.
            seen_original.add(original)
            if (
                re.fullmatch(r"^[a-z][a-z0-9_]{0,39}$", original)
                and original != "start"
            ):
                remapped[original] = original
                continue
            candidate = original.casefold().translate(_CYRILLIC_TO_LATIN)
            candidate = re.sub(r"[^a-z0-9]+", "_", candidate).strip("_")
            if not candidate or not candidate[0].isalpha():
                candidate = "node_" + candidate
            candidate = candidate[:40].rstrip("_") or "node"
            base = candidate
            suffix = 2
            while candidate in used or candidate == "start":
                tail = f"_{suffix}"
                candidate = base[: 40 - len(tail)].rstrip("_") + tail
                suffix += 1
            node["id"] = candidate
            remapped[original] = candidate
            used.add(candidate)
        for flow in value.get("flows", []):
            if not isinstance(flow, dict):
                continue
            for endpoint in ("source", "target"):
                if flow.get(endpoint) in remapped:
                    flow[endpoint] = remapped[flow[endpoint]]
        # If a task already has two or more explicitly conditioned routes,
        # insert the BPMN decision node between it and those same routes.
        # No target, condition or alternative is inferred here.
        used_ids = {n.get("id") for n in value["nodes"] if isinstance(n, dict)}
        for node in list(value["nodes"]):
            if not isinstance(node, dict) or node.get("kind") not in {
                "task",
                "userTask",
                "scriptTask",
            }:
                continue
            branches = [
                f
                for f in value.get("flows", [])
                if isinstance(f, dict) and f.get("source") == node.get("id")
            ]
            if len(branches) < 2 or not all(
                isinstance(f.get("condition"), str) and f["condition"].strip()
                for f in branches
            ):
                continue
            base = ("decision_" + node["id"])[:40].rstrip("_")
            gateway_id = base
            suffix = 2
            while gateway_id in used_ids:
                tail = f"_{suffix}"
                gateway_id = base[: 40 - len(tail)].rstrip("_") + tail
                suffix += 1
            used_ids.add(gateway_id)
            value["nodes"].append(
                {
                    "id": gateway_id,
                    "name": ("Решение после: " + node.get("name", "действия"))[:120],
                    "kind": "exclusiveGateway",
                    "actor": node.get("actor"),
                    "evidence": node.get("evidence", [])[:1],
                    "requirement_ids": [],
                }
            )
            value["flows"].append(
                {
                    "source": node["id"],
                    "target": gateway_id,
                    "evidence": branches[0].get("evidence"),
                    "requirement_ids": [],
                }
            )
            for flow in branches:
                flow["source"] = gateway_id
        # A gateway with exactly one incoming and one unconditional outgoing
        # flow performs no branch or merge. Replace that two-edge path with its
        # equivalent direct edge; keep the inbound condition if it comes from
        # a real decision. Never fill a missing edge or synthesize a condition.
        while True:
            simplified = False
            for node in value["nodes"]:
                if not isinstance(node, dict) or node.get("kind") not in {
                    "exclusiveGateway",
                    "parallelGateway",
                }:
                    continue
                node_id = node.get("id")
                incoming = [
                    f
                    for f in value.get("flows", [])
                    if isinstance(f, dict) and f.get("target") == node_id
                ]
                outgoing = [
                    f
                    for f in value.get("flows", [])
                    if isinstance(f, dict) and f.get("source") == node_id
                ]
                if (
                    len(incoming) != 1
                    or len(outgoing) != 1
                    or outgoing[0].get("condition")
                ):
                    continue
                source, target = incoming[0].get("source"), outgoing[0].get("target")
                if (
                    not isinstance(source, str)
                    or not isinstance(target, str)
                    or source == target
                    or any(
                        f is not incoming[0]
                        and f is not outgoing[0]
                        and f.get("source") == source
                        and f.get("target") == target
                        for f in value["flows"]
                        if isinstance(f, dict)
                    )
                ):
                    continue
                replacement = dict(incoming[0], target=target)
                replacement["requirement_ids"] = list(
                    dict.fromkeys(
                        [
                            *incoming[0].get("requirement_ids", []),
                            *node.get("requirement_ids", []),
                            *outgoing[0].get("requirement_ids", []),
                        ]
                    )
                )
                value["nodes"].remove(node)
                value["flows"] = [
                    f
                    for f in value["flows"]
                    if f is not incoming[0] and f is not outgoing[0]
                ] + [replacement]
                simplified = True
                break
            if not simplified:
                break
        return value

    @model_validator(mode="after")
    def validate_references_and_topology(self) -> "ProcessPlan":
        if len(set(self.lanes)) != len(self.lanes) or any(
            not lane.strip() for lane in self.lanes
        ):
            raise ValueError("Дорожки должны иметь непустые уникальные названия")
        if any(lane != lane.strip() for lane in self.lanes):
            raise ValueError("У названий дорожек не должно быть пробелов по краям")
        if any(
            not role.strip() or role != role.strip() or lane not in self.lanes
            for role, lane in self.actor_aliases.items()
        ):
            raise ValueError(
                "Каждая роль должна ссылаться на существующую каноническую дорожку"
            )

        by_id = {node.id: node for node in self.nodes}
        if len(by_id) != len(self.nodes):
            raise ValueError("ID узлов должны быть уникальны")
        if not any(node.kind == "endEvent" for node in self.nodes):
            raise ValueError("В плане должно быть хотя бы одно конечное событие")

        known = {"start", *by_id}
        pairs: set[tuple[str, str]] = set()
        outgoing: dict[str, list[PlanFlow]] = {node_id: [] for node_id in known}
        incoming: dict[str, list[PlanFlow]] = {node_id: [] for node_id in known}
        for flow in self.flows:
            if flow.source not in known or flow.target not in by_id:
                raise ValueError(
                    f"Переход ссылается на неизвестный узел: {flow.source} → {flow.target}"
                )
            source_node = by_id.get(flow.source)
            if flow.source == flow.target or (
                source_node is not None and source_node.kind == "endEvent"
            ):
                raise ValueError("Из конечного события нельзя вести переход")
            pair = (flow.source, flow.target)
            if pair in pairs:
                raise ValueError(f"Повторный переход: {flow.source} → {flow.target}")
            pairs.add(pair)
            outgoing[flow.source].append(flow)
            incoming[flow.target].append(flow)
            if flow.condition and (
                source_node is None or source_node.kind != "exclusiveGateway"
            ):
                source_kind = "start" if source_node is None else source_node.kind
                raise ValueError(
                    f"Переход {flow.source} → {flow.target} имеет condition, но его источник имеет тип {source_kind}; "
                    "условие разрешено только у выхода exclusiveGateway"
                )

        if not outgoing["start"]:
            raise ValueError("От стартового события должен идти переход")
        for node in self.nodes:
            if node.kind in {"task", "userTask", "scriptTask"}:
                if (
                    self.lanes
                    and node.actor is not None
                    and node.actor not in self.lanes
                ):
                    raise ValueError(
                        f"У действия «{node.name}» указана неизвестная дорожка «{node.actor}»; "
                        f"существующие дорожки: {', '.join(self.lanes)}"
                    )
                if not self.lanes and node.actor is not None:
                    raise ValueError(
                        f"У действия «{node.name}» задан исполнитель без дорожки"
                    )
            elif node.actor and node.actor not in self.lanes:
                raise ValueError(f"Узел «{node.name}» ссылается на неизвестную дорожку")

            if node.kind == "exclusiveGateway":
                branches = outgoing[node.id]
                missing_conditions = [
                    flow.target for flow in branches if not flow.condition
                ]
                is_merge = (
                    len(branches) == 1
                    and len(incoming[node.id]) >= 2
                    and not branches[0].condition
                )
                if not is_merge and (len(branches) < 2 or missing_conditions):
                    raise ValueError(
                        f"XOR «{node.name}» должен иметь минимум два выхода с непустыми condition; "
                        f"сейчас выходов={len(branches)}, без условия ведут к={missing_conditions}"
                    )
            if (
                node.kind == "parallelGateway"
                and len(incoming[node.id]) < 2
                and len(outgoing[node.id]) < 2
            ):
                raise ValueError(
                    f"AND-шлюз «{node.name}» должен разделять или объединять ветви"
                )

        # Reject disconnected pieces before BPMN serialization.
        reached = {"start"}
        stack = ["start"]
        while stack:
            current = stack.pop()
            for flow in outgoing[current]:
                if flow.target not in reached:
                    reached.add(flow.target)
                    stack.append(flow.target)
        unreachable = [node.id for node in self.nodes if node.id not in reached]
        if unreachable:
            raise ValueError("Недостижимые узлы плана: " + ", ".join(unreachable))
        if not any(
            node.kind == "endEvent" and node.id in reached for node in self.nodes
        ):
            raise ValueError("Ни одно конечное событие плана недостижимо")
        can_reach_end = {node.id for node in self.nodes if node.kind == "endEvent"}
        changed = True
        while changed:
            changed = False
            for flow in self.flows:
                if flow.target in can_reach_end and flow.source not in can_reach_end:
                    can_reach_end.add(flow.source)
                    changed = True
        stranded = [node.id for node in self.nodes if node.id not in can_reach_end]
        if stranded:
            raise ValueError(
                "Узлы без пути к конечному событию: " + ", ".join(stranded)
            )
        return self


FindingKind = Literal[
    "missing_action",
    "unsupported_action",
    "wrong_actor",
    "wrong_order",
    "wrong_branch",
    "wrong_parallelism",
    "wrong_loop",
    "missing_evidence",
]


class PlanFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: FindingKind
    explanation: str = Field(min_length=1, max_length=1200)
    evidence_quote: str | None = Field(default=None, max_length=500)
    node_ids: list[str] = Field(default_factory=list, max_length=12)
    suggested_change: str | None = Field(default=None, max_length=1000)


def normalize_evidence(value: str) -> str:
    value = value.casefold().replace("ё", "е")
    return re.sub(r"\s+", " ", value).strip()


_EVIDENCE_FILLER_WORDS = {
    "а",
    "и",
    "в",
    "во",
    "на",
    "по",
    "при",
    "для",
    "только",
    "лишь",
    "же",
    "уже",
}


def _evidence_supported(quote: str, source: str) -> bool:
    normalized_quote = normalize_evidence(quote)
    normalized_source = normalize_evidence(source)
    if normalized_quote in normalized_source:
        return True
    quote_words = [
        word
        for word in re.findall(r"[a-zа-я0-9]+", normalized_quote)
        if word not in _EVIDENCE_FILLER_WORDS
    ]
    source_words = [
        word
        for word in re.findall(r"[a-zа-я0-9]+", normalized_source)
        if word not in _EVIDENCE_FILLER_WORDS
    ]
    if not quote_words or len(quote_words) > len(source_words):
        return False
    width = len(quote_words)
    return any(
        source_words[index : index + width] == quote_words
        for index in range(len(source_words) - width + 1)
    )


def evidence_findings(
    description: str,
    plan: ProcessPlan,
    clarification_answers: list[dict[str, str]] | None = None,
) -> list[PlanFinding]:
    """Require each generated BPMN concept to point at actual supplied text."""
    evidence_sources = [
        description,
        *(item.get("answer", "") for item in clarification_answers or []),
    ]
    findings: list[PlanFinding] = []

    def check(quote: str, label: str, node_ids: list[str] | None = None) -> None:
        if not quote.strip() or not any(
            _evidence_supported(quote, source) for source in evidence_sources
        ):
            findings.append(
                PlanFinding(
                    kind="missing_evidence",
                    explanation=f"Для {label} приведён фрагмент, которого нет в инструкции или ответах пользователя.",
                    evidence_quote=quote[:500] or None,
                    node_ids=node_ids or [],
                    suggested_change="Используй точную цитату из исходного описания или ответа либо удали неподтверждённый элемент.",
                )
            )

    check(plan.start_evidence, "стартового события")
    for node in plan.nodes:
        # Direct quotes are meaningful for claimed work. Gateway shape, event
        # labels, and sequence-flow evidence can be implied by BPMN structure and
        # often have no standalone verbatim sentence in the source.
        if node.kind in {"task", "userTask", "scriptTask"}:
            for quote in node.evidence:
                check(quote, f"узла «{node.name}»", [node.id])
    return findings


def compile_plan(plan: ProcessPlan) -> ProcessGraph:
    """Compile a validated ProcessPlan to the existing typed graph model."""
    plan = ProcessPlan.model_validate(plan.model_dump())
    graph = ProcessGraph(process_name=plan.title)
    graph.nodes["StartEvent_1"] = Node("StartEvent_1", plan.start_event, "startEvent")
    graph.nodes["EndEvent_1"] = Node("EndEvent_1", "Завершение", "endEvent")
    graph.source_node_ids["start"] = "StartEvent_1"

    lane_ids: dict[str, str] = {}
    for index, name in enumerate(plan.lanes, start=1):
        lane_id = f"Lane_{index}"
        graph.lanes.append(Lane(lane_id, name))
        lane_ids[name] = lane_id

    prefixes: dict[str, str] = {
        "task": "Task",
        "userTask": "UserTask",
        "scriptTask": "ScriptTask",
        "exclusiveGateway": "ExclusiveGateway",
        "parallelGateway": "ParallelGateway",
        "endEvent": "EndEvent",
    }
    counters: dict[str, int] = {value: 0 for value in prefixes.values()}
    node_ids: dict[str, str] = {}
    for node in plan.nodes:
        prefix = prefixes[node.kind]
        counters[prefix] += 1
        if node.kind == "endEvent" and counters[prefix] == 1:
            node_id = "EndEvent_1"
        else:
            node_id = f"{prefix}_{counters[prefix]}"
        node_ids[node.id] = node_id
        graph.source_node_ids[node.id] = node_id
        lane_id = lane_ids.get(node.actor) if node.actor else None
        graph.nodes[node_id] = Node(
            node_id,
            node.name,
            node.kind,
            lane_id=lane_id,
            documentation=node.documentation,
            end_mode=node.end_mode,
        )
        if lane_id:
            next(lane for lane in graph.lanes if lane.id == lane_id).node_ids.append(
                node_id
            )

    for index, flow in enumerate(plan.flows, start=1):
        source_id = "StartEvent_1" if flow.source == "start" else node_ids[flow.source]
        target_id = node_ids[flow.target]
        graph.flows[f"Flow_{index}"] = Flow(
            f"Flow_{index}",
            source_id,
            target_id,
            name=flow.condition or "",
            condition=flow.condition,
        )
        graph.source_flow_ids[(flow.source, flow.target)] = f"Flow_{index}"
    # This compiler creates AI lanes; declared participants without performed
    # work remain source context, not empty swimlanes in the generated XML.
    graph.lanes = [lane for lane in graph.lanes if lane.node_ids]
    graph.validate()
    return graph
