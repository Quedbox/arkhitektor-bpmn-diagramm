"""Release regressions: real contracts and transport mocks, never live inference."""

import json
import re
from types import SimpleNamespace

import httpx
import pytest
from app.bpmn.coverage import coverage_report, source_actions
from app.bpmn.motifs import analyze_tokens
from app.bpmn.planning import ProcessPlan, compile_plan
from app.bpmn.validation import validate_bpmn_acceptance
from app.bpmn.xml_export import export_semantic_xml
from app.connector import BpmnConnector
from app.contracts import (
    Audit,
    Question,
    Requirement,
    Requirements,
    gate_questions,
    verify_plan,
)
from app.inference import InferenceSession
from app.provider import HFProvider, ProviderError
from bpmn_fixtures import fixture_layout


def single(
    source="Руководитель рассматривает служебную записку.",
    label="Рассмотреть служебную записку",
):
    reqs = Requirements(
        process=True,
        participants=["руководитель подразделения"],
        items=[
            Requirement(
                id="r1",
                kind="action",
                text=label,
                actor="руководитель подразделения",
                source_id="s1",
                quote=source,
            ),
            Requirement(
                id="r2",
                kind="outcome",
                text="Завершение",
                source_id="s2",
                quote="Процесс завершается.",
            ),
        ],
    )
    plan = ProcessPlan(
        title="Test",
        start_event="Начало",
        start_evidence=source,
        lanes=reqs.participants,
        nodes=[
            dict(
                id="work",
                name=label,
                kind="task",
                actor=reqs.participants[0],
                evidence=[source],
                requirement_ids=["r1"],
            ),
            dict(
                id="end",
                name="Завершение",
                kind="endEvent",
                evidence=["Процесс завершается."],
                requirement_ids=["r2"],
            ),
        ],
        flows=[
            dict(source="start", target="work", evidence=source),
            dict(source="work", target="end", evidence=source),
        ],
    )
    return plan, reqs, {"s1": source, "s2": "Процесс завершается."}


@pytest.mark.parametrize(
    "source,label",
    [
        (
            "Руководитель рассматривает служебную записку.",
            "Рассмотреть служебную записку",
        ),
        (
            "После этого руководитель утверждает служебную записку.",
            "Утвердить служебную записку",
        ),
        (
            "После регистрации специалист передаёт счёт бухгалтеру.",
            "Передать счёт бухгалтеру",
        ),
    ],
)
def test_finite_infinitive_coverage(source, label):
    plan, reqs, sources = single(source, label)
    actor = "специалист" if "специалист" in source else "руководитель подразделения"
    reqs.participants = [actor]
    reqs.items[0].actor = actor
    plan.lanes = [actor]
    plan.nodes[0].actor = actor
    report = coverage_report(plan, reqs, compile_plan(plan), sources)
    assert report["complete"], [(r["status"], r["reason"]) for r in report["records"]]


def test_dictionary_verb_is_not_discarded_by_dependency_tagging():
    rows = source_actions(
        {"s1": "После регистрации специалист передаёт счёт бухгалтеру."}, ["специалист"]
    )
    assert any(r["applicable"] and r["normalized_action"] == "передать" for r in rows)


def test_source_inventory_identifiers_are_stable_and_unique():
    src = {"s1": "Специалист получает счёт, проверяет позиции и регистрирует документ."}
    first = source_actions(src, ["специалист"])
    second = source_actions(src, ["специалист"])
    assert [r["action_id"] for r in first] == [r["action_id"] for r in second]
    assert len({r["action_id"] for r in first}) == len(first)


def test_unknown_interrupted_call_requires_explicit_retry(monkeypatch):
    import app.inference as inference

    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: pytest.fail("Unexpected retry"))
    )
    monkeypatch.setattr(inference, "CLIENT", client)
    from app.connector import ConnectorError

    try:
        with pytest.raises(ConnectorError, match="INFERENCE_INTERRUPTED"):
            BpmnConnector(HFProvider("test", model_id="mock-interrupted")).generate(
                {"text": "Operator reviews request.", "inference_pending": True}
            )
    finally:
        client.close()


def test_retryable_draft_keeps_checkpoint_and_attempt_history(monkeypatch, tmp_path):
    import app.main as main
    from app.provider import FixtureProvider
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("DATA_ENCRYPTION_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("EMBEDDED_WORKER", "false")
    monkeypatch.setattr(main, "connector", BpmnConnector(FixtureProvider()))
    plan, reqs, sources = single()
    payload = {
        "text": " ".join(sources.values()),
        "requirements": reqs.model_dump(),
        "plan": plan.model_dump(),
        "stage": "audit_1",
        "inference_pending": False,
        "calls": 4,
        "tokens": 30,
        "attempts": [{"code": "MODEL_REQUEST_FAILED", "calls": 4}],
        "result": {"status": "completed", "review_status": "draft", "retryable": True},
    }
    with TestClient(main.app) as client:
        from auth_helpers import sign_in

        sign_in(client)
        store = main.app.state.store
        job = store.submit(payload)
        store.save(job["id"], payload, "completed", "completed")
        main.app.state.product.access_job(job["id"], client.test_user["id"])
        assert client.post("/api/v1/jobs/" + job["id"] + "/retry").status_code == 202
        saved = store.get(job["id"])
        assert saved["status"] == "queued" and saved["stage"] == "audit_1"
        value = saved["payload"]
        assert (
            "result" not in value
            and value["plan"] == payload["plan"]
            and value["requirements"] == payload["requirements"]
        )
        assert value["calls"] == 0 and value["operation_history"][0]["calls"] == 4
        assert (
            value["operation_history"][0]["attempts"][0]["code"]
            == "MODEL_REQUEST_FAILED"
        )
        assert client.post("/api/v1/jobs/" + job["id"] + "/retry").status_code == 409


def test_call_budget_counts_format_fallback_without_eleventh_request(monkeypatch):
    import app.inference as inference

    posts = []
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: (posts.append(1) or httpx.Response(400))
        )
    )
    monkeypatch.setattr(inference, "CLIENT", client)
    session = InferenceSession(HFProvider("test", model_id="mock-budget"))
    session.calls = 9
    try:
        with pytest.raises(ProviderError, match="MODEL_CALL_BUDGET_EXCEEDED"):
            session.complete("Extract", {}, Requirements)
        assert session.calls == 10 and len(posts) == 1
    finally:
        client.close()


def test_cache_excludes_answers_and_worker_presence_expires(tmp_path, monkeypatch):
    import app.jobs as module
    from app.jobs import JOBS, JobStore
    from sqlalchemy import select, update

    store = JobStore(
        "sqlite:///" + str(tmp_path / "jobs.sqlite3"), key_path=tmp_path / "key"
    )
    try:
        assert not store.workers_ready()
        store.worker_seen("worker")
        assert store.workers_ready()
        now = module.time.time()
        monkeypatch.setattr(module.time, "time", lambda: now + 61)
        assert not store.workers_ready()
        first = store.submit({"text": "same"}, fingerprint="shared")
        store.save(
            first["id"],
            {
                "text": "same",
                "facts": {"answer_1": {"answer": "private"}},
                "result": {"semantic_status": "ACCEPTED", "cache_eligible": True},
            },
            "completed",
            "completed",
        )
        assert (
            store.submit({"text": "same"}, fingerprint="shared")["status"] == "queued"
        )
        with store.engine.begin() as con:
            con.execute(
                update(JOBS).where(JOBS.c.id == first["id"]).values(expires=now)
            )
        assert store.get(first["id"]) is None
        store.claim("worker")
        with store.engine.connect() as con:
            assert (
                con.execute(select(JOBS.c.id).where(JOBS.c.id == first["id"])).first()
                is None
            )
    finally:
        store.close()


def test_xml_wellformedness_is_independent_of_schema_validity():
    xml = re.sub(
        r'isExecutable="[^"]*"',
        'isExecutable="bad"',
        export_semantic_xml(compile_plan(single()[0])),
    )
    report = validate_bpmn_acceptance(xml)
    assert report["xml_valid"] and not report["xsd"]["valid"] and not report["valid"]


def test_trigger_maps_to_reserved_start_but_explicit_work_does_not():
    plan, reqs, _ = single()
    trigger = Requirement(
        id="r3",
        kind="trigger",
        text="Счёт получен",
        quote="После получения счёта.",
        source_id="s3",
    )
    reqs.items.append(trigger)
    plan = ProcessPlan.model_validate(
        {**plan.model_dump(), "start_requirement_ids": ["r3"]}
    )
    assert not verify_plan(plan, reqs)
    plan.start_requirement_ids.append("r1")
    assert any(f.kind == "missing_action" for f in verify_plan(plan, reqs))


def parallel_abort(mode):
    return ProcessPlan(
        title="Abort",
        start_event="Start",
        start_evidence="start",
        nodes=[
            dict(
                id="split", name="Split", kind="parallelGateway", evidence=["parallel"]
            ),
            dict(
                id="choice",
                name="Budget?",
                kind="exclusiveGateway",
                evidence=["budget"],
            ),
            dict(id="legal", name="Legal", kind="task", evidence=["review"]),
            dict(id="finance", name="Finance", kind="task", evidence=["approve"]),
            dict(id="join", name="Join", kind="parallelGateway", evidence=["wait"]),
            dict(
                id="reject",
                name="Rejected",
                kind="endEvent",
                evidence=["close process"],
                end_mode=mode,
            ),
            dict(id="end", name="Approved", kind="endEvent", evidence=["done"]),
        ],
        flows=[
            dict(source=a, target=b, evidence="source", condition=condition)
            for a, b, condition in [
                ("start", "split", None),
                ("split", "legal", None),
                ("split", "choice", None),
                ("legal", "join", None),
                ("choice", "reject", "no budget"),
                ("choice", "finance", "budget"),
                ("finance", "join", None),
                ("join", "end", None),
            ]
        ],
    )


def test_terminate_clears_other_tokens_and_roundtrips_xml():
    plan = parallel_abort("terminate")
    tokens = analyze_tokens(plan)
    assert tokens["complete"] and not tokens["deadlocks"] and tokens["can_complete"]
    xml = export_semantic_xml(compile_plan(plan))
    assert "terminateEventDefinition" in xml
    assert validate_bpmn_acceptance(fixture_layout(xml))["valid"]
    assert "join" in analyze_tokens(parallel_abort("normal"))["deadlocks"]


def test_termination_property_is_only_allowed_on_end():
    raw = parallel_abort("terminate").model_dump()
    raw["nodes"][2]["end_mode"] = "terminate"
    with pytest.raises(ValueError):
        ProcessPlan.model_validate(raw)


def test_unanchored_warning_does_not_pick_an_unrelated_flow(monkeypatch):
    plan, reqs, sources = single()
    reqs.items.append(
        Requirement(
            id="r3",
            kind="action",
            text="Архивировать договор",
            quote="Специалист архивирует договор.",
            source_id="s3",
        )
    )
    sources["s3"] = "Специалист архивирует договор."
    c = BpmnConnector(SimpleNamespace(model_id="test"))
    monkeypatch.setattr(c, "layout", fixture_layout)
    result = c._finish(plan, reqs, [], 0, sources=sources)
    missing = next(
        x for x in result["semantic_issues"] if x["requirement_ids"] == ["r3"]
    )
    assert missing["element_ids"] == []


def test_renumbered_question_has_same_source_key():
    q = Question(
        requirement_id="r1",
        field="next_action",
        question="Что дальше?",
        options=["Завершить", "Продолжить"],
        quote="Оператор проверяет заявку.",
        impact="Определяет продолжение",
    )
    reqs = Requirements(
        process=True,
        items=[
            Requirement(
                id="r1",
                kind="action",
                text="Проверить заявку",
                quote=q.quote,
                source_id="s1",
            )
        ],
    )
    first = gate_questions(Audit(questions=[q]), reqs, {"s1": q.quote}, {})[0]
    reqs.items[0].id = "r7"
    q = q.model_copy(update={"requirement_id": "r7"})
    assert (
        gate_questions(
            Audit(questions=[q]),
            reqs,
            {"s1": q.quote},
            {first.key: {"answer": "Завершить"}},
        )
        == []
    )


@pytest.mark.parametrize(
    "body,code",
    [
        ("broken", "MODEL_JSON_INVALID"),
        (json.dumps({"unexpected": 1}), "MODEL_SCHEMA_INVALID"),
    ],
)
def test_structured_failures_have_precise_codes(monkeypatch, body, code):
    import app.inference as module

    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"choices": [{"message": {"content": body}}]}
            )
        )
    )
    monkeypatch.setattr(module, "CLIENT", client)
    try:
        with pytest.raises(ProviderError, match=code):
            InferenceSession(HFProvider("test", model_id="mock-precise")).complete(
                "extract", {}, Requirements
            )
    finally:
        client.close()


def test_schema_fallback_is_reserved_and_tokens_are_counted_once(monkeypatch):
    import app.inference as inference

    records = []
    reservations = []
    posts = []

    def respond(request):
        posts.append(json.loads(request.content)["response_format"]["type"])
        if len(posts) == 1:
            return httpx.Response(400)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"process":false,"items":[]}'}}],
                "usage": {"total_tokens": 7},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", client)
    session = InferenceSession(
        HFProvider("test", model_id="mock-fallback"), lambda **kw: records.append(kw)
    )
    session.before_call = lambda: reservations.append(session.calls)
    attempts = []
    session.on_attempt = attempts.append
    try:
        session.complete("Extract", {}, Requirements)
        assert reservations == [1, 2] and posts == ["json_schema", "json_object"]
        assert session.tokens == 7 and sum(x["tokens"] for x in records) == 7
        assert [x["code"] for x in attempts] == ["SCHEMA_FORMAT_UNSUPPORTED", "OK"]
    finally:
        client.close()


def test_cancellation_is_checked_before_each_contract_retry(monkeypatch):
    import app.inference as inference
    from app.jobs import QueueError

    posts = []
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: (
                posts.append(1)
                or httpx.Response(
                    200, json={"choices": [{"message": {"content": "broken"}}]}
                )
            )
        )
    )
    monkeypatch.setattr(inference, "CLIENT", client)
    session = InferenceSession(HFProvider("test", model_id="mock-cancel"))

    def reserve():
        if session.calls == 2:
            raise QueueError("JOB_VERSION_CONFLICT")

    session.before_call = reserve
    try:
        with pytest.raises(QueueError):
            session.complete("Extract", {}, Requirements)
        assert len(posts) == 1
    finally:
        client.close()


@pytest.mark.parametrize("kind", ["startEvent", "exclusiveGateway"])
def test_test5_observed_event_and_gateway_bindings_do_not_cover_work(kind):
    plan, reqs, _ = single()
    raw = plan.model_dump()
    raw["nodes"][0]["requirement_ids"] = []
    if kind == "startEvent":
        raw["start_requirement_ids"] = ["r1"]
    else:
        raw["nodes"][0]["kind"] = "exclusiveGateway"
        raw["nodes"].append(
            dict(id="other", name="Alternative", kind="endEvent", evidence=["end"])
        )
        raw["nodes"][0]["requirement_ids"] = ["r1"]
        raw["flows"][1]["condition"] = "yes"
        raw["flows"].append(
            dict(source="work", target="other", condition="no", evidence="alternative")
        )
    assert any(
        f.kind == "missing_action" and "r1" in f.requirement_ids
        for f in verify_plan(ProcessPlan.model_validate(raw), reqs)
    )


@pytest.mark.parametrize("failure", ["unreachable", "no_path_to_end"])
def test_test5_observed_topology_failure_classes(failure):
    plan, _, _ = single()
    raw = plan.model_dump()
    raw["nodes"].append(
        dict(id="stranded", name="Stranded", kind="task", evidence=["work"])
    )
    if failure == "no_path_to_end":
        raw["nodes"].append(
            dict(
                id="loop_gate", name="Loop", kind="exclusiveGateway", evidence=["work"]
            )
        )
        raw["flows"][0]["target"] = "loop_gate"
        raw["flows"].extend(
            [
                dict(
                    source="loop_gate",
                    target="stranded",
                    condition="yes",
                    evidence="work",
                ),
                dict(
                    source="loop_gate", target="work", condition="no", evidence="work"
                ),
            ]
        )
    with pytest.raises(
        ValueError,
        match="Недостижимые узлы" if failure == "unreachable" else "Узлы без пути",
    ):
        ProcessPlan.model_validate(raw)


def test_source_action_cannot_be_claimed_for_another_object():
    from app.bpmn.coverage import bind_source_actions

    source = "Бухгалтер проверяет счёт и проверяет договор."
    rows = source_actions({"s1": source}, ["бухгалтер"])
    wrong = next(
        r["action_id"] for r in rows if "договор" in (r.get("normalized_object") or "")
    )
    reqs = Requirements(
        process=True,
        items=[
            dict(
                id="r1",
                kind="action",
                text="Проверить счёт",
                actor="бухгалтер",
                source_id="s1",
                quote=source,
                source_action_ids=[wrong],
            )
        ],
    )
    with pytest.raises(ValueError, match="SOURCE_ACTION_BINDING_INVALID"):
        bind_source_actions(reqs, {"s1": source})


def test_shared_document_does_not_make_different_checks_equivalent():
    from app.bpmn.coverage import bind_source_actions

    source = "Бухгалтер проверяет реквизиты документа и проверяет сумму документа."
    wrong = next(
        row["action_id"]
        for row in source_actions({"s1": source}, ["бухгалтер"])
        if "сумма" in (row.get("normalized_object") or "")
    )
    reqs = Requirements(
        process=True,
        items=[
            dict(
                id="r1",
                kind="action",
                text="Проверить реквизиты документа",
                actor="бухгалтер",
                source_id="s1",
                quote=source,
                source_action_ids=[wrong],
            )
        ],
    )
    with pytest.raises(ValueError, match="SOURCE_ACTION_BINDING_INVALID"):
        bind_source_actions(reqs, {"s1": source})
