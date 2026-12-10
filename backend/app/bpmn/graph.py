from dataclasses import dataclass, field
from typing import Literal

NodeKind = Literal[
    "startEvent",
    "endEvent",
    "task",
    "userTask",
    "scriptTask",
    "exclusiveGateway",
    "parallelGateway",
]


@dataclass
class Node:
    id: str
    name: str
    kind: NodeKind
    process_id: str = "Process_main"
    lane_id: str | None = None
    default_flow: str | None = None
    documentation: str | None = None
    end_mode: Literal["normal", "terminate"] = "normal"


@dataclass
class Flow:
    id: str
    source_id: str
    target_id: str
    name: str = ""
    condition: str | None = None


@dataclass
class Lane:
    id: str
    name: str
    node_ids: list[str] = field(default_factory=list)


@dataclass
class ProcessGraph:
    nodes: dict[str, Node] = field(default_factory=dict)
    flows: dict[str, Flow] = field(default_factory=dict)
    lanes: list[Lane] = field(default_factory=list)
    process_id: str = "Process_main"
    process_name: str = "Сгенерированный процесс"
    source_node_ids: dict[str, str] = field(default_factory=dict)
    source_flow_ids: dict[tuple[str, str], str] = field(default_factory=dict)

    def validate(self) -> None:
        if (
            not self.nodes
            or "StartEvent_1" not in self.nodes
            or "EndEvent_1" not in self.nodes
        ):
            raise ValueError(
                "GRAPH_ROOT_EVENTS: отсутствуют корневые старт или конечное событие"
            )
        if (
            self.nodes["StartEvent_1"].kind != "startEvent"
            or self.nodes["EndEvent_1"].kind != "endEvent"
        ):
            raise ValueError("GRAPH_ROOT_EVENTS: тип корневого события нарушен")
        issues: list[str] = []
        incoming: dict[str, int] = {node_id: 0 for node_id in self.nodes}
        outgoing: dict[str, int] = {node_id: 0 for node_id in self.nodes}
        edge_pairs: set[tuple[str, str]] = set()
        for flow in self.flows.values():
            if flow.source_id not in self.nodes or flow.target_id not in self.nodes:
                issues.append(
                    f"GRAPH_DANGLING_FLOW: связь {flow.id} ссылается на отсутствующий узел"
                )
                continue
            if (
                self.nodes[flow.source_id].process_id
                != self.nodes[flow.target_id].process_id
            ):
                issues.append(
                    f"GRAPH_CROSS_PROCESS_FLOW: связь {flow.id} пересекает процессы"
                )
            incoming[flow.target_id] += 1
            outgoing[flow.source_id] += 1
            pair = (flow.source_id, flow.target_id)
            if pair in edge_pairs:
                issues.append(
                    f"GRAPH_DUPLICATE_FLOW: повторная связь {flow.source_id} → {flow.target_id}"
                )
            edge_pairs.add(pair)
            if flow.condition and self.nodes[flow.source_id].kind != "exclusiveGateway":
                issues.append(
                    f"GRAPH_CONDITIONAL_SOURCE: условная связь {flow.id} выходит из "
                    f"«{self.nodes[flow.source_id].name}», нужен XOR-шлюз"
                )
        if outgoing["StartEvent_1"] == 0:
            issues.append(
                "GRAPH_START_DISCONNECTED: от стартового события нет исходящих связей"
            )
        ends = [node for node in self.nodes.values() if node.kind == "endEvent"]
        if any(outgoing[node.id] for node in ends):
            bad_ends = [node.id for node in ends if outgoing[node.id]]
            labels = [f"{node_id} «{self.nodes[node_id].name}»" for node_id in bad_ends]
            issues.append(
                f"GRAPH_END_HAS_OUTGOING: у конечных событий есть исходящие связи: {', '.join(labels)}"
            )
        if not ends:
            issues.append(
                "GRAPH_END_UNREACHABLE: нет конечного события без исходящих связей"
            )
        for node in self.nodes.values():
            if node.end_mode != "normal" and node.kind != "endEvent":
                issues.append("GRAPH_TERMINATE_NON_END")
            if (
                node.kind in {"startEvent", "task", "userTask", "scriptTask"}
                and outgoing[node.id] > 1
            ):
                issues.append(
                    f"GRAPH_IMPLICIT_SPLIT: у «{node.name}» {outgoing[node.id]} исходящих связей; "
                    "используй явный XOR или AND-шлюз"
                )
            if node.kind == "exclusiveGateway" and outgoing[node.id] > 1:
                missing = [
                    f"{flow.id} → «{self.nodes[flow.target_id].name if flow.target_id in self.nodes else flow.target_id}»"
                    for flow in self.flows.values()
                    if flow.source_id == node.id and not flow.condition
                ]
                if missing:
                    issues.append(
                        f"GRAPH_GATEWAY_CONDITION: у XOR «{node.name}» отсутствуют условия "
                        f"на переходах {', '.join(missing)}"
                    )
            if (
                node.kind == "parallelGateway"
                and incoming[node.id] < 2
                and outgoing[node.id] < 2
            ):
                issues.append(
                    f"GRAPH_PARALLEL_SHAPE: шлюз «{node.name}» ({node.id}) имеет "
                    f"входов={incoming[node.id]}, выходов={outgoing[node.id]}; "
                    "он должен разделять или синхронизировать ветви"
                )
        task_labels: dict[tuple[str | None, str], str] = {}
        for node in self.nodes.values():
            if node.kind not in {"task", "userTask", "scriptTask"}:
                continue
            key = (node.lane_id, node.name.strip().casefold().replace("ё", "е"))
            if key in task_labels:
                issues.append(
                    f"GRAPH_DUPLICATE_TASK: задачи «{node.name}» ({task_labels[key]}, {node.id}) "
                    "имеют одинаковое имя и исполнителя; для повторной проверки верни "
                    "поток к исходной задаче"
                )
            task_labels[key] = node.id
        for lane in self.lanes:
            if len(lane.node_ids) != len(set(lane.node_ids)):
                issues.append(f"GRAPH_LANE_DUPLICATE: повтор узла в дорожке {lane.id}")
            for node_id in lane.node_ids:
                lane_node = self.nodes.get(node_id)
                if lane_node is None or lane_node.lane_id != lane.id:
                    issues.append(
                        f"GRAPH_LANE_REFERENCE: неверная ссылка {node_id} в дорожке {lane.id}"
                    )
        # A visited set makes graph validation safe in the presence of BPMN cycles.
        seen: set[str] = set()
        stack = ["StartEvent_1"]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(
                flow.target_id
                for flow in self.flows.values()
                if flow.source_id == current and flow.target_id in self.nodes
            )
        unreachable_ends = [node.id for node in ends if node.id not in seen]
        if unreachable_ends:
            labels = [
                f"{node_id} «{self.nodes[node_id].name}»"
                for node_id in unreachable_ends
            ]
            issues.append(
                f"GRAPH_END_UNREACHABLE: конечные события недостижимы: {', '.join(labels)}"
            )
        if not any(node.kind == "endEvent" and node.id in seen for node in ends):
            issues.append(
                "GRAPH_END_UNREACHABLE: конечное событие недостижимо от старта"
            )
        unreachable = [
            n.id
            for n in self.nodes.values()
            if n.kind not in ("startEvent", "endEvent") and n.id not in seen
        ]
        if unreachable:
            labels = [
                f"{node_id} «{self.nodes[node_id].name}»" for node_id in unreachable
            ]
            issues.append(
                f"GRAPH_UNREACHABLE_NODES: недостижимые узлы: {', '.join(labels)}"
            )
        if issues:
            raise ValueError("; ".join(dict.fromkeys(issues)))
