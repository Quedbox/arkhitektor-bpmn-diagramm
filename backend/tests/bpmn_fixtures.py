"""Minimal valid DI for unit tests; preserves the actual generated graph."""

import xml.etree.ElementTree as ET


def fixture_layout(xml):
    bpmn = "http://www.omg.org/spec/BPMN/20100524/MODEL"
    di = "http://www.omg.org/spec/BPMN/20100524/DI"
    dc = "http://www.omg.org/spec/DD/20100524/DC"
    ddi = "http://www.omg.org/spec/DD/20100524/DI"
    for prefix, uri in [("bpmn", bpmn), ("bpmndi", di), ("dc", dc), ("di", ddi)]:
        ET.register_namespace(prefix, uri)
    root = ET.fromstring(xml)
    process = root.find(f"{{{bpmn}}}process")
    diagram = ET.SubElement(root, f"{{{di}}}BPMNDiagram", id="TestDiagram")
    plane = ET.SubElement(
        diagram, f"{{{di}}}BPMNPlane", id="TestPlane", bpmnElement=process.get("id")
    )
    for i, el in enumerate(process.iter()):
        kind = el.tag.rsplit("}", 1)[-1]
        if kind in {
            "lane",
            "startEvent",
            "endEvent",
            "task",
            "userTask",
            "scriptTask",
            "exclusiveGateway",
            "parallelGateway",
        }:
            shape = ET.SubElement(
                plane,
                f"{{{di}}}BPMNShape",
                id=el.get("id") + "_di",
                bpmnElement=el.get("id"),
            )
            ET.SubElement(
                shape,
                f"{{{dc}}}Bounds",
                x=str(i * 160),
                y="100",
                width="100",
                height="80",
            )
        elif kind == "sequenceFlow":
            edge = ET.SubElement(
                plane,
                f"{{{di}}}BPMNEdge",
                id=el.get("id") + "_di",
                bpmnElement=el.get("id"),
            )
            for x in ("100", "260"):
                ET.SubElement(edge, f"{{{ddi}}}waypoint", x=x, y="140")
    return ET.tostring(root, encoding="unicode")
