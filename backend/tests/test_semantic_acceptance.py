"""One deterministic suite for typed semantics, topology and official XML gates."""

import pytest
from app.bpmn.coverage import coverage_report
from app.bpmn.motifs import analyze_tokens
from app.bpmn.planning import ProcessPlan, compile_plan
from app.bpmn.validation import validate_bpmn
from app.bpmn.xml_export import export_semantic_xml
from app.bpmn.xsd import validate_xsd
from app.connector import BpmnConnector, ConnectorError
from app.contracts import verify_plan, verify_requirements
from app.provider import FixtureProvider
from blind_cases import BUILDERS as BLIND_BUILDERS
from semantic_cases import BUILDERS, design, nested


def reaches(plan, a, b, blocked=()):
    seen, pending = set(blocked), [a]
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        if node == b:
            return True
        seen.add(node)
        pending.extend(f.target for f in plan.flows if f.source == node)
    return False


def topology_assertions(case, plan):
    splits = {
        n.id
        for n in plan.nodes
        if n.kind == "parallelGateway" and sum(f.source == n.id for f in plan.flows) > 1
    }
    joins = {
        n.id
        for n in plan.nodes
        if n.kind == "parallelGateway" and sum(f.target == n.id for f in plan.flows) > 1
    }
    xors = {
        n.id
        for n in plan.nodes
        if n.kind == "exclusiveGateway"
        and sum(f.source == n.id for f in plan.flows) > 1
    }
    ends = {n.id for n in plan.nodes if n.kind == "endEvent"}
    expected = {
        "15": (3, 0, 0, 0, 1),
        "16": (2, 0, 0, 1, 2),
        "17": (4, 1, 1, 0, 1),
        "18": (2, 0, 0, 1, 1),
        "19": (3, 1, 1, 1, 1),
        "20": (3, 0, 0, 2, 3),
        "21": (4, 3, 3, 2, 1),
        "06": (4, 1, 1, 1, 2),
        "22": (3, 0, 0, 0, 1),
        "23": (2, 0, 0, 1, 2),
        "24": (2, 0, 0, 1, 1),
        "25": (4, 1, 1, 0, 1),
        "26": (4, 1, 1, 4, 3),
    }[case.name]
    actual = (len(plan.lanes), len(splits), len(joins), len(xors), len(ends))
    assert actual == expected, (
        f"stage=topology lanes/AND splits/AND joins/XOR decisions/Ends expected={expected} actual={actual}"
    )
    if case.name == "15":
        assert reaches(plan, "approve", "receive") and any(
            f.source == "receive" and f.target == "end" for f in plan.flows
        )
        assert not set(case.aliases) & set(plan.lanes)
    if case.name == "16":
        assert reaches(plan, "reject", "archive") and reaches(
            plan, "archive", "rejected_end"
        )
        assert reaches(plan, "approve", "register") and reaches(
            plan, "register", "approved_end"
        )
        assert not reaches(plan, "reject", "approve")
    if case.name == "17":
        assert sum(f.source == "split" for f in plan.flows) == 3
        assert sum(f.target == "join" for f in plan.flows) == 3
        for a in ["technical", "permission", "reserve"]:
            assert reaches(plan, a, "package")
            for b in ["technical", "permission", "reserve"]:
                if a != b:
                    assert not reaches(plan, a, b), (
                        "stage=parallel no imposed branch order"
                    )
        assert reaches(plan, "package", "register") and reaches(
            plan, "register", "notify"
        )
    if case.name == "18":
        assert sum(n.id == "review" for n in plan.nodes) == 1
        assert any(f.source == "resend" and f.target == "review" for f in plan.flows)
        assert reaches(plan, "choice", "end")
    if case.name == "19":
        assert sum(f.target == "join" for f in plan.flows) == 2
        assert {f.source for f in plan.flows if f.target == "join"} == {
            "conclusion",
            "merge",
        }
        assert {f.target for f in plan.flows if f.source == "choice"} == {
            "reserve_available",
            "order_parts",
        }
        assert reaches(plan, "order_parts", "receive_parts") and reaches(
            plan, "receive_parts", "reserve_received"
        )
        assert reaches(plan, "reserve_available", "merge") and reaches(
            plan, "reserve_received", "merge"
        )
        assert reaches(plan, "join", "confirmation") and reaches(
            plan, "confirmation", "register"
        )
        assert not reaches(plan, "diagnose", "check") and not reaches(
            plan, "check", "diagnose"
        )
    if case.name == "20":
        assert not reaches(plan, "start", "second_choice", {"prepare"})
        assert not reaches(plan, "technical_reject", "second_choice")
        for branch, end in [
            ("technical_reject", "technical_end"),
            ("manager_reject", "manager_end"),
            ("approve", "approved_end"),
        ]:
            assert reaches(plan, branch, end)
    if case.name == "21":
        assert any(
            f.source == "resend_brief" and f.target == "brief_review"
            for f in plan.flows
        )
        assert any(
            f.source == "resend" and f.target == "client_review" for f in plan.flows
        )
        assert (
            reaches(plan, "approve", "final_split")
            and reaches(plan, "final_join", "delivery")
            and reaches(plan, "delivery", "receipt")
        )
    if case.name == "06":
        assert reaches(plan, "conclusion", "transfer") and reaches(
            plan, "permission", "transfer"
        )
        assert not reaches(plan, "diagnose", "safety") and reaches(
            plan, "register", "started_end"
        )
        assert reaches(plan, "notify", "cancelled_end")
    if case.name == "22":
        assert reaches(plan, "receive", "positions") and reaches(
            plan, "positions", "register"
        )
        assert reaches(plan, "approve", "approved") and reaches(
            plan, "approved", "payment"
        )
    if case.name == "23":
        assert {f.target for f in plan.flows if f.source == "choice"} == {
            "approve",
            "reason",
        }
        assert reaches(plan, "reason", "reject") and reaches(
            plan, "reject", "rejected_end"
        )
    if case.name == "24":
        assert any(f.source == "resend" and f.target == "review" for f in plan.flows)
        assert not any(n.id.startswith("repeat") for n in plan.nodes)
    if case.name == "25":
        assert sum(f.source == "split" for f in plan.flows) == 3
        assert not reaches(plan, "start", "ready", {"join"})
        assert reaches(plan, "ready", "instructions")
    if case.name == "26":
        assert (
            next(n for n in plan.nodes if n.id == "budget_end").end_mode == "terminate"
        )
        assert not reaches(plan, "budget_end", "join")
        assert not reaches(plan, "start", "final", {"join"})
        assert any(f.source == "update" and f.target == "complete" for f in plan.flows)
        assert any(
            f.source == "resend_legal" and f.target == "legal" for f in plan.flows
        )


@pytest.mark.parametrize("builder", BUILDERS + BLIND_BUILDERS, ids=lambda b: b.__name__)
def test_curated_acceptance(builder):
    case, plan, reqs = builder()
    assert verify_requirements(reqs, case.sources) == [], "stage=requirements evidence"
    assert verify_plan(plan, reqs) == [], "stage=semantic verifier"
    topology_assertions(case, plan)
    tokens = analyze_tokens(plan)
    assert tokens["complete"] and not tokens["deadlocks"] and tokens["can_complete"], (
        "stage=tokens",
        tokens,
    )
    graph = compile_plan(plan)
    report = coverage_report(plan, reqs, graph, case.sources)
    failures = [
        (
            r["source_id"],
            r["normalized_action"],
            r["requirement_id"],
            r["status"],
            r["reason"],
        )
        for r in report["records"]
        if r["status"] not in {"COVERED", "NOT_APPLICABLE"}
    ]
    assert report["complete"], (
        "stage=coverage expected=all actions covered actual=",
        failures,
    )
    assert all(
        r["bpmn_elements"] for r in report["records"] if r["status"] == "COVERED"
    ), "stage=trace"
    xml = export_semantic_xml(graph)
    assert validate_bpmn(xml)["valid"], "stage=structure"
    xsd = validate_xsd(xml)
    assert xsd["valid"], ("stage=XSD", xsd["issues"])


def test_nested_alternatives_wired_directly_into_and_join_deadlock():
    _, plan, _ = nested()
    raw = plan.model_dump()
    raw["nodes"] = [n for n in raw["nodes"] if n["id"] != "merge"]
    raw["flows"] = [
        dict(f, target="join") if f["target"] == "merge" else f
        for f in raw["flows"]
        if f["source"] != "merge"
    ]
    bad = ProcessPlan.model_validate(raw)
    assert "join" in analyze_tokens(bad)["deadlocks"]
    connector = BpmnConnector(FixtureProvider())
    with pytest.raises(ConnectorError, match="PLAN_TOKEN_DEADLOCK"):
        connector._finish(bad, None, [], 0)


def test_loop_wrong_target_is_detected_without_cloning():
    _, plan, reqs = design()
    raw = plan.model_dump()
    for f in raw["flows"]:
        if f["source"] == "resend":
            f["target"] = "client_choice"
    changed = ProcessPlan.model_validate(raw)
    assert any(f.kind == "wrong_loop" for f in verify_plan(changed, reqs))
