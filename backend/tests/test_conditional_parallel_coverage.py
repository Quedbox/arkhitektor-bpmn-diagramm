"""Mandatory work on an AND sibling cannot be bypassed by a single token path."""

from app.bpmn.planning import ProcessPlan
from app.contracts import Requirement, Requirements, verify_plan


def test_source_conditioned_and_tasks_are_mandatory_despite_sibling_graph_paths():
    finance = "Если заявка одобрена, финансист проверяет бюджет."
    technical = "Если заявка одобрена, техник проверяет требования."
    nodes = [
        dict(
            id="review",
            name="Проверить заявку",
            kind="task",
            actor="Оператор",
            evidence=["Оператор проверяет заявку."],
            requirement_ids=["r1"],
        ),
        dict(
            id="decision",
            name="Заявка одобрена?",
            kind="exclusiveGateway",
            actor=None,
            evidence=["Заявка одобрена?"],
        ),
        dict(
            id="split",
            name="Начало двух проверок",
            kind="parallelGateway",
            actor=None,
            evidence=["Проверки одновременно."],
        ),
        dict(
            id="finance",
            name="Проверить бюджет",
            kind="task",
            actor="Финансист",
            evidence=[finance],
            requirement_ids=["r2"],
            semantic_stage_id="finance",
        ),
        dict(
            id="technical",
            name="Проверить требования",
            kind="task",
            actor="Техник",
            evidence=[technical],
            requirement_ids=["r3"],
            semantic_stage_id="technical",
        ),
        dict(
            id="join",
            name="Проверки завершены",
            kind="parallelGateway",
            actor=None,
            evidence=["Обе проверки завершены."],
        ),
        dict(
            id="approved",
            name="Одобрено",
            kind="endEvent",
            actor=None,
            evidence=["Одобрено."],
            requirement_ids=["r4"],
        ),
        dict(
            id="rejected",
            name="Отклонено",
            kind="endEvent",
            actor=None,
            evidence=["Отклонено."],
            requirement_ids=["r5"],
        ),
    ]

    def flow(
        source, target, condition=None, evidence="Явная последовательность процесса."
    ):
        return dict(
            source=source, target=target, condition=condition, evidence=evidence
        )

    plan = ProcessPlan.model_validate(
        dict(
            title="Две проверки после решения",
            start_event="Заявка получена",
            start_evidence="Заявка получена.",
            lanes=["Оператор", "Финансист", "Техник"],
            nodes=nodes,
            flows=[
                flow("start", "review", evidence="Оператор проверяет заявку."),
                flow("review", "decision"),
                flow("decision", "split", "Заявка одобрена", finance + " " + technical),
                flow("decision", "rejected", "Заявка отклонена", "Отклонено."),
                flow("split", "finance"),
                flow("split", "technical"),
                flow("finance", "join"),
                flow("technical", "join"),
                flow("join", "approved"),
            ],
        )
    )
    requirements = Requirements(
        process=True,
        items=[
            Requirement(
                id="r1",
                kind="action",
                text="Проверить заявку",
                actor="Оператор",
                quote="Оператор проверяет заявку.",
            ),
            Requirement(
                id="r2",
                kind="action",
                text="Проверить бюджет",
                actor="Финансист",
                quote=finance,
            ),
            Requirement(
                id="r3",
                kind="action",
                text="Проверить требования",
                actor="Техник",
                quote=technical,
            ),
            Requirement(id="r4", kind="outcome", text="Одобрено", quote="Одобрено."),
            Requirement(id="r5", kind="outcome", text="Отклонено", quote="Отклонено."),
        ],
    )

    findings = verify_plan(plan, requirements)

    assert not [finding for finding in findings if finding.kind == "wrong_order"], (
        findings
    )
