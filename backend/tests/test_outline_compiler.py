"""The model supplies semantic blocks; code supplies all physical topology."""

import pytest
from app.bpmn.motifs import analyze_tokens
from app.bpmn.outline import OutlineCompileError, ProcessOutline, compile_outline
from app.bpmn.planning import compile_plan
from app.bpmn.xml_export import export_semantic_xml
from app.bpmn.xsd import validate_xsd


def outline(blocks, stages=None):
    sources = {
        "s1": "Clerk reviews the form.",
        "s2": "Clerk corrects the form.",
        "s3": "Clerk archives the form.",
        "s4": "Auditor checks the record.",
        "s5": "Designer prepares the image.",
        "s6": "The process ends.",
        "s7": "The three independent preparations occur concurrently.",
        "s8": "If errors remain, correction and review repeat until the form is correct.",
    }
    stages = stages or [
        dict(key="review", name="Review form", actor="Clerk", source_ids=["s1"]),
        dict(key="correct", name="Correct form", actor="Clerk", source_ids=["s2"]),
        dict(key="archive", name="Archive form", actor="Clerk", source_ids=["s3"]),
        dict(key="check", name="Check record", actor="Auditor", source_ids=["s4"]),
        dict(key="prepare", name="Prepare image", actor="Designer", source_ids=["s5"]),
    ]
    result = ProcessOutline(
        process=True,
        title="Review process",
        participants=["Clerk", "Auditor", "Designer"],
        trigger="Form available",
        trigger_source_ids=["s1"],
        stages=stages,
        blocks=blocks,
    )
    return result, sources


def action(stage):
    return dict(kind="action", stage=stage)


def end(label="Done"):
    return dict(kind="outcome", name=label, source_ids=["s6"])


def test_sequence_compiles_ids_flows_and_xsd_deterministically():
    value, sources = outline([action("review"), action("archive"), end()])
    compiled = compile_outline(value, sources)
    assert (
        compiled.plan.model_dump() == compile_outline(value, sources).plan.model_dump()
    )
    assert not any("Gateway" in n.kind for n in compiled.plan.nodes)
    assert analyze_tokens(compiled.plan)["can_complete"]
    assert validate_xsd(export_semantic_xml(compile_plan(compiled.plan)))["valid"]
    assert all(n.semantic_stage_id for n in compiled.plan.nodes if n.kind == "task")


def test_xor_terminal_branches_have_no_and_join():
    value, sources = outline(
        [
            action("review"),
            dict(
                kind="decision",
                name="Accepted?",
                source_ids=["s8"],
                branches=[
                    dict(
                        condition="Accepted",
                        blocks=[action("archive"), end("Accepted")],
                    ),
                    dict(
                        condition="Rejected",
                        blocks=[action("correct"), end("Rejected")],
                    ),
                ],
            ),
        ]
    )
    compiled = compile_outline(value, sources)
    assert len([n for n in compiled.plan.nodes if n.kind == "endEvent"]) == 2
    assert len([n for n in compiled.plan.nodes if n.kind == "exclusiveGateway"]) == 1
    assert not analyze_tokens(compiled.plan)["deadlocks"]


def test_three_way_and_and_downstream_tail():
    value, sources = outline(
        [
            dict(
                kind="parallel",
                source_ids=["s7"],
                branches=[
                    dict(blocks=[action("review")]),
                    dict(blocks=[action("check")]),
                    dict(blocks=[action("prepare")]),
                ],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    gateways = [n for n in compiled.plan.nodes if n.kind == "parallelGateway"]
    assert len(gateways) == 2
    assert sorted(
        sum(f.source == n.id for f in compiled.plan.flows) for n in gateways
    ) == [1, 3]
    assert not analyze_tokens(compiled.plan)["deadlocks"]


def test_repeat_reuses_review_and_routes_back_to_it():
    value, sources = outline(
        [
            action("review"),
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors remain",
                exit_when="No errors",
                source_ids=["s8"],
                blocks=[action("correct")],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    review = [n for n in compiled.plan.nodes if n.semantic_stage_id == "review"]
    assert len(review) == 1
    assert sum(f.target == review[0].id for f in compiled.plan.flows) == 2
    assert analyze_tokens(compiled.plan)["can_complete"]
    assert not analyze_tokens(compiled.plan)["deadlocks"]


def test_xor_and_repeat_inside_parallel_branch():
    value, sources = outline(
        [
            dict(
                kind="parallel",
                source_ids=["s7"],
                branches=[
                    dict(
                        blocks=[
                            action("review"),
                            dict(
                                kind="repeat",
                                target_stage="review",
                                repeat_when="Errors",
                                exit_when="Correct",
                                source_ids=["s8"],
                                blocks=[action("correct")],
                            ),
                        ]
                    ),
                    dict(
                        blocks=[
                            dict(
                                kind="decision",
                                name="Image required?",
                                source_ids=["s8"],
                                branches=[
                                    dict(
                                        condition="Required", blocks=[action("prepare")]
                                    ),
                                    dict(
                                        condition="Not required",
                                        blocks=[action("check")],
                                    ),
                                ],
                            )
                        ]
                    ),
                ],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    assert not analyze_tokens(compiled.plan)["deadlocks"]
    assert validate_xsd(export_semantic_xml(compile_plan(compiled.plan)))["valid"]


def test_unknown_stage_reference_is_hard():
    value, sources = outline([action("nonexistent"), end()])
    with pytest.raises(OutlineCompileError, match="UNKNOWN_STAGE"):
        compile_outline(value, sources)


def test_repeat_may_contain_its_first_target_execution():
    value, sources = outline(
        [
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors remain",
                exit_when="No errors",
                source_ids=["s8"],
                blocks=[action("review"), action("correct")],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    review = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "review")
    assert len([n for n in compiled.plan.nodes if n.semantic_stage_id == "review"]) == 1
    assert sum(f.target == review.id for f in compiled.plan.flows) == 2
    assert not analyze_tokens(compiled.plan)["deadlocks"]


def test_single_stage_repeat_has_conditioned_return_without_cloning():
    value, sources = outline(
        [
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Not ready",
                exit_when="Ready",
                source_ids=["s8"],
                blocks=[action("review")],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    review = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "review")
    assert any(
        f.target == review.id and f.condition == "Not ready"
        for f in compiled.plan.flows
    )
    assert analyze_tokens(compiled.plan)["can_complete"]


def test_unused_explicit_repeat_mention_binds_original_stage_by_actor_object_context():
    value, sources = outline(
        [
            action("review"),
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors",
                exit_when="Correct",
                source_ids=["s8", "s9"],
                blocks=[action("correct")],
            ),
            action("archive"),
            end(),
        ]
    )
    sources["s9"] = "Clerk again checks the same form."
    from app.bpmn.outline import SemanticStage

    value.stages.append(
        SemanticStage(
            key="recheck", name="Check same form", actor="Clerk", source_ids=["s9"]
        )
    )
    compiled = compile_outline(value, sources)
    repeated = next(
        r
        for r in compiled.requirements.items
        if r.kind == "action" and r.source_id == "s9"
    )
    assert repeated.repeat_of
    owners = [n for n in compiled.plan.nodes if repeated.id in n.requirement_ids]
    assert len(owners) == 1 and owners[0].semantic_stage_id == "review"


def test_repeat_word_does_not_merge_different_objects():
    value, sources = outline(
        [
            action("review"),
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors",
                source_ids=["s8", "s9"],
                blocks=[action("correct")],
            ),
            end(),
        ]
    )
    sources["s9"] = "Clerk again checks the invoice."
    from app.bpmn.outline import SemanticStage

    value.stages.append(
        SemanticStage(
            key="other_check", name="Check invoice", actor="Clerk", source_ids=["s9"]
        )
    )
    compiled = compile_outline(value, sources)
    repeated = next(
        r
        for r in compiled.requirements.items
        if r.kind == "action" and r.source_id == "s9"
    )
    assert not repeated.repeat_of and not any(
        repeated.id in n.requirement_ids for n in compiled.plan.nodes
    )


def test_semantic_keys_may_be_human_names_in_any_language():
    value, sources = outline(
        [action("Проверить форму"), end()],
        stages=[
            dict(
                key="Проверить форму",
                name="Review form",
                actor="Clerk",
                source_ids=["s1"],
            )
        ],
    )
    compiled = compile_outline(value, sources)
    assert compiled.plan.nodes[0].semantic_stage_id == "Проверить форму"
    assert all(n.id.isascii() for n in compiled.plan.nodes)


def test_declared_repeat_target_is_materialized_when_not_already_executed():
    value, sources = outline(
        [
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors",
                exit_when="Correct",
                source_ids=["s8"],
                blocks=[action("correct")],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    assert len([n for n in compiled.plan.nodes if n.semantic_stage_id == "review"]) == 1
    assert not analyze_tokens(compiled.plan)["deadlocks"]


def test_unconfirmed_repeat_of_startup_does_not_clone_startup_activity():
    value, sources = outline(
        [
            action("prepare"),
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors",
                exit_when="Correct",
                source_ids=["s8"],
                blocks=[action("correct"), action("prepare")],
            ),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    assert (
        len([n for n in compiled.plan.nodes if n.semantic_stage_id == "prepare"]) == 1
    )
    assert compiled.warnings and not analyze_tokens(compiled.plan)["deadlocks"]


def test_conditional_parts_of_review_are_placed_in_rework_route():
    from app.bpmn.control_flow import exclusive_branch_groups
    from app.bpmn.coverage import source_actions
    from app.bpmn.outline import SemanticStage

    value, sources = outline(
        [
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors exist",
                exit_when="No errors",
                source_ids=["s8", "s9"],
                blocks=[action("correct")],
            ),
            action("archive"),
            end(),
        ]
    )
    sources["s9"] = "If errors exist, Clerk records errors and returns the form."
    ids = [
        r["action_id"]
        for r in source_actions(sources, ["Clerk"])
        if r["applicable"] and r["source_id"] in {"s1", "s9"}
    ]
    value.stages[0] = SemanticStage(
        key="review",
        name="Review form",
        actor="Clerk",
        source_ids=["s1", "s9"],
        source_action_ids=ids,
    )
    compiled = compile_outline(value, sources)
    conditional = [
        r.id
        for r in compiled.requirements.items
        if r.kind == "action" and r.source_id == "s9"
    ]
    branches = [
        branch
        for _, alternatives in exclusive_branch_groups(compiled.plan)
        for _, branch in alternatives
    ]
    assert conditional
    assert all(
        any(n.id in branch for branch in branches)
        for n in compiled.plan.nodes
        if set(n.requirement_ids) & set(conditional)
    )


def test_repeat_cannot_jump_across_parallel_branch_boundary():
    value, sources = outline(
        [
            dict(
                kind="parallel",
                source_ids=["s7"],
                branches=[
                    dict(blocks=[action("review")]),
                    dict(
                        blocks=[
                            action("check"),
                            dict(
                                kind="repeat",
                                target_stage="review",
                                repeat_when="Errors",
                                source_ids=["s8"],
                                blocks=[action("correct")],
                            ),
                        ]
                    ),
                ],
            ),
            end(),
        ]
    )
    with pytest.raises(OutlineCompileError, match="REPEAT_SCOPE"):
        compile_outline(value, sources)


def test_guard_restatement_inside_repeat_preserves_negative_continuation():
    value, sources = outline(
        [
            dict(
                kind="repeat",
                target_stage="review",
                repeat_when="Errors remain",
                exit_when="No errors",
                source_ids=["s8"],
                blocks=[
                    action("review"),
                    dict(
                        kind="decision",
                        name="Errors remain?",
                        source_ids=["s8"],
                        branches=[
                            dict(condition="Errors", blocks=[action("correct")]),
                            dict(condition="No errors", blocks=[action("archive")]),
                        ],
                    ),
                ],
            ),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    review = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "review")
    correct = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "correct")
    archive = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "archive")
    assert any(
        f.source == correct.id and f.target == review.id for f in compiled.plan.flows
    )
    assert any(
        f.target == archive.id and f.condition == "No errors"
        for f in compiled.plan.flows
    )
    assert sum(f.target == review.id for f in compiled.plan.flows) == 2
    assert not analyze_tokens(compiled.plan)["deadlocks"]


def test_single_conditioned_guard_compiles_strict_two_exit_xor_and_warning():
    value, sources = outline(
        [
            dict(
                kind="decision",
                name="Required?",
                source_ids=["s8"],
                branches=[dict(condition="Required", blocks=[action("check")])],
            ),
            action("archive"),
            end(),
        ]
    )
    compiled = compile_outline(value, sources)
    gateway = next(n for n in compiled.plan.nodes if n.kind == "exclusiveGateway")
    assert sum(f.source == gateway.id for f in compiled.plan.flows) == 2
    assert compiled.warnings
    assert validate_xsd(export_semantic_xml(compile_plan(compiled.plan)))["valid"]


def test_reused_semantic_stage_in_alternatives_is_draft_without_cloning():
    value, sources = outline(
        [
            dict(
                kind="decision",
                name="Accepted?",
                source_ids=["s8"],
                branches=[
                    dict(
                        condition="Accepted",
                        blocks=[action("review"), action("archive"), end("Accepted")],
                    ),
                    dict(
                        condition="Rejected", blocks=[action("review"), end("Rejected")]
                    ),
                ],
            )
        ]
    )
    compiled = compile_outline(value, sources)
    assert len([n for n in compiled.plan.nodes if n.semantic_stage_id == "review"]) == 1
    assert any(
        w["kind"] == "wrong_branch" and w["confirmation"] == "unconfirmed"
        for w in compiled.warnings
    )
    assert not analyze_tokens(compiled.plan)["deadlocks"]
    assert validate_xsd(export_semantic_xml(compile_plan(compiled.plan)))["valid"]


def test_bad_source_binding_preserves_valid_graph_with_uncertainty():
    value, sources = outline(
        [action("review"), end()],
        stages=[
            dict(
                key="review",
                name="Review form",
                actor="Clerk",
                source_ids=["s1"],
                source_action_ids=["a_unknown"],
            )
        ],
    )
    compiled = compile_outline(value, sources)
    assert compiled.warnings
    assert validate_xsd(export_semantic_xml(compile_plan(compiled.plan)))["valid"]


def test_source_outcome_is_preserved_even_when_outline_omits_it():
    from app.contracts import verify_plan

    value, sources = outline([action("review")])
    sources["s6"] = 'The process ends with result "Form accepted".'
    compiled = compile_outline(value, sources)
    expected = next(
        r
        for r in compiled.requirements.items
        if r.kind == "outcome" and r.text == "Form accepted"
    )
    assert any(
        expected.id in f.requirement_ids
        for f in verify_plan(compiled.plan, compiled.requirements)
    )
    assert not any(expected.id in n.requirement_ids for n in compiled.plan.nodes)


def test_source_outcome_binds_by_literal_result_and_source_context():
    from app.contracts import verify_plan

    value, sources = outline([action("review"), end("Form accepted")])
    sources["s6"] = 'The process ends with result "Form accepted".'
    compiled = compile_outline(value, sources)
    expected = [r for r in compiled.requirements.items if r.kind == "outcome"]
    assert len(expected) == 1
    assert any(expected[0].id in n.requirement_ids for n in compiled.plan.nodes)
    assert not [
        f
        for f in verify_plan(compiled.plan, compiled.requirements)
        if expected[0].id in f.requirement_ids
    ]


def test_unique_quoted_result_restores_source_label_without_lexical_guess():
    value, sources = outline([action("review"), end("Accepted")])
    sources["s6"] = 'The process ends with result "Form accepted for processing".'
    compiled = compile_outline(value, sources)
    terminal = next(n for n in compiled.plan.nodes if n.kind == "endEvent")
    assert terminal.name == "Form accepted for processing"
    assert len([r for r in compiled.requirements.items if r.kind == "outcome"]) == 1


def test_duplicate_semantic_stage_keys_are_hard():
    with pytest.raises(ValueError, match="Duplicate semantic stage"):
        outline(
            [action("review"), end()],
            stages=[
                dict(key="review", name="Review", source_ids=["s1"]),
                dict(key="review", name="Delete", source_ids=["s2"]),
            ],
        )
