"""Independent source-to-route regressions for actor, XOR and review bypasses."""

import pytest
from app.bpmn.control_flow import exclusive_branch_groups
from app.bpmn.coverage import source_actions
from app.bpmn.outline import ProcessOutline, compile_outline
from app.bpmn.planning import ProcessPlan
from app.contracts import Requirement, Requirements, verify_plan


def stage(key, name, actor, sids, sources, participants):
    aids = [
        r["action_id"]
        for r in source_actions(sources, participants)
        if r["applicable"] and r["source_id"] in sids
    ]
    return dict(
        key=key, name=name, actor=actor, source_ids=sids, source_action_ids=aids
    )


def test_cross_actor_aggregate_is_split_into_review_and_rework_owner():
    sources = {
        "s1": "Analyst reviews the request.",
        "s2": "If details are missing, Analyst returns the request.",
        "s3": "Requestor corrects the request and resends it.",
        "s4": "The process ends.",
    }
    participants = ["Analyst", "Requestor"]
    outline = ProcessOutline(
        process=True,
        title="Review",
        participants=participants,
        trigger="Request submitted",
        trigger_source_ids=["s1"],
        stages=[
            stage(
                "review",
                "Review and correct request",
                "Analyst",
                ["s1", "s2", "s3"],
                sources,
                participants,
            )
        ],
        blocks=[
            dict(kind="action", stage="review"),
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="details missing",
                exit_when="details complete",
                source_ids=["s2", "s3"],
                blocks=[],
            ),
            dict(kind="outcome", name="Done", source_ids=["s4"]),
        ],
    )
    compiled = compile_outline(outline, sources)
    for node in compiled.plan.nodes:
        actors = {
            r.actor
            for r in compiled.requirements.items
            if r.id in node.requirement_ids and r.kind == "action" and r.actor
        }
        assert len(actors) <= 1 and (not actors or node.actor in actors)
    requestor = next(n for n in compiled.plan.nodes if n.actor == "Requestor")
    review = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "review")
    assert any(
        f.source == requestor.id and f.target == review.id for f in compiled.plan.flows
    )
    assert not [
        f
        for f in verify_plan(compiled.plan, compiled.requirements)
        if f.kind == "wrong_actor"
    ]


def test_conditioned_manager_actions_leave_common_review_and_enter_exact_alternatives():
    sources = {
        "s1": "Manager reviews the request and makes a decision.",
        "s2": "If accepted, Manager approves the request.",
        "s3": "If rejected, Manager records the reason and rejects the request.",
        "s4": "The process ends.",
    }
    participants = ["Manager"]
    outline = ProcessOutline(
        process=True,
        title="Decision",
        participants=participants,
        trigger="Request submitted",
        trigger_source_ids=["s1"],
        stages=[
            stage(
                "all",
                "Review approve or reject",
                "Manager",
                ["s1", "s2", "s3"],
                sources,
                participants,
            )
        ],
        blocks=[
            dict(kind="action", stage="all"),
            dict(
                kind="decision",
                name="Accepted?",
                source_ids=["s1", "s2", "s3"],
                branches=[
                    dict(
                        condition="Accepted",
                        source_ids=["s2"],
                        blocks=[
                            dict(kind="outcome", name="Approved", source_ids=["s4"])
                        ],
                    ),
                    dict(
                        condition="Rejected",
                        source_ids=["s3"],
                        blocks=[
                            dict(kind="outcome", name="Rejected", source_ids=["s4"])
                        ],
                    ),
                ],
            ),
        ],
    )
    compiled = compile_outline(outline, sources)
    groups = exclusive_branch_groups(compiled.plan)
    common = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "all")
    assert not any(
        common.id in branch for _, branches in groups for _, branch in branches
    )
    for sid in ["s2", "s3"]:
        rids = {
            r.id
            for r in compiled.requirements.items
            if r.kind == "action" and r.source_id == sid
        }
        owners = [n.id for n in compiled.plan.nodes if set(n.requirement_ids) & rids]
        assert owners and any(
            all(n in branch for n in owners)
            for _, branches in groups
            for _, branch in branches
        )
    assert not [
        f
        for f in verify_plan(compiled.plan, compiled.requirements)
        if f.kind == "wrong_branch"
    ]


def test_source_anchored_predecision_action_is_hoisted_from_positive_branch():
    sources = {
        "s1": "Manager reviews the request and decides.",
        "s2": "If accepted, Manager approves the request.",
        "s3": "If rejected, Manager rejects the request.",
        "s4": "The process ends.",
    }
    participants = ["Manager"]
    stages = [
        stage(k, n, "Manager", [sid], sources, participants)
        for k, n, sid in [
            ("review", "Review and decide", "s1"),
            ("approve", "Approve request", "s2"),
            ("reject", "Reject request", "s3"),
        ]
    ]
    o = ProcessOutline(
        process=True,
        title="Decision",
        participants=participants,
        trigger="Request submitted",
        trigger_source_ids=["s1"],
        stages=stages,
        blocks=[
            dict(
                kind="decision",
                name="Accepted?",
                source_ids=["s1", "s2", "s3"],
                branches=[
                    dict(
                        condition="Accepted",
                        source_ids=["s2"],
                        blocks=[
                            dict(kind="action", stage="review"),
                            dict(kind="action", stage="approve"),
                            dict(kind="outcome", name="Approved", source_ids=["s4"]),
                        ],
                    ),
                    dict(
                        condition="Rejected",
                        source_ids=["s3"],
                        blocks=[
                            dict(kind="action", stage="reject"),
                            dict(kind="outcome", name="Rejected", source_ids=["s4"]),
                        ],
                    ),
                ],
            )
        ],
    )
    compiled = compile_outline(o, sources)
    review = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "review")
    gateway = next(n for n in compiled.plan.nodes if n.kind == "exclusiveGateway")
    assert any(
        f.source == "start" and f.target == review.id for f in compiled.plan.flows
    )
    assert any(
        f.source == review.id and f.target == gateway.id for f in compiled.plan.flows
    )


def test_verifier_detects_second_exit_that_bypasses_repeated_review():
    nodes = [
        dict(
            id=k,
            name=k,
            kind=kind,
            actor="Agent" if kind == "task" else None,
            evidence=["Agent handles request."],
            requirement_ids=refs,
        )
        for k, kind, refs in [
            ("review", "task", ["r1"]),
            ("decision", "exclusiveGateway", []),
            ("return", "task", ["r2"]),
            ("extra", "exclusiveGateway", []),
            ("correct", "task", ["r3"]),
            ("approve", "task", ["r4"]),
            ("end", "endEvent", ["r5"]),
        ]
    ]
    edges = [
        ("start", "review", None),
        ("review", "decision", None),
        ("decision", "return", "Errors"),
        ("decision", "approve", "No errors"),
        ("return", "extra", None),
        ("extra", "correct", "Errors remain"),
        ("extra", "approve", "Errors cleared"),
        ("correct", "review", None),
        ("approve", "end", None),
    ]
    plan = ProcessPlan(
        title="Review",
        start_event="Start",
        start_evidence="Agent handles request.",
        lanes=["Agent"],
        nodes=nodes,
        flows=[
            dict(source=a, target=b, condition=c, evidence="Agent handles request.")
            for a, b, c in edges
        ],
    )
    reqs = Requirements(
        process=True,
        participants=["Agent"],
        items=[
            Requirement(
                id="r" + str(i),
                kind="outcome" if i == 5 else "action",
                text=name,
                actor=None if i == 5 else "Agent",
                quote="Agent handles request.",
            )
            for i, name in enumerate(
                ["review", "return", "correct", "approve", "Done"], 1
            )
        ]
        + [
            Requirement(
                id="r6",
                kind="loop",
                text="Repeat review after correction",
                refs=["r1", "r3"],
                quote="Review repeats until no errors remain.",
            )
        ],
    )
    findings = verify_plan(plan, reqs)
    assert any(
        f.kind == "wrong_loop"
        and f.confirmation == "confirmed"
        and "without repeating" in f.explanation
        for f in findings
    )


def test_indirect_business_question_is_not_performed_action():
    rows = source_actions(
        {
            "s1": "Служба информационной безопасности проверяет, затрагивает ли изменение требования безопасности."
        },
        ["Служба информационной безопасности"],
    )
    assert [r["normalized_action"] for r in rows if r["applicable"]] == ["проверить"]


def test_participant_spelling_comes_from_declared_source():
    sources = {
        "s1": "В процессе участвуют менеджер по закупкам и бухгалтер.",
        "s2": "Менеджер по закупкам получает документы.",
        "s3": "Процесс завершается.",
    }
    o = ProcessOutline(
        process=True,
        title="Process",
        participants=["Менеджер закупкам", "бухгалтер"],
        trigger="Документы поступили",
        trigger_source_ids=["s2"],
        stages=[
            dict(
                key="receive",
                name="Получить документы",
                actor="Менеджер закупкам",
                source_ids=["s2"],
            )
        ],
        blocks=[
            dict(kind="action", stage="receive"),
            dict(kind="outcome", name="Готово", source_ids=["s3"]),
        ],
    )
    compiled = compile_outline(o, sources)
    assert (
        compiled.plan.lanes[0] == "менеджер по закупкам"
        and compiled.plan.nodes[0].actor == "менеджер по закупкам"
    )


def test_privacy_placeholder_is_not_an_extra_nominal_action():
    rows = source_actions(
        {"s1": "PII_9865bcdf_PERSON_1 создаёт карточку и подтверждает создание."}
    )
    assert len([r for r in rows if r["applicable"]]) == 2
    assert not any(r.get("uncertain") for r in rows)


def test_parallel_work_start_is_control_even_when_role_contains_work():
    rows = source_actions(
        {"s1": "После подготовки требований одновременно начинаются три работы."},
        ["менеджер по работе с клиентами"],
    )
    assert not any(r["applicable"] for r in rows)


def test_explicit_repeat_without_loop_is_rejected():
    from app.bpmn.outline import OutlineCompileError

    sources = {
        "s1": "Reviewer checks the form.",
        "s2": "Проверка повторяется до устранения замечаний.",
        "s3": "The process ends.",
    }
    o = ProcessOutline(
        process=True,
        title="Check",
        participants=["Reviewer"],
        trigger="Form received",
        trigger_source_ids=["s1"],
        stages=[
            stage("check", "Check form", "Reviewer", ["s1"], sources, ["Reviewer"])
        ],
        blocks=[
            dict(kind="action", stage="check"),
            dict(kind="outcome", name="Done", source_ids=["s3"]),
        ],
    )
    with pytest.raises(OutlineCompileError, match="SOURCE_LOOP_NOT_REPRESENTED"):
        compile_outline(o, sources)


def test_repeated_decision_and_identical_rework_become_one_review_loop():
    sources = {
        "s1": "Reviewer checks the form.",
        "s2": "If errors exist, Author corrects the form.",
        "s3": "The review repeats until errors disappear.",
        "s4": "The process ends.",
    }
    participants = ["Reviewer", "Author"]
    fix = dict(kind="action", stage="fix")
    o = ProcessOutline(
        process=True,
        title="Check",
        participants=participants,
        trigger="Form received",
        trigger_source_ids=["s1"],
        stages=[
            stage("check", "Check form", "Reviewer", ["s1"], sources, participants),
            stage("fix", "Correct form", "Author", ["s2"], sources, participants),
        ],
        blocks=[
            dict(kind="action", stage="check"),
            dict(
                kind="decision",
                name="Errors?",
                source_ids=["s2"],
                branches=[
                    dict(
                        condition="Errors exist",
                        source_ids=["s2"],
                        blocks=[
                            fix,
                            dict(
                                kind="repeat",
                                target_stage="check",
                                repeat_when="Errors remain",
                                exit_when="No errors",
                                source_ids=["s3"],
                                blocks=[fix],
                            ),
                        ],
                    ),
                    dict(condition="No errors", blocks=[]),
                ],
            ),
            dict(kind="outcome", name="Done", source_ids=["s4"]),
        ],
    )
    compiled = compile_outline(o, sources)
    assert len([n for n in compiled.plan.nodes if n.semantic_stage_id == "fix"]) == 1
    assert any(
        f.source
        == next(n.id for n in compiled.plan.nodes if n.semantic_stage_id == "fix")
        and f.target
        == next(n.id for n in compiled.plan.nodes if n.semantic_stage_id == "check")
        for f in compiled.plan.flows
    )
    assert not [
        f
        for f in verify_plan(compiled.plan, compiled.requirements)
        if f.kind == "wrong_loop"
    ]
