import pytest
from app.bpmn.planning import ProcessPlan, compile_plan
from app.bpmn.xml_export import export_semantic_xml
from test_connector import small_plan


def test_generated_xml_passes_official_schema():
    from app.bpmn.xsd import validate_xsd

    report = validate_xsd(export_semantic_xml(compile_plan(small_plan())))
    assert report["valid"], report["issues"]


@pytest.mark.parametrize(
    "value,code",
    [
        ("<broken>", "XML_INVALID"),
        (
            '<!DOCTYPE x [<!ENTITY y SYSTEM "file:///etc/passwd">]><x>&y;</x>',
            "XML_UNSAFE",
        ),
    ],
)
def test_unsafe_and_malformed_xml_fail(value, code):
    from app.bpmn.xsd import validate_xsd

    report = validate_xsd(value)
    assert not report["valid"] and report["issues"][0]["code"] == code


def test_well_formed_schema_invalid_bpmn_is_distinguished():
    from app.bpmn.xsd import validate_xsd

    xml = export_semantic_xml(compile_plan(small_plan()))
    report = validate_xsd(
        xml.replace('isExecutable="false"', 'isExecutable="not-a-boolean"')
    )
    assert report["well_formed"] and not report["valid"]
    assert report["issues"][0]["code"] == "BPMN_XSD_INVALID"


def test_loop_export_orders_all_incoming_before_outgoing():
    from app.bpmn.xsd import validate_xsd

    raw = small_plan().model_dump()
    raw["nodes"] += [
        {
            "id": "choice",
            "name": "Continue?",
            "kind": "exclusiveGateway",
            "evidence": ["Done."],
        }
    ]
    raw["flows"] = [
        dict(source=a, target=b, evidence="Done.", condition=c)
        for a, b, c in [
            ("start", "receive", None),
            ("receive", "confirm", None),
            ("confirm", "choice", None),
            ("choice", "receive", "repeat"),
            ("choice", "end", "done"),
        ]
    ]
    report = validate_xsd(
        export_semantic_xml(compile_plan(ProcessPlan.model_validate(raw)))
    )
    assert report["valid"], report["issues"]


def test_schema_bundle_is_pinned_and_has_only_local_dependencies():
    import hashlib
    import json

    from app.bpmn.xsd import BUNDLE
    from lxml import etree

    manifest = json.loads((BUNDLE / "manifest.json").read_text())
    assert set(manifest["files"]) == {
        "BPMN20.xsd",
        "Semantic.xsd",
        "BPMNDI.xsd",
        "DI.xsd",
        "DC.xsd",
    }
    for name, metadata in manifest["files"].items():
        path = BUNDLE / name
        assert hashlib.sha256(path.read_bytes()).hexdigest() == metadata["sha256"]
        for element in etree.parse(str(path)).getroot():
            if "schemaLocation" in element.attrib:
                assert element.get("schemaLocation") in manifest["files"]
