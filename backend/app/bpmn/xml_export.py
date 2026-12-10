import xml.etree.ElementTree as ET

from .graph import ProcessGraph

BPMN = "http://www.omg.org/spec/BPMN/20100524/MODEL"
ET.register_namespace("bpmn", BPMN)


def export_semantic_xml(graph: ProcessGraph) -> str:
    graph.validate()
    definitions = ET.Element(
        f"{{{BPMN}}}definitions",
        {
            "id": "Definitions_main",
            "targetNamespace": "https://example.local/bpmn",
            "exporter": "BPMN Process Architect",
            "exporterVersion": "0.1.0",
        },
    )
    process = ET.SubElement(
        definitions,
        f"{{{BPMN}}}process",
        {
            "id": graph.process_id,
            "name": graph.process_name,
            "isExecutable": "false",
        },
    )
    if graph.lanes:
        lane_set = ET.SubElement(process, f"{{{BPMN}}}laneSet", {"id": "LaneSet_main"})
        for lane in graph.lanes:
            lane_el = ET.SubElement(
                lane_set, f"{{{BPMN}}}lane", {"id": lane.id, "name": lane.name}
            )
            for node_id in lane.node_ids:
                ET.SubElement(lane_el, f"{{{BPMN}}}flowNodeRef").text = node_id
    for node in graph.nodes.values():
        element = ET.SubElement(
            process, f"{{{BPMN}}}{node.kind}", {"id": node.id, "name": node.name}
        )
        if node.documentation:
            ET.SubElement(element, f"{{{BPMN}}}documentation").text = node.documentation
        for flow in graph.flows.values():
            if flow.target_id == node.id:
                ET.SubElement(element, f"{{{BPMN}}}incoming").text = flow.id
        for flow in graph.flows.values():
            if flow.source_id == node.id:
                ET.SubElement(element, f"{{{BPMN}}}outgoing").text = flow.id
        if node.kind == "endEvent" and node.end_mode == "terminate":
            ET.SubElement(
                element,
                f"{{{BPMN}}}terminateEventDefinition",
                {"id": node.id + "_terminate"},
            )
    for flow in graph.flows.values():
        attrs = {
            "id": flow.id,
            "sourceRef": flow.source_id,
            "targetRef": flow.target_id,
        }
        if flow.name:
            attrs["name"] = flow.name
        flow_el = ET.SubElement(process, f"{{{BPMN}}}sequenceFlow", attrs)
        if flow.condition:
            condition = ET.SubElement(
                flow_el,
                f"{{{BPMN}}}conditionExpression",
                {
                    "{http://www.w3.org/2001/XMLSchema-instance}type": "bpmn:tFormalExpression"
                },
            )
            condition.text = flow.condition
    return ET.tostring(definitions, encoding="unicode", xml_declaration=True)


def validate_semantic_xml(xml: str) -> None:
    root = ET.fromstring(xml)
    if root.tag != f"{{{BPMN}}}definitions":
        raise ValueError("XML_ROOT: корень должен быть bpmn:definitions")
    processes = root.findall(f"{{{BPMN}}}process")
    if len(processes) != 1:
        raise ValueError("XML_PROCESS_COUNT: ожидается один bpmn:process")
    ids: set[str] = set()
    for el in root.iter():
        item_id = el.attrib.get("id")
        if item_id:
            if item_id in ids:
                raise ValueError(f"XML_DUPLICATE_ID: повтор id {item_id}")
            ids.add(item_id)
    node_ids = {
        el.attrib["id"]
        for el in processes[0]
        if el.tag.rsplit("}", 1)[-1]
        in {
            "startEvent",
            "endEvent",
            "task",
            "userTask",
            "scriptTask",
            "exclusiveGateway",
            "parallelGateway",
        }
    }
    for flow in processes[0].findall(f"{{{BPMN}}}sequenceFlow"):
        if (
            flow.attrib.get("sourceRef") not in node_ids
            or flow.attrib.get("targetRef") not in node_ids
        ):
            raise ValueError(
                f"XML_FLOW_REFERENCE: неверная ссылка в {flow.attrib.get('id')}"
            )
