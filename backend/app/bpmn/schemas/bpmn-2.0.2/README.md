# Official BPMN 2.0.2 XML schemas

Vendored unchanged from the normative machine-readable bundle linked by
[OMG BPMN 2.0.2](https://www.omg.org/spec/BPMN/2.0.2).
Its schema URLs use the `20100501` directory. MODEL XML namespaces use
`20100524`; these are the dates supplied by the official bundle.

`manifest.json` pins each download URL and SHA-256. The bundle contains
`BPMN20.xsd`, `Semantic.xsd`, `BPMNDI.xsd`, `DI.xsd`, and `DC.xsd`.
`test_bpmn_xsd.py` checks hashes and local dependency resolution.
Validation resolves only these local schema files and makes no network calls.
XSD conformity does not establish business semantics or engine execution.
