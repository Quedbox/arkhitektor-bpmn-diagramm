"""Regressions for observed gaps, independent of paid inference."""

import pytest
from app.bpmn.planning import ProcessPlan
from app.contracts import Requirement, Requirements, verify_plan
from test_connector import requirements, small_plan


@pytest.mark.parametrize(
    "text",
    [
        "Инженер подготавливает заключение.",
        "Инженер направляет заключение руководителю.",
        "Руководитель получает заключение.",
        "Руководитель утверждает заключение.",
    ],
)
def test_source_action_omitted_at_extraction_is_reported(text):
    from app.bpmn.coverage import coverage_report

    reqs = Requirements(process=True, items=[])
    report = coverage_report(small_plan(), reqs, sources={"s1": text})
    assert any(
        row["status"] == "NOT_COVERED"
        and row["source_id"] == "s1"
        and row["requirement_id"] is None
        for row in report["records"]
    )


def test_trace_reaches_bpmn_element_and_has_source_span():
    from app.bpmn.coverage import coverage_report
    from app.bpmn.planning import compile_plan

    plan, reqs = small_plan(), requirements()
    report = coverage_report(
        plan,
        reqs,
        compile_plan(plan),
        sources={"s1": reqs.items[0].quote, "s2": reqs.items[1].quote},
    )
    rows = [row for row in report["records"] if row["requirement_id"] == "r1"]
    assert rows and all(row["status"] == "COVERED" for row in rows)
    assert rows[0]["plan_nodes"] == ["receive"]
    assert rows[0]["bpmn_elements"] == ["UserTask_1"]
    assert rows[0]["normalized_action"] and rows[0]["source_span"]


def test_explicit_aggregation_preserves_each_action_without_false_warning():
    raw = small_plan().model_dump()
    raw["nodes"][0].update(
        name="Receive and confirm request",
        requirement_ids=["r1", "r2"],
        action_evidence={
            "r1": "Agent receives request.",
            "r2": "Agent confirms receipt.",
        },
    )
    raw["nodes"] = [raw["nodes"][0], raw["nodes"][-1]]
    raw["flows"] = [raw["flows"][0], dict(raw["flows"][-1], source="receive")]
    plan = ProcessPlan.model_validate(raw)
    assert verify_plan(plan, requirements()) == []


def test_parallel_order_relation_is_diagnosed_without_false_global_bypass():
    # a precedes b only inside its XOR alternative; another alternative reaches tail.
    raw = small_plan().model_dump()
    raw["nodes"] += [
        {
            "id": "decision",
            "kind": "exclusiveGateway",
            "name": "Choice",
            "evidence": ["Done."],
        },
        {
            "id": "other",
            "kind": "task",
            "name": "Other",
            "actor": "Agent",
            "evidence": ["Other."],
            "requirement_ids": ["r5"],
        },
    ]
    edges = [
        ("start", "decision", None),
        ("decision", "receive", "yes"),
        ("decision", "other", "no"),
        ("receive", "confirm", None),
        ("confirm", "end", None),
        ("other", "end", None),
    ]
    raw["flows"] = [
        dict(source=a, target=b, evidence="Done.", condition=c) for a, b, c in edges
    ]
    reqs = Requirements(
        process=True,
        items=[
            *requirements().items,
            Requirement(
                id="r5", kind="action", text="Other", actor="Agent", quote="Other."
            ),
            Requirement(
                id="r6",
                kind="order",
                text="This branch finishes after receipt",
                quote="Agent receives request.",
                refs=["r1", "r3"],
            ),
        ],
    )
    assert verify_plan(ProcessPlan.model_validate(raw), reqs) == []


def test_unclassified_nominal_source_cannot_be_silently_accepted():
    from app.bpmn.coverage import coverage_report

    report = coverage_report(
        small_plan(), requirements(), sources={"s1": "Архивирование заявки оператором."}
    )
    assert not report["complete"]
    assert any(
        r["status"] == "PARTIALLY_COVERED" and r["source_id"] == "s1"
        for r in report["records"]
    )


def test_source_actor_conflict_cannot_be_hidden_by_requirement_actor():
    from app.bpmn.coverage import coverage_report

    reqs = requirements()
    reqs.items[0].quote = "Reviewer receives request."
    report = coverage_report(
        small_plan(), reqs, sources={"s1": "Reviewer receives request."}
    )
    assert not report["complete"]


def test_source_coordinated_send_survives_dependency_tagging_error():
    from app.bpmn.coverage import coverage_report

    source = "Инженер оформляет технический отказ и передаёт его оператору."
    reqs = Requirements(
        process=True,
        items=[
            Requirement(
                id="r1", kind="action", text="оформляет технический отказ", quote=source
            )
        ],
    )
    report = coverage_report(small_plan(), reqs, sources={"s1": source})
    assert any(
        row["requirement_id"] is None
        and row["source_action"] == "передаёт"
        and row["status"] == "NOT_COVERED"
        for row in report["records"]
    )


def test_finish_source_omission_is_a_draft_with_explicit_warning(monkeypatch):
    from app.connector import BpmnConnector
    from app.provider import FixtureProvider
    from bpmn_fixtures import fixture_layout

    raw = small_plan().model_dump()
    raw["nodes"] = [raw["nodes"][0], raw["nodes"][-1]]
    raw["flows"] = [raw["flows"][0], dict(raw["flows"][-1], source="receive")]
    reqs = Requirements(
        process=True, items=[r for r in requirements().items if r.id in {"r1", "r3"}]
    )
    connector = BpmnConnector(FixtureProvider())
    monkeypatch.setattr(connector, "layout", fixture_layout)
    result = connector._finish(
        ProcessPlan.model_validate(raw),
        reqs,
        [],
        0,
        sources={"s1": "Agent receives request.", "s2": "Agent confirms receipt."},
    )
    assert result["semantic_status"] == "DRAFT" and result["review_status"] == "draft"
    assert not result["coverage_report"]["complete"]
    assert any(
        i["kind"] == "missing_requirement"
        and i["source_id"] == "s2"
        and i["quote"] == "Agent confirms receipt."
        for i in result["semantic_issues"]
    )


def test_finish_does_not_accept_incomplete_token_exploration(monkeypatch):
    import app.connector as module
    from app.provider import FixtureProvider
    from bpmn_fixtures import fixture_layout

    connector = module.BpmnConnector(FixtureProvider())
    monkeypatch.setattr(connector, "layout", fixture_layout)
    monkeypatch.setattr(
        module,
        "analyze_tokens",
        lambda *args: {"complete": False, "deadlocks": [], "states": 5000},
    )
    result = connector._finish(small_plan(), requirements(), [], 0)
    assert result["semantic_status"] == "DRAFT"
    assert result["semantic_issues"][-1]["element_ids"] == []


def test_layout_cannot_substitute_a_different_valid_graph(monkeypatch):
    from app.connector import BpmnConnector, ConnectorError
    from app.provider import FixtureProvider
    from bpmn_fixtures import fixture_layout

    connector = BpmnConnector(FixtureProvider())

    def changed(xml):
        # A different, fully valid linear graph still uses all the same IDs.
        return fixture_layout(
            xml.replace("UserTask_1", "swap")
            .replace("UserTask_2", "UserTask_1")
            .replace("swap", "UserTask_2")
        )

    monkeypatch.setattr(connector, "layout", changed)
    with pytest.raises(ConnectorError, match="LAYOUT_GRAPH_CHANGED"):
        connector._finish(small_plan(), requirements(), [], 0)


def test_layout_cannot_change_an_action_label_with_same_ids(monkeypatch):
    from app.connector import BpmnConnector, ConnectorError
    from app.provider import FixtureProvider
    from bpmn_fixtures import fixture_layout

    connector = BpmnConnector(FixtureProvider())
    monkeypatch.setattr(
        connector,
        "layout",
        lambda xml: fixture_layout(xml.replace("Receive request", "Unrelated work")),
    )
    with pytest.raises(ConnectorError, match="LAYOUT_GRAPH_CHANGED"):
        connector._finish(small_plan(), requirements(), [], 0)


def test_distinct_omitted_actions_in_one_sentence_keep_distinct_warnings():
    from app.bpmn.control_flow import deduplicate_findings
    from app.bpmn.coverage import coverage_findings, coverage_report

    source = "Оператор регистрирует отказ, уведомляет заявителя и архивирует заявку."
    reqs = Requirements(
        process=True,
        items=[
            Requirement(id="r1", kind="action", text="регистрирует отказ", quote=source)
        ],
    )
    findings = coverage_findings(
        coverage_report(small_plan(), reqs, sources={"s1": source})
    )
    missing = [
        f for f in deduplicate_findings(findings) if f.kind == "missing_requirement"
    ]
    assert len(missing) == 2
    assert any("уведом" in f.explanation for f in missing) and any(
        "архив" in f.explanation for f in missing
    )


def test_same_anchored_defect_is_deduplicated_across_evidence_contexts():
    from app.bpmn.control_flow import deduplicate_findings
    from app.contracts import Finding

    first = Finding(
        kind="missing_action",
        explanation="Unconfirmed action",
        requirement_ids=["r1"],
        node_ids=["receive"],
        quote="Agent receives request.",
        source_id="description",
    )
    second = first.model_copy(
        update={
            "source_id": "s1",
            "quote": "receives request",
            "explanation": "Unconfirmed binding",
        }
    )
    assert len(deduplicate_findings([first, second])) == 1


def test_choice_requirement_cannot_be_satisfied_by_a_serial_graph():
    reqs = Requirements(
        process=True,
        items=[r for r in requirements().items if r.kind != "order"]
        + [
            Requirement(
                id="r5",
                kind="choice",
                text="Choose receive or confirmation",
                quote="Agent receives request.",
                refs=["r1", "r2"],
            )
        ],
    )
    assert any(
        f.kind == "wrong_branch" and f.requirement_ids == ["r5"]
        for f in verify_plan(small_plan(), reqs)
    )
