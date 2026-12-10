"""Regressions for supplied incremental process descriptions, without inference."""

from types import SimpleNamespace

import pytest
from app.bpmn.coverage import source_action_label, source_actions
from app.bpmn.motifs import analyze_tokens
from app.bpmn.outline import ProcessOutline, compile_outline
from app.source_text import accumulate_process_context, russian_presentation


def test_imperative_build_request_is_not_a_process_trigger():
    from app.source_text import conversational_meta

    assert conversational_meta("Построй диаграмму закупки оборудования.")
    assert not conversational_meta("Закупщик проверяет заявку.")


def test_explicit_correction_replaces_old_fact_and_retains_its_branch():
    previous = "Аналитик изучает заявку.\nЕсли руководитель отказал, аналитик фиксирует причину и уведомляет инициатора.\nЕсли руководитель одобрил, аналитик передаёт задачу разработчикам."
    corrected = accumulate_process_context(
        previous,
        "Исправление: причину отказа формулирует руководитель, аналитик только регистрирует её и уведомляет инициатора.",
    )
    assert "фиксирует причину" not in corrected
    assert (
        "Если руководитель отказал, причину отказа формулирует руководитель"
        in corrected
    )
    assert corrected.count("уведомляет инициатора") == 1
    assert "Если руководитель одобрил" in corrected
    assert "Аналитик изучает заявку" in corrected


def test_ordinary_incremental_addition_does_not_supersede_prior_work():
    context = accumulate_process_context(
        "HR создаёт заявку.", "HR исправляет заявку и отправляет её на проверку."
    )
    assert "HR создаёт заявку" in context and "HR исправляет заявку" in context


def test_complete_description_is_preserved_exactly_when_no_cleaning_is_needed():
    description = "Участники: оператор и контролёр. Оператор регистрирует обращение. Контролёр проверяет обращение."
    assert accumulate_process_context("", description) == description
    assert (
        accumulate_process_context(description, "Контролёр закрывает обращение.")
        == description + "\n\nКонтролёр закрывает обращение."
    )


def test_ambiguous_correction_preserves_evidence_for_clarification():
    previous = "Юрист проверяет договор.\nМенеджер проверяет договор."
    result = accumulate_process_context(
        previous, "Исправление: директор проверяет договор."
    )
    assert (
        "Юрист проверяет договор" in result and "Менеджер проверяет договор" in result
    )
    assert "директор проверяет договор" in result


def test_correction_inside_single_numbered_message_supersedes_original():
    text = "Шаг 1:\nЕсли бюджета нет, заявку надо отклонить.\nШаг 2:\nЕсли бюджет есть, закупщик оформляет заказ.\nШаг 3:\nСтоп. Я неправильно сказал: при отсутствии бюджета не надо сразу отклонять. Финансист возвращает заявку руководителю."
    result = accumulate_process_context("", text)
    assert "заявку надо отклонить" not in result
    assert "при отсутствии бюджета не надо сразу отклонять" in result
    assert "закупщик оформляет заказ" in result
    assert "Финансист возвращает заявку руководителю" in result
    assert "Шаг " not in result and "Я неправильно сказал" not in result


def test_context_removes_step_headings_and_only_exact_chatter():
    result = accumulate_process_context(
        "",
        "Шаг 1:\nХочу описать процесс возврата товара.\nШаг 2:\nОператор проверяет заявку.\nКстати, сколько весит Луна?\nладно неважно\nШаг 3:\nСклад получает товар.",
    )
    assert (
        result
        == "Хочу описать процесс возврата товара.\nОператор проверяет заявку.\nСклад получает товар."
    )


@pytest.mark.parametrize(
    "aside", ["Кстати, сколько весит Юпитер?", "К слову, какая глубина океана?"]
)
def test_asides_are_classified_without_named_offtopic_subjects(aside):
    context = "Оператор проверяет заявку."
    assert accumulate_process_context(context, aside) == context
    nominal = "Регистрация документа. Проверка документа."
    assert accumulate_process_context(context, nominal) == context + "\n\n" + nominal


def test_business_uncertainty_is_retained_even_when_introduced_as_aside():
    context = "Оператор проверяет заявку."
    result = accumulate_process_context(context, "Кстати, кто утверждает заявку?")
    assert "кто утверждает заявку?" in result


def test_keyboard_testing_is_never_an_unknown_nominal_business_activity():
    rows = source_actions(
        {
            "s1": "банан трактор синий четверг 9283 фыва олджф",
            "s2": "Регистрация документа.",
        }
    )
    assert all(not row["applicable"] for row in rows if row["source_id"] == "s1")
    assert any(row["applicable"] for row in rows if row["source_id"] == "s2")


@pytest.mark.parametrize(
    "question",
    [
        "Сколько весит Юпитер?",
        "А сколько весит Луна?",
        "Оператор утверждает заявку?",
        "Which employee approves it?",
    ],
)
def test_direct_questions_preserve_uncertainty_without_asserting_business_work(
    question,
):
    assert not any(
        row["applicable"] for row in source_actions({"s1": question}, ["Оператор"])
    )


def test_exact_procurement_correction_preserves_parallel_recheck_and_all_prior_work():
    steps = [
        "Нужно описать согласование закупки оборудования. Заявку создаёт руководитель отдела, дальше её проверяет закупщик.",
        "После первичной проверки одновременно должны пройти финансовая и техническая проверки.",
        "Финансист проверяет наличие бюджета, технический специалист — соответствие оборудования требованиям.",
        "Продолжить можно только если обе проверки завершены.",
        "Если бюджета нет, заявку надо отклонить.",
        "Если бюджет есть, закупщик оформляет заказ.",
        "Стоп. Я неправильно сказал: при отсутствии бюджета не надо сразу отклонять. Финансист возвращает заявку руководителю, тот может изменить состав оборудования и отправить её снова.",
        "Техническую проверку при этом тоже надо проходить заново.",
    ]
    numbered = "\n".join(
        "Шаг " + str(i) + ":\n" + text for i, text in enumerate(steps, 1)
    )
    combined = accumulate_process_context("", numbered)
    incremental = ""
    for step in steps:
        incremental = accumulate_process_context(incremental, step)
    for result in (combined, incremental):
        assert "заявку надо отклонить" not in result
        for fragment in (
            "Заявку создаёт руководитель отдела",
            "проверяет закупщик",
            "одновременно должны пройти финансовая и техническая проверки",
            "обе проверки завершены",
            "закупщик оформляет заказ",
            "Финансист возвращает заявку руководителю",
            "изменить состав оборудования",
            "отправить её снова",
            "Техническую проверку при этом тоже надо проходить заново",
        ):
            assert fragment in result


def test_meta_and_control_flow_are_not_performed_work():
    rows = source_actions(
        {
            "s1": "Строим процесс согласования изменения системы.",
            "s2": "После разработчиков и ИБ процесс снова объединяется и идёт руководителю проекта.",
        },
        ["Руководитель проекта"],
    )
    assert rows and all(
        not row["applicable"] and row.get("control_only") for row in rows
    )


def test_named_actor_describing_work_is_not_meta_chat():
    rows = source_actions({"s1": "HR описывает процесс сотруднику."}, ["HR"])
    assert any(row["applicable"] for row in rows)


def test_passive_explicit_work_is_preserved_without_inventing_an_executor():
    rows = source_actions(
        {"s1": "Если всё нормально, пропуск выпускается и сотрудник его получает."},
        ["сотрудник"],
    )
    release = next(row for row in rows if row["source_action"] == "выпускается")
    receive = next(row for row in rows if row["source_action"] == "получает")
    assert (
        release["applicable"]
        and release["actor"] is None
        and release["executor_unspecified"]
    )
    assert source_action_label(release) == "пропуск выпускается"
    assert source_action_label(receive) == "получить пропуск"


def test_passive_work_retains_explicit_declared_agent_and_ignores_instruments():
    rows = source_actions(
        {"s1": "Пропуск выпускается службой безопасности."}, ["служба безопасности"]
    )
    release = next(row for row in rows if row["applicable"])
    assert (
        release["actor"] == "службой безопасности"
        and not release["executor_unspecified"]
    )
    rows = source_actions({"s1": "Документ заверяется печатью."}, ["юрист"])
    work = next(row for row in rows if row["applicable"])
    assert work["actor"] is None and work["executor_unspecified"]


def test_source_label_preserves_word_order_and_case():
    rows = source_actions(
        {"s1": "Руководитель формулирует причину отказа."}, ["Руководитель"]
    )
    assert (
        source_action_label(next(row for row in rows if row["applicable"]))
        == "формулировать причину отказа"
    )


def test_corrected_refusal_keeps_notification_with_analyst_after_subject_change():
    previous = "Если руководитель отказал, аналитик фиксирует причину и уведомляет инициатора. Если одобрил — аналитик передаёт задачу разработчикам."
    corrected = accumulate_process_context(
        previous,
        "Исправление: причину отказа формулирует руководитель, аналитик только регистрирует её и уведомляет инициатора.",
    )
    rows = source_actions({"s1": corrected}, ["руководитель", "аналитик"])
    applicable = [row for row in rows if row["applicable"]]
    assert (
        next(row for row in applicable if row["source_action"] == "формулирует")[
            "actor"
        ]
        == "руководитель"
    )
    assert (
        next(row for row in applicable if row["source_action"] == "регистрирует")[
            "actor"
        ]
        == "аналитик"
    )
    assert (
        next(row for row in applicable if row["source_action"] == "уведомляет")["actor"]
        == "аналитик"
    )
    assert len([row for row in applicable if row["source_action"] == "уведомляет"]) == 1


def test_unspecified_return_executor_is_not_confused_with_trailing_recipient():
    rows = source_actions({"s1": "Если есть проблема, заявку возвращают HR."}, ["HR"])
    work = next(row for row in rows if row["applicable"])
    assert (
        work["source_action"] == "возвращают"
        and work["actor"] is None
        and work["executor_unspecified"]
    )
    assert source_action_label(work) == "вернуть заявку"


def test_compiler_removes_control_task_and_meta_start():
    sources = {
        "s1": "Строим процесс согласования изменения системы.",
        "s2": "Аналитик изучает заявку.",
        "s3": "После разработчиков процесс идёт руководителю проекта.",
        "s4": "Руководитель проекта утверждает заявку.",
    }
    value = ProcessOutline(
        process=True,
        title="Согласование",
        participants=["Аналитик", "Руководитель проекта"],
        trigger="Строится процесс согласования изменения системы",
        trigger_source_ids=["s1"],
        stages=[
            dict(
                key="review", name="Изучить заявку", actor="Аналитик", source_ids=["s2"]
            ),
            dict(
                key="transfer",
                name="Процесс передаётся руководителю проекта",
                actor="Аналитик",
                source_ids=["s3"],
            ),
            dict(
                key="approval",
                name="Утвердить заявку",
                actor="Руководитель проекта",
                source_ids=["s4"],
            ),
        ],
        blocks=[
            dict(kind="action", stage=key) for key in ("review", "transfer", "approval")
        ],
    )
    compiled = compile_outline(value, sources)
    assert compiled.plan.start_event == "Начало процесса"
    assert [
        node.semantic_stage_id for node in compiled.plan.nodes if node.kind == "task"
    ] == ["review", "approval"]
    assert analyze_tokens(compiled.plan)["can_complete"]


@pytest.mark.parametrize(
    "trigger,expected",
    [
        ("Оформление нового сотрудника", "После оформления сотрудника"),
        ("После оформления сотрудника", "После оформления сотрудника"),
        ("Заявка получена", "Заявка получена"),
    ],
)
def test_start_preserves_completed_precondition_without_adding_performed_work(
    trigger, expected
):
    sources = {"s1": "HR создаёт заявку после оформления сотрудника."}
    value = ProcessOutline(
        process=True,
        title="Пропуск",
        participants=["HR"],
        trigger=trigger,
        trigger_source_ids=["s1"],
        stages=[
            dict(key="create", name="Создать заявку", actor="HR", source_ids=["s1"])
        ],
        blocks=[dict(kind="action", stage="create")],
    )
    compiled = compile_outline(value, sources)
    assert compiled.plan.start_event == expected
    tasks = [n for n in compiled.plan.nodes if n.kind == "task"]
    assert len(tasks) == 1 and tasks[0].semantic_stage_id == "create"
    assert (
        next(r.text for r in compiled.requirements.items if r.kind == "trigger")
        == expected
    )


def test_mutually_exclusive_return_conditions_cannot_become_simultaneous_work():
    sources = {
        "s1": "Оператор проверяет заявку.",
        "s2": "Если товар подходит под условия возврата, оператор подтверждает возврат.",
        "s3": "Если товар не подходит под условия возврата, оператор указывает причину отказа.",
    }
    value = ProcessOutline(
        process=True,
        title="Возврат",
        participants=["оператор"],
        trigger="Получена заявка",
        trigger_source_ids=["s1"],
        stages=[
            dict(
                key="check",
                name="Проверить заявку",
                actor="оператор",
                source_ids=["s1"],
            ),
            dict(
                key="accept",
                name="Подтвердить возврат",
                actor="оператор",
                source_ids=["s2"],
            ),
            dict(
                key="reject",
                name="Указать причину отказа",
                actor="оператор",
                source_ids=["s3"],
            ),
        ],
        blocks=[
            dict(kind="action", stage="check"),
            dict(
                kind="parallel",
                source_ids=["s2", "s3"],
                branches=[
                    dict(
                        source_ids=["s2"], blocks=[dict(kind="action", stage="accept")]
                    ),
                    dict(
                        source_ids=["s3"], blocks=[dict(kind="action", stage="reject")]
                    ),
                ],
            ),
        ],
    )
    compiled = compile_outline(value, sources)
    gateways = [n for n in compiled.plan.nodes if n.kind.endswith("Gateway")]
    assert gateways and all(
        n.kind == "exclusiveGateway" and n.actor is None for n in gateways
    )
    assert any("не подходит" in (f.condition or "") for f in compiled.plan.flows)
    assert analyze_tokens(compiled.plan)["can_complete"]


def _parallel_review_example(repeat_technical):
    sources = {
        "s1": "Финансист проверяет бюджет.",
        "s2": "Технический специалист проверяет оборудование.",
        "s3": "Финансовая и техническая проверки выполняются одновременно.",
        "s4": "Если бюджета нет, финансист возвращает заявку руководителю.",
        "s5": "Руководитель исправляет состав оборудования и отправляет заявку снова.",
    }
    if repeat_technical:
        sources["s6"] = (
            "Обе проверки после исправления надо пройти заново."
            if repeat_technical == "both"
            else "Техническую проверку при этом тоже надо проходить заново."
        )
    value = ProcessOutline(
        process=True,
        title="Закупка",
        participants=["Финансист", "Технический специалист", "Руководитель"],
        trigger="Заявка получена",
        trigger_source_ids=["s1"],
        stages=[
            dict(
                key="finance",
                name="Финансовая проверка бюджета",
                actor="Финансист",
                source_ids=["s1"],
            ),
            dict(
                key="technical",
                name="Техническая проверка оборудования",
                actor="Технический специалист",
                source_ids=["s2"],
            ),
            dict(
                key="return",
                name="Вернуть заявку",
                actor="Финансист",
                source_ids=["s4"],
            ),
            dict(
                key="fix",
                name="Исправить оборудование и отправить заявку",
                actor="Руководитель",
                source_ids=["s5"],
            ),
        ],
        blocks=[
            dict(
                kind="parallel",
                source_ids=["s3"],
                branches=[
                    dict(blocks=[dict(kind="action", stage="finance")]),
                    dict(blocks=[dict(kind="action", stage="technical")]),
                ],
            ),
            dict(
                kind="repeat",
                target_stage="finance",
                repeat_when="Бюджета нет",
                exit_when="Бюджет есть",
                source_ids=["s4", "s5"] + (["s6"] if repeat_technical else []),
                blocks=[
                    dict(kind="action", stage="return"),
                    dict(kind="action", stage="fix"),
                ],
            ),
        ],
    )
    return value, sources


@pytest.mark.parametrize("repeat_technical", [False, True, "both"])
def test_parallel_financial_and_technical_reviews_restart_together_only_when_stated(
    repeat_technical,
):
    from app.bpmn.outline import OutlineCompileError

    value, sources = _parallel_review_example(repeat_technical)
    if not repeat_technical:
        with pytest.raises(OutlineCompileError, match="REPEAT_SCOPE"):
            compile_outline(value, sources)
        return
    compiled = compile_outline(value, sources)
    split = next(n for n in compiled.plan.nodes if n.kind == "parallelGateway")
    fix = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "fix")
    entry = next(f.target for f in compiled.plan.flows if f.source == fix.id)
    assert any(
        n.id == entry and n.kind == "exclusiveGateway" for n in compiled.plan.nodes
    )
    assert any(f.source == entry and f.target == split.id for f in compiled.plan.flows)
    assert not any(
        f.source == fix.id
        and f.target
        == next(n.id for n in compiled.plan.nodes if n.semantic_stage_id == "finance")
        for f in compiled.plan.flows
    )
    assert analyze_tokens(compiled.plan)["can_complete"]
    from app.contracts import verify_plan

    assert not [
        finding
        for finding in verify_plan(compiled.plan, compiled.requirements)
        if finding.kind in {"wrong_parallelism", "wrong_loop"}
    ]


def test_parallel_group_does_not_hide_a_real_bypass_inside_required_financial_review():
    from app.bpmn.planning import ProcessPlan
    from app.contracts import verify_plan

    value, sources = _parallel_review_example(True)
    compiled = compile_outline(value, sources)
    finance = next(n for n in compiled.plan.nodes if n.semantic_stage_id == "finance")
    split = next(n for n in compiled.plan.nodes if n.kind == "parallelGateway")
    join = next(f.target for f in compiled.plan.flows if f.source == finance.id)
    raw = compiled.plan.model_dump()
    evidence = sources["s1"]
    raw["nodes"].extend(
        [
            dict(
                id="optional_finance",
                kind="exclusiveGateway",
                name="Пропустить проверку бюджета?",
                evidence=[evidence],
            ),
            dict(
                id="finance_merge",
                kind="exclusiveGateway",
                name="Продолжение финансовой ветви",
                evidence=[evidence],
            ),
        ]
    )
    for flow in raw["flows"]:
        if flow["source"] == split.id and flow["target"] == finance.id:
            flow["target"] = "optional_finance"
        if flow["source"] == finance.id and flow["target"] == join:
            flow["target"] = "finance_merge"
    raw["flows"].extend(
        [
            dict(
                source="optional_finance",
                target=finance.id,
                condition="Проверять",
                evidence=evidence,
            ),
            dict(
                source="optional_finance",
                target="finance_merge",
                condition="Пропустить",
                evidence=evidence,
            ),
            dict(source="finance_merge", target=join, evidence=evidence),
        ]
    )
    bad = ProcessPlan.model_validate(raw)
    assert analyze_tokens(bad)["can_complete"]
    assert any(
        finding.kind == "wrong_loop"
        and finding.confirmation == "confirmed"
        and "without repeating" in finding.explanation
        for finding in verify_plan(bad, compiled.requirements)
    )


@pytest.mark.parametrize("explicit_binding", [False, True])
@pytest.mark.parametrize("branch_sources", [False, True])
def test_compiler_recovers_omitted_passive_action_inside_its_confirmed_branch(
    explicit_binding, branch_sources
):
    sources = {
        "s1": "Безопасность проверяет заявку.",
        "s2": "Если всё нормально, пропуск выпускается и сотрудник его получает.",
        "s3": "Если есть проблема, HR исправляет заявку.",
    }
    ids = (
        [
            row["action_id"]
            for row in source_actions(sources, ["Безопасность", "сотрудник", "HR"])
            if row["applicable"] and row["source_id"] == "s2"
        ]
        if explicit_binding
        else []
    )
    value = ProcessOutline(
        process=True,
        title="Выдача пропуска",
        participants=["Безопасность", "сотрудник", "HR"],
        trigger="Заявка получена",
        trigger_source_ids=["s1"],
        stages=[
            dict(
                key="review",
                name="Проверить заявку",
                actor="Безопасность",
                source_ids=["s1"],
            ),
            dict(
                key="receive",
                name="Получить",
                actor="сотрудник",
                source_ids=["s2"],
                source_action_ids=ids,
            ),
            dict(key="fix", name="Исправить заявку", actor="HR", source_ids=["s3"]),
        ],
        blocks=[
            dict(kind="action", stage="review"),
            dict(
                kind="decision",
                name="Результат проверки",
                source_ids=["s1"],
                branches=[
                    dict(
                        condition="Всё нормально",
                        source_ids=["s2"] if branch_sources else [],
                        blocks=[dict(kind="action", stage="receive")],
                    ),
                    dict(
                        condition="Есть проблема",
                        source_ids=["s3"] if branch_sources else [],
                        blocks=[dict(kind="action", stage="fix")],
                    ),
                ],
            ),
        ],
    )
    compiled = compile_outline(value, sources)
    tasks = [node for node in compiled.plan.nodes if node.kind == "task"]
    release = next(node for node in tasks if "выпускается" in node.name)
    receive = next(node for node in tasks if "получить" in node.name.casefold())
    assert release.actor is None and receive.actor == "сотрудник"
    assert "пропуск" in receive.name.casefold()
    assert any(
        flow.source == release.id and flow.target == receive.id
        for flow in compiled.plan.flows
    )
    assert any(warning["kind"] == "wrong_actor" for warning in compiled.warnings)
    assert analyze_tokens(compiled.plan)["can_complete"]


@pytest.mark.parametrize(
    "text",
    [
        "Кто exactly инициирует процесс?",
        "Передаёт puis документы.",
        "ПодписьDirector/менеджера",
        "Какой otherLiteral вариант?",
    ],
)
def test_russian_presentation_rejects_reported_language_corruption(text):
    value = SimpleNamespace(model_dump=lambda **kwargs: {"assistant_message": text})
    with pytest.raises(ValueError, match="USER_TEXT_LANGUAGE_INVALID"):
        russian_presentation(value, SimpleNamespace(restore=lambda payload: payload))


def test_russian_presentation_keeps_business_acronyms_and_quoted_literals():
    value = SimpleNamespace(
        model_dump=lambda **kwargs: {
            "assistant_message": "HR проверяет заявку в ERP. Задача «Director / manager» сохранена."
        }
    )
    russian_presentation(value, SimpleNamespace(restore=lambda payload: payload))
