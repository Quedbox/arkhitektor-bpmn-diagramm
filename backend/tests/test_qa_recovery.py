"""Regressions from the first manual chat campaign; no external inference."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.bpmn.coverage import source_actions
from app.connector import BpmnConnector
from app.conversation_engine import (
    ChatInterpretation,
    CurrentReview,
    execute_turn,
    review_turn,
)
from app.diagram_state import NS, parse, refresh_compiled_evidence, verify_current
from app.inference import InferenceSession
from app.privacy import PrivacyFilter
from app.provider import FixtureProvider, HFProvider
from app.source_text import clean_description, russian_presentation
from test_product import wait_turn

SNAPSHOT = json.loads(
    (Path(__file__).parent / "fixtures/qa_laptop_snapshot.json").read_text()
)


def test_inventory_has_semantic_type_for_nominal_uncertainty_and_roles():
    rows = source_actions(
        {"s1": "Участники: оператор и контролёр.", "s2": "Регистрация документа."}
    )
    assert rows and all("semantic_type" in row for row in rows)
    assert not any(row["applicable"] for row in rows if row["source_id"] == "s1")
    assert any(
        row["applicable"] and row["uncertain"]
        for row in rows
        if row["source_id"] == "s2"
    )


def test_goals_questions_and_absence_constraints_are_not_performed_work():
    rows = source_actions(
        {
            "s1": "Хочу описать выдачу ноутбука.",
            "s2": "Кто инициирует выдачу ноутбука?",
            "s3": "В этом процессе нет согласования, оплаты и альтернативных ветвей.",
            "s4": "Сотрудник создаёт заявку.",
        }
    )
    assert all(
        not r["applicable"] for r in rows if r["source_id"] in {"s1", "s2", "s3"}
    )
    assert any(r["applicable"] for r in rows if r["source_id"] == "s4")


def test_clean_legacy_answers_without_removing_explicit_repeated_work():
    body = "Оператор создаёт заявку. Контролёр проверяет заявку."
    assert clean_description("Какие действия? Ответ: " + body + "\n" + body) == body
    repeated = "Контролёр проверяет заявку.\nОператор исправляет заявку.\nКонтролёр проверяет заявку."
    assert clean_description(repeated) == repeated


def test_legacy_question_answer_without_marker_is_not_a_second_source_statement():
    question = "Кто выполняет проверку — контролёр или оператор?"
    assert (
        clean_description(question + " Ответ: Контролёр\n" + question + " Контролёр")
        == "Контролёр"
    )
    assert clean_description(question) == question


def test_standalone_known_role_is_a_fact_but_nominal_work_stays_uncertain():
    rows = source_actions(
        {"s1": "Контролёр", "s2": "Регистрация документа."}, ["Контролёр"]
    )
    assert all(not r["applicable"] for r in rows if r["source_id"] == "s1")
    assert any(
        r["applicable"] and r["uncertain"] for r in rows if r["source_id"] == "s2"
    )


def test_addressed_commands_and_mistagged_adverbs_are_not_stated_executor_work():
    rows = source_actions(
        {"s1": "Иди нахуй", "s2": "Контролёр, проверь заявку."}, ["Контролёр"]
    )
    assert rows and all(not r["applicable"] for r in rows if r["source_id"] == "s1")
    assert any(
        r["applicable"] and r["actor"] == "Контролёр"
        for r in rows
        if r["source_id"] == "s2"
    )


def test_laptop_evidence_refresh_removes_false_warnings_without_changing_xml():
    source = copy.deepcopy(SNAPSHOT)
    fixed = refresh_compiled_evidence(source["bpmn"], source)
    assert fixed["evidence_refreshed"]
    assert fixed["bpmn"] == source["bpmn"] and source == SNAPSHOT
    review = verify_current(source["bpmn"], source, BpmnConnector(FixtureProvider()))
    assert review["review_status"] == "verified" and review["semantic_issues"] == []
    actions = [r for r in review["requirements"]["items"] if r["kind"] == "action"]
    assert len(actions) == 6


def test_evidence_refresh_rejects_current_graph_changes():
    from lxml import etree

    root = parse(SNAPSHOT["bpmn"])
    root.find(".//b:task", NS).set("name", "Другое действие")
    xml = etree.tostring(root, encoding="unicode")
    assert not refresh_compiled_evidence(xml, SNAPSHOT).get("evidence_refreshed")


def test_answer_only_submission_is_structured_and_not_duplicated(client):
    c = client.post("/api/v1/conversations").json()
    client.post(
        "/api/v1/conversations/" + c["id"] + "/turns",
        json={"content": "Хочу описать процесс."},
    )
    c = wait_turn(client, c["id"])
    q = c["messages"][-1]["metadata"]["questions"][0]
    body = "Участвуют сотрудник и руководитель. Сотрудник создаёт заявку и передаёт её руководителю. Руководитель рассматривает заявку и утверждает её. Затем сотрудник сохраняет решение. Процесс завершён."
    response = client.post(
        "/api/v1/conversations/" + c["id"] + "/turns", json={"answers": {q["id"]: body}}
    )
    assert response.status_code == 202, response.text
    c = wait_turn(client, c["id"])
    user = c["messages"][-2]
    assert user["content"] == ""
    assert user["metadata"]["answers"] == [
        {"id": q["id"], "question": q["question"], "answer": body}
    ]
    assert c["process_context"].count(body) == 1
    assert q["question"] not in c["process_context"]


def test_unknown_question_id_is_not_silently_applied(client):
    c = client.post("/api/v1/conversations").json()
    r = client.post(
        "/api/v1/conversations/" + c["id"] + "/turns",
        json={"answers": {"unknown": "Actor"}},
    )
    assert r.status_code == 409
    assert client.get("/api/v1/conversations/" + c["id"]).json()["messages"] == []


def test_pii_preserves_common_roles_but_masks_real_names():
    text = "Архивариус сохраняет документ. Иван Петров проверяет его."

    class Detector:
        def analyze(self, text, **kwargs):
            spans = []
            for name in ("Архивариус", "Иван Петров"):
                if name in text:
                    spans.append(
                        SimpleNamespace(
                            start=text.index(name),
                            end=text.index(name) + len(name),
                            score=0.9,
                            entity_type="PERSON",
                        )
                    )
            return spans

    privacy = PrivacyFilter(detector=Detector())
    masked = privacy.mask(text)
    assert "Архивариус" in masked and "Иван Петров" not in masked
    assert privacy.restore(masked) == text
    old = PrivacyFilter(
        {"PII_abcdef12_PERSON_1": "Архивариус", "PII_abcdef12_PERSON_2": "Иван Петров"},
        detector=Detector(),
    )
    assert old.restore("PII_abcdef12_PERSON_1") == "Архивариус"
    again = old.mask(text)
    assert "Архивариус" in again and "Иван Петров" not in again


@pytest.mark.parametrize(
    "message",
    [
        "В provided text не указан участник.",
        "Исполнитель PII_1234abcd_PERSON_1 неизвестен.",
    ],
)
def test_malformed_user_facing_language_and_placeholders_trigger_retry(message):
    value = ChatInterpretation(assistant_message=message, summary="", title="Процесс")
    with pytest.raises(ValueError):
        russian_presentation(value, PrivacyFilter(detector=SimpleNamespace()))


def test_short_complete_description_does_not_crash_or_ask_for_role_identity(
    monkeypatch,
):
    connector = BpmnConnector(HFProvider("unused", model_id="mock-qa"))
    captured = []

    def generate(state, checkpoint):
        captured.append(state["text"])
        return {"status": "needs_clarification", "questions": []}

    monkeypatch.setattr(connector, "generate", generate)
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda *a, **k: pytest.fail("Complete facts must not ask who a stated role is"),
    )
    text = "Участники: оператор и контролёр. Оператор регистрирует обращение. Контролёр проверяет обращение."
    result = execute_turn(
        connector, {"text": text, "conversation_turn": {"messages": []}}, lambda s: None
    )
    assert captured == [text] and result["status"] == "completed"


def test_unrelated_turn_before_first_diagram_cannot_trigger_generation_from_old_context(
    monkeypatch,
):
    connector = BpmnConnector(HFProvider("unused", model_id="mock-qa-context"))
    context = "Участники: оператор и контролёр. Оператор регистрирует обращение. Контролёр проверяет обращение."
    monkeypatch.setattr(
        connector,
        "generate",
        lambda *a: pytest.fail("Unrelated text must not trigger generation"),
    )
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda *a, **kw: ChatInterpretation(
            assistant_message="Продолжим описание, когда потребуется.",
            summary="",
            title="Обращение",
            contributes_to_process=False,
        ),
    )
    result = execute_turn(
        connector,
        {
            "text": "Кстати, я люблю кофе.",
            "conversation_turn": {"process_context": context, "messages": []},
        },
        lambda s: None,
    )
    assert (
        result["process_context"] == context
        and result["questions"] == []
        and not result.get("bpmn")
    )


def test_review_rejects_unstated_receiving_or_approval_tasks(monkeypatch):
    connector = BpmnConnector(HFProvider("unused", model_id="mock-review"))
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda self, prompt, data, schema, **kw: CurrentReview(
            complete=False,
            issues=[
                {
                    "kind": "missing_action",
                    "explanation": "Не хватает одобрения заявки.",
                    "expected_action": "Одобрить заявку",
                    "quote": "ИТ-специалист подбирает ноутбук и передаёт номер устройства кладовщику.",
                    "element_ids": ["Task_3"],
                }
            ],
        ),
    )
    result = review_turn(
        connector,
        {
            "conversation_turn": {
                "current_version": copy.deepcopy(SNAPSHOT),
                "process_context": SNAPSHOT["sources"]["description"],
            }
        },
        lambda s: None,
    )
    assert result["review"]["review_status"] == "verified"
    assert result["review"]["semantic_issues"] == []


def test_review_cannot_invent_missing_evidence_for_a_source_proven_task(monkeypatch):
    connector = BpmnConnector(HFProvider("unused", model_id="mock-evidence-review"))
    monkeypatch.setattr(
        InferenceSession,
        "complete",
        lambda *a, **kw: CurrentReview(
            complete=False,
            issues=[
                {
                    "kind": "missing_evidence",
                    "explanation": "Задача не подтверждена источником.",
                    "quote": "Task_1 не упоминается в документации.",
                    "element_ids": ["Task_1"],
                }
            ],
        ),
    )
    result = review_turn(
        connector,
        {"conversation_turn": {"current_version": copy.deepcopy(SNAPSHOT)}},
        lambda s: None,
    )
    assert (
        result["review"]["review_status"] == "verified"
        and result["review"]["semantic_issues"] == []
    )


def test_selected_insertion_retries_invented_actor_and_inherits_current_lane(
    monkeypatch,
):
    import app.inference as inference
    import httpx
    from app.diagram_state import canonical_graph
    from bpmn_fixtures import fixture_layout

    calls = []

    def respond(request):
        calls.append(request)
        value = ChatInterpretation(
            assistant_message="Добавлено уведомление.",
            summary="",
            title="Ноутбук",
            edits=[
                {
                    "operation": "insert_after",
                    "target_id": "Task_6",
                    "name": "Отправить уведомление",
                    "actor": "Придуманный исполнитель" if len(calls) == 1 else None,
                }
            ],
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": value.model_dump_json()}}]}
        )

    transport = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", transport)
    connector = BpmnConnector(HFProvider("test", model_id="mock-current-insertion"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    try:
        result = execute_turn(
            connector,
            {
                "text": "После этого блока добавь уведомление.",
                "conversation_turn": {
                    "current_version": copy.deepcopy(SNAPSHOT),
                    "selected_element_id": "Task_6",
                    "messages": [],
                },
            },
            lambda s: None,
        )
        before = canonical_graph(SNAPSHOT["bpmn"])
        after = canonical_graph(result["bpmn"])
        added = [
            n
            for n in after["nodes"]
            if n["id"] not in {n["id"] for n in before["nodes"]}
        ]
        assert len(calls) == 2 and len(added) == 1
        assert added[0]["actor"] == next(
            n["actor"] for n in before["nodes"] if n["id"] == "Task_6"
        )
    finally:
        transport.close()


def test_failed_pre_fix_parser_state_restarts_from_saved_facts(monkeypatch):
    connector = BpmnConnector(HFProvider("unused", model_id="mock-restart"))
    captured = []
    monkeypatch.setattr(
        connector,
        "generate",
        lambda state, checkpoint: (
            captured.append(copy.deepcopy(state))
            or {"status": "needs_clarification", "questions": []}
        ),
    )
    text = "Участники: оператор и контролёр. Оператор регистрирует заявку. Контролёр проверяет заявку."
    pending = {
        "text": text,
        "sources": {"s1": "Stale unvalidated source"},
        "responses": {},
    }
    execute_turn(
        connector,
        {
            "text": "Попробуй сгенерировать по-другому",
            "conversation_turn": {"pending_generation": pending},
        },
        lambda s: None,
    )
    assert captured[0]["text"] == text and "sources" not in captured[0]


@pytest.mark.parametrize("case", ["39_qa_recheck_loop", "40_qa_campaign_parallel"])
def test_exact_qa_loop_outlines_preserve_review_and_rework_with_no_false_findings(case):
    from app.bpmn.coverage import coverage_report
    from app.bpmn.outline import ProcessOutline, compile_outline
    from app.bpmn.planning import compile_plan
    from app.contracts import verify_plan

    fixture = json.loads(
        (Path(__file__).parent / "fixtures/qa_repeat_outlines.json").read_text()
    )[case]
    c = compile_outline(
        ProcessOutline.model_validate(fixture["outline"]), fixture["sources"]
    )
    assert c.warnings == [] and verify_plan(c.plan, c.requirements) == []
    rows = coverage_report(
        c.plan, c.requirements, compile_plan(c.plan), fixture["sources"]
    )
    assert rows["complete"]
    repeats = [r for r in c.requirements.items if r.repeat_of]
    assert len(repeats) == 1
    owner = next(n for n in c.plan.nodes if repeats[0].id in n.requirement_ids)
    assert any(f.target == owner.id and f.source != "start" for f in c.plan.flows)
    if case == "40_qa_campaign_parallel":
        designer = next(
            n for n in c.plan.nodes if (n.actor or "").casefold() == "дизайнер"
        )
        assert len([f for f in c.plan.flows if f.target == designer.id]) == 1
        corrected = next(
            n
            for n in c.plan.nodes
            if (n.actor or "").casefold() == "менеджер" and "исправить" in n.name
        )
        assert any(
            f.source == corrected.id and f.target == owner.id for f in c.plan.flows
        )


def test_same_review_reference_rejects_different_nominal_work():
    from app.bpmn.coverage import repeated_action_matches

    rows = source_actions(
        {
            "s1": "Контролёр проверяет комплект.",
            "s2": "Контролёр снова выполняет ту же проверку.",
            "s3": "Контролёр снова выполняет ту же упаковку.",
        },
        ["Контролёр"],
    )
    by_source = {r["source_id"]: r for r in rows if r["applicable"]}
    assert repeated_action_matches(by_source["s2"], by_source["s1"])
    assert not repeated_action_matches(by_source["s3"], by_source["s1"])


VARIANTS = json.loads(
    (Path(__file__).parent / "fixtures/qa_loop_variants.json").read_text()
)


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_recorded_model_variants_preserve_real_defects_and_reconcile_proven_same_work(
    variant,
):
    from app.bpmn.outline import ProcessOutline, compile_outline
    from app.contracts import verify_plan

    value = VARIANTS[variant]
    c = compile_outline(
        ProcessOutline.model_validate(value["outline"]), value["sources"]
    )
    assert c.warnings == []
    findings = verify_plan(c.plan, c.requirements)
    assert findings == []
    if variant.endswith("verified-1/40_qa_campaign_parallel/0"):
        # Two omitted predicates now have a unique source-anchored position;
        # restoring them must retain the director/manager actor boundary.
        assert any(
            "руководител" in (n.actor or "").lower() and "причин" in n.name.lower()
            for n in c.plan.nodes
        )
        assert any(
            "менеджер" in (n.actor or "").lower() and "уведом" in n.name.lower()
            for n in c.plan.nodes
        )


def test_source_anchored_omissions_are_restored_without_an_extra_model_call(
    monkeypatch,
):
    import app.inference as inference
    import httpx
    from bpmn_fixtures import fixture_layout

    first = VARIANTS["qa-recovery-20261003-verified-1/40_qa_campaign_parallel/0"]
    repaired = VARIANTS["qa-recovery-20261003-verified-1/40_qa_campaign_parallel/1"]
    calls = []

    def respond(request):
        body = json.loads(request.content)
        calls.append(body)
        value = first["outline"] if len(calls) == 1 else repaired["outline"]
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": json.dumps(value, ensure_ascii=False)}}
                ]
            },
        )

    transport = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", transport)
    connector = BpmnConnector(HFProvider("test", model_id="mock-qa-meaning-repair"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    try:
        result = connector.generate({"text": first["sources"]["description"]})
        assert len(calls) == 1 and result["semantic_status"] == "ACCEPTED"
        tasks = [
            n
            for n in result["plan"]["nodes"]
            if n["kind"] in {"task", "userTask", "scriptTask"}
        ]
        assert any(
            "руководител" in (n.get("actor") or "").lower()
            and "причин" in n["name"].lower()
            for n in tasks
        )
        assert any(
            "менеджер" in (n.get("actor") or "").lower()
            and "уведом" in n["name"].lower()
            for n in tasks
        )
        first_request = json.loads(
            calls[0]["messages"][1]["content"].split("\nJSON Schema:")[0]
        )
        assert any(
            row["source_id"] == "s15" and row["applicable"]
            for row in first_request["source_inventory"]
        )
        assert result["semantic_issues"] == []
    finally:
        transport.close()


@pytest.mark.parametrize("supported", [True, False])
def test_omitted_rework_is_added_only_to_a_uniquely_source_confirmed_repeat(supported):
    from app.bpmn.outline import ProcessOutline, compile_outline
    from app.contracts import verify_plan

    value = json.loads(
        (Path(__file__).parent / "fixtures/qa_omitted_rework.json").read_text()
    )
    outline = ProcessOutline.model_validate(value["outline"])
    if not supported:
        outline.blocks[1].source_ids = ["s7"]
    c = compile_outline(outline, value["sources"])
    missing = [
        r for r in c.requirements.items if r.kind == "action" and r.source_id == "s4"
    ]
    owners = [
        n for n in c.plan.nodes if set(n.requirement_ids) & {r.id for r in missing}
    ]
    if supported:
        assert c.warnings == [] and verify_plan(c.plan, c.requirements) == []
        assert len(owners) == 1 and owners[0].actor.casefold() == "контролёр качества"
    else:
        assert owners == []
        assert any(
            f.kind == "missing_action" for f in verify_plan(c.plan, c.requirements)
        )


def test_legacy_generic_failure_is_retryable_without_rewriting_history(client):
    from app.product_store import MESSAGES
    from sqlalchemy import update

    c = client.post("/api/v1/conversations").json()
    client.post(
        "/api/v1/conversations/" + c["id"] + "/turns",
        json={"content": "Хочу описать процесс."},
    )
    c = wait_turn(client, c["id"])
    message = c["messages"][-1]
    jid = message["metadata"]["job_id"]
    store = client.app.state.store
    product = client.app.state.product
    job = store.get(jid)
    payload = job["payload"]
    payload["error"] = {"code": "GENERATION_FAILED", "retryable": False}
    payload.pop("result", None)
    store.save(jid, payload, "failed", "outline", None, job["version"])
    with store.engine.begin() as con:
        raw = (
            con.execute(MESSAGES.select().where(MESSAGES.c.id == message["id"]))
            .mappings()
            .one()
        )
        body = product.vault.decrypt(raw["payload"], "message:" + message["id"])
        body["metadata"]["error"] = payload["error"]
        con.execute(
            update(MESSAGES)
            .where(MESSAGES.c.id == message["id"])
            .values(payload=product.vault.encrypt(body, "message:" + message["id"]))
        )
    shown = client.get("/api/v1/conversations/" + c["id"]).json()
    assert shown["messages"][-1]["metadata"]["error"]["retryable"]
    assert not body["metadata"]["error"]["retryable"]
    assert client.post("/api/v1/jobs/" + jid + "/retry").status_code == 202
    done = wait_turn(client, c["id"])
    assert len([m for m in done["messages"] if m["role"] == "user"]) == 1
    assert len(done["messages"]) == len(c["messages"]) + 1


def test_single_hash_typo_is_rebound_only_with_unique_lexical_actor_and_object_evidence():
    from app.bpmn.outline import ProcessOutline, compile_outline

    sources = {"s1": "Оператор отправляет подтверждение заказчику."}
    aid = next(
        r["action_id"] for r in source_actions(sources, ["Оператор"]) if r["applicable"]
    )
    wrong = aid[:-1] + ("0" if aid[-1] != "0" else "1")
    outline = ProcessOutline(
        process=True,
        title="Подтверждение",
        participants=["Оператор"],
        trigger="Готово",
        trigger_source_ids=["s1"],
        stages=[
            {
                "key": "confirm",
                "name": "Отправка подтверждения заказчику",
                "actor": "Оператор",
                "source_ids": ["s1"],
                "source_action_ids": [wrong],
            }
        ],
        blocks=[{"kind": "action", "stage": "confirm"}],
    )
    compiled = compile_outline(outline, sources)
    assert compiled.warnings == [] and compiled.plan.nodes[0].source_action_ids == [aid]
    outline.stages[0].name = "Регистрация подтверждения заказчику"
    assert compile_outline(outline, sources).warnings
