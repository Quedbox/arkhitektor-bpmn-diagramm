"""Retain newly supplied work and accepted answer checkpoints without inference."""

import copy

import pytest
from app.connector import BpmnConnector
from app.contracts import Question
from app.conversation_engine import execute_turn
from app.inference import InferenceSession
from app.provider import HFProvider

SOURCE = "Оператор создаёт заявку. Контролёр проверяет заявку."


def question():
    return Question(
        requirement_id="r1",
        field="actor",
        question="Кто проверяет заявку?",
        options=["Контролёр", "Оператор"],
        quote=SOURCE,
        impact="Исполнитель",
    )


def captured_generator(monkeypatch):
    connector = BpmnConnector(HFProvider("unused", model_id="offline-chat-retry"))
    captured = []
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda *args, **kwargs: pytest.fail(
            "Explicit process facts and accepted checkpoints require no chat interpretation"
        ),
    )
    monkeypatch.setattr(
        connector,
        "generate",
        lambda state, checkpoint: captured.append(copy.deepcopy(state))
        or {"status": "needs_clarification", "questions": []},
    )
    return connector, captured


def test_poll_answer_with_new_work_invalidates_stale_outline_and_retains_answer(
    monkeypatch,
):
    connector, captured = captured_generator(monkeypatch)
    q = question()
    bound_answer = {
        "id": q.public()["id"],
        "question": q.question,
        "answer": "Контролёр",
    }
    state = {
        "text": "Контролёр\nПосле проверки бухгалтер возвращает деньги.",
        "conversation_turn": {
            "process_context": SOURCE,
            "pending_generation": {
                "text": SOURCE,
                "outline": {"stale": True},
                "questions_internal": [q.model_dump()],
            },
            "answers": {q.public()["id"]: "Контролёр"},
            "answered_question_history": [bound_answer],
        },
    }

    result = execute_turn(connector, state, lambda stage: None)

    assert len(captured) == 1
    generation = captured[0]
    assert "бухгалтер возвращает деньги" in generation["text"]
    assert "Оператор создаёт заявку" in generation["text"]
    assert "outline" not in generation and "new_answers" not in generation
    assert bound_answer in generation["answered_questions"]
    assert result["answered_question_history"] == [bound_answer]


def test_same_job_retry_reuses_accepted_answer_checkpoint_without_reapplying_answer(
    monkeypatch,
):
    connector, captured = captured_generator(monkeypatch)
    q = question()
    bound_answer = {
        "id": q.public()["id"],
        "question": q.question,
        "answer": "Контролёр",
    }
    stale_pending = {
        "text": SOURCE,
        "outline": {"stale": True},
        "questions_internal": [q.model_dump()],
    }
    accepted_outline = {"accepted_after_answer": True}
    accepted_facts = {q.key: {"source_id": "answer_1", "answer": "Контролёр"}}
    accepted_generation = {
        **copy.deepcopy(stale_pending),
        "outline": accepted_outline,
        "sources": {"description": SOURCE, "answer_1": "Контролёр"},
        "facts": accepted_facts,
        "chat_answers": {q.public()["id"]: "Контролёр"},
        "responses": {"outline_answers_1": {"accepted": True}},
        "accepted_checkpoint": "answers_applied",
        "calls": 3,
        "tokens": 77,
    }
    state = {
        "text": "Контролёр",
        "stage": "layout",
        "generation_state": copy.deepcopy(accepted_generation),
        "conversation_turn": {
            "process_context": SOURCE,
            "pending_generation": stale_pending,
            "answers": {q.public()["id"]: "Контролёр"},
            "answered_question_history": [bound_answer],
        },
    }

    execute_turn(connector, state, lambda stage: None)

    assert len(captured) == 1
    resumed = captured[0]
    assert resumed["outline"] == accepted_outline
    assert resumed["facts"] == accepted_facts
    assert resumed["sources"]["answer_1"] == "Контролёр"
    assert resumed["responses"] == accepted_generation["responses"]
    assert "new_answers" not in resumed
    assert resumed["chat_answers"] == {q.public()["id"]: "Контролёр"}
    assert resumed["calls"] == 3 and resumed["tokens"] == 77


def test_new_business_fact_invalidates_old_pending_before_interpreter_failure(
    monkeypatch,
):
    connector = BpmnConnector(HFProvider("unused", model_id="offline-chat-retry"))
    q = question()
    before = "Оператор создаёт заявку."
    state = {
        "text": "Затем проверяется бюджет.",
        "conversation_turn": {
            "process_context": before,
            "pending_generation": {
                "text": before,
                "outline": {"stale": True},
                "questions_internal": [q.model_dump()],
            },
        },
    }
    checkpoints = []

    def fail(session, *args, **kwargs):
        session.before_call()
        raise RuntimeError("offline interpreter failure")

    monkeypatch.setattr(InferenceSession, "complete", fail)
    monkeypatch.setattr(
        connector,
        "generate",
        lambda *args, **kwargs: pytest.fail(
            "One action with a stated actor is still conversational context"
        ),
    )

    with pytest.raises(RuntimeError, match="offline interpreter failure"):
        execute_turn(
            connector, state, lambda stage: checkpoints.append(copy.deepcopy(state))
        )

    assert "проверяется бюджет" in state["process_context"]
    assert state["conversation_turn"]["pending_generation"] is None
    assert (
        checkpoints
        and checkpoints[-1]["conversation_turn"]["pending_generation"] is None
    )
