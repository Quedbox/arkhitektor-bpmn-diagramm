"""Confirmed live failures and general semantic/compiler regressions."""

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from app.bpmn.coverage import coverage_report, source_actions
from app.bpmn.planning import ProcessPlan, compile_plan
from app.connector import BpmnConnector
from app.contracts import verify_plan
from app.provider import HFProvider
from bpmn_fixtures import fixture_layout
from test_release_recovery import single


@pytest.mark.parametrize(
    "source",
    [
        "Процесс начинается, когда сотруднику требуется оборудование.",
        "The process starts when equipment is needed by an employee.",
    ],
)
def test_opening_need_is_state_not_performed_action(source):
    rows = source_actions({"s1": source}, ["сотрудник", "employee"])
    assert not [row for row in rows if row["applicable"]], rows


def test_named_actor_work_inside_trigger_stays_action():
    rows = source_actions(
        {"s1": "Процесс начинается, когда секретарь регистрирует письмо."},
        ["секретарь"],
    )
    assert any(
        row["applicable"] and row["normalized_action"] == "зарегистрировать"
        for row in rows
    )


def test_conditional_work_in_common_predecessor_is_proven_branch_conflict():
    plan, reqs, sources = single(
        "If accepted, Clerk archives the form.", "Archive form"
    )
    reqs.items[0].actor = "Clerk"
    reqs.participants = ["Clerk"]
    raw = plan.model_dump()
    raw["lanes"] = ["Clerk"]
    raw["nodes"][0]["actor"] = "Clerk"
    raw["nodes"].append(
        dict(
            id="decision",
            name="Accepted?",
            kind="exclusiveGateway",
            evidence=[sources["s1"]],
        )
    )
    raw["nodes"].append(
        dict(id="other_end", name="Rejected", kind="endEvent", evidence=[sources["s2"]])
    )
    raw["flows"] = [
        dict(source=a, target=b, evidence=sources["s1"], condition=c)
        for a, b, c in [
            ("start", "work", None),
            ("work", "decision", None),
            ("decision", "end", "Accepted"),
            ("decision", "other_end", "Rejected"),
        ]
    ]
    findings = verify_plan(ProcessPlan.model_validate(raw), reqs)
    assert any(
        f.kind == "wrong_branch"
        and f.confirmation == "confirmed"
        and f.node_ids == ["work"]
        for f in findings
    )


def test_unrelated_xor_does_not_confirm_source_action_condition():
    plan, reqs, sources = single(
        "If accepted, Clerk archives the form.", "Archive form"
    )
    raw = plan.model_dump()
    raw["nodes"][0]["semantic_stage_id"] = "archive"
    raw["nodes"].extend(
        [
            dict(
                id="decision",
                name="Required?",
                kind="exclusiveGateway",
                evidence=["Unrelated condition"],
            ),
            dict(
                id="other_end",
                name="Skipped",
                kind="endEvent",
                evidence=[sources["s2"]],
            ),
        ]
    )
    raw["flows"] = [
        dict(source=a, target=b, evidence="Unrelated condition", condition=c)
        for a, b, c in [
            ("start", "decision", None),
            ("decision", "work", "Required"),
            ("decision", "other_end", "Not required"),
            ("work", "end", None),
        ]
    ]
    findings = verify_plan(ProcessPlan.model_validate(raw), reqs)
    assert any(
        f.kind == "wrong_branch"
        and f.confirmation == "unconfirmed"
        and f.node_ids == ["work"]
        for f in findings
    )


def test_one_requirement_can_trace_two_tasks_without_cardinality_defect():
    quote = "Рецензент фиксирует замечания и возвращает документ автору."
    plan, reqs, sources = single(quote, "Фиксировать замечания")
    reqs.items[0].text = quote
    reqs.items[0].actor = "рецензент"
    reqs.participants = ["рецензент"]
    raw = plan.model_dump()
    raw["lanes"] = ["рецензент"]
    raw["nodes"][0]["actor"] = "рецензент"
    raw["nodes"].insert(
        1,
        dict(
            id="send",
            name="Возвратить документ",
            kind="task",
            actor="рецензент",
            evidence=[quote],
            requirement_ids=["r1"],
        ),
    )
    raw["flows"] = [
        dict(source="start", target="work", evidence=quote),
        dict(source="work", target="send", evidence=quote),
        dict(source="send", target="end", evidence=quote),
    ]
    plan = ProcessPlan.model_validate(raw)
    assert not [f for f in verify_plan(plan, reqs) if "exactly one" in f.explanation]
    report = coverage_report(plan, reqs, compile_plan(plan), sources)
    assert report["complete"], report
    assert any(set(row["plan_nodes"]) == {"work", "send"} for row in report["records"])


def test_compound_requirement_covers_each_claimed_source_action():
    quote = "Оператор проверяет документ и сохраняет документ."
    plan, reqs, sources = single(quote, "Проверка и сохранение документа")
    reqs.items[0].text = quote
    reqs.items[0].actor = "оператор"
    reqs.participants = ["оператор"]
    plan.lanes = ["оператор"]
    plan.nodes[0].actor = "оператор"
    plan.nodes[0].documentation = quote
    ids = [
        row["action_id"]
        for row in source_actions(sources, ["оператор"])
        if row["applicable"]
    ]
    reqs.items[0].source_action_ids = ids
    report = coverage_report(plan, reqs, compile_plan(plan), sources)
    assert report["complete"], report
    assert {
        row.get("action_id") for row in report["records"] if row["status"] == "COVERED"
    } >= set(ids)


def test_fresh_generation_attempts_one_bounded_repair_and_keeps_real_omission(
    monkeypatch,
):
    import app.inference as inference

    source = "Clerk reviews the form. Clerk archives the form. The process ends."
    calls = []

    def respond(request):
        body = json.loads(request.content)
        calls.append(body["response_format"]["json_schema"]["name"])
        json.loads(body["messages"][1]["content"].split("\nJSON Schema:")[0])
        value = dict(
            process=True,
            title="Review",
            participants=["Clerk"],
            trigger="Form available",
            trigger_source_ids=["s1"],
            stages=[
                dict(key="review", name="Review form", actor="Clerk", source_ids=["s1"])
            ],
            blocks=[
                dict(kind="action", stage="review"),
                dict(kind="outcome", name="Done", source_ids=["s3"]),
            ],
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(value)}}]}
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", client)
    connector = BpmnConnector(HFProvider("test", model_id="mock-outline-omission"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    try:
        state = {"text": source}
        result = connector.generate(state)
        assert calls == ["ProcessOutline", "ProcessOutline"]
        assert result["validation"]["valid"] and result["semantic_status"] == "DRAFT"
        assert result["semantic_quality"]["action_coverage"] == "CONFLICT"
        assert any(
            i["kind"] == "missing_action" and not i["element_ids"]
            for i in result["semantic_issues"]
        )
        assert result["coverage_report"]["relations"] and state["plan"]
    finally:
        client.close()


def test_outline_clarification_answer_is_targeted_and_resume_reuses_outline(
    monkeypatch,
):
    import app.inference as inference

    # This prefix previously made spaCy classify a masked name as a verb.
    monkeypatch.setattr("app.privacy.secrets.token_hex", lambda _: "5528058f")
    source = "The office roles are Clerk and Auditor. The form is reviewed."
    outline = dict(
        process=True,
        title="Review",
        participants=["Clerk", "Auditor"],
        trigger="Form available",
        trigger_source_ids=["s2"],
        stages=[dict(key="review", name="Review form", actor=None, source_ids=["s2"])],
        blocks=[dict(kind="action", stage="review")],
        questions=[
            dict(
                stage="review",
                field="actor",
                question="Кто проверяет форму?",
                options=["Clerk", "Auditor"],
                source_id="s2",
                impact="Выбор исполнителя проверки",
            )
        ],
    )
    calls = []

    def respond(request):
        body = json.loads(request.content)
        name = body["response_format"]["json_schema"]["name"]
        calls.append(name)
        context = json.loads(body["messages"][1]["content"].split("\nJSON Schema:")[0])
        if name == "ProcessOutline":
            value = outline
        elif name == "AuditDecision":
            value = dict(
                finding_indexes=[],
                question_keys=[q["key"] for q in context["questions"]],
                rationale="Reviewer is absent",
            )
        elif name == "OutlineFactsPatch":
            value = dict(
                upsert_stages=[{**outline["stages"][0], "actor": "Clerk"}],
                tail_updates=[],
            )
        else:
            pytest.fail("Unexpected model stage: " + name)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(value)}}]}
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", client)
    connector = BpmnConnector(HFProvider("test", model_id="mock-outline-answer"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    try:
        state = {"text": source}
        first = connector.generate(state)
        assert first["status"] == "needs_clarification" and first["draft_plan"] is None
        assert calls == ["ProcessOutline", "AuditDecision"]
        saved = state["outline"]
        key = state["questions_internal"][0]["fact_key"]
        state.update(new_answers=[dict(key=key, answer="Clerk")], calls=0, tokens=0)
        result = connector.generate(state)
        assert (
            result["status"] == "completed"
            and result["plan"]["nodes"][0]["actor"] == "Clerk"
        )
        assert calls == ["ProcessOutline", "AuditDecision", "OutlineFactsPatch"]
        assert state["outline"]["blocks"] == saved["blocks"]
        assert not result["cache_eligible"]
    finally:
        client.close()


def test_valid_outline_checkpoint_survives_layout_failure_without_model_regeneration(
    monkeypatch,
):
    from app.bpmn.outline import ProcessOutline
    from app.connector import ConnectorError

    value = ProcessOutline(
        process=True,
        title="Review",
        participants=["Clerk"],
        trigger="Form available",
        trigger_source_ids=["s1"],
        stages=[
            dict(key="review", name="Review form", actor="Clerk", source_ids=["s1"])
        ],
        blocks=[dict(kind="action", stage="review")],
    )
    state = {
        "text": "Clerk reviews the form.",
        "pipeline_mode": "outline",
        "outline": value.model_dump(),
    }
    connector = BpmnConnector(HFProvider("test", model_id="mock-outline-checkpoint"))
    monkeypatch.setattr(
        connector,
        "layout",
        lambda xml: (_ for _ in ()).throw(
            ConnectorError("LAYOUT_UNAVAILABLE", "Layout unavailable", 503)
        ),
    )
    with pytest.raises(ConnectorError, match="LAYOUT_UNAVAILABLE"):
        connector.generate(state)
    assert (
        state["plan"]
        and not state.get("inference_pending")
        and state.get("calls", 0) == 0
    )
    monkeypatch.setattr(connector, "layout", fixture_layout)
    result = connector.generate(state)
    assert result["status"] == "completed" and result["timings"]["model_calls"] == 0


def test_verifier_exception_preserves_valid_xml_and_marks_uncertainty(monkeypatch):
    import app.connector as module

    plan, reqs, sources = single()
    connector = BpmnConnector(HFProvider("test", model_id="mock-verifier-down"))
    order = []

    def layout(xml):
        order.append("layout")
        return fixture_layout(xml)

    def unavailable(*args):
        order.append("verifier")
        raise RuntimeError("Synthetic verifier failure")

    monkeypatch.setattr(connector, "layout", layout)
    monkeypatch.setattr(module, "verify_plan", unavailable)
    result = connector._finish(plan, reqs, [], time.monotonic(), sources=sources)
    assert order == ["layout", "verifier"]
    assert result["validation"]["valid"] and result["semantic_status"] == "DRAFT"
    assert all(v == "UNCERTAIN" for v in result["semantic_quality"].values())
    assert any(
        i["confirmation"] == "unconfirmed" and not i["element_ids"]
        for i in result["semantic_issues"]
    )


def test_optional_trace_reference_is_soft_but_unknown_flow_endpoint_is_hard(
    monkeypatch,
):
    plan, reqs, sources = single()
    plan.nodes[0].requirement_ids.append("unknown_semantic_ref")
    connector = BpmnConnector(HFProvider("test", model_id="mock-optional-trace"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    result = connector._finish(plan, reqs, [], time.monotonic(), sources=sources)
    assert result["validation"]["valid"] and result["semantic_status"] == "DRAFT"
    raw = plan.model_dump()
    raw["flows"][0]["target"] = "unknown_physical_node"
    with pytest.raises(ValueError):
        ProcessPlan.model_validate(raw)


def test_recovery_preserves_compiler_uncertainty(monkeypatch):
    plan, reqs, sources = single()
    connector = BpmnConnector(HFProvider("test", model_id="mock-recovered-warning"))
    monkeypatch.setattr(connector, "layout", fixture_layout)
    warning = dict(
        kind="wrong_loop",
        explanation="Repeat equivalence is unconfirmed",
        quote=sources["s1"],
        node_ids=["work"],
        confirmation="unconfirmed",
    )
    result = connector.draft_from_state(
        dict(
            plan=plan.model_dump(),
            requirements=reqs.model_dump(),
            sources=sources,
            outline_warnings=[warning],
        ),
        "interrupted",
    )
    assert result["semantic_status"] == "DRAFT"
    assert result["semantic_quality"]["loop"] == "UNCERTAIN"
    from app.bpmn.warnings import localize_explanation

    assert any(
        i["explanation"] == localize_explanation(warning["explanation"])
        and i["element_ids"]
        and i["confirmation"] == "unconfirmed"
        for i in result["semantic_issues"]
    )


def test_unsupported_schema_format_is_not_retried_after_fallback(monkeypatch):
    import app.inference as inference
    from app.bpmn.outline import ProcessOutline

    formats = []
    value = dict(
        process=True,
        title="Review",
        participants=["Clerk"],
        trigger="Form",
        trigger_source_ids=["s1"],
        stages=[
            dict(key="review", name="Review form", actor="Clerk", source_ids=["s1"])
        ],
        blocks=[dict(kind="action", stage="review")],
    )

    def respond(request):
        body = json.loads(request.content)
        formats.append(body["response_format"]["type"])
        if formats[-1] == "json_schema":
            return httpx.Response(400, json={"error": "unsupported"})
        content = "{}" if len(formats) == 2 else json.dumps(value)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(inference, "CLIENT", client)
    try:
        session = inference.InferenceSession(
            HFProvider("test", model_id="mock-fallback-retry")
        )
        assert session.complete("Semantic outline", {}, ProcessOutline).process
        assert (
            formats == ["json_schema", "json_object", "json_object"]
            and session.calls == 3
        )
    finally:
        client.close()


def test_api_cache_does_not_reuse_result_from_other_pipeline_version(
    tmp_path, monkeypatch
):
    import app.main as main
    from app.jobs import JobStore

    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("DATA_ENCRYPTION_KEY_FILE", str(tmp_path / "data.key"))
    store = JobStore()
    from app.product_store import ProductStore

    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(store=store, product=ProductStore(store))
        ),
        state=SimpleNamespace(user={"id": "test-user"}),
    )
    body = main.GenerateRequest(text="Clerk reviews the form.")

    def submit():
        response = asyncio.run(
            main.generate(body, request, prefer="respond-async", idempotency_key=None)
        )
        return json.loads(response.body)["job_id"]

    try:
        monkeypatch.setattr(main, "PIPELINE_VERSION", "previous-outline")
        first = submit()
        store.save(
            first,
            {
                "text": body.text,
                "result": {
                    "status": "completed",
                    "semantic_status": "ACCEPTED",
                    "cache_eligible": True,
                },
            },
            "completed",
            "completed",
        )
        same = store.get(submit())
        assert same["status"] == "completed" and same["payload"]["cache_hit"]
        monkeypatch.setattr(main, "PIPELINE_VERSION", "current-outline")
        different = store.get(submit())
        assert different["status"] == "queued" and not different["payload"].get(
            "cache_hit"
        )
    finally:
        store.close()
