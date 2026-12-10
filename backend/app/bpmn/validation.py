"""Structural validation of imported XML, independent of generator-specific IDs."""

import math

from defusedxml import ElementTree as ET

BPMN = "http://www.omg.org/spec/BPMN/20100524/MODEL"
DI = "http://www.omg.org/spec/BPMN/20100524/DI"
ALLOWED_NS = {
    BPMN,
    DI,
    "http://www.omg.org/spec/DD/20100524/DC",
    "http://www.omg.org/spec/DD/20100524/DI",
    "http://www.w3.org/2001/XMLSchema-instance",
    "http://www.w3.org/XML/1998/namespace",
}
TASKS = {
    "task",
    "userTask",
    "serviceTask",
    "scriptTask",
    "manualTask",
    "businessRuleTask",
    "sendTask",
    "receiveTask",
    "callActivity",
    "subProcess",
    "transaction",
}
EVENTS = {
    "startEvent",
    "endEvent",
    "intermediateCatchEvent",
    "intermediateThrowEvent",
    "boundaryEvent",
}
GATEWAYS = {
    "exclusiveGateway",
    "parallelGateway",
    "inclusiveGateway",
    "complexGateway",
    "eventBasedGateway",
}
MAX_XML = 2 * 1024 * 1024


def validate_bpmn_acceptance(xml):
    """Conformance and structural validity are independent acceptance gates."""
    from .xsd import validate_xsd

    structure = validate_bpmn(xml)
    xsd = validate_xsd(xml)
    return {
        **structure,
        "valid": structure["valid"] and xsd["valid"],
        "xml_valid": xsd["well_formed"],
        "structure_valid": structure["valid"],
        "xsd": xsd,
        "issues": [*structure["issues"], *xsd["issues"]],
    }


def local(tag):
    return tag.rsplit("}", 1)[-1]


def validate_bpmn(xml: str) -> dict:
    issues = []

    def issue(code, message, ids=(), severity="error"):
        issues.append(
            {
                "code": code,
                "message": message,
                "element_ids": list(ids),
                "severity": severity,
            }
        )

    if len(xml.encode()) > MAX_XML:
        return {
            "valid": False,
            "level": "structural",
            "has_di": False,
            "issues": [
                {
                    "code": "XML_TOO_LARGE",
                    "message": "XML превышает 2 MiB",
                    "severity": "error",
                    "element_ids": [],
                }
            ],
        }
    try:
        root = ET.fromstring(
            xml, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except Exception:
        return {
            "valid": False,
            "level": "structural",
            "has_di": False,
            "issues": [
                {
                    "code": "XML_INVALID",
                    "message": "Некорректный или небезопасный XML",
                    "severity": "error",
                    "element_ids": [],
                }
            ],
        }
    if root.tag != f"{{{BPMN}}}definitions":
        issue("XML_ROOT", "Ожидается BPMN definitions")
    ids = {}
    for el in root.iter():
        key = el.get("id")
        if key:
            if key in ids:
                issue("DUPLICATE_ID", "Повторяется идентификатор элемента", [key])
            ids[key] = el
        namespace = el.tag[1:].split("}")[0] if el.tag.startswith("{") else ""
        if (
            namespace not in ALLOWED_NS
            or local(el.tag) == "extensionElements"
            and len(el)
        ):
            issue(
                "UNSUPPORTED_EXTENSION",
                "Редактор не может гарантировать сохранение этого расширения",
                [key] if key else [],
            )
        for attr in el.attrib:
            if attr.startswith("{") and attr[1:].split("}")[0] not in ALLOWED_NS:
                issue(
                    "UNSUPPORTED_EXTENSION",
                    "Неподдерживаемый атрибут расширения",
                    [key] if key else [],
                )
    processes = root.findall(f"{{{BPMN}}}process")
    if not processes:
        issue("NO_PROCESS", "В документе нет процесса")
    node_scope = {}
    for scope in root.iter():
        if local(scope.tag) not in {"process", "subProcess", "transaction"}:
            continue
        nodes = {
            el.get("id"): el
            for el in scope
            if local(el.tag) in TASKS | EVENTS | GATEWAYS
        }
        flows = [el for el in scope if local(el.tag) == "sequenceFlow"]
        for key in nodes:
            if not key:
                issue("NODE_ID_MISSING", "У элемента нет ID")
            node_scope[key] = scope.get("id")
        adjacency = {key: [] for key in nodes}
        incoming = {key: [] for key in nodes}
        outgoing = {key: [] for key in nodes}
        for f in flows:
            if not f.get("id"):
                issue("FLOW_ID_MISSING", "У потока нет ID")
            a, b = f.get("sourceRef"), f.get("targetRef")
            if a not in nodes or b not in nodes:
                issue(
                    "DANGLING_FLOW",
                    "Поток ссылается на отсутствующий элемент или пересекает границу процесса",
                    [f.get("id")],
                )
                continue
            adjacency[a].append(b)
            incoming[b].append(f)
            outgoing[a].append(f)
        starts = [key for key, n in nodes.items() if local(n.tag) == "startEvent"]
        ends = [key for key, n in nodes.items() if local(n.tag) == "endEvent"]
        if nodes and not starts:
            issue(
                "IMPLICIT_START",
                "Нет явного стартового события; начальные задачи проверены как точки входа",
                severity="warning",
            )
            starts = [
                key
                for key in nodes
                if not incoming[key]
                and local(nodes[key].tag) not in {"boundaryEvent", "endEvent"}
            ]
        if nodes and not ends:
            issue("NO_END", "Нет конечного события", [scope.get("id")])
        for key, n in nodes.items():
            kind = local(n.tag)
            for relation, declared in (
                ("incoming", incoming[key]),
                ("outgoing", outgoing[key]),
            ):
                expected = {f.get("id") for f in declared}
                for ref in n.findall(f"{{{BPMN}}}{relation}"):
                    if (ref.text or "").strip() not in expected:
                        issue(
                            "FLOW_REFERENCE",
                            "Ссылка входящего или исходящего потока не соответствует элементу",
                            [key],
                        )
            if kind == "startEvent" and incoming[key]:
                issue("START_INCOMING", "Стартовое событие имеет входящий поток", [key])
            if kind == "endEvent" and outgoing[key]:
                issue("END_OUTGOING", "Конечное событие имеет исходящий поток", [key])
            if kind == "boundaryEvent":
                if n.get("attachedToRef") not in nodes:
                    issue(
                        "BOUNDARY_REFERENCE",
                        "Граничное событие не привязано к существующему действию",
                        [key],
                    )
                else:
                    adjacency[n.get("attachedToRef")].append(key)
            if (
                kind != "endEvent"
                and not outgoing[key]
                and not (kind == "subProcess" and n.get("triggeredByEvent") == "true")
            ):
                issue("DEAD_END", "Поток обрывается до конечного события", [key])
            if kind == "exclusiveGateway" and len(outgoing[key]) > 1:
                default = n.get("default")
                if default and default not in {f.get("id") for f in outgoing[key]}:
                    issue(
                        "DEFAULT_FLOW_REFERENCE",
                        "Неверная ссылка на поток по умолчанию",
                        [key],
                    )
                for f in outgoing[key]:
                    condition = f.find(f"{{{BPMN}}}conditionExpression")
                    if f.get("id") != default and not (
                        condition is not None and (condition.text or "").strip()
                    ):
                        issue(
                            "XOR_CONDITION",
                            "У альтернативы отсутствует условие",
                            [f.get("id"), key],
                        )
            if (
                kind == "parallelGateway"
                and len(incoming[key]) < 2
                and len(outgoing[key]) < 2
            ):
                issue("AND_SHAPE", "AND должен разделять или объединять ветви", [key])
            if kind in {
                "inclusiveGateway",
                "complexGateway",
                "eventBasedGateway",
                "subProcess",
                "transaction",
                "boundaryEvent",
            }:
                issue(
                    "PARTIAL_SEMANTIC_CHECK",
                    "Для этой конструкции проверена структура; полная проверка исполнения не выполнена",
                    [key],
                    "warning",
                )

        def visit(seeds, edges):
            seen, stack = set(), list(seeds)
            while stack:
                x = stack.pop()
                if x not in seen:
                    seen.add(x)
                    stack.extend(edges.get(x, []))
            return seen

        reachable = visit(starts, adjacency)
        reverse = {key: [] for key in nodes}
        for a, targets in adjacency.items():
            for b in targets:
                reverse[b].append(a)
        finishing = visit(ends, reverse)
        for key, node in nodes.items():
            if node.get("triggeredByEvent") == "true":
                continue
            if key not in reachable:
                issue("UNREACHABLE", "Элемент недостижим от начала процесса", [key])
            if key not in finishing:
                issue("NO_PATH_TO_END", "Из элемента нет пути к завершению", [key])
        lane_sets = scope.findall(f"{{{BPMN}}}laneSet")
        for lane in (
            lane for lanes in lane_sets for lane in lanes.iter(f"{{{BPMN}}}lane")
        ):
            for ref in lane.findall(f"{{{BPMN}}}flowNodeRef"):
                if (ref.text or "").strip() not in nodes:
                    issue(
                        "LANE_REFERENCE",
                        "Дорожка ссылается на отсутствующий элемент или другой процесс",
                        [lane.get("id")],
                    )
    for participant in root.findall(f".//{{{BPMN}}}participant"):
        ref = participant.get("processRef")
        if ref and (ref not in ids or local(ids[ref].tag) != "process"):
            issue(
                "PARTICIPANT_REFERENCE",
                "Участник ссылается на отсутствующий процесс",
                [participant.get("id")],
            )
    for f in root.findall(f".//{{{BPMN}}}messageFlow"):
        a, b = f.get("sourceRef"), f.get("targetRef")
        if a not in ids or b not in ids:
            issue(
                "MESSAGE_REFERENCE",
                "Сообщение ссылается на отсутствующий элемент",
                [f.get("id")],
            )
        elif a in node_scope and b in node_scope and node_scope[a] == node_scope[b]:
            issue(
                "MESSAGE_SAME_PROCESS",
                "MessageFlow соединяет разные участников",
                [f.get("id")],
            )
    shapes = root.findall(f".//{{{DI}}}BPMNShape")
    edges = root.findall(f".//{{{DI}}}BPMNEdge")
    for element in shapes + edges:
        if element.get("bpmnElement") not in ids:
            issue(
                "DI_REFERENCE",
                "Графическое представление ссылается на отсутствующий элемент",
                [element.get("id")],
            )
        if local(element.tag) == "BPMNShape":
            bounds = next((x for x in element if local(x.tag) == "Bounds"), None)
            try:
                values = {
                    key: float(bounds.get(key)) for key in ("x", "y", "width", "height")
                }
                if (
                    not all(math.isfinite(x) for x in values.values())
                    or values["width"] <= 0
                    or values["height"] <= 0
                ):
                    raise ValueError()
            except (AttributeError, TypeError, ValueError):
                issue(
                    "DI_BOUNDS",
                    "Некорректные координаты или размер элемента",
                    [element.get("bpmnElement")],
                )
        else:
            points = [x for x in element if local(x.tag) == "waypoint"]
            try:
                if len(points) < 2 or not all(
                    math.isfinite(float(p.get(k))) for p in points for k in ("x", "y")
                ):
                    raise ValueError()
            except (TypeError, ValueError):
                issue(
                    "DI_WAYPOINTS",
                    "У графического потока отсутствуют корректные точки",
                    [element.get("bpmnElement")],
                )
    # Geometric readability is independent of graph/XSD validity. Bound this
    # optional comparison for large imported files; never spend quadratic work
    # on arbitrarily many user-controlled edges.
    if len(edges) <= 250:
        routes = []
        for edge in edges:
            flow = ids.get(edge.get("bpmnElement"))
            if flow is None or local(flow.tag) != "sequenceFlow":
                continue
            try:
                points = [
                    (float(p.get("x")), float(p.get("y")))
                    for p in edge
                    if local(p.tag) == "waypoint"
                ]
            except (TypeError, ValueError):
                continue
            routes.append((flow, points))

        def coincident(a, b, c, d):
            if (
                abs(a[1] - b[1]) < 0.01
                and abs(c[1] - d[1]) < 0.01
                and abs(a[1] - c[1]) < 0.01
            ):
                return (
                    min(max(a[0], b[0]), max(c[0], d[0]))
                    - max(min(a[0], b[0]), min(c[0], d[0]))
                    > 24
                )
            if (
                abs(a[0] - b[0]) < 0.01
                and abs(c[0] - d[0]) < 0.01
                and abs(a[0] - c[0]) < 0.01
            ):
                return (
                    min(max(a[1], b[1]), max(c[1], d[1]))
                    - max(min(a[1], b[1]), min(c[1], d[1]))
                    > 24
                )
            return False

        for i, (first, points) in enumerate(routes):
            for second, other in routes[i + 1 :]:
                if first.get("sourceRef") == second.get("sourceRef") or first.get(
                    "targetRef"
                ) == second.get("targetRef"):
                    continue
                if any(
                    coincident(a, b, c, d)
                    for a, b in zip(points, points[1:])
                    for c, d in zip(other, other[1:])
                ):
                    issue(
                        "DI_ROUTE_OVERLAP",
                        "Участки потоков совпадают; проверьте направление стрелок и при необходимости переместите связь.",
                        [first.get("id"), second.get("id")],
                        "warning",
                    )
    else:
        issue(
            "DI_ROUTING_CHECK_LIMIT",
            "Проверка наложения потоков пропущена для большой схемы.",
            severity="warning",
        )
    # Partial DI must not silently hide top-level work during import/export.
    if shapes:
        drawn = {x.get("bpmnElement") for x in shapes + edges}
        for process in processes:
            for element in process:
                if (
                    local(element.tag) in TASKS | EVENTS | GATEWAYS | {"sequenceFlow"}
                    and element.get("id") not in drawn
                ):
                    issue(
                        "DI_INCOMPLETE",
                        "В раскладке отсутствует элемент процесса",
                        [element.get("id")],
                    )
    return {
        "valid": not any(x["severity"] == "error" for x in issues),
        "level": "partial"
        if any(x["code"] == "PARTIAL_SEMANTIC_CHECK" for x in issues)
        else "structural",
        "has_di": bool(shapes),
        "issues": issues,
    }
