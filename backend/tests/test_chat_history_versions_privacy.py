"""Manual chat regressions: exact privacy restoration and selectable history."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from app.diagram_state import DiagramEdit, apply_edits, canonical_graph
from app.jobs import JobStore
from app.privacy import PrivacyFilter
from app.product_routes import _composer_answer
from app.product_store import (
    CONVERSATIONS,
    MESSAGES,
    VERSIONS,
    ProductError,
    ProductStore,
)
from sqlalchemy import select, update

XML = (
    Path(__file__).resolve().parents[2] / "examples/generated/fixture.bpmn"
).read_text()
PREFIX = "PII_abcdef12_PERSON_"


def renamed(xml, name):
    activity = next(n for n in canonical_graph(xml)["nodes"] if n["kind"] == "task")
    return apply_edits(
        xml, [DiagramEdit(operation="rename", target_id=activity["id"], name=name)]
    )


def test_numbered_privacy_tokens_restore_whole_values_without_trailing_digits():
    mapping = {PREFIX + str(i): "Исходное имя " + str(i) for i in range(1, 26)}
    privacy = PrivacyFilter(mapping)
    value = " → ".join(mapping)
    assert privacy.restore(value) == " → ".join(mapping.values())
    # A token not present in the local mapping cannot become a guessed name.
    assert privacy.restore(PREFIX + "256") == PREFIX + "256"
    assert privacy.restore("id_" + PREFIX + "1") == "id_" + PREFIX + "1"


def test_restoration_is_single_pass_and_preserves_xml_escaping():
    privacy = PrivacyFilter(
        {PREFIX + "1": PREFIX + "2", PREFIX + "2": 'Иван <Петров> & "Сын"'}
    )
    assert privacy.restore(PREFIX + "1") == PREFIX + "2"
    restored = privacy.restore(
        {
            "assistant_message": PREFIX + "2",
            "bpmn": '<task name="' + PREFIX + "2" + '"/>',
        }
    )
    assert restored["assistant_message"] == 'Иван <Петров> & "Сын"'
    assert (
        restored["bpmn"] == '<task name="Иван &lt;Петров&gt; &amp; &quot;Сын&quot;"/>'
    )


def test_more_than_ten_masked_values_round_trip_without_egress():
    values = ["person" + str(i) + "@example.com" for i in range(1, 23)]
    text = "; ".join(values)

    class Detector:
        def analyze(self, text, **kwargs):
            return [
                SimpleNamespace(
                    start=text.index(value),
                    end=text.index(value) + len(value),
                    score=0.95,
                    entity_type="EMAIL_ADDRESS",
                )
                for value in values
                if value in text
            ]

    privacy = PrivacyFilter(detector=Detector())
    masked = privacy.mask(text)
    assert all(value not in masked for value in values)
    assert len(privacy.mapping) == len(values)
    assert privacy.restore(masked) == text
    assert privacy.restore(privacy.mask(masked)) == text


@pytest.fixture
def history(tmp_path):
    jobs = JobStore(
        "sqlite:///" + str(tmp_path / "history.sqlite3"), str(tmp_path / "key")
    )
    product = ProductStore(jobs)
    uid = product.create_user("history-user", "history-test-password")["id"]
    conversation = product.create_conversation(uid)
    cid = conversation["id"]
    v1 = product.save_manual(cid, uid, XML, None, {"valid": True})
    v2 = product.save_manual(
        cid, uid, renamed(XML, "Вторая версия"), v1, {"valid": True}
    )
    v3 = product.save_manual(
        cid, uid, renamed(XML, "Третья версия"), v2, {"valid": True}
    )
    yield jobs, product, uid, cid, (v1, v2, v3)
    jobs.close()


def test_selecting_old_snapshot_preserves_history_and_next_edit_branches(history):
    jobs, product, uid, cid, (v1, v2, v3) = history
    with jobs.engine.connect() as con:
        before = [
            dict(r)
            for r in con.execute(
                select(VERSIONS).where(VERSIONS.c.conversation_id == cid)
            ).mappings()
        ]
        messages = list(
            con.execute(
                select(MESSAGES.c.id).where(MESSAGES.c.conversation_id == cid)
            ).scalars()
        )
    assert product.restore(cid, uid, v1, v3) == v1
    assert product.restore(cid, uid, v1, v1) == v1
    assert product.save_manual(cid, uid, XML, v1, {"valid": True}) == v1
    selected = product.get_conversation(cid, uid)
    assert selected["current_version_id"] == v1 and len(selected["versions"]) == 3
    with jobs.engine.connect() as con:
        assert before == [
            dict(r)
            for r in con.execute(
                select(VERSIONS).where(VERSIONS.c.conversation_id == cid)
            ).mappings()
        ]
        assert messages == list(
            con.execute(
                select(MESSAGES.c.id).where(MESSAGES.c.conversation_id == cid)
            ).scalars()
        )
    with pytest.raises(ProductError):
        product.save_manual(
            cid, uid, renamed(XML, "Устаревшее изменение"), v3, {"valid": True}
        )
    v4 = product.save_manual(
        cid, uid, renamed(XML, "Изменение первой версии"), v1, {"valid": True}
    )
    branched = product.get_conversation(cid, uid)
    assert len(branched["versions"]) == 4
    assert branched["current_version"]["id"] == v4
    assert branched["current_version"]["version_number"] == 4
    assert branched["current_version"]["parent_version_id"] == v1
    assert ProductStore(jobs).get_conversation(cid, uid)["current_version_id"] == v4


def test_chat_restore_selects_existing_version_and_ai_edit_branches(history):
    jobs, product, uid, cid, (v1, v2, v3) = history

    def submit(base, text):
        return jobs.submit(
            {"text": text},
            admission=lambda con, jid: product.start_turn(
                con, cid, uid, text, base, jid
            ),
        )["id"]

    restore_job = submit(v3, "Открой первую версию")
    with pytest.raises(ProductError):
        product.restore(cid, uid, v2, v3)
    product.finish_turn(
        restore_job,
        {"_restore_version_id": v1, "assistant_message": "Открыта первая версия."},
    )
    selected = product.get_conversation(cid, uid)
    assert selected["current_version_id"] == v1 and len(selected["versions"]) == 3
    assert selected["messages"][-1]["metadata"]["applied_version"] == v1
    edit_job = submit(v1, "Измени первую версию")
    product.finish_turn(
        edit_job,
        {"bpmn": renamed(XML, "Изменение ИИ"), "assistant_message": "Изменено."},
    )
    changed = product.get_conversation(cid, uid)
    assert changed["current_version"]["version_number"] == 4
    assert changed["current_version"]["parent_version_id"] == v1


def test_new_number_uses_max_history_and_selection_checks_owner(history):
    jobs, product, uid, cid, (v1, v2, v3) = history
    with pytest.raises(ProductError) as error:
        product.restore(cid, "another-owner", v1, v3)
    assert error.value.status == 404
    with jobs.engine.begin() as con:
        con.execute(
            update(VERSIONS).where(VERSIONS.c.id == v3).values(version_number=9)
        )
    product.restore(cid, uid, v1, v3)
    product.save_manual(
        cid, uid, renamed(XML, "Следующее изменение"), v1, {"valid": True}
    )
    assert product.get_conversation(cid, uid)["current_version"]["version_number"] == 10


@pytest.mark.parametrize("via_chat", [False, True])
def test_selecting_source_snapshot_restores_its_context_for_further_business_updates(
    history, via_chat
):
    jobs, product, uid, cid, (v1, v2, v3) = history
    initial = "Оператор регистрирует документ. Контролёр проверяет документ."
    later = initial + " Бухгалтер проводит платёж."
    with jobs.engine.begin() as con:
        row = con.execute(
            select(VERSIONS.c.payload).where(VERSIONS.c.id == v1)
        ).scalar_one()
        snapshot = product.vault.decrypt(row, "version:" + v1)
        snapshot.update(process_context=initial, summary="Без платежа")
        con.execute(
            update(VERSIONS)
            .where(VERSIONS.c.id == v1)
            .values(payload=product.vault.encrypt(snapshot, "version:" + v1))
        )
        current = product._conversation(con, cid, uid)
        payload = {k: current[k] for k in ("title", "summary", "process_context")}
        payload.update(
            process_context=later,
            summary="С платежом",
            pending_generation={"text": later},
        )
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == cid)
            .values(payload=product.vault.encrypt(payload, "conversation:" + cid))
        )
    if via_chat:
        job = jobs.submit(
            {"text": "Открой первую версию"},
            admission=lambda con, jid: product.start_turn(
                con, cid, uid, "Открой первую версию", v3, jid
            ),
        )
        product.finish_turn(
            job["id"],
            {
                "_restore_version_id": v1,
                "assistant_message": "Открыта первая версия.",
                "summary": "С платежом",
                "process_context": later,
                "_pending_generation": {"text": later},
            },
        )
    else:
        product.restore(cid, uid, v1, v3)
    selected = product.get_conversation(cid, uid, internal=True)
    assert selected["process_context"] == initial
    assert selected["summary"] == "Без платежа"
    assert selected["pending_generation"] is None


def test_bound_answers_remain_available_after_recent_message_window(
    client, monkeypatch
):
    import app.main as main

    conversation = client.post("/api/v1/conversations").json()
    cid = conversation["id"]
    with main.app.state.product.engine.begin() as con:
        for i in range(12):
            main.app.state.product._message(
                con,
                cid,
                "user",
                "",
                {
                    "answers": [
                        {
                            "id": "q" + str(i),
                            "question": "Кто выполняет действие " + str(i) + "?",
                            "answer": "Исполнитель " + str(i),
                        }
                    ]
                },
            )
            main.app.state.product._message(con, cid, "assistant", "Ответ сохранён.")
        main.app.state.product._message(
            con,
            cid,
            "assistant",
            "Уточните исполнителя.",
            {
                "questions": [
                    {
                        "id": "current",
                        "question": "Кто подписывает документ?",
                        "options": ["Директор"],
                    }
                ]
            },
        )
    captured = []

    def submit(state, *args):
        captured.append(state)
        return {"id": "queued-test-job", "status": "queued"}

    monkeypatch.setattr(main.app.state.store, "submit", submit)
    response = client.post(
        "/api/v1/conversations/" + cid + "/turns",
        json={"answers": {"current": "Директор"}},
    )
    assert response.status_code == 202, response.text
    context = captured[0]["conversation_turn"]
    assert len(context["messages"]) == 10
    assert len(context["answered_question_history"]) == 13
    assert context["answered_question_history"][0]["answer"] == "Исполнитель 0"
    assert context["answered_question_history"][-1] == {
        "id": "current",
        "question": "Кто подписывает документ?",
        "answer": "Директор",
    }


@pytest.mark.parametrize(
    "answer, expected",
    [
        ("HR", True),
        ("Финансист", True),
        ("Специалист по закупкам", True),
        ("Система", True),
        ("  директор. ", True),
        ("Сделай уже схему", False),
        ("Где мы остановились?", False),
        ("ладно неважно", False),
        ("Я люблю кофе", False),
        ("Менеджер получает документы и передаёт их директору.", False),
    ],
)
def test_only_unambiguous_composer_replies_bind_actor_question(answer, expected):
    question = {
        "id": "actor",
        "question": "Кто инициирует процесс?",
        "options": ["Директор", "Менеджер"],
    }
    assert _composer_answer(answer.strip(), question) is expected


def test_role_reply_is_not_bound_to_question_about_next_action():
    assert not _composer_answer(
        "Финансист",
        {"question": "Какое действие следует дальше?", "options": ["Проверка"]},
    )
    assert _composer_answer(
        "проверка",
        {"question": "Какое действие следует дальше?", "options": ["Проверка"]},
    )


def test_free_composer_role_is_persisted_with_question_binding(client, monkeypatch):
    import app.main as main

    conversation = client.post("/api/v1/conversations").json()
    cid = conversation["id"]
    question = {
        "id": "actor",
        "question": "Кто инициирует процесс?",
        "options": ["Менеджер"],
    }
    with main.app.state.product.engine.begin() as con:
        main.app.state.product._message(
            con, cid, "assistant", "Уточните инициатора.", {"questions": [question]}
        )
    captured = []

    def submit(state, *args):
        captured.append(state)
        with main.app.state.product.engine.begin() as con:
            args[-1](con, "queued-test-job")
        return {"id": "queued-test-job", "status": "queued"}

    monkeypatch.setattr(main.app.state.store, "submit", submit)
    response = client.post(
        "/api/v1/conversations/" + cid + "/turns", json={"content": "HR"}
    )
    assert response.status_code == 202, response.text
    assert captured[0]["text"] == "HR"
    assert captured[0]["conversation_turn"]["answers"] == {"actor": "HR"}
    with main.app.state.product.engine.connect() as con:
        row = (
            con.execute(
                select(MESSAGES).where(
                    MESSAGES.c.conversation_id == cid, MESSAGES.c.role == "user"
                )
            )
            .mappings()
            .one()
        )
        saved = main.app.state.product.vault.decrypt(
            row["payload"], "message:" + row["id"]
        )
    assert saved["content"] == ""
    assert saved["metadata"]["answers"] == [
        {"id": "actor", "question": question["question"], "answer": "HR"}
    ]


def test_selected_snapshot_answer_history_excludes_future_branch_answers(
    client, monkeypatch
):
    import app.main as main

    product = main.app.state.product
    uid = client.test_user["id"]
    cid = client.post("/api/v1/conversations").json()["id"]
    original_answer = {
        "id": "actor",
        "question": "Кто проверяет?",
        "answer": "Контролёр",
    }
    later_answer = {"id": "actor", "question": "Кто проверяет?", "answer": "Бухгалтер"}
    with product.engine.begin() as con:
        v1 = product._new_version(
            con,
            product._conversation(con, cid, uid),
            {"bpmn": XML, "answered_question_history": [original_answer]},
            "ai",
        )
        product._message(con, cid, "user", "", {"answers": [later_answer]})
        v2 = product._new_version(
            con,
            product._conversation(con, cid, uid),
            {
                "bpmn": renamed(XML, "Позднее изменение"),
                "answered_question_history": [later_answer],
            },
            "ai",
        )
        product._message(
            con,
            cid,
            "assistant",
            "Кто проверяет?",
            {
                "questions": [
                    {
                        "id": "old",
                        "question": "Кто проверяет?",
                        "options": ["Бухгалтер"],
                    }
                ]
            },
        )
    product.restore(cid, uid, v1, v2)
    # Renaming must preserve the answer cutoff established by selection.
    product.rename(cid, uid, "Исходный процесс")
    stale = client.post(
        "/api/v1/conversations/" + cid + "/turns",
        json={"base_version_id": v1, "answers": {"old": "Бухгалтер"}},
    )
    assert stale.status_code == 409
    new_answer = {
        "id": "new",
        "question": "Кто получает документ?",
        "answer": "Менеджер",
    }
    with product.engine.begin() as con:
        product._message(con, cid, "user", "", {"answers": [new_answer]})
        product._message(con, cid, "assistant", "Ответ сохранён.")
    captured = []
    monkeypatch.setattr(
        main.app.state.store,
        "submit",
        lambda state, *args: captured.append(state)
        or {"id": "queued-test-job", "status": "queued"},
    )
    response = client.post(
        "/api/v1/conversations/" + cid + "/turns",
        json={
            "base_version_id": v1,
            "content": "Дальше менеджер подписывает документ.",
        },
    )
    assert response.status_code == 202, response.text
    assert captured[0]["conversation_turn"]["answered_question_history"] == [
        original_answer,
        new_answer,
    ]


def test_manual_snapshot_retains_its_context_and_excludes_discarded_future_answers(
    client, monkeypatch
):
    import app.main as main

    product = main.app.state.product
    uid = client.test_user["id"]
    cid = client.post("/api/v1/conversations").json()["id"]
    initial = "Оператор регистрирует документ. Контролёр проверяет документ."
    original_answer = {
        "id": "actor",
        "question": "Кто проверяет?",
        "answer": "Контролёр",
    }
    future_answer = {"id": "actor", "question": "Кто проверяет?", "answer": "Бухгалтер"}
    with product.engine.begin() as con:
        payload = {
            "title": "Процесс",
            "summary": "Исходная ветка",
            "process_context": initial,
            "pending_generation": {"text": initial, "outline": {"stale": True}},
        }
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == cid)
            .values(payload=product.vault.encrypt(payload, "conversation:" + cid))
        )
        product._message(con, cid, "user", "", {"answers": [original_answer]})
    manual = product.save_manual(cid, uid, XML, None, {"valid": True})
    saved = product.get_conversation(cid, uid, True)
    assert saved["current_version"]["process_context"] == initial
    assert saved["current_version"]["summary"] == "Исходная ветка"
    assert saved["current_version"]["answered_question_history"] == [original_answer]
    assert saved["pending_generation"] is None
    with product.engine.begin() as con:
        payload.update(
            process_context=initial + " Бухгалтер проводит платёж.",
            summary="Поздняя ветка",
        )
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == cid)
            .values(payload=product.vault.encrypt(payload, "conversation:" + cid))
        )
        product._message(con, cid, "user", "", {"answers": [future_answer]})
    newer = product.save_manual(
        cid, uid, renamed(XML, "Поздняя схема"), manual, {"valid": True}
    )
    product.restore(cid, uid, manual, newer)
    captured = []
    monkeypatch.setattr(
        main.app.state.store,
        "submit",
        lambda state, *args: captured.append(state)
        or {"id": "queued-test-job", "status": "queued"},
    )
    response = client.post(
        "/api/v1/conversations/" + cid + "/turns",
        json={
            "base_version_id": manual,
            "content": "Дальше менеджер подписывает документ.",
        },
    )
    assert response.status_code == 202, response.text
    context = captured[0]["conversation_turn"]
    assert context["process_context"] == initial
    assert context["summary"] == "Исходная ветка"
    assert context["answered_question_history"] == [original_answer]


def test_legacy_snapshot_without_embedded_answers_excludes_future_branch_after_restore(
    client, monkeypatch
):
    import app.main as main

    product = main.app.state.product
    uid = client.test_user["id"]
    cid = client.post("/api/v1/conversations").json()["id"]
    original_answer = {
        "id": "actor",
        "question": "Кто проверяет?",
        "answer": "Контролёр",
    }
    future_answer = {"id": "actor", "question": "Кто проверяет?", "answer": "Бухгалтер"}
    new_answer = {"id": "recipient", "question": "Кто получает?", "answer": "Менеджер"}
    with product.engine.begin() as con:
        product._message(con, cid, "user", "", {"answers": [original_answer]})
        old = product._new_version(
            con, product._conversation(con, cid, uid), {"bpmn": XML}, "manual"
        )
        snapshot = product._version(con, old, cid)
        snapshot.pop("answered_question_history")
        snapshot.pop("summary")
        snapshot.pop("process_context")
        con.execute(
            update(VERSIONS)
            .where(VERSIONS.c.id == old)
            .values(
                payload=product.vault.encrypt(
                    {k: v for k, v in snapshot.items() if k not in VERSIONS.c},
                    "version:" + old,
                )
            )
        )
        product._message(con, cid, "user", "", {"answers": [future_answer]})
        newer = product._new_version(
            con,
            product._conversation(con, cid, uid),
            {
                "bpmn": renamed(XML, "Поздняя схема"),
                "process_context": "Бухгалтер проводит платёж.",
                "summary": "Поздняя ветка",
            },
            "ai",
        )
        current = product._conversation(con, cid, uid)
        payload = {k: current.get(k) for k in ("title", "summary", "process_context")}
        payload.update(
            process_context="Бухгалтер проводит платёж.", summary="Поздняя ветка"
        )
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == cid)
            .values(payload=product.vault.encrypt(payload, "conversation:" + cid))
        )
    product.restore(cid, uid, old, newer)
    with product.engine.begin() as con:
        product._message(con, cid, "user", "", {"answers": [new_answer]})
        product._message(con, cid, "assistant", "Ответ сохранён.")
    captured = []
    monkeypatch.setattr(
        main.app.state.store,
        "submit",
        lambda state, *args: captured.append(state)
        or {"id": "queued-test-job", "status": "queued"},
    )
    response = client.post(
        "/api/v1/conversations/" + cid + "/turns",
        json={"base_version_id": old, "content": "Добавь действие после проверки."},
    )
    assert response.status_code == 202, response.text
    context = captured[0]["conversation_turn"]
    assert context["answered_question_history"] == [original_answer, new_answer]
    assert "Бухгалтер" not in context["process_context"]
    assert context["summary"] != "Поздняя ветка"


def test_layout_snapshot_includes_answers_received_since_prior_version(history):
    from bpmn_fixtures import fixture_layout
    from lxml import etree

    jobs, product, uid, cid, (v1, v2, v3) = history
    answer = {"id": "recipient", "question": "Кто получает?", "answer": "Менеджер"}
    with jobs.engine.begin() as con:
        product._message(con, cid, "user", "", {"answers": [answer]})
    current = product.get_conversation(cid, uid)["current_version"]
    root = etree.fromstring(fixture_layout(current["bpmn"]).encode())
    bounds = root.find(".//{http://www.omg.org/spec/DD/20100524/DC}Bounds")
    bounds.set("x", str(float(bounds.get("x")) + 10))
    version = product.save_manual(
        cid, uid, etree.tostring(root, encoding="unicode"), v3, {"valid": True}
    )
    saved = product.get_conversation(cid, uid)["current_version"]
    assert saved["id"] == version
    assert answer in saved["answered_question_history"]
