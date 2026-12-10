import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from app.bpmn.planning import ProcessPlan, compile_plan
from app.bpmn.validation import validate_bpmn
from app.bpmn.xml_export import export_semantic_xml
from app.connector import BpmnConnector
from app.contracts import (
    Audit,
    Question,
    Requirement,
    Requirements,
    canonicalize_participants,
    gate_questions,
    supported,
    verify_plan,
    verify_requirements,
)
from app.jobs import JOBS, JobStore, QueueError
from app.privacy import PrivacyError, PrivacyFilter, enforce_provider_policy
from app.provider import FixtureProvider, HFProvider, ProviderError
from bpmn_fixtures import fixture_layout
from fastapi.testclient import TestClient
from sqlalchemy import select, update

ROOT = Path(__file__).resolve().parents[2]


def small_plan():
    return ProcessPlan.model_validate(
        {
            "title": "Review",
            "start_event": "Start",
            "start_evidence": "Agent receives request.",
            "lanes": ["Agent"],
            "nodes": [
                {
                    "id": "receive",
                    "name": "Receive request",
                    "kind": "userTask",
                    "actor": "Agent",
                    "evidence": ["Agent receives request."],
                    "requirement_ids": ["r1"],
                },
                {
                    "id": "confirm",
                    "name": "Confirm receipt",
                    "kind": "userTask",
                    "actor": "Agent",
                    "evidence": ["Agent confirms receipt."],
                    "requirement_ids": ["r2"],
                },
                {
                    "id": "end",
                    "name": "Done",
                    "kind": "endEvent",
                    "actor": None,
                    "evidence": ["Done."],
                    "requirement_ids": ["r3"],
                },
            ],
            "flows": [
                {
                    "source": "start",
                    "target": "receive",
                    "evidence": "Agent receives request.",
                },
                {
                    "source": "receive",
                    "target": "confirm",
                    "evidence": "Agent confirms receipt.",
                },
                {"source": "confirm", "target": "end", "evidence": "Done."},
            ],
        }
    )


def requirements():
    return Requirements(
        process=True,
        items=[
            Requirement(
                id="r1",
                kind="action",
                text="Receive request",
                actor="Agent",
                quote="Agent receives request.",
            ),
            Requirement(
                id="r2",
                kind="action",
                text="Confirm receipt",
                actor="Agent",
                quote="Agent confirms receipt.",
            ),
            Requirement(id="r3", kind="outcome", text="Done", quote="Done."),
            Requirement(
                id="r4",
                kind="order",
                text="Confirm after receipt",
                quote="Agent confirms receipt.",
                refs=["r1", "r2"],
            ),
        ],
    )


def test_coverage_order_and_explicit_confirmation():
    plan = small_plan()
    reqs = requirements()
    assert verify_plan(plan, reqs) == []
    raw = plan.model_dump()
    raw["nodes"][1]["requirement_ids"] = []
    assert {"missing_action", "unsupported_action"} <= {
        f.kind for f in verify_plan(ProcessPlan.model_validate(raw), reqs)
    }


def test_failed_inference_can_expose_only_a_structurally_valid_draft(monkeypatch):
    connector = BpmnConnector(FixtureProvider())
    monkeypatch.setattr(connector, "layout", fixture_layout)
    raw = small_plan().model_dump(mode="json")
    raw["nodes"][1]["requirement_ids"] = []
    state = {
        "plan": raw,
        "requirements": requirements().model_dump(mode="json"),
        "sources": {
            "description": "Agent receives request. Agent confirms receipt. Done."
        },
    }
    draft = connector.draft_from_state(state, "STRUCTURED_RESPONSE_INVALID")
    assert draft["review_status"] == "draft" and draft["fixture"] is False
    assert draft["validation"]["valid"] and draft["bpmn"]
    assert {"missing_action", "unsupported_action"} <= {
        issue["kind"] for issue in draft["semantic_issues"]
    }
    assert all(
        issue["quote"] and issue["explanation"] for issue in draft["semantic_issues"]
    )
    graph = compile_plan(ProcessPlan.model_validate(raw))
    valid_ids = set(graph.nodes) | set(graph.flows)
    assert all(
        set(issue["element_ids"]) <= valid_ids for issue in draft["semantic_issues"]
    )
    assert any(
        issue["kind"] == "missing_action"
        and issue["element_ids"] == []
        and issue["anchor_is_context"]
        for issue in draft["semantic_issues"]
    )
    assert any(
        issue["kind"] == "unsupported_action"
        and issue["element_ids"] == ["UserTask_2"]
        and not issue["anchor_is_context"]
        for issue in draft["semantic_issues"]
    )
    assert (
        connector.draft_from_state(
            {"requirements": state["requirements"]}, "STRUCTURED_RESPONSE_INVALID"
        )
        is None
    )


def test_worker_publishes_draft_after_model_contract_failure(store):
    import asyncio

    from app.worker import work

    job = store.submit(
        {"text": "Agent receives request. Agent confirms receipt. Done."}
    )

    class DraftConnector:
        def generate(self, state, checkpoint):
            checkpoint("audit_1")
            raise ProviderError("STRUCTURED_RESPONSE_INVALID")

        def draft_from_state(self, state, reason):
            assert reason == "STRUCTURED_RESPONSE_INVALID"
            return {
                "status": "completed",
                "review_status": "draft",
                "fixture": False,
                "bpmn": "<xml/>",
                "validation": {"valid": True},
                "semantic_issues": [],
            }

    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(work(store, DraftConnector(), stop))
        try:
            for _ in range(100):
                row = await asyncio.to_thread(store.get, job["id"])
                if row["status"] == "completed":
                    return row
                await asyncio.sleep(0.01)
            pytest.fail(
                "Draft was not published: "
                + str(row["status"])
                + " "
                + str(row["payload"].get("error"))
            )
        finally:
            stop.set()
            await task

    row = asyncio.run(run())
    assert row["payload"]["result"]["review_status"] == "draft"
    assert (
        row["payload"]["result"]["retryable"]
        and row["payload"]["result"]["failure_stage"] == "audit_1"
    )
    assert "error" not in row["payload"]


def test_wrong_order_is_detected_without_domain_keywords():
    plan = small_plan()
    data = plan.model_dump()
    data["flows"] = [
        {"source": a, "target": b, "evidence": "Done."}
        for a, b in [("start", "confirm"), ("confirm", "receive"), ("receive", "end")]
    ]
    assert any(
        f.kind == "wrong_order"
        for f in verify_plan(ProcessPlan.model_validate(data), requirements())
    )


def test_parallel_requirement_rejects_serial_branches_and_conflicting_order():
    reqs = Requirements(
        process=True,
        items=[
            Requirement(id="r1", kind="action", text="A", actor="Role", quote="A."),
            Requirement(id="r2", kind="action", text="B", actor="Role", quote="B."),
            Requirement(id="r3", kind="action", text="C", actor="Role", quote="C."),
            Requirement(id="r4", kind="outcome", text="Done", quote="Done."),
            Requirement(
                id="r5",
                kind="parallel",
                text="A B C together",
                quote="Together.",
                refs=["r1", "r2", "r3"],
            ),
        ],
    )
    with pytest.raises(ValueError, match="sequences explicitly parallel"):
        Requirements(
            process=True,
            items=[
                *reqs.items,
                Requirement(
                    id="r6",
                    kind="order",
                    text="A then B",
                    quote="Together.",
                    refs=["r1", "r2"],
                ),
            ],
        )
    nodes = [
        {
            "id": key,
            "name": key,
            "kind": kind,
            "actor": actor,
            "evidence": ["Together."],
            "requirement_ids": refs,
        }
        for key, kind, actor, refs in [
            ("split", "parallelGateway", None, ["r5"]),
            ("a", "task", "Role", ["r1"]),
            ("b", "task", "Role", ["r2"]),
            ("c", "task", "Role", ["r3"]),
            ("join", "parallelGateway", None, ["r5"]),
            ("end", "endEvent", None, ["r4"]),
        ]
    ]
    pairs = [
        ("start", "split"),
        ("split", "a"),
        ("a", "b"),
        ("b", "join"),
        ("split", "c"),
        ("c", "join"),
        ("join", "end"),
    ]
    plan = ProcessPlan.model_validate(
        {
            "title": "Parallel",
            "start_event": "Start",
            "start_evidence": "Together.",
            "lanes": ["Role"],
            "nodes": nodes,
            "flows": [
                {"source": a, "target": b, "evidence": "Together."} for a, b in pairs
            ],
        }
    )
    assert any(f.kind == "wrong_parallelism" for f in verify_plan(plan, reqs))


def test_explicit_final_action_cannot_be_claimed_by_end_event():
    plan = small_plan()
    reqs = Requirements(
        process=True,
        items=[
            *requirements().items,
            Requirement(
                id="r5",
                kind="action",
                text="Receive approved plan",
                actor="Agent",
                quote="Agent receives approved plan.",
            ),
        ],
    )
    raw = plan.model_dump()
    raw["nodes"][-1]["requirement_ids"].append("r5")
    findings = verify_plan(ProcessPlan.model_validate(raw), reqs)
    assert any(
        f.kind == "missing_action" and f.requirement_ids == ["r5"] for f in findings
    )


def test_canonical_lanes_preserve_source_roles_and_final_receipt():
    lines = (
        (ROOT / "examples/inputs/15_canonical_participants.txt")
        .read_text()
        .splitlines()
    )
    roles = [
        "инженер технического отдела",
        "специалист финансового отдела",
        "руководитель",
    ]
    lanes = ["технический отдел", "финансовый отдел", "руководство"]
    actions = [
        ("Создаёт заявку", roles[0], lanes[0], lines[1]),
        ("Передаёт заявку", roles[0], lanes[0], lines[2]),
        ("Проверяет стоимость", roles[1], lanes[1], lines[3]),
        ("Согласовывает бюджет", roles[1], lanes[1], lines[3]),
        ("Подготавливает план", roles[0], lanes[0], lines[4]),
        ("Утверждает план", roles[2], lanes[2], lines[5]),
        ("Получает утверждённый план", roles[0], lanes[0], lines[6]),
    ]
    reqs = Requirements(
        process=True,
        participants=lanes,
        items=[
            Requirement(id=f"r{i}", kind="action", text=name, actor=role, quote=quote)
            for i, (name, role, _, quote) in enumerate(actions, 1)
        ]
        + [Requirement(id="r8", kind="outcome", text="Завершение", quote=lines[-1])],
    )
    nodes = [
        {
            "id": f"a{i}",
            "name": name,
            "kind": "task",
            "actor": lane,
            "evidence": [quote],
            "requirement_ids": [f"r{i}"],
        }
        for i, (name, _, lane, quote) in enumerate(actions, 1)
    ] + [
        {
            "id": "end",
            "name": "Завершение",
            "kind": "endEvent",
            "actor": None,
            "evidence": [lines[-1]],
            "requirement_ids": ["r8"],
        }
    ]
    sequence = ["start", *[f"a{i}" for i in range(1, 8)], "end"]
    raw = {
        "title": "Ремонт",
        "start_event": "Начало",
        "start_evidence": lines[1],
        "lanes": lanes,
        "actor_aliases": dict(zip(roles, lanes)),
        "nodes": nodes,
        "flows": [
            {"source": a, "target": b, "evidence": lines[1]}
            for a, b in zip(sequence, sequence[1:])
        ],
    }
    plan = ProcessPlan.model_validate(raw)
    assert len(compile_plan(plan).lanes) == 3
    assert verify_plan(plan, reqs) == []
    raw.pop("actor_aliases")
    assert {
        f.requirement_ids[0]
        for f in verify_plan(ProcessPlan.model_validate(raw), reqs)
        if f.kind == "wrong_actor"
    } == {f"r{i}" for i in range(1, 8)}
    raw["lanes"] = [*lanes, roles[0]]
    assert any(
        f.explanation == "Plan lanes differ from declared participants"
        for f in verify_plan(ProcessPlan.model_validate(raw), reqs)
    )


def test_case_only_lane_variants_use_source_participant_spelling():
    reqs = Requirements(
        process=True,
        participants=[" аналитик ", "руководитель"],
        items=[
            Requirement(
                id="r1",
                kind="action",
                text="Review",
                actor="аналитик",
                quote="аналитик проверяет.",
            )
        ],
    )
    assert reqs.participants == ["аналитик", "руководитель"]
    raw = small_plan().model_dump()
    raw["lanes"] = ["Аналитик", "Руководитель"]
    for node in raw["nodes"]:
        if node["actor"]:
            node["actor"] = "Аналитик"
    raw["actor_aliases"] = {"аналитик": "Аналитик"}
    normalized = canonicalize_participants(ProcessPlan.model_validate(raw), reqs)
    assert normalized.lanes == ["аналитик", "руководитель"]
    assert normalized.actor_aliases == {"аналитик": "аналитик"}
    assert all(node.actor == "аналитик" for node in normalized.nodes if node.actor)


def test_repeated_review_reuses_original_activity_and_requires_return_route():
    source = (ROOT / "examples/inputs/18_report_review_loop.txt").read_text()
    reqs = Requirements(
        process=True,
        items=[
            Requirement(
                id="r1",
                kind="action",
                text="Review report",
                actor="Manager",
                quote=source.splitlines()[2],
            ),
            Requirement(
                id="r2",
                kind="action",
                text="Return with comments",
                actor="Manager",
                quote=source.splitlines()[3],
            ),
            Requirement(
                id="r3",
                kind="action",
                text="Correct comments",
                actor="Analyst",
                quote=source.splitlines()[4],
            ),
            Requirement(
                id="r4",
                kind="action",
                text="Approve report",
                actor="Manager",
                quote=source.splitlines()[7],
            ),
            Requirement(
                id="r5",
                kind="action",
                text="Receive approved report",
                actor="Analyst",
                quote=source.splitlines()[8],
            ),
            Requirement(
                id="r6",
                kind="action",
                text="Repeat same review",
                actor="Manager",
                quote=source.splitlines()[5],
                repeat_of="r1",
            ),
            Requirement(
                id="r7", kind="outcome", text="Done", quote=source.splitlines()[8]
            ),
        ],
    )
    base = {
        "title": "Review",
        "start_event": "Start",
        "start_evidence": source.splitlines()[1],
        "lanes": ["Manager", "Analyst"],
        "nodes": [
            {
                "id": key,
                "name": name,
                "kind": kind,
                "actor": actor,
                "evidence": [source.splitlines()[2]],
                "requirement_ids": refs,
            }
            for key, name, kind, actor, refs in [
                ("review", "Review report", "task", "Manager", ["r1", "r6"]),
                ("decision", "Comments?", "exclusiveGateway", None, []),
                ("return", "Return with comments", "task", "Manager", ["r2"]),
                ("correct", "Correct comments", "task", "Analyst", ["r3"]),
                ("approve", "Approve report", "task", "Manager", ["r4"]),
                ("receive", "Receive approved report", "task", "Analyst", ["r5"]),
                ("end", "Done", "endEvent", None, ["r7"]),
            ]
        ],
        "flows": [
            {
                "source": a,
                "target": b,
                "evidence": source.splitlines()[2],
                **({"condition": condition} if condition else {}),
            }
            for a, b, condition in [
                ("start", "review", None),
                ("review", "decision", None),
                ("decision", "return", "comments"),
                ("return", "correct", None),
                ("correct", "review", None),
                ("decision", "approve", "approved"),
                ("approve", "receive", None),
                ("receive", "end", None),
            ]
        ],
    }
    plan = ProcessPlan.model_validate(base)
    assert verify_plan(plan, reqs) == []
    raw = plan.model_dump()
    raw["flows"] = [
        flow
        for flow in raw["flows"]
        if not (flow["source"] == "correct" and flow["target"] == "review")
    ]
    raw["flows"].append(
        {"source": "correct", "target": "decision", "evidence": source.splitlines()[4]}
    )
    assert any(
        f.kind == "wrong_loop" and f.requirement_ids == ["r6"]
        for f in verify_plan(ProcessPlan.model_validate(raw), reqs)
    )


def test_complete_positive_and_negative_xor_from_regression_input():
    lines = (ROOT / "examples/inputs/16_complete_xor.txt").read_text().splitlines()
    actions = [
        ("create", "Создаёт заявку", "заявитель", lines[1]),
        ("send", "Направляет заявку", "заявитель", lines[1]),
        ("review", "Рассматривает заявку", "руководитель", lines[2]),
        ("approve", "Утверждает заявку", "руководитель", lines[3]),
        ("confirmation", "Получает подтверждение", "заявитель", lines[3]),
        ("register", "Регистрирует заявку", "заявитель", lines[3]),
        ("reject", "Оформляет отказ", "руководитель", lines[4]),
        ("notification", "Получает уведомление", "заявитель", lines[4]),
        ("reason", "Сохраняет причину отказа", "заявитель", lines[4]),
        ("archive", "Архивирует заявку", "заявитель", lines[4]),
    ]
    reqs = Requirements(
        process=True,
        participants=["заявитель", "руководитель"],
        items=[
            Requirement(id=f"r{i}", kind="action", text=name, actor=actor, quote=quote)
            for i, (_, name, actor, quote) in enumerate(actions, 1)
        ]
        + [
            Requirement(
                id="r11", kind="outcome", text="Заявка одобрена", quote=lines[3]
            ),
            Requirement(
                id="r12", kind="outcome", text="Заявка отклонена", quote=lines[4]
            ),
        ],
    )
    nodes = [
        {
            "id": key,
            "name": name,
            "kind": "task",
            "actor": actor,
            "evidence": [quote],
            "requirement_ids": [f"r{i}"],
        }
        for i, (key, name, actor, quote) in enumerate(actions, 1)
    ] + [
        {
            "id": "choice",
            "name": "Решение",
            "kind": "exclusiveGateway",
            "actor": None,
            "evidence": [lines[3]],
            "requirement_ids": [],
        },
        {
            "id": "approved_end",
            "name": "Заявка одобрена",
            "kind": "endEvent",
            "actor": None,
            "evidence": [lines[3]],
            "requirement_ids": ["r11"],
        },
        {
            "id": "rejected_end",
            "name": "Заявка отклонена",
            "kind": "endEvent",
            "actor": None,
            "evidence": [lines[4]],
            "requirement_ids": ["r12"],
        },
    ]
    edges = [
        ("start", "create", None),
        ("create", "send", None),
        ("send", "review", None),
        ("review", "choice", None),
        ("choice", "approve", "одобрена"),
        ("approve", "confirmation", None),
        ("confirmation", "register", None),
        ("register", "approved_end", None),
        ("choice", "reject", "отклонена"),
        ("reject", "notification", None),
        ("notification", "reason", None),
        ("reason", "archive", None),
        ("archive", "rejected_end", None),
    ]
    plan = ProcessPlan.model_validate(
        {
            "title": "Заявка",
            "start_event": "Начало",
            "start_evidence": lines[1],
            "lanes": ["заявитель", "руководитель"],
            "nodes": nodes,
            "flows": [
                {
                    "source": a,
                    "target": b,
                    "evidence": lines[1],
                    **({"condition": condition} if condition else {}),
                }
                for a, b, condition in edges
            ],
        }
    )
    assert verify_plan(plan, reqs) == []
    assert sum(node.kind == "exclusiveGateway" for node in plan.nodes) == 1
    assert sum(node.kind == "endEvent" for node in plan.nodes) == 2
    assert len(compile_plan(plan).lanes) == 2


@pytest.mark.parametrize(
    "names",
    [
        ("Получить посылку", "Подтвердить получение"),
        ("Inspect sample", "Record findings"),
        ("入庫", "確認"),
    ],
)
def test_checks_are_invariant_under_action_label_changes(names):
    raw = small_plan().model_dump()
    raw["nodes"][0]["name"], raw["nodes"][1]["name"] = names
    assert verify_plan(ProcessPlan.model_validate(raw), requirements()) == []


def test_exact_source_quotes_preserve_scope_words():
    assert not supported("only one action", "one action")
    reqs = requirements()
    assert (
        verify_requirements(
            reqs,
            {"description": "Agent receives request. Agent confirms receipt. Done."},
        )
        == []
    )
    assert verify_requirements(reqs, {"description": "Agent receives request. Done."})


def question(**updates):
    return Question(
        requirement_id="r1",
        field="next_action",
        question="Что происходит при отказе?",
        options=["Завершить", "Вернуть на проверку"],
        quote="Agent receives request.",
        impact="Изменяет исход заявки",
        **updates,
    )


def test_answered_or_rephrased_questions_are_not_repeated():
    q = question()
    paraphrase = q.model_copy(update={"question": "Как продолжить после отказа?"})
    assert (
        gate_questions(
            Audit(questions=[q, paraphrase]),
            requirements(),
            {"description": "Agent receives request."},
            {q.key: {"answer": "Завершить"}},
        )
        == []
    )
    assert (
        len(
            gate_questions(
                Audit(questions=[q, paraphrase]),
                requirements(),
                {"description": "Agent receives request."},
                {},
            )
        )
        == 1
    )


def test_modeling_details_and_already_known_actor_are_not_questions():
    q = question().model_copy(update={"question": "Нужен отдельный узел?"})
    actor = q.model_copy(update={"field": "actor", "question": "Кто получает заявку?"})
    assert (
        gate_questions(
            Audit(questions=[q, actor]),
            requirements(),
            {"description": "Agent receives request."},
            {},
        )
        == []
    )


def test_duration_survives_compilation():
    plan = small_plan()
    plan.nodes[0].documentation = "Maximum duration: P5D"
    assert "P5D" in export_semantic_xml(compile_plan(plan))


def xml(inner, di=""):
    return (
        '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL" id="Definitions"><process id="P">'
        + inner
        + "</process>"
        + di
        + "</definitions>"
    )


BASE = '<startEvent id="arbitrary_start"/><task id="work"/><endEvent id="done"/><sequenceFlow id="a" sourceRef="arbitrary_start" targetRef="work"/><sequenceFlow id="b" sourceRef="work" targetRef="done"/>'


def test_import_validation_accepts_external_ids():
    assert validate_bpmn(xml(BASE))["valid"]


@pytest.mark.parametrize(
    "fragment,code",
    [
        ('<task id="lonely"/>', "UNREACHABLE"),
        ('<task id="work"/>', "DUPLICATE_ID"),
        (
            '<sequenceFlow id="bad" sourceRef="work" targetRef="absent"/>',
            "DANGLING_FLOW",
        ),
        ('<sequenceFlow id="back" sourceRef="done" targetRef="work"/>', "END_OUTGOING"),
        (
            '<extensionElements><vendor:foo xmlns:vendor="urn:vendor"/></extensionElements>',
            "UNSUPPORTED_EXTENSION",
        ),
    ],
)
def test_invalid_structures_have_specific_diagnostics(fragment, code):
    report = validate_bpmn(xml(BASE + fragment))
    assert not report["valid"] and code in {x["code"] for x in report["issues"]}


@pytest.mark.parametrize(
    "value",
    [
        "<bad>",
        '<!DOCTYPE x [<!ENTITY y SYSTEM "file:///etc/passwd">]><definitions>&y;</definitions>',
    ],
)
def test_unsafe_or_malformed_xml_is_rejected(value):
    assert not validate_bpmn(value)["valid"]


def test_import_default_xor_flow_is_valid():
    body = BASE.replace(
        '<task id="work"/>',
        '<exclusiveGateway id="work" default="b"/><endEvent id="other"/>',
    )
    body += '<sequenceFlow id="condition" sourceRef="work" targetRef="other"><conditionExpression>approved</conditionExpression></sequenceFlow>'
    assert validate_bpmn(xml(body))["valid"]


def test_cross_process_sequence_rejected_but_message_accepted():
    value = xml(BASE).replace(
        "</definitions>",
        '<process id="P2"><startEvent id="s2"/><endEvent id="e2"/><sequenceFlow id="f2" sourceRef="s2" targetRef="e2"/></process><collaboration id="C"><participant id="p1" processRef="P"/><participant id="p2" processRef="P2"/><messageFlow id="m" sourceRef="p1" targetRef="p2"/></collaboration></definitions>',
    )
    assert validate_bpmn(value)["valid"]
    assert not validate_bpmn(value.replace('targetRef="work"', 'targetRef="s2"'))[
        "valid"
    ]


@pytest.fixture
def store(tmp_path):
    result = JobStore(
        "sqlite:///" + str(tmp_path / "jobs.sqlite3"),
        tmp_path / "secrets/key",
        capacity=3,
    )
    yield result
    result.close()


def test_storage_encrypts_raw_text_and_uses_unique_nonces(store):
    job = store.submit({"text": "Иван Петров ivan@example.com"})
    with store.engine.connect() as con:
        encrypted = con.execute(select(JOBS.c.payload)).scalar()
    assert "Иван".encode() not in encrypted and b"ivan@example.com" not in encrypted
    assert store.get(job["id"])["payload"]["text"].startswith("Иван")
    vault = store.vault
    assert vault.encrypt({"x": 1}, "a") != vault.encrypt({"x": 1}, "a")
    with pytest.raises(RuntimeError):
        vault.decrypt(vault.encrypt({"x": 1}, "a"), "b")


def test_missing_key_never_reinitializes_existing_database(tmp_path):
    url = "sqlite:///" + str(tmp_path / "db")
    s = JobStore(url, tmp_path / "key")
    s.submit({"text": "process"})
    s.close()
    (tmp_path / "key").unlink()
    with pytest.raises(RuntimeError, match="KEY_MISSING"):
        JobStore(url, tmp_path / "key")


def test_idempotency_conflict_queue_limit_and_deletion(store):
    first = store.submit({"text": "a"}, "same")
    assert store.submit({"text": "a"}, "same")["id"] == first["id"]
    with pytest.raises(QueueError, match="IDEMPOTENCY_CONFLICT"):
        store.submit({"text": "b"}, "same")
    store.submit({"text": "b"})
    store.submit({"text": "c"})
    with pytest.raises(QueueError, match="QUEUE_FULL"):
        store.submit({"text": "d"})
    store.remove(first["id"])
    assert store.get(first["id"]) is None
    with pytest.raises(QueueError, match="RESULT_DELETED"):
        store.submit({"text": "a"}, "same")


def test_single_claim_under_concurrency_and_expired_lease(store):
    job = store.submit({"text": "a"})
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(store.claim, [str(i) for i in range(8)]))
    assert sum(x is not None for x in claims) == 1
    with store.engine.begin() as con:
        con.execute(update(JOBS).values(lease=0))
    assert store.claim("new")["id"] == job["id"]
    with pytest.raises(QueueError):
        store.save(
            job["id"],
            {},
            "completed",
            "completed",
            owner=next(x for x in claims if x)["owner"],
        )


def test_cancellation_prevents_stale_completion(store):
    job = store.submit({"text": "a"})
    store.claim("worker")
    store.remove(job["id"])
    with pytest.raises(QueueError):
        store.save(
            job["id"], {"result": "late"}, "completed", "completed", owner="worker"
        )


def test_completed_only_cache_and_ack_removes_payload(store):
    first = store.submit({"text": "a"})
    store.save(
        first["id"],
        {
            "text": "a",
            "result": {
                "status": "completed",
                "semantic_status": "ACCEPTED",
                "cache_eligible": True,
            },
        },
        "completed",
        "completed",
    )
    second = store.submit({"text": "a"})
    assert second["status"] == "completed" and second["payload"]["cache_hit"]
    store.remove(first["id"])
    with store.engine.connect() as con:
        row = con.execute(select(JOBS).where(JOBS.c.id == first["id"])).mappings().one()
    assert store.vault.decrypt(row["payload"], "job:" + first["id"]) == {}


def test_unverified_draft_is_not_reused_as_a_verified_result(store):
    first = store.submit({"text": "a draft"})
    store.save(
        first["id"],
        {
            "text": "a draft",
            "result": {"status": "completed", "review_status": "draft"},
        },
        "completed",
        "completed",
    )
    second = store.submit({"text": "a draft"})
    assert second["status"] == "queued" and "result" not in second["payload"]


def test_local_only_forbids_external_inference(monkeypatch):
    monkeypatch.setenv("PRIVACY_MODE", "local_only")
    with pytest.raises(PrivacyError, match="EXTERNAL_PROVIDER_FORBIDDEN"):
        enforce_provider_policy(HFProvider("test-secret"))
    enforce_provider_policy(FixtureProvider())


def test_local_redaction_and_restore_without_network(monkeypatch):
    import socket

    def blocked(*args, **kwargs):
        raise AssertionError("Network attempted by local PII detector")

    monkeypatch.setattr(socket, "create_connection", blocked)
    from app.privacy import analyzer

    analyzer.cache_clear()
    p = PrivacyFilter()
    masked = p.mask(
        "Иван Петров пишет на ivan@example.com. John Smith calls +1 415 555 0132."
    )
    for value in ["Иван Петров", "ivan@example.com", "John Smith", "+1 415 555 0132"]:
        assert value not in masked
    assert (
        p.restore(masked)
        == "Иван Петров пишет на ivan@example.com. John Smith calls +1 415 555 0132."
    )
    assert p.mask("ivan@example.com") in masked


def test_redaction_failure_never_calls_model(monkeypatch):
    class BlockedPrivacy:
        def __init__(self, *a):
            pass

        def mask(self, text):
            raise PrivacyError("PRIVACY_UNAVAILABLE")

    c = BpmnConnector(HFProvider("test-secret"), privacy_factory=BlockedPrivacy)
    monkeypatch.setattr(
        "app.generation.InferenceSession.complete",
        lambda *a: pytest.fail("Unsafe model invocation"),
    )
    with pytest.raises(PrivacyError):
        c.generate({"text": "private"})


@pytest.fixture
def client(monkeypatch, tmp_path):
    import app.main as main

    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("DATA_ENCRYPTION_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("SYNC_WAIT_SECONDS", "3")
    monkeypatch.setattr(main, "connector", BpmnConnector(FixtureProvider()))
    monkeypatch.setattr(main.connector, "layout", fixture_layout)
    with TestClient(main.app) as c:
        from auth_helpers import sign_in

        sign_in(c)
        yield c


def test_api_async_poll_idempotency_and_ack(client):
    headers = {"Prefer": "respond-async", "Idempotency-Key": "request-1"}
    response = client.post(
        "/api/v1/bpmn/generate", json={"text": "Receive request"}, headers=headers
    )
    assert response.status_code == 202
    jid = response.json()["job_id"]
    assert (
        client.post(
            "/api/v1/bpmn/generate", json={"text": "Receive request"}, headers=headers
        ).json()["job_id"]
        == jid
    )
    for _ in range(60):
        job = client.get("/api/v1/jobs/" + jid).json()
        if job["status"] == "completed":
            break
        time.sleep(0.03)
    assert job["status"] == "completed" and "<bpmn:" in job["result"]["bpmn"]
    assert client.delete("/api/v1/jobs/" + jid).status_code == 204
    assert client.get("/api/v1/jobs/" + jid).status_code == 404


@pytest.mark.parametrize("body", [{"text": ""}, {"text": " "}, {"wrong": "value"}])
def test_bad_input_is_graceful_without_echo(client, body):
    response = client.post("/api/v1/bpmn/generate", json=body)
    assert (
        response.status_code == 422
        and response.json()["detail"]["code"] == "REQUEST_INVALID"
    )


def test_api_import_validate_and_export(client):
    original = (ROOT / "examples/generated/fixture.bpmn").read_text()
    imported = client.post(
        "/api/v1/bpmn/import", files={"file": ("diagram.bpmn", original)}
    )
    assert imported.status_code == 200 and imported.json()["bpmn"] == original
    exported = client.post(
        "/api/v1/bpmn/export", json={"bpmn": original, "format": "bpmn"}
    )
    assert exported.status_code == 200 and exported.text == original
    invalid = client.post(
        "/api/v1/bpmn/validate", json={"bpmn": xml(BASE + '<task id="orphan"/>')}
    )
    assert invalid.status_code == 200 and not invalid.json()["valid"]
    assert (
        client.post(
            "/api/v1/bpmn/export", json={"bpmn": xml(BASE + '<task id="orphan"/>')}
        ).status_code
        == 422
    )


def test_size_and_file_extension_limits(client):
    assert (
        client.post(
            "/api/v1/bpmn/import", files={"file": ("data.txt", "text")}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/bpmn/validate", json={"bpmn": "x" * (2 * 1024 * 1024 + 1)}
        ).status_code
        == 413
    )


def test_explicit_start_event_is_folded_without_adding_flows():
    raw = small_plan().model_dump()
    raw["nodes"].insert(
        0,
        {
            "id": "source_start",
            "kind": "startEvent",
            "name": "Begin",
            "evidence": ["Agent receives request."],
        },
    )
    raw["flows"][0]["source"] = "source_start"
    parsed = ProcessPlan.model_validate(raw)
    assert parsed.start_event == "Begin" and parsed.flows[0].source == "start"
    assert len(parsed.flows) == len(raw["flows"]) and len(parsed.nodes) == 3
    assert raw["nodes"][0]["id"] == "source_start"


def test_gateway_evidence_does_not_claim_activity_coverage():
    raw = small_plan().model_dump()
    raw["nodes"] += [
        {
            "id": "decision",
            "kind": "exclusiveGateway",
            "name": "Decision",
            "evidence": ["Done."],
            "requirement_ids": ["r2"],
        },
        {
            "id": "other",
            "kind": "endEvent",
            "name": "Other",
            "evidence": ["Done."],
            "requirement_ids": [],
        },
    ]
    raw["flows"][2]["target"] = "decision"
    raw["flows"] += [
        {
            "source": "decision",
            "target": "end",
            "condition": "yes",
            "evidence": "Done.",
        },
        {
            "source": "decision",
            "target": "other",
            "condition": "no",
            "evidence": "Done.",
        },
    ]
    assert not any(
        f.kind == "missing_action" and "r2" in f.requirement_ids
        for f in verify_plan(ProcessPlan.model_validate(raw), requirements())
    )


def test_executable_catalog_rejects_xor_branches_joined_with_and():
    from app.bpmn.motifs import analyze_tokens

    raw = small_plan().model_dump()
    raw["nodes"] += [
        {
            "id": "split",
            "kind": "exclusiveGateway",
            "name": "Choice",
            "evidence": ["Done."],
        },
        {
            "id": "join",
            "kind": "parallelGateway",
            "name": "Wait",
            "evidence": ["Done."],
        },
    ]
    raw["flows"] = [
        {"source": a, "target": b, "condition": c, "evidence": "Done."}
        for a, b, c in [
            ("start", "split", None),
            ("split", "receive", "yes"),
            ("split", "confirm", "no"),
            ("receive", "join", None),
            ("confirm", "join", None),
            ("join", "end", None),
        ]
    ]
    assert analyze_tokens(ProcessPlan.model_validate(raw))["deadlocks"] == ["join"]
    raw["nodes"][-2]["kind"] = "parallelGateway"
    raw["flows"][1]["condition"] = None
    raw["flows"][2]["condition"] = None
    assert analyze_tokens(ProcessPlan.model_validate(raw))["can_complete"]


def test_async_answers_resume_then_delete_without_losing_facts(client, monkeypatch):
    import app.main as main

    store = main.app.state.store
    q = question()
    job = store.submit({"text": "Receive request"})
    main.app.state.product.access_job(job["id"], client.test_user["id"])
    state = {
        "text": "Receive request",
        "questions_internal": [q.model_dump()],
        "facts": {},
        "result": {"status": "needs_clarification", "questions": [q.public()]},
    }
    store.save(job["id"], state, "needs_clarification", "needs_clarification")
    received = []

    def resume(payload, checkpoint):
        received.extend(payload["new_answers"])
        return {
            "status": "completed",
            "bpmn": "<test/>",
            "xml": "<test/>",
            "model_id": "test",
        }

    monkeypatch.setattr(main.connector, "generate", resume)
    missing = client.post(
        "/api/v1/jobs/" + job["id"] + "/answers", json={"answers": {"wrong": "Finish"}}
    )
    assert missing.status_code == 422
    result = client.post(
        "/api/v1/jobs/" + job["id"] + "/answers",
        json={"answers": {q.public()["id"]: "Finish"}},
        headers={"Prefer": "respond-async"},
    )
    assert result.status_code == 202
    for _ in range(60):
        result = client.get("/api/v1/jobs/" + job["id"]).json()
        if result["status"] == "completed":
            break
        time.sleep(0.03)
    assert result["status"] == "completed" and received == [
        {
            "key": q.key,
            "answer": "Finish",
            "requirement_id": "r1",
            "field": "next_action",
        }
    ]
    assert client.delete("/api/v1/jobs/" + job["id"]).status_code == 204


def test_inference_failure_checkpoint_does_not_automatically_repeat(
    client, monkeypatch
):
    import app.main as main
    from app.provider import ProviderError

    calls = []

    def failed(state, checkpoint):
        calls.append(1)
        state["inference_pending"] = True
        checkpoint("audit")
        raise ProviderError("MODEL_REQUEST_FAILED")

    monkeypatch.setattr(main.connector, "generate", failed)
    response = client.post(
        "/api/v1/bpmn/generate", json={"text": "Receive private request"}
    )
    assert response.status_code == 503
    jid = response.json()["job_id"]
    assert (
        len(calls) == 1
        and main.app.state.store.get(jid)["payload"]["inference_pending"]
    )
    time.sleep(0.35)
    assert len(calls) == 1
    assert client.post("/api/v1/jobs/" + jid + "/retry").status_code == 202


def test_empty_evidence_is_never_support():
    from app.contracts import resolve_evidence

    assert not supported("", "Any source")
    req = Requirement(id="r1", kind="action", text="Check", source_id="s1")
    raw = Requirements(process=True, items=[req])
    assert verify_requirements(raw, {"s1": "Agent checks the sample."})
    resolved = resolve_evidence(raw, {"s1": "Agent checks the sample."})
    assert resolved.items[0].quote == "Agent checks the sample."
    assert not verify_requirements(resolved, {"s1": "Agent checks the sample."})


def test_parallel_startup_and_claim_do_not_duplicate(tmp_path):
    def open_store(_):
        return JobStore(
            "sqlite:///" + str(tmp_path / "shared.sqlite3"),
            key_path=tmp_path / "shared.key",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        stores = list(pool.map(open_store, range(4)))
    stores[0].submit({"text": "secret"}, idem="same")
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda s: s.claim("worker" + str(id(s))), stores))
    assert sum(x is not None for x in claims) == 1
    for s in stores:
        s.close()


def test_import_rejects_wrong_lane_and_participant_references():
    report = validate_bpmn(
        xml(
            BASE
            + '<laneSet id="L"><lane id="lane"><flowNodeRef>a</flowNodeRef></lane></laneSet>'
        )
    )
    assert "LANE_REFERENCE" in {x["code"] for x in report["issues"]}
    document = xml(BASE).replace(
        "</definitions>",
        '<collaboration id="C"><participant id="Pool" processRef="missing"/></collaboration></definitions>',
    )
    assert "PARTICIPANT_REFERENCE" in {
        x["code"] for x in validate_bpmn(document)["issues"]
    }
