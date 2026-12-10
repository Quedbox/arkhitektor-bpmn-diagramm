"""JSON-compatible internal contracts; JobStore encrypts them at persistence time.

TypedDict keeps checkpoints as ordinary dictionaries: no model-specific serializer
or second in-memory state representation is needed. Optional fields appear as each
stage completes. Conversation-specific fields live in the outer job payload.
"""

from typing import Literal, Required, TypedDict


class GenerationResult(TypedDict, total=False):
    status: Required[Literal["completed", "needs_clarification"]]
    bpmn: str
    xml: str
    plan: dict
    outline: dict
    requirements: dict | None
    semantic_status: Literal["ACCEPTED", "DRAFT", "NOT_APPLICABLE"]
    semantic_issues: list[dict]
    semantic_quality: dict
    review_status: str
    validation: dict
    coverage_report: dict | None
    diagnostics: list[str]
    questions: list[dict]
    model_id: str
    fixture: bool
    cache_eligible: bool
    timings: dict
    actors: dict[str, str]
    contract_version: str
    draft_plan: dict | None
    draft_reason: str
    retryable: bool
    request_id: str
    session_id: str
    failure_stage: str


class GenerationState(TypedDict, total=False):
    text: Required[str]
    contract_version: str
    sources: dict[str, str]
    pii: dict[str, str]
    facts: dict[str, dict]
    answered_questions: list[dict]
    new_answers: list[dict]
    questions_internal: list[dict]
    outline: dict
    plan: dict
    requirements: dict
    actors: dict[str, str]
    outline_warnings: list[dict]
    semantic_warnings: list[dict]
    responses: dict[str, dict]
    calls: int
    tokens: int
    rounds: int
    inference_pending: bool
    accepted_checkpoint: str
    contract_failures: list[dict]
    attempts: list[dict]
    request_id: str
    result: GenerationResult
