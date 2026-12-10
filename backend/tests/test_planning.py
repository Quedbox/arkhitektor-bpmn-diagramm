import pytest
from app.bpmn.planning import (
    PlanFlow,
    PlanNode,
    ProcessPlan,
    compile_plan,
    evidence_findings,
)


def approval_plan() -> ProcessPlan:
    return ProcessPlan(
        title="Согласование заявки",
        start_event="Получение заявки",
        start_evidence="Сотрудник подаёт заявку.",
        lanes=["Сотрудник", "Бухгалтер"],
        nodes=[
            PlanNode(
                id="check",
                name="Проверить заявку",
                kind="userTask",
                actor="Сотрудник",
                evidence=["проверяет заявку"],
            ),
            PlanNode(
                id="choice",
                name="Бюджета достаточно?",
                kind="exclusiveGateway",
                actor="Бухгалтер",
                evidence=["Если бюджет достаточен", "Если средств недостаточно"],
            ),
            PlanNode(
                id="approve",
                name="Согласовать бюджет",
                kind="userTask",
                actor="Бухгалтер",
                evidence=["бухгалтер согласует бюджет"],
            ),
            PlanNode(
                id="adjust",
                name="Скорректировать расходы",
                kind="userTask",
                actor="Сотрудник",
                evidence=["сотрудник корректирует расходы"],
            ),
            PlanNode(
                id="done",
                name="Согласовано",
                kind="endEvent",
                evidence=["заявка согласована"],
            ),
        ],
        flows=[
            PlanFlow(
                source="start", target="check", evidence="Сотрудник подаёт заявку."
            ),
            PlanFlow(
                source="check", target="choice", evidence="Сотрудник проверяет заявку."
            ),
            PlanFlow(
                source="choice",
                target="approve",
                condition="Бюджет достаточен",
                evidence="Если бюджет достаточен, бухгалтер согласует бюджет.",
            ),
            PlanFlow(
                source="choice",
                target="adjust",
                condition="Средств недостаточно",
                evidence="Если средств недостаточно, сотрудник корректирует расходы.",
            ),
            PlanFlow(
                source="approve",
                target="done",
                evidence="бухгалтер согласует бюджет, заявка согласована",
            ),
            PlanFlow(
                source="adjust",
                target="check",
                evidence="сотрудник корректирует расходы, затем проверяет заявку",
            ),
        ],
    )


def test_process_plan_compiles_to_typed_graph_with_xor_and_cycle():
    plan = approval_plan()
    graph = compile_plan(plan)
    decision = next(
        node for node in graph.nodes.values() if node.name == "Бюджета достаточно?"
    )
    branches = [flow for flow in graph.flows.values() if flow.source_id == decision.id]
    assert len(branches) == 2
    assert all(flow.condition for flow in branches)
    assert graph.nodes["EndEvent_1"].name == "Согласовано"
    check = next(
        node for node in graph.nodes.values() if node.name == "Проверить заявку"
    )
    adjust = next(
        node for node in graph.nodes.values() if node.name == "Скорректировать расходы"
    )
    assert any(
        flow.source_id == adjust.id and flow.target_id == check.id
        for flow in graph.flows.values()
    )
    assert graph.nodes[check.id].lane_id == graph.lanes[0].id


def test_process_plan_rejects_missing_xor_conditions():
    plan = approval_plan()
    data = plan.model_dump()
    branch = next(flow for flow in data["flows"] if flow["source"] == "choice")
    branch["condition"] = None
    with pytest.raises(ValueError, match="XOR.*должен иметь минимум два выхода"):
        ProcessPlan.model_validate(data)


def test_passthrough_gateway_folds_without_changing_decision_condition():
    data = approval_plan().model_dump(mode="json")
    branch = next(flow for flow in data["flows"] if flow["source"] == "choice")
    original_target, original_condition = branch["target"], branch["condition"]
    branch["target"] = "pass_through"
    branch["evidence"] = [branch["evidence"], "Additional citation"]
    data["nodes"].append(
        {
            "id": "pass_through",
            "name": "Redundant gateway",
            "kind": "exclusiveGateway",
            "evidence": ["decision"],
        }
    )
    data["flows"].append(
        {"source": "pass_through", "target": original_target, "evidence": ["decision"]}
    )
    normalized = ProcessPlan.model_validate(data)
    assert all(node.id != "pass_through" for node in normalized.nodes)
    assert any(
        flow.source == "choice"
        and flow.target == original_target
        and flow.condition == original_condition
        for flow in normalized.flows
    )
    assert len(normalized.flows) == len(data["flows"]) - 1


def test_conditioned_task_routes_gain_only_a_structural_xor():
    data = {
        "title": "Decision",
        "start_event": "Start",
        "start_evidence": "Request received",
        "lanes": [],
        "nodes": [
            {
                "id": "check",
                "name": "Check request",
                "kind": "task",
                "evidence": ["Check request"],
            },
            {
                "id": "yes",
                "name": "Approved",
                "kind": "endEvent",
                "evidence": ["Approved"],
            },
            {
                "id": "no",
                "name": "Rejected",
                "kind": "endEvent",
                "evidence": ["Rejected"],
            },
        ],
        "flows": [
            {"source": "start", "target": "check", "evidence": "Request received"},
            {
                "source": "check",
                "target": "yes",
                "condition": "Valid",
                "evidence": "Approved",
            },
            {
                "source": "check",
                "target": "no",
                "condition": "Invalid",
                "evidence": "Rejected",
            },
        ],
    }
    plan = ProcessPlan.model_validate(data)
    gateways = [node for node in plan.nodes if node.kind == "exclusiveGateway"]
    assert len(gateways) == 1
    gateway = gateways[0]
    assert {
        (flow.target, flow.condition)
        for flow in plan.flows
        if flow.source == gateway.id
    } == {("yes", "Valid"), ("no", "Invalid")}
    assert any(
        flow.source == "check" and flow.target == gateway.id and flow.condition is None
        for flow in plan.flows
    )
    data["flows"][2]["condition"] = None
    with pytest.raises(ValueError, match="condition.*exclusiveGateway"):
        ProcessPlan.model_validate(data)


def test_process_plan_allows_task_without_invented_lane_assignment():
    data = approval_plan().model_dump(mode="json")
    next(node for node in data["nodes"] if node["id"] == "adjust")["actor"] = None
    normalized = ProcessPlan.model_validate(data)
    graph = compile_plan(normalized)
    unassigned = next(
        node for node in graph.nodes.values() if node.name == "Скорректировать расходы"
    )
    assert unassigned.lane_id is None


def test_process_plan_rejects_nodes_without_a_path_to_an_end():
    plan = approval_plan()
    data = plan.model_dump()
    data["nodes"].append(
        {
            "id": "stranded",
            "name": "Бесконечная задача",
            "kind": "userTask",
            "actor": "Сотрудник",
            "evidence": ["сотрудник подаёт заявку"],
        }
    )
    data["flows"].append(
        {
            "source": "check",
            "target": "stranded",
            "condition": None,
            "evidence": "Сотрудник проверяет заявку.",
        }
    )
    with pytest.raises(ValueError, match="без пути к конечному событию"):
        ProcessPlan.model_validate(data)


def test_process_plan_normalizes_invalid_model_ids_and_remaps_flows():
    data = approval_plan().model_dump(mode="json")
    next(node for node in data["nodes"] if node["id"] == "adjust")["id"] = (
        "коррекция расходов"
    )
    next(flow for flow in data["flows"] if flow["source"] == "adjust")["source"] = (
        "коррекция расходов"
    )
    next(flow for flow in data["flows"] if flow["target"] == "adjust")["target"] = (
        "коррекция расходов"
    )
    normalized = ProcessPlan.model_validate(data)
    corrected_id = next(
        node.id for node in normalized.nodes if node.name == "Скорректировать расходы"
    )
    assert corrected_id == "korrektsiya_rashodov"
    assert any(
        flow.source == corrected_id and flow.target == "check"
        for flow in normalized.flows
    )
    assert any(
        flow.source == "choice" and flow.target == corrected_id
        for flow in normalized.flows
    )


def test_process_plan_allows_xor_merge_with_single_unconditional_exit():
    plan = ProcessPlan(
        title="Решение и продолжение",
        start_event="Получение заявки",
        start_evidence="Клиент отправляет заявку",
        nodes=[
            PlanNode(
                id="decision",
                name="Заявка допустима?",
                kind="exclusiveGateway",
                evidence=["если допустима", "если отклонена"],
            ),
            PlanNode(
                id="approve", name="Одобрить", kind="task", evidence=["одобрить заявку"]
            ),
            PlanNode(
                id="reject",
                name="Отклонить",
                kind="task",
                evidence=["отклонить заявку"],
            ),
            PlanNode(
                id="merge",
                name="Объединить варианты",
                kind="exclusiveGateway",
                evidence=["после решения"],
            ),
            PlanNode(
                id="done",
                name="Завершить",
                kind="endEvent",
                evidence=["процесс завершается"],
            ),
        ],
        flows=[
            PlanFlow(
                source="start", target="decision", evidence="Клиент отправляет заявку"
            ),
            PlanFlow(
                source="decision",
                target="approve",
                condition="Допустима",
                evidence="если допустима",
            ),
            PlanFlow(
                source="decision",
                target="reject",
                condition="Отклонена",
                evidence="если отклонена",
            ),
            PlanFlow(source="approve", target="merge", evidence="одобрить заявку"),
            PlanFlow(source="reject", target="merge", evidence="отклонить заявку"),
            PlanFlow(source="merge", target="done", evidence="процесс завершается"),
        ],
    )
    normalized = ProcessPlan.model_validate(plan.model_dump(mode="json"))
    assert any(
        flow.source == "merge" and flow.target == "done" for flow in normalized.flows
    )


def test_source_evidence_catches_unsupported_generated_actions():
    plan = approval_plan()
    data = plan.model_dump()
    next(node for node in data["nodes"] if node["id"] == "adjust")["evidence"] = [
        "Бухгалтер перечисляет премию"
    ]
    altered = ProcessPlan.model_validate(data)
    findings = evidence_findings(
        "Сотрудник подаёт заявку. Сотрудник проверяет заявку. Если бюджет достаточен, бухгалтер согласует бюджет. Если средств недостаточно, сотрудник корректирует расходы. Заявка согласована.",
        altered,
    )
    assert any(
        finding.kind == "missing_evidence"
        and "Скорректировать расходы" in finding.explanation
        for finding in findings
    )


def test_source_evidence_does_not_require_direct_quotes_for_gateway_or_end_event():
    plan = approval_plan()
    data = plan.model_dump(mode="json")
    next(node for node in data["nodes"] if node["id"] == "choice")["evidence"] = [
        "ветвление по правилу бюджета"
    ]
    next(node for node in data["nodes"] if node["id"] == "done")["evidence"] = [
        "согласованная заявка завершена"
    ]
    updated = ProcessPlan.model_validate(data)
    findings = evidence_findings(
        "Сотрудник подаёт заявку. Сотрудник проверяет заявку. Если бюджет достаточен, "
        "бухгалтер согласует бюджет. Если средств недостаточно, сотрудник корректирует расходы.",
        updated,
    )
    assert not findings


def test_source_evidence_accepts_supported_phrase_with_inserted_scope_word():
    from app.bpmn.planning import _evidence_supported

    assert _evidence_supported(
        "Склад принимает товар", "Склад только принимает товар и проверяет состояние."
    )
    assert not _evidence_supported(
        "Бухгалтер перечисляет премию", "Склад только принимает товар."
    )


@pytest.mark.parametrize("kind", ["exclusiveGateway", "parallelGateway"])
def test_orphan_gateway_is_rejected_without_inventing_start_route(kind):
    data = approval_plan().model_dump()
    data["nodes"].append(
        {"id": "orphan", "name": "Orphan", "kind": kind, "evidence": ["unlinked"]}
    )
    data["flows"].append({"source": "orphan", "target": "done", "evidence": "unlinked"})
    with pytest.raises(ValueError):
        ProcessPlan.model_validate(data)


def test_absent_start_is_rejected_not_inferred_from_evidence():
    data = approval_plan().model_dump()
    data["flows"] = [f for f in data["flows"] if f["source"] != "start"]
    with pytest.raises(ValueError):
        ProcessPlan.model_validate(data)


@pytest.mark.parametrize("condition", [None, "Another condition"])
def test_duplicate_flows_are_rejected_without_semantic_rewrite(condition):
    data = approval_plan().model_dump()
    edge = next(f for f in data["flows"] if f["source"] == "choice")
    data["flows"].append({**edge, "condition": condition or edge["condition"]})
    with pytest.raises(ValueError):
        ProcessPlan.model_validate(data)
