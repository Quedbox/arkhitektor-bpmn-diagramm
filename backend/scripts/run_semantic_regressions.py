"""Curated local acceptance. Never initializes or calls an inference provider."""

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
from app.bpmn.coverage import coverage_report
from app.bpmn.motifs import analyze_tokens
from app.bpmn.planning import compile_plan
from app.bpmn.validation import validate_bpmn_acceptance
from app.bpmn.xml_export import export_semantic_xml
from app.connector import BpmnConnector
from app.contracts import verify_plan, verify_requirements
from blind_cases import BUILDERS as BLIND_BUILDERS
from semantic_cases import BUILDERS
from test_semantic_acceptance import topology_assertions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "examples/generated/release-acceptance"
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Also verify every diagram in real Chromium",
    )
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "live_model_calls": 0,
        "cases": [],
    }
    typed_cases = {}
    for build in BUILDERS + BLIND_BUILDERS:
        case, plan, reqs = build()
        row = {
            "case": case.name,
            "input": str(case.path.relative_to(ROOT)),
            "input_sha256": hashlib.sha256(case.path.read_bytes()).hexdigest(),
            "stages": {},
            "status": "FAIL",
        }
        summary["cases"].append(row)
        typed_cases[case.name] = (case, plan, reqs)
        stage = "requirements"
        try:
            assert not verify_requirements(reqs, case.sources), (
                "requirements: evidence mismatch"
            )
            stage = "semantic"
            assert not verify_plan(plan, reqs), "semantic: " + str(
                verify_plan(plan, reqs)
            )
            stage = "topology"
            topology_assertions(case, plan)
            stage = "tokens"
            tokens = analyze_tokens(plan)
            assert (
                tokens["complete"]
                and not tokens["deadlocks"]
                and tokens["can_complete"]
            ), "tokens: " + str(tokens)
            stage = "graph"
            graph = compile_plan(plan)
            trace = coverage_report(plan, reqs, graph, case.sources)
            stage = "coverage"
            assert trace["complete"], "coverage: " + str(
                [
                    r
                    for r in trace["records"]
                    if r["status"] not in {"COVERED", "NOT_APPLICABLE"}
                ]
            )
            stage = "xml_xsd"
            xml = export_semantic_xml(graph)
            valid = validate_bpmn_acceptance(xml)
            assert valid["valid"], "XML/XSD: " + str(valid["issues"])
            (out / (case.name + ".bpmn")).write_text(xml)
            (out / (case.name + ".json")).write_text(
                json.dumps(
                    {
                        "plan": plan.model_dump(mode="json"),
                        "requirements": reqs.model_dump(mode="json"),
                        "coverage_report": trace,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n"
            )
            row["stages"].update(
                plan="PASS",
                coverage="PASS",
                topology="PASS",
                tokens="PASS",
                semantic="PASS",
                xsd_before_layout="PASS",
            )
            row.update(
                status="PASS",
                action_requirements=sum(r.kind == "action" for r in reqs.items),
                token_states=tokens["states"],
            )
        except (AssertionError, ValueError) as error:
            assertion = traceback.extract_tb(error.__traceback__)[-1].line
            row.update(
                error=str(error) or assertion,
                failed_stage=stage,
                expected=assertion,
                actual={
                    "assertion_passed": False,
                    "diagnostic": str(error),
                    "plan": plan.model_dump(mode="json"),
                },
            )
            print(
                f"FAIL {case.name} stage={stage} expected={assertion} actual={error or 'assertion was false'}"
            )
    if all(row["status"] == "PASS" for row in summary["cases"]):
        current_case = "corpus"
        stage = "layout"
        try:
            subprocess.run(
                ["node", "layout/scripts/layout-corpus.mjs", str(out)],
                cwd=ROOT,
                check=True,
                timeout=120,
            )
            files = [out / (row["case"] + ".bpmn") for row in summary["cases"]]
            for file in files:
                current_case = file.stem
                stage = "xsd_after_layout"
                report = validate_bpmn_acceptance(file.read_text())
                assert report["valid"] and report["has_di"], (
                    str(file.name) + ": layout/XSD " + str(report["issues"])
                )
                case, plan, reqs = typed_cases[file.stem]
                connector = BpmnConnector(
                    SimpleNamespace(model_id="deterministic-curated")
                )
                connector.layout = lambda _xml, path=file: path.read_text()
                stage = "connector_finish"
                finished = connector._finish(
                    plan, reqs, [], time.monotonic(), sources=case.sources
                )
                assert finished["semantic_status"] == "ACCEPTED", (
                    file.name
                    + ": final semantic gate "
                    + str(finished["semantic_issues"])
                )
                data = json.loads(file.with_suffix(".json").read_text())
                data.update(
                    semantic_status=finished["semantic_status"],
                    validation=finished["validation"],
                    coverage_report=finished["coverage_report"],
                )
                file.with_suffix(".json").write_text(
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n"
                )
            current_case = "corpus"
            stage = "bpmn_js"
            subprocess.run(
                ["node", "frontend/test/import-smoke.mjs", *map(str, files)],
                cwd=ROOT,
                check=True,
                timeout=120,
                env={**os.environ, "BPMN_EDITED_DIR": str(out / "edited")},
            )
            if args.browser:
                stage = "chromium"
                subprocess.run(
                    ["node", "layout/scripts/verify-semantic-corpus.mjs", str(out)],
                    cwd=ROOT,
                    check=True,
                    timeout=180,
                )
            for row in summary["cases"]:
                current_case = row["case"]
                stage = "edited_xsd"
                for directory in [
                    "edited",
                    *(["browser-edited"] if args.browser else []),
                ]:
                    report = validate_bpmn_acceptance(
                        (out / directory / (row["case"] + ".bpmn")).read_text()
                    )
                    assert report["valid"] and report["has_di"], (
                        row["case"] + ": edited XML/XSD " + str(report["issues"])
                    )
                row["stages"].update(
                    layout="PASS",
                    connector_finish="PASS",
                    xsd_after_layout="PASS",
                    bpmn_js="PASS",
                    edited_xsd="PASS",
                )
                if args.browser:
                    row["stages"]["chromium"] = "PASS"
        except (AssertionError, subprocess.SubprocessError) as error:
            summary["acceptance_error"] = str(error)
            summary["acceptance_failure"] = {
                "case": current_case,
                "stage": stage,
                "expected": "All acceptance assertions pass; subprocess exits 0",
                "actual": str(error)
                or traceback.extract_tb(error.__traceback__)[-1].line,
            }
            print(
                "FAIL " + json.dumps(summary["acceptance_failure"], ensure_ascii=False)
            )
            for row in summary["cases"]:
                row["status"] = "FAIL"
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    )
    for row in summary["cases"]:
        print(f"{row['status']} {row['case']}: " + ", ".join(row["stages"]))
    return 0 if all(row["status"] == "PASS" for row in summary["cases"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
