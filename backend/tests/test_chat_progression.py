"""Conversation regressions: accumulated facts, sequential answers and editor authority."""

import copy
import json
from pathlib import Path

import httpx
import pytest
from app.connector import BpmnConnector
from app.contracts import Question
from app.conversation_engine import ChatInterpretation, execute_turn
from app.diagram_state import (
    DiagramEdit,
    apply_edits,
    canonical_graph,
    fingerprints,
    preserve_element_ids,
)
from app.inference import InferenceSession
from app.provider import HFProvider
from bpmn_fixtures import fixture_layout
from test_product import wait_turn

SNAPSHOT = json.loads(
    (Path(__file__).parent / "fixtures/qa_laptop_snapshot.json").read_text()
)


def connector():
    return BpmnConnector(HFProvider("unused", model_id="offline-chat-progression"))


def no_interpretation(monkeypatch):
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda *a, **k: pytest.fail(
            "Explicit accumulated work needs no preliminary interrogation"
        ),
    )


def test_two_steps_accumulated_without_explicit_participant_list(monkeypatch):
    c = connector()
    captured = []
    no_interpretation(monkeypatch)
    monkeypatch.setattr(
        c,
        "generate",
        lambda state, checkpoint: (
            captured.append(copy.deepcopy(state))
            or {"status": "needs_clarification", "questions": []}
        ),
    )
    before = "Хочу описать процесс выдачи пропусков.\nHR создаёт заявку после оформления сотрудника."
    result = execute_turn(
        c,
        {
            "text": "Потом безопасность проверяет заявку.",
            "conversation_turn": {"process_context": before},
        },
        lambda stage: None,
    )
    assert len(captured) == 1
    assert (
        "HR создаёт заявку" in captured[0]["text"]
        and "безопасность проверяет заявку" in captured[0]["text"]
    )
    assert result["status"] == "completed"


def test_first_owned_step_asks_for_next_step_without_reasking_initiator(monkeypatch):
    c = connector()
    no_interpretation(monkeypatch)
    monkeypatch.setattr(
        c,
        "generate",
        lambda *a: pytest.fail("One incremental step needs no generation yet"),
    )
    before = "Хочу описать процесс выдачи пропусков.\nУчаствуют HR, служба безопасности и сотрудник."
    result = execute_turn(
        c,
        {
            "text": "HR создаёт заявку после оформления сотрудника.",
            "conversation_turn": {"process_context": before},
        },
        lambda stage: None,
    )
    assert result["questions"][0]["question"] == "Что происходит после этого шага?"
    assert "HR создаёт заявку" in result["process_context"]


def test_generation_command_reuses_collected_facts_instead_of_answering_old_poll(
    monkeypatch,
):
    c = connector()
    captured = []
    no_interpretation(monkeypatch)
    text = "Оператор создаёт заявку. Контролёр проверяет заявку."
    q = Question(
        requirement_id="r1",
        field="outcome",
        question="Какой результат?",
        options=["Решение", "Ответ"],
        quote=text,
        impact="Результат",
    )
    pending = {
        "text": text,
        "questions_internal": [q.model_dump()],
        "sources": {"description": text, "s1": "Устаревший вопрос"},
    }
    monkeypatch.setattr(
        c,
        "generate",
        lambda state, checkpoint: (
            captured.append(copy.deepcopy(state))
            or {"status": "needs_clarification", "questions": []}
        ),
    )
    execute_turn(
        c,
        {
            "text": "У тебя всё есть — сделай схему.",
            "conversation_turn": {
                "process_context": text,
                "pending_generation": pending,
            },
        },
        lambda stage: None,
    )
    assert captured[0]["text"] == text
    assert "sources" not in captured[0] and "new_answers" not in captured[0]


def test_legacy_question_batch_accepts_one_answer_at_a_time_without_loss(monkeypatch):
    c = connector()
    captured = []
    questions = [
        Question(
            requirement_id="r" + str(i),
            field="actor",
            question="Кто выполняет этап " + str(i) + "?",
            options=["Оператор", "Контролёр"],
            quote="Оператор обрабатывает заявку.",
            impact="Исполнитель",
        )
        for i in range(1, 4)
    ]
    pending = {
        "text": "Оператор обрабатывает заявку.",
        "questions_internal": [q.model_dump() for q in questions],
    }
    monkeypatch.setattr(
        c,
        "generate",
        lambda state, checkpoint: (
            captured.append(copy.deepcopy(state))
            or {**copy.deepcopy(SNAPSHOT), "status": "completed"}
        ),
    )
    context = "Оператор обрабатывает заявку."
    for i, q in enumerate(questions):
        result = execute_turn(
            c,
            {
                "text": "Оператор",
                "conversation_turn": {
                    "process_context": context,
                    "pending_generation": pending,
                    "answers": {q.public()["id"]: "Оператор"},
                },
            },
            lambda stage: None,
        )
        context = result["process_context"]
        if i < 2:
            assert result["questions"] == [questions[i + 1].public()]
            pending = result["_pending_generation"]
            assert len(pending["chat_answers"]) == i + 1
    assert len(captured) == 1 and len(captured[0]["new_answers"]) == 3
    assert all(a["answer"] == "Оператор" for a in captured[0]["new_answers"])


def test_new_business_step_invalidates_old_pending_outline(monkeypatch):
    c = connector()
    captured = []
    no_interpretation(monkeypatch)
    before = "Оператор создаёт заявку. Контролёр проверяет заявку."
    q = Question(
        requirement_id="r1",
        field="next_action",
        question="Что дальше?",
        options=["Продолжить", "Завершить"],
        quote=before,
        impact="Маршрут",
    )
    monkeypatch.setattr(
        c,
        "generate",
        lambda state, checkpoint: (
            captured.append(copy.deepcopy(state))
            or {"status": "needs_clarification", "questions": []}
        ),
    )
    execute_turn(
        c,
        {
            "text": "После проверки бухгалтер возвращает деньги.",
            "conversation_turn": {
                "process_context": before,
                "pending_generation": {
                    "text": before,
                    "outline": {"stale": True},
                    "questions_internal": [q.model_dump()],
                },
            },
        },
        lambda stage: None,
    )
    assert "бухгалтер возвращает деньги" in captured[0]["text"]
    assert "outline" not in captured[0] and "new_answers" not in captured[0]


def test_ai_source_extension_preserves_existing_activity_ids(monkeypatch):
    c = connector()
    no_interpretation(monkeypatch)
    current = copy.deepcopy(SNAPSHOT)
    current["source"] = "ai"
    old = canonical_graph(current["bpmn"])
    anchor = next(n for n in old["nodes"] if n["kind"] == "task")
    candidate = apply_edits(
        current["bpmn"],
        [
            DiagramEdit(
                operation="insert_after",
                target_id=anchor["id"],
                name="Отправить документ",
                actor=anchor["actor"],
            )
        ],
    )
    candidate = fixture_layout(candidate)
    generated = {
        **copy.deepcopy(SNAPSHOT),
        "status": "completed",
        "bpmn": candidate,
        "xml": candidate,
    }
    monkeypatch.setattr(c, "generate", lambda state, checkpoint: generated)
    result = execute_turn(
        c,
        {
            "text": "После этого кладовщик отправляет документ.",
            "conversation_turn": {
                "current_version": current,
                "process_context": SNAPSHOT["sources"]["description"],
            },
        },
        lambda stage: None,
    )
    new = canonical_graph(result["bpmn"])
    for n in old["nodes"]:
        assert any(x["id"] == n["id"] and x["name"] == n["name"] for x in new["nodes"])
    assert c.validate(result["bpmn"])["valid"]
    assert "кладовщик отправляет документ" in result["process_context"]


def test_manual_diagram_is_never_regenerated_from_old_source(monkeypatch):
    c = connector()
    current = copy.deepcopy(SNAPSHOT)
    current["source"] = "manual"
    monkeypatch.setattr(
        c, "generate", lambda *a: pytest.fail("Manual graph is authoritative")
    )
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda *a, **kw: ChatInterpretation(
            assistant_message="Уточним, куда добавить действие.",
            summary="",
            title="Ноутбук",
            questions=[
                {
                    "question": "После какого действия отправляется документ?",
                    "options": ["После выдачи", "После проверки"],
                }
            ],
        ),
    )
    result = execute_turn(
        c,
        {
            "text": "После этого кладовщик отправляет документ.",
            "conversation_turn": {
                "current_version": current,
                "process_context": SNAPSHOT["sources"]["description"],
            },
        },
        lambda stage: None,
    )
    assert not result.get("bpmn") and len(result["questions"]) == 1


@pytest.mark.parametrize(
    "bad_question", ["Какой идентификатор задачи?", "Кто выполняет XOR-шлюз заявки?"]
)
def test_technical_questions_are_retried_as_one_business_question(
    monkeypatch, bad_question
):
    import app.inference as inference

    calls = []

    def respond(request):
        calls.append(request)
        value = ChatInterpretation(
            assistant_message="Начнём с первого шага.",
            summary="",
            title="Пропуска",
            questions=[
                {
                    "question": bad_question
                    if len(calls) == 1
                    else "Что делает HR в начале процесса?",
                    "options": ["Создаёт заявку", "Передаёт данные"],
                }
            ],
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": value.model_dump_json()}}]}
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(inference, "CLIENT", transport)
        result = execute_turn(
            connector(),
            {"text": "Хочу описать процесс выдачи пропусков.", "conversation_turn": {}},
            lambda stage: None,
        )
    assert len(calls) == 2 and len(result["questions"]) == 1
    assert "Что делает HR" in result["questions"][0]["question"]


def test_many_questions_in_one_model_answer_trigger_a_single_question_retry(
    monkeypatch,
):
    import app.inference as inference

    calls = []

    def respond(request):
        calls.append(request)
        qs = [
            {"question": q, "options": ["Первое действие", "Следующий шаг"]}
            for q in [
                "Что делает HR?",
                "Что происходит потом?",
                "Как завершается процесс?",
            ]
        ]
        value = ChatInterpretation(
            assistant_message="Начнём с первого шага.",
            summary="",
            title="Пропуска",
            questions=qs if len(calls) == 1 else qs[:1],
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": value.model_dump_json()}}]}
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(inference, "CLIENT", transport)
        result = execute_turn(
            connector(),
            {"text": "Хочу описать процесс выдачи пропусков.", "conversation_turn": {}},
            lambda stage: None,
        )
    assert len(calls) == 2 and len(result["questions"]) == 1


def test_new_facts_invalidate_failed_checkpoint_without_questions(monkeypatch):
    c = connector()
    captured = []
    no_interpretation(monkeypatch)
    before = "Оператор создаёт заявку. Контролёр проверяет заявку."
    monkeypatch.setattr(
        c,
        "generate",
        lambda state, checkpoint: (
            captured.append(copy.deepcopy(state))
            or {"status": "needs_clarification", "questions": []}
        ),
    )
    execute_turn(
        c,
        {
            "text": "После проверки бухгалтер возвращает деньги.",
            "conversation_turn": {
                "process_context": before,
                "pending_generation": {
                    "text": before,
                    "outline": {"stale": True},
                    "plan": {"stale": True},
                },
            },
        },
        lambda stage: None,
    )
    assert "бухгалтер возвращает деньги" in captured[0]["text"]
    assert "outline" not in captured[0] and "plan" not in captured[0]


def test_generation_failure_keeps_latest_facts_and_last_poll_answer(monkeypatch):
    c = connector()
    no_interpretation(monkeypatch)

    def fail(*args):
        raise RuntimeError("offline failure before checkpoint")

    monkeypatch.setattr(c, "generate", fail)
    before = "Оператор создаёт заявку. Контролёр проверяет заявку."
    state = {
        "text": "После проверки бухгалтер возвращает деньги.",
        "conversation_turn": {"process_context": before},
    }
    with pytest.raises(RuntimeError):
        execute_turn(c, state, lambda stage: None)
    assert "бухгалтер возвращает деньги" in state["process_context"]
    q = Question(
        requirement_id="r1",
        field="actor",
        question="Кто проверяет заявку?",
        options=["Контролёр", "Оператор"],
        quote=before,
        impact="Исполнитель",
    )
    state = {
        "text": "Контролёр",
        "conversation_turn": {
            "process_context": before,
            "pending_generation": {
                "text": before,
                "questions_internal": [q.model_dump()],
            },
            "answers": {q.public()["id"]: "Контролёр"},
        },
    }
    with pytest.raises(RuntimeError):
        execute_turn(c, state, lambda stage: None)
    assert state["generation_state"]["chat_answers"] == {q.public()["id"]: "Контролёр"}


def test_unchanged_regeneration_preserves_semantic_identity_and_all_references():
    xml, mapping = preserve_element_ids(SNAPSHOT["bpmn"], SNAPSHOT["bpmn"])
    assert fingerprints(xml) == fingerprints(SNAPSHOT["bpmn"])
    assert canonical_graph(xml) == canonical_graph(SNAPSHOT["bpmn"])
    assert all(key == value for key, value in mapping.items())


def test_worker_failure_persists_facts_for_next_message(client, monkeypatch):
    import app.main as main
    from app.provider import ProviderError

    c = client.post("/api/v1/conversations").json()
    captured = []
    main.connector.provider = HFProvider("unused", model_id="offline-chat-progression")
    no_interpretation(monkeypatch)

    def fail(state, checkpoint):
        captured.append(copy.deepcopy(state))
        raise ProviderError("MODEL_REQUEST_FAILED: synthetic offline failure")

    monkeypatch.setattr(main.connector, "generate", fail)
    monkeypatch.setattr(main.connector, "draft_from_state", lambda *args: None)
    for message in [
        "Оператор создаёт заявку. Контролёр проверяет заявку.",
        "После проверки бухгалтер возвращает деньги.",
    ]:
        response = client.post(
            "/api/v1/conversations/" + c["id"] + "/turns",
            json={"content": message, "base_version_id": c["current_version_id"]},
        )
        assert response.status_code == 202, response.text
        c = wait_turn(client, c["id"])
        assert c["messages"][-1]["metadata"]["error"]["retryable"]
        assert message in c["process_context"]
    assert len(captured) == 2
    assert "Оператор создаёт заявку" in captured[1]["text"]
    assert "бухгалтер возвращает деньги" in captured[1]["text"]
