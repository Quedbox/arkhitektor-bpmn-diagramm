"""Offline official OMG BPMN 2.0.2 XML Schema validation."""

from pathlib import Path
from threading import local

from lxml import etree

BUNDLE = Path(__file__).with_name("schemas") / "bpmn-2.0.2"
_local = local()


class BundleResolver(etree.Resolver):
    def resolve(self, url, public_id, context):
        path = Path(url).resolve()
        if path.parent != BUNDLE.resolve() or path.name not in {
            "BPMN20.xsd",
            "Semantic.xsd",
            "BPMNDI.xsd",
            "DI.xsd",
            "DC.xsd",
        }:
            raise OSError("Schema reference outside pinned bundle")
        return self.resolve_filename(str(path), context)


def _schema():
    if not hasattr(_local, "schema"):
        parser = etree.XMLParser(
            no_network=True, resolve_entities=False, load_dtd=False
        )
        parser.resolvers.add(BundleResolver())
        _local.schema = etree.XMLSchema(etree.parse(str(BUNDLE / "BPMN20.xsd"), parser))
    return _local.schema


def validate_xsd(xml):
    def failure(code, message, well_formed=False):
        return {
            "valid": False,
            "well_formed": well_formed,
            "schema_version": "BPMN 2.0.2",
            "issues": [
                {
                    "code": code,
                    "message": message,
                    "severity": "error",
                    "element_ids": [],
                }
            ],
        }

    data = xml.encode("utf-8") if isinstance(xml, str) else xml
    if len(data) > 2 * 1024 * 1024:
        return failure("XML_TOO_LARGE", "XML превышает 2 MiB")
    try:
        tree = etree.fromstring(
            data,
            etree.XMLParser(no_network=True, resolve_entities=False, load_dtd=False),
        )
    except etree.XMLSyntaxError:
        return failure("XML_INVALID", "XML parsing failed")
    if tree.getroottree().docinfo.doctype:
        return failure("XML_UNSAFE", "DTD and entities are forbidden")
    schema = _schema()
    valid = schema.validate(tree)
    return {
        "valid": valid,
        "well_formed": True,
        "schema_version": "BPMN 2.0.2",
        "issues": [
            {
                "code": "BPMN_XSD_INVALID",
                "message": error.message[:500],
                "line": error.line,
                "severity": "error",
                "element_ids": [],
            }
            for error in list(schema.error_log)[:30]
        ],
    }
