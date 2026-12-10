"""Canonical editor state and bounded semantic edits; preserve XML identities."""

import hashlib
import json
import uuid
from typing import Literal

from lxml import etree as ET
from pydantic import BaseModel, ConfigDict, Field

from .product_store import ProductError

BPMN = "http://www.omg.org/spec/BPMN/20100524/MODEL"
DI = "http://www.omg.org/spec/BPMN/20100524/DI"
NS = {"b": BPMN, "di": DI}
ACTIVITIES = {"task", "userTask", "scriptTask"}
KINDS = ACTIVITIES | {"startEvent", "endEvent", "exclusiveGateway", "parallelGateway"}


def parse(xml):
    if (
        len(xml.encode()) > 2 * 1024 * 1024
        or "<!DOCTYPE" in xml.upper()
        or "<!ENTITY" in xml.upper()
    ):
        raise ProductError("Небезопасный или слишком большой XML.", 422)
    try:
        return ET.fromstring(
            xml.encode(),
            ET.XMLParser(
                resolve_entities=False, no_network=True, remove_blank_text=True
            ),
        )
    except ET.XMLSyntaxError:
        raise ProductError("Некорректный BPMN XML.", 422) from None


def fingerprints(xml):
    root = parse(xml)

    def tree(el, layout=False):
        attrs = dict(el.attrib)
        qname = ET.QName(el)
        if qname.namespace == BPMN and qname.localname == "definitions":
            attrs.pop("exporter", None)
            attrs.pop("exporterVersion", None)
        if layout:
            from decimal import Decimal, InvalidOperation

            for key in ("x", "y", "width", "height"):
                if key in attrs:
                    try:
                        attrs[key] = format(Decimal(attrs[key]).normalize(), "f")
                    except InvalidOperation:
                        pass
        children = [tree(c, layout) for c in el if isinstance(c.tag, str)]
        if qname.namespace == BPMN and qname.localname in {
            "definitions",
            "process",
            "laneSet",
            "lane",
            "childLaneSet",
        }:
            children.sort(key=lambda value: json.dumps(value, ensure_ascii=False))
        return [el.tag, sorted(attrs.items()), (el.text or "").strip(), children]

    diagram = [tree(el, True) for el in root.findall("di:BPMNDiagram", NS)]
    for el in root.findall("di:BPMNDiagram", NS):
        root.remove(el)
    # Process declaration order and exporter metadata are irrelevant; ordered
    # script/extension data remains intact.
    for el in root.iter():
        if (
            isinstance(el.tag, str)
            and ET.QName(el).namespace == BPMN
            and ET.QName(el).localname in {"incoming", "outgoing", "flowNodeRef"}
        ):
            if el.getparent() is not None:
                el.getparent().remove(el)
    # Canonical membership is needed even if lane references are reordered.
    original = parse(xml)
    membership = sorted(
        (lane.get("id"), ref.text)
        for lane in original.findall(".//b:lane", NS)
        for ref in lane.findall("b:flowNodeRef", NS)
    )
    semantic = hashlib.sha256(
        json.dumps(
            [tree(root), membership], ensure_ascii=False, sort_keys=True
        ).encode()
    ).hexdigest()
    layout = hashlib.sha256(
        json.dumps(diagram, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return semantic, layout


def canonical_graph(xml):
    root = parse(xml)
    lanes = [
        {
            "id": e.get("id"),
            "name": e.get("name", ""),
            "nodes": sorted(x.text for x in e.findall("b:flowNodeRef", NS) if x.text),
        }
        for e in root.findall(".//b:lane", NS)
    ]
    lane_map = {n: lane["id"] for lane in lanes for n in lane["nodes"]}
    nodes, flows, unsupported = [], [], []
    for process in root.findall("b:process", NS):
        for el in process:
            if not isinstance(el.tag, str):
                continue
            kind = ET.QName(el).localname
            if kind in KINDS:
                nodes.append(
                    {
                        "id": el.get("id"),
                        "kind": kind,
                        "name": el.get("name", ""),
                        "lane_id": lane_map.get(el.get("id")),
                        "actor": next(
                            (
                                lane_item["name"]
                                for lane_item in lanes
                                if lane_item["id"] == lane_map.get(el.get("id"))
                            ),
                            None,
                        ),
                        "documentation": el.findtext("b:documentation", namespaces=NS),
                        "end_mode": "terminate"
                        if el.find("b:terminateEventDefinition", NS) is not None
                        else "normal",
                        "default_flow": el.get("default"),
                    }
                )
            elif kind == "sequenceFlow":
                flows.append(
                    {
                        "id": el.get("id"),
                        "source": el.get("sourceRef"),
                        "target": el.get("targetRef"),
                        "name": el.get("name", ""),
                        "condition": el.findtext(
                            "b:conditionExpression", namespaces=NS
                        ),
                    }
                )
            elif kind not in {
                "laneSet",
                "documentation",
                "extensionElements",
                "property",
            }:
                unsupported.append(kind)
    return {
        "title": next((e.get("name", "") for e in root.findall("b:process", NS)), ""),
        "nodes": nodes,
        "flows": flows,
        "lanes": lanes,
        "unsupported": sorted(set(unsupported)),
        "process_count": len(root.findall("b:process", NS)),
    }


def preserve_element_ids(previous_xml, generated_xml):
    """Keep unambiguous activity identities when extending an AI source draft."""
    old, candidate = canonical_graph(previous_xml), canonical_graph(generated_xml)
    root, previous_root = parse(generated_xml), parse(previous_xml)
    mapping = {}

    def signature(node):
        return (
            node["kind"],
            " ".join(node["name"].casefold().split()),
            node.get("actor"),
        )

    for node in candidate["nodes"]:
        matches = [n for n in old["nodes"] if signature(n) == signature(node)]
        if (
            len(matches) == 1
            and sum(signature(n) == signature(node) for n in candidate["nodes"]) == 1
        ):
            mapping[node["id"]] = matches[0]["id"]
    # Fresh IDs avoid collisions when compiler numbering shifts after inserting
    # a stage. Match unchanged lanes and flows only after mapping endpoints.
    for lane in candidate["lanes"]:
        matches = [
            lane_item for lane_item in old["lanes"] if lane_item["name"] == lane["name"]
        ]
        if (
            len(matches) == 1
            and sum(
                lane_item["name"] == lane["name"] for lane_item in candidate["lanes"]
            )
            == 1
        ):
            mapping[lane["id"]] = matches[0]["id"]
    for node in candidate["nodes"]:
        mapping.setdefault(node["id"], "Chat_" + uuid.uuid4().hex)
    for flow in candidate["flows"]:
        matches = [
            f
            for f in old["flows"]
            if f["source"] == mapping[flow["source"]]
            and f["target"] == mapping[flow["target"]]
            and f.get("condition") == flow.get("condition")
        ]
        if (
            len(matches) == 1
            and sum(
                f["source"] == flow["source"]
                and f["target"] == flow["target"]
                and f.get("condition") == flow.get("condition")
                for f in candidate["flows"]
            )
            == 1
        ):
            mapping[flow["id"]] = matches[0]["id"]
    for tag in ("definitions", "process", "laneSet"):
        previous_elements = [
            e for e in previous_root.iter("{" + BPMN + "}" + tag) if e.get("id")
        ]
        new_elements = [e for e in root.iter("{" + BPMN + "}" + tag) if e.get("id")]
        if len(previous_elements) == len(new_elements) == 1:
            mapping[new_elements[0].get("id")] = previous_elements[0].get("id")
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.get("id") and ET.QName(el).namespace == BPMN:
            mapping.setdefault(el.get("id"), "Chat_" + uuid.uuid4().hex)
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for key, value in list(el.attrib.items()):
            if (
                key
                in {
                    "id",
                    "sourceRef",
                    "targetRef",
                    "bpmnElement",
                    "default",
                    "attachedToRef",
                    "processRef",
                }
                and value in mapping
            ):
                el.set(key, mapping[value])
        if (
            ET.QName(el).namespace == BPMN
            and ET.QName(el).localname in {"incoming", "outgoing", "flowNodeRef"}
            and el.text in mapping
        ):
            el.text = mapping[el.text]
    return ET.tostring(root, encoding="unicode"), mapping


def remap_issue_elements(issues, mapping):
    return [
        {
            **issue,
            "element_ids": [mapping.get(e, e) for e in issue.get("element_ids", [])],
        }
        for issue in issues
    ]


class DiagramEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal[
        "rename",
        "assign_actor",
        "insert_after",
        "insert_on_flow",
        "remove_activity",
        "parallelize",
        "loop_back",
        "end_branch",
    ]
    target_id: str = Field(max_length=120)
    name: str | None = Field(default=None, max_length=120)
    actor: str | None = Field(default=None, max_length=80)
    other_id: str | None = Field(default=None, max_length=120)
    condition: str | None = Field(default=None, max_length=160)
    exit_condition: str | None = Field(default=None, max_length=160)


def apply_edits(xml, edits, remove_empty_lanes=False):
    """No model-created IDs, flows or XML. Changes reference existing elements."""
    root = parse(xml)
    graph = canonical_graph(xml)
    if graph["unsupported"] or graph["process_count"] != 1:
        raise ProductError(
            "AI-редактирование поддерживает один процесс с задачами, XOR, AND и простыми циклами. Сохраните сложные элементы вручную.",
            422,
        )
    process = root.find("b:process", NS)
    elements = {e.get("id"): e for e in process.iter() if e.get("id")}

    def resolve(key, kinds=None):
        el = elements.get(key)
        if el is None or kinds and ET.QName(el).localname not in kinds:
            raise ProductError(
                "Не удалось однозначно найти изменяемый элемент. Уточните его название.",
                422,
            )
        return el

    def new(kind, name=""):
        nid = "Chat_" + uuid.uuid4().hex
        el = ET.SubElement(process, "{" + BPMN + "}" + kind, id=nid)
        if name:
            el.set("name", name)
        elements[nid] = el
        return el

    def flows(source=None, target=None):
        return [
            e
            for e in process.findall("b:sequenceFlow", NS)
            if (source is None or e.get("sourceRef") == source)
            and (target is None or e.get("targetRef") == target)
        ]

    def link(source, target, condition=None):
        el = new("sequenceFlow", condition or "")
        el.set("sourceRef", source)
        el.set("targetRef", target)
        if condition:
            c = ET.SubElement(el, "{" + BPMN + "}conditionExpression")
            c.set(
                "{http://www.w3.org/2001/XMLSchema-instance}type",
                "bpmn:tFormalExpression",
            )
            c.text = condition
        return el

    def assign(el, actor, inherit=None):
        lane = None
        if actor:
            lane = next(
                (
                    lane_item
                    for lane_item in process.findall(".//b:lane", NS)
                    if lane_item.get("name") == actor
                ),
                None,
            )
            if lane is None:
                lane_set = process.find("b:laneSet", NS)
                if lane_set is None:
                    lane_set = ET.Element(
                        "{" + BPMN + "}laneSet", id="LaneSet_" + uuid.uuid4().hex
                    )
                    process.insert(0, lane_set)
                lane = ET.SubElement(
                    lane_set,
                    "{" + BPMN + "}lane",
                    id="Lane_" + uuid.uuid4().hex,
                    name=actor,
                )
        elif inherit:
            lane = next(
                (
                    lane_item
                    for lane_item in process.findall(".//b:lane", NS)
                    if any(
                        r.text == inherit
                        for r in lane_item.findall("b:flowNodeRef", NS)
                    )
                ),
                None,
            )
        if lane is None:
            raise ProductError("Уточните исполнителя нового действия.", 422)
        for lane_item in process.findall(".//b:lane", NS):
            for ref in lane_item.findall("b:flowNodeRef", NS):
                if ref.text == el.get("id"):
                    lane_item.remove(ref)
        ET.SubElement(lane, "{" + BPMN + "}flowNodeRef").text = el.get("id")

    for edit in edits:
        e = edit if isinstance(edit, DiagramEdit) else DiagramEdit.model_validate(edit)
        target = resolve(e.target_id)
        if e.operation == "rename":
            if not e.name:
                raise ProductError("Укажите новое название.", 422)
            target.set("name", e.name)
        elif e.operation == "assign_actor":
            resolve(e.target_id, ACTIVITIES)
            if not e.actor:
                raise ProductError("Укажите исполнителя.", 422)
            assign(target, e.actor)
        elif e.operation in {"insert_after", "insert_on_flow"}:
            if not e.name:
                raise ProductError("Укажите новое действие.", 422)
            if e.operation == "insert_on_flow":
                flow = resolve(e.target_id, {"sequenceFlow"})
                anchor = flow.get("sourceRef")
            else:
                resolve(e.target_id, ACTIVITIES | {"startEvent"})
                outgoing = flows(source=e.target_id)
                if len(outgoing) != 1:
                    raise ProductError(
                        "Уточните переход, после которого нужно добавить действие.", 422
                    )
                flow, anchor = outgoing[0], e.target_id
            activity = new("task", e.name)
            assign(activity, e.actor, anchor)
            successor = flow.get("targetRef")
            flow.set("targetRef", activity.get("id"))
            link(activity.get("id"), successor)
        elif e.operation == "remove_activity":
            resolve(e.target_id, ACTIVITIES)
            incoming, outgoing = flows(target=e.target_id), flows(source=e.target_id)
            if len(incoming) != 1 or len(outgoing) != 1:
                raise ProductError(
                    "Удаление действия с несколькими переходами требует уточнения маршрута.",
                    422,
                )
            if any(x.get("attachedToRef") == e.target_id for x in process.iter()):
                raise ProductError("Сначала уточните судьбу связанного события.", 422)
            incoming[0].set("targetRef", outgoing[0].get("targetRef"))
            process.remove(outgoing[0])
            process.remove(target)
            for ref in process.findall(".//b:flowNodeRef", NS):
                if ref.text == e.target_id:
                    ref.getparent().remove(ref)
        elif e.operation == "parallelize":
            resolve(e.target_id, ACTIVITIES)
            other = resolve(e.other_id, ACTIVITIES)
            bridge = flows(source=e.target_id, target=e.other_id)
            incoming, outgoing = flows(target=e.target_id), flows(source=e.other_id)
            if (
                len(bridge) != 1
                or len(incoming) != 1
                or len(outgoing) != 1
                or len(flows(source=e.target_id)) != 1
                or len(flows(target=e.other_id)) != 1
            ):
                raise ProductError(
                    "Для параллельности выберите два соседних независимых действия.",
                    422,
                )
            split, join = new("parallelGateway"), new("parallelGateway")
            incoming[0].set("targetRef", split.get("id"))
            outgoing[0].set("sourceRef", join.get("id"))
            process.remove(bridge[0])
            for el in (target, other):
                link(split.get("id"), el.get("id"))
                link(el.get("id"), join.get("id"))
        elif e.operation == "loop_back":
            resolve(e.target_id, ACTIVITIES)
            resolve(e.other_id, ACTIVITIES)
            outgoing = flows(source=e.target_id)
            if len(outgoing) != 1 or not e.condition or not e.exit_condition:
                raise ProductError(
                    "Для возврата нужны условия повторения и выхода.", 422
                )
            split = new("exclusiveGateway", e.condition)
            outgoing[0].set("sourceRef", split.get("id"))
            outgoing[0].set("name", e.exit_condition)
            for child in outgoing[0].findall("b:conditionExpression", NS):
                outgoing[0].remove(child)
            c = ET.SubElement(outgoing[0], "{" + BPMN + "}conditionExpression")
            c.set(
                "{http://www.w3.org/2001/XMLSchema-instance}type",
                "bpmn:tFormalExpression",
            )
            c.text = e.exit_condition
            link(e.target_id, split.get("id"))
            link(split.get("id"), e.other_id, e.condition)
        elif e.operation == "end_branch":
            resolve(e.target_id, {"sequenceFlow"})
            origin = resolve(target.get("sourceRef"))
            if ET.QName(origin).localname != "exclusiveGateway" or not e.name:
                raise ProductError(
                    "Выберите условную ветвь XOR и укажите её результат.", 422
                )
            ending = new("endEvent", e.name)
            target.set("targetRef", ending.get("id"))
            # A bypass that strands existing work is rejected by hard validation;
            # removing that work requires an explicit subsequent edit.
    # Refresh reference lists after changes. DI is re-created by the existing
    # deterministic layout service only for a semantic topology change.
    for el in process:
        for ref in list(el):
            if ref.tag in {"{" + BPMN + "}incoming", "{" + BPMN + "}outgoing"}:
                el.remove(ref)
    for diagram in root.findall("di:BPMNDiagram", NS):
        root.remove(diagram)
    if remove_empty_lanes:
        for lane in process.findall(".//b:lane", NS):
            if not lane.findall("b:flowNodeRef", NS):
                lane.getparent().remove(lane)
    return ET.tostring(root, encoding="unicode")


def refresh_compiled_evidence(xml, snapshot):
    """Rebind old chat evidence only when the compiled graph matches the XML.

    This changes review metadata, never editor XML. Missing or reordered work
    prevents the refresh, so recompilation cannot hide actual graph defects.
    """
    if not snapshot.get("outline") or not snapshot.get("sources"):
        return snapshot
    from .bpmn.coverage import _lemmas
    from .bpmn.outline import ProcessOutline, compile_outline
    from .bpmn.planning import compile_plan
    from .bpmn.xml_export import export_semantic_xml
    from .source_text import clean_description, source_sentences

    original = snapshot["sources"]
    text = clean_description(
        original.get("description", snapshot.get("process_context", ""))
    )
    if not text:
        return snapshot
    sources = {
        "description": text,
        **{"s" + str(i + 1): s for i, s in enumerate(source_sentences(text))},
    }

    def signature(s):
        return " ".join(s.casefold().replace("ё", "е").split())

    by_text = {signature(s): sid for sid, s in sources.items() if sid != "description"}
    aliases = {
        sid: by_text.get(signature(clean_description(s))) for sid, s in original.items()
    }

    def rewrite(value, key=""):
        if isinstance(value, dict):
            return {k: rewrite(v, k) for k, v in value.items()}
        if isinstance(value, list):
            if key == "source_ids" or key == "trigger_source_ids":
                return list(dict.fromkeys(aliases[s] for s in value if aliases.get(s)))
            if key == "source_action_ids":
                return []
            return [rewrite(v, key) for v in value]
        if key == "source_id":
            return aliases.get(value, value)
        return value

    try:
        outline = ProcessOutline.model_validate(rewrite(snapshot["outline"]))
        compiled = compile_outline(outline, sources, preserve_trigger=True)
        graph = compile_plan(compiled.plan)
        expected = canonical_graph(export_semantic_xml(graph))
        actual = canonical_graph(xml)

        def actor(label):
            words = _lemmas(label or "", {"NOUN", "PROPN", "ADJ"})
            matches = [
                r
                for r in compiled.plan.lanes
                if words and words <= _lemmas(r, {"NOUN", "PROPN", "ADJ"})
            ]
            return matches[0] if len(matches) == 1 else label

        def projection(g):
            return sorted(
                (n["id"], n["kind"], n["name"], actor(n.get("actor")))
                for n in g["nodes"]
            ), sorted(
                (
                    f["id"],
                    f["source"],
                    f["target"],
                    f.get("condition"),
                    f.get("default", False),
                )
                for f in g["flows"]
            )

        if projection(expected) != projection(actual):
            return snapshot
        from .bpmn.warnings import warning_issue
        from .contracts import Finding

        return {
            **snapshot,
            "outline": outline.model_dump(mode="json"),
            "sources": sources,
            "requirements": compiled.requirements.model_dump(mode="json"),
            "plan": compiled.plan.model_dump(mode="json"),
            "compiler_issues": [
                warning_issue(
                    Finding.model_validate(w),
                    compiled.plan,
                    compiled.requirements,
                    graph,
                )
                for w in compiled.warnings
            ],
            "evidence_refreshed": True,
        }
    except (ValueError, KeyError, TypeError):
        return snapshot


def verify_current(xml, snapshot, connector):
    """Check actual editor XML; never certify a changed graph against stale bindings."""
    report = connector.validate(xml)
    if not report["valid"]:
        return {
            "validation": report,
            "review_status": "draft",
            "semantic_issues": snapshot.get("semantic_issues", []),
        }
    snapshot = refresh_compiled_evidence(xml, snapshot)
    issues = []
    if (
        fingerprints(xml)[0] == snapshot.get("semantic_hash")
        and snapshot.get("outline")
        and snapshot.get("requirements")
        and snapshot.get("plan")
    ):
        from .bpmn.control_flow import deduplicate_findings
        from .bpmn.coverage import coverage_findings, coverage_report
        from .bpmn.planning import ProcessPlan, compile_plan
        from .bpmn.warnings import warning_issue
        from .contracts import Requirements, verify_plan

        plan = ProcessPlan.model_validate(snapshot["plan"])
        reqs = Requirements.model_validate(snapshot["requirements"])
        graph = compile_plan(plan)
        findings = verify_plan(plan, reqs)
        if snapshot.get("sources"):
            findings += coverage_findings(
                coverage_report(plan, reqs, graph, snapshot["sources"])
            )
        issues = [
            warning_issue(f, plan, reqs, graph) for f in deduplicate_findings(findings)
        ]
        issues += snapshot.get("compiler_issues", [])
        issues = remap_issue_elements(issues, snapshot.get("element_id_map", {}))
        seen = set()
        issues = [
            i
            for i in issues
            if not (
                (
                    key := (
                        i["kind"],
                        i.get("confirmation"),
                        tuple(sorted(i.get("requirement_ids", []))),
                        tuple(sorted(i.get("element_ids", []))),
                        i["explanation"],
                    )
                )
                in seen
                or seen.add(key)
            )
        ]
    else:
        issues = snapshot.get("semantic_issues", []) or [
            {
                "kind": "missing_evidence",
                "confirmation": "unconfirmed",
                "explanation": "Структура проверена. После ручных или разговорных изменений соответствие исходному описанию требует сверки.",
                "element_ids": [],
                "anchor_is_context": True,
            }
        ]
    result = {
        "validation": report,
        "review_status": "draft" if issues else "verified",
        "semantic_issues": issues,
    }
    if snapshot.get("evidence_refreshed"):
        result.update(
            {
                k: snapshot[k]
                for k in (
                    "outline",
                    "sources",
                    "requirements",
                    "plan",
                    "compiler_issues",
                )
            }
        )
    return result
