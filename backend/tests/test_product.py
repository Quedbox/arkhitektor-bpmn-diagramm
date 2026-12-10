"""Auth isolation, durable conversations, editor authority and bounded chat changes."""

import json
import time
from pathlib import Path

import httpx
import pytest
from app.connector import BpmnConnector
from app.diagram_state import (
    BPMN,
    NS,
    DiagramEdit,
    apply_edits,
    canonical_graph,
    fingerprints,
    parse,
)
from app.product_store import SESSIONS, USERS, ProductStore
from app.provider import FixtureProvider, HFProvider
from auth_helpers import sign_in
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_connector import fixture_layout

ROOT = Path(__file__).resolve().parents[2]
XML = (ROOT / "examples/generated/fixture.bpmn").read_text()


def wait_turn(client, cid):
    for _ in range(160):
        c = client.get("/api/v1/conversations/" + cid).json()
        if not c["active_job_id"]:
            return c
        time.sleep(0.025)
    pytest.fail("Conversation did not finish")


def turn(client, c, content):
    r = client.post(
        "/api/v1/conversations/" + c["id"] + "/turns",
        json={"content": content, "base_version_id": c["current_version_id"]},
    )
    assert r.status_code == 202, r.text
    return wait_turn(client, c["id"])


def test_auth_owner_admin_disabled_reset_and_no_signup(client):
    import app.main as main

    anonymous = TestClient(main.app)
    anonymous.headers["X-BPMN-Client"] = "web"
    assert anonymous.get("/api/v1/conversations").status_code == 401
    assert (
        anonymous.post("/api/v1/bpmn/generate", json={"text": "Process"}).status_code
        == 401
    )
    assert anonymous.post("/api/v1/auth/register", json={}).status_code in {401, 404}
    created = client.post(
        "/api/v1/admin/users",
        json={"username": "second", "password": "second-account-test"},
    )
    assert created.status_code == 201
    second = TestClient(main.app)
    second.headers["X-BPMN-Client"] = "web"
    assert (
        second.post(
            "/api/v1/auth/login",
            json={"username": "second", "password": "second-account-test"},
        ).status_code
        == 200
    )
    assert second.get("/api/v1/admin/users").status_code == 403
    assert (
        second.post(
            "/api/v1/admin/users",
            json={"username": "hack", "password": "hacker-test-pass"},
        ).status_code
        == 403
    )
    c = client.post("/api/v1/conversations").json()
    cid = c["id"]
    assert second.get("/api/v1/conversations/" + cid).status_code == 404
    assert (
        second.patch(
            "/api/v1/conversations/" + cid, json={"title": "steal"}
        ).status_code
        == 404
    )
    assert second.delete("/api/v1/conversations/" + cid).status_code == 404
    assert (
        second.post(
            "/api/v1/conversations/" + cid + "/editor",
            json={"bpmn": XML, "base_version_id": None},
        ).status_code
        == 404
    )
    uid = created.json()["id"]
    assert (
        client.patch(
            "/api/v1/admin/users/" + uid, json={"password": "new-password-test"}
        ).status_code
        == 200
    )
    assert second.get("/api/v1/auth/me").status_code == 401
    assert (
        second.post(
            "/api/v1/auth/login",
            json={"username": "second", "password": "second-account-test"},
        ).status_code
        == 401
    )
    assert (
        second.post(
            "/api/v1/auth/login",
            json={"username": "second", "password": "new-password-test"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            "/api/v1/admin/users/" + uid, json={"is_active": False}
        ).status_code
        == 200
    )
    assert second.get("/api/v1/auth/me").status_code == 401
    assert (
        second.post(
            "/api/v1/auth/login",
            json={"username": "second", "password": "new-password-test"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/conversations", headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/conversations", headers={"Sec-Fetch-Site": "cross-site"}
        ).status_code
        == 403
    )
    cookie = client.cookies.get("bpmn_session")
    assert cookie and "bpmn_session" not in client.get("/api/v1/auth/me").text
    with main.app.state.store.engine.connect() as con:
        row = con.execute(select(USERS).where(USERS.c.id == uid)).mappings().one()
        assert row["password_hash"].startswith("scrypt$")
        assert cookie not in json.dumps(
            [dict(r) for r in con.execute(select(SESSIONS)).mappings()]
        )
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401


def test_progressive_chat_persistence_manual_versions_restore_and_job_isolation(client):
    import app.main as main

    c = client.post("/api/v1/conversations").json()
    c = turn(client, c, "Хочу описать процесс согласования командировки.")
    assert c["current_version"] is None and c["messages"][-1]["metadata"]["questions"]
    c = turn(
        client,
        c,
        "Участвуют сотрудник и руководитель. Сотрудник создаёт заявку. Руководитель рассматривает её. Если согласен — утверждает, иначе указывает причину отказа.",
    )
    assert c["current_version"] and len(c["versions"]) == 1
    v1 = c["current_version_id"]
    c = turn(client, c, "Спасибо")
    assert c["current_version_id"] == v1
    graph = canonical_graph(c["current_version"]["bpmn"])
    activity = next(
        n for n in graph["nodes"] if n["kind"] in {"task", "userTask", "scriptTask"}
    )
    xml = apply_edits(
        c["current_version"]["bpmn"],
        [
            DiagramEdit(
                operation="assign_actor", target_id=activity["id"], actor="Директор"
            )
        ],
    )
    # XML without DI is laid out by the real adapter path (local deterministic mock).
    r = client.post(
        "/api/v1/conversations/" + c["id"] + "/editor",
        json={"bpmn": xml, "base_version_id": v1},
    )
    assert r.status_code == 200, r.text
    c = r.json()
    manual = c["current_version_id"]
    assert manual != v1 and c["versions"][0]["source"] == "manual"
    r = client.post(
        "/api/v1/conversations/" + c["id"] + "/editor",
        json={"bpmn": c["current_version"]["bpmn"], "base_version_id": manual},
    )
    assert r.json()["current_version_id"] == manual
    c = turn(client, c, "Добавь после этого уведомление.")
    assert len(c["versions"]) == 3
    assert (
        next(
            n
            for n in canonical_graph(c["current_version"]["bpmn"])["nodes"]
            if n["id"] == activity["id"]
        )["actor"]
        == "Директор"
    )
    jid = c["messages"][-1]["metadata"]["job_id"]
    other = TestClient(main.app)
    sign_in(other, "otheruser", "user")
    assert other.get("/api/v1/jobs/" + jid).status_code == 404
    assert other.delete("/api/v1/jobs/" + jid).status_code == 404
    r = client.post(
        "/api/v1/conversations/" + c["id"] + "/versions/" + v1 + "/restore",
        json={"base_version_id": c["current_version_id"]},
    )
    assert r.status_code == 200
    c = r.json()
    assert len(c["versions"]) == 3 and c["current_version_id"] == v1
    assert c["current_version"]["parent_version_id"] is None
    # TTL/ack of the job does not affect persisted messages/versions.
    assert client.delete("/api/v1/jobs/" + jid).status_code == 204
    saved = main.app.state.product.get_conversation(c["id"], client.test_user["id"])
    assert len(saved["versions"]) == 3 and len(saved["messages"]) >= 7
    # A new store instance/re-login reads the same durable state.
    assert (
        ProductStore(main.app.state.store).get_conversation(
            c["id"], client.test_user["id"]
        )["current_version_id"]
        == c["current_version_id"]
    )
    assert (
        client.post(
            "/api/v1/conversations/" + c["id"] + "/editor",
            json={"bpmn": XML, "base_version_id": manual},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            "/api/v1/conversations/" + c["id"], json={"title": "Мой процесс"}
        ).status_code
        == 204
    )
    assert client.get("/api/v1/conversations").json()[0]["title"] == "Мой процесс"
    assert (
        client.post(
            "/api/v1/conversations/" + c["id"] + "/review",
            json={"base_version_id": c["current_version_id"]},
        ).status_code
        == 202
    )
    reviewed = wait_turn(client, c["id"])
    assert len(reviewed["versions"]) == 3 and reviewed["status"] == "needs_review"
    assert client.delete("/api/v1/conversations/" + c["id"]).status_code == 204
    assert client.get("/api/v1/conversations/" + c["id"]).status_code == 404


def test_hash_distinguishes_layout_actor_label_and_flow():
    semantic, layout = fingerprints(XML)
    root = parse(XML)
    bounds = root.find(".//{http://www.omg.org/spec/DD/20100524/DC}Bounds")
    bounds.set("x", str(float(bounds.get("x")) + 50))
    from lxml import etree as ET

    moved = ET.tostring(root, encoding="unicode")
    assert fingerprints(moved)[0] == semantic and fingerprints(moved)[1] != layout
    activity = next(n for n in canonical_graph(XML)["nodes"] if n["kind"] == "task")
    renamed = apply_edits(
        XML,
        [DiagramEdit(operation="rename", target_id=activity["id"], name="Новое имя")],
    )
    assert fingerprints(renamed)[0] != semantic
    assigned = apply_edits(
        XML,
        [
            DiagramEdit(
                operation="assign_actor",
                target_id=activity["id"],
                actor="Новый исполнитель",
            )
        ],
    )
    assert fingerprints(assigned)[0] != semantic


def test_hash_ignores_serialization_metadata_and_preserves_extensions():
    from lxml import etree as ET

    root = parse(XML)
    root.set("exporter", "bpmn-js")
    root.set("exporterVersion", "18.16")
    process = root.find("b:process", NS)
    for child in list(process):
        process.remove(child)
        process.insert(0, child)
    for bounds in root.findall(".//{http://www.omg.org/spec/DD/20100524/DC}Bounds"):
        for key in ("x", "y", "width", "height"):
            bounds.set(key, str(float(bounds.get(key))))
    assert fingerprints(ET.tostring(root, encoding="unicode")) == fingerprints(XML)
    ext = ET.SubElement(process, "{" + BPMN + "}extensionElements")
    ET.SubElement(ext, "{urn:custom}incoming").text = "Opaque user data"
    first = fingerprints(ET.tostring(root, encoding="unicode"))
    ext[0].text = "Changed opaque data"
    assert fingerprints(ET.tostring(root, encoding="unicode"))[0] != first[0]


def test_scoped_branch_insert_preserves_positive_branch_ids_and_conditions():
    graph = canonical_graph(XML)
    xor = next(n for n in graph["nodes"] if n["kind"] == "exclusiveGateway")
    flow = next(f for f in graph["flows"] if f["source"] == xor["id"])
    edited = apply_edits(
        XML,
        [
            DiagramEdit(
                operation="insert_on_flow",
                target_id=flow["id"],
                name="Записать результат",
                actor="Сотрудник",
            )
        ],
    )
    after = canonical_graph(edited)
    new = next(
        n for n in after["nodes"] if n["id"] not in {n["id"] for n in graph["nodes"]}
    )
    newflow = next(f for f in after["flows"] if f["id"] == flow["id"])
    assert newflow["condition"] == flow["condition"] and newflow["target"] == new["id"]
    assert all(f in after["flows"] for f in graph["flows"] if f["id"] != flow["id"])
    assert all(n in after["nodes"] for n in graph["nodes"])


def test_turn_uses_actual_manual_state_and_masks_transport(monkeypatch):
    import app.inference as inference
    from app.conversation_engine import execute_turn

    graph = canonical_graph(XML)
    node = next(n for n in graph["nodes"] if n["kind"] == "task")
    manual = apply_edits(
        XML,
        [DiagramEdit(operation="assign_actor", target_id=node["id"], actor="Director")],
    )
    seen = []

    def respond(request):
        body = json.loads(request.content)
        seen.append(body)
        context = json.loads(body["messages"][1]["content"].split("\nJSON Schema:")[0])
        assert (
            next(n for n in context["current_graph"]["nodes"] if n["id"] == node["id"])[
                "actor"
            ]
            == "Director"
        )
        answer = {
            "assistant_message": "Добавлено уведомление.",
            "summary": "Исполнитель Director.",
            "title": "Process",
            "ready_for_diagram": False,
            "questions": [],
            "edits": [
                {
                    "operation": "insert_after",
                    "target_id": node["id"],
                    "name": "Notify",
                    "actor": None,
                    "other_id": None,
                    "condition": None,
                    "exit_condition": None,
                }
            ],
            "restore_version_number": None,
        }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": json.dumps(answer)},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    transport = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", transport)
    connector = BpmnConnector(HFProvider("mock-secret", model_id="mock-product"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    state = {
        "text": "Add notification for ivan@example.com.",
        "conversation_turn": {
            "current_version": {"bpmn": manual},
            "summary": "",
            "process_context": "Old source: accountant reviews",
            "messages": [],
        },
    }
    try:
        result = execute_turn(connector, state, lambda stage: None)
        assert result["validation"]["valid"]
        assert (
            next(
                n
                for n in canonical_graph(result["bpmn"])["nodes"]
                if n["id"] == node["id"]
            )["actor"]
            == "Director"
        )
        assert len(seen) == 1 and "ivan@example.com" not in json.dumps(seen)
    finally:
        transport.close()


def test_expired_job_releases_chat_and_missing_key_fails_closed(tmp_path):
    from app.jobs import JOBS, JobStore
    from sqlalchemy import delete, update

    key = tmp_path / "key"
    url = "sqlite:///" + str(tmp_path / "db.sqlite3")
    jobs = JobStore(url, str(key))
    product = ProductStore(jobs)
    uid = product.create_user("expiry-user", "expiry-test-password")["id"]
    c = product.create_conversation(uid)
    job = jobs.submit(
        {"text": "Synthetic turn"},
        admission=lambda con, jid: product.start_turn(
            con, c["id"], uid, "Synthetic turn", None, jid
        ),
    )
    with jobs.engine.begin() as con:
        con.execute(update(JOBS).where(JOBS.c.id == job["id"]).values(expires=0))
    reopened = product.get_conversation(c["id"], uid)
    assert reopened["active_job_id"] is None
    assert (
        len(reopened["messages"]) == 2
        and "истёк" in reopened["messages"][-1]["content"]
    )
    with jobs.engine.begin() as con:
        con.execute(delete(JOBS))
    jobs.close()
    key.rename(tmp_path / "retained-key")
    with pytest.raises(RuntimeError, match="ENCRYPTION_KEY_MISSING"):
        JobStore(url, str(key))


def test_publication_and_retry_are_atomic_and_stale_worker_cannot_publish(tmp_path):
    from app.jobs import JobStore, QueueError

    jobs = JobStore("sqlite:///" + str(tmp_path / "db.sqlite3"), str(tmp_path / "key"))
    product = ProductStore(jobs)
    uid = product.create_user("atomic-user", "atomic-test-password")["id"]
    c = product.create_conversation(uid)
    job = jobs.submit(
        {"text": "Synthetic turn"},
        admission=lambda con, jid: product.start_turn(
            con, c["id"], uid, "Synthetic turn", None, jid
        ),
    )
    claimed = jobs.claim("worker")
    result = {
        "status": "completed",
        "bpmn": XML,
        "review_status": "draft",
        "request_id": job["id"],
        "assistant_message": "Saved",
    }
    state = {**claimed["payload"], "result": result}
    with pytest.raises(QueueError):
        product.finish_turn(job["id"], result, "stale-worker", state)
    assert product.get_conversation(c["id"], uid)["current_version_id"] is None
    product.finish_turn(job["id"], result, "worker", state)
    assert (
        jobs.get(job["id"])["status"] == "completed"
        and len(product.get_conversation(c["id"], uid)["versions"]) == 1
    )

    def admission(con):
        product.resume_turn(job["id"], uid, con)

    with pytest.raises(QueueError):
        jobs.save(
            job["id"],
            state,
            "queued",
            "queued",
            expected_version=-1,
            admission=admission,
        )
    assert product.get_conversation(c["id"], uid)["active_job_id"] is None
    jobs.save(
        job["id"],
        state,
        "queued",
        "queued",
        expected_version=jobs.get(job["id"])["version"],
        admission=admission,
    )
    assert (
        product.get_conversation(c["id"], uid)["active_job_id"] == job["id"]
        and jobs.get(job["id"])["status"] == "queued"
    )
    jobs.close()


def test_acknowledgement_never_replays_previous_edits():
    from app.conversation_engine import execute_turn

    connector = BpmnConnector(FixtureProvider())
    state = {
        "text": "Спасибо!",
        "conversation_turn": {
            "current_version": {"bpmn": XML},
            "summary": "Added notification",
            "messages": [{"role": "user", "content": "Add notification"}],
        },
    }
    result = execute_turn(
        connector, state, lambda stage: pytest.fail("Acknowledgement must not generate")
    )
    assert not result.get("bpmn") and not result.get("edits")


def test_partial_clarification_does_not_copy_one_answer_to_all_questions():
    from app.contracts import Question
    from app.conversation_engine import execute_turn

    qs = [
        Question(
            requirement_id="r" + str(i),
            field="actor",
            question="Who performs action " + str(i) + "?",
            options=["Agent", "Manager"],
            quote="A stated action",
            impact="Actor changes route",
        )
        for i in range(1, 3)
    ]
    first = qs[0].public()["id"]
    second = qs[1].public()["id"]
    state = {
        "text": "Agent",
        "conversation_turn": {
            "current_version": None,
            "process_context": "Process context",
            "pending_generation": {
                "questions_internal": [q.model_dump() for q in qs],
                "text": "Process",
            },
            "answers": {first: "Agent"},
        },
    }
    result = execute_turn(
        BpmnConnector(HFProvider("mock-secret", model_id="mock-product")),
        state,
        lambda stage: pytest.fail("Partial clarification must not generate"),
    )
    assert [q["id"] for q in result["questions"]] == [second]
    assert result["_pending_generation"]["chat_answers"] == {first: "Agent"}
