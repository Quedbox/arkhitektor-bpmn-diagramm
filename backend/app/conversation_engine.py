"""A bounded conversation interpreter around the existing generation pipeline."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import prompts
from .diagram_state import DiagramEdit, apply_edits, canonical_graph
from .inference import InferenceSession
from .privacy import enforce_provider_policy
from .provider import FixtureProvider
from .source_text import (
    accumulate_process_context,
    clean_description,
    collection_pending,
    explicit_correction,
    russian_presentation,
    uncertain_actions,
)
from .telemetry import record


class ChatQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(min_length=2, max_length=5)


class ChatInterpretation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assistant_message: str = Field(min_length=1, max_length=2000)
    summary: str = Field(max_length=4000)
    title: str = Field(min_length=1, max_length=120)
    ready_for_diagram: bool = False
    questions: list[ChatQuestion] = Field(default_factory=list, max_length=3)
    edits: list[DiagramEdit] = Field(default_factory=list, max_length=8)
    restore_version_number: int | None = Field(default=None, ge=1)
    contributes_to_process: bool = True


def _mask_context(value, privacy, field=""):
    if isinstance(value, dict):
        return {k: _mask_context(v, privacy, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_context(v, privacy, field) for v in value]
    if isinstance(value, str) and field not in {
        "id",
        "source",
        "target",
        "lane_id",
        "selected_element_id",
        "target_id",
        "other_id",
        "kind",
        "operation",
        "role",
        "end_mode",
        "default_flow",
    }:
        return privacy.mask(value)
    return value


def _business_actions(text):
    from .bpmn.coverage import source_actions

    return [
        r
        for r in source_actions({"description": text})
        if r["applicable"]
        and r.get("normalized_action")
        and r["normalized_action"]
        not in {
            "любить",
            "нравиться",
            "весить",
            "хотеть",
            "сказать",
            "описать",
            "помнить",
            "есть",
            "быть",
        }
    ]


def _generation_request(text):
    return bool(
        re.search(
            r"\b(?:сделай|делай|построй|сгенерируй|создай|покажи|продолжай|повтори|попробуй)\b",
            text,
            re.I,
        )
    )


def _public_chat_questions(questions):
    return [
        {
            "id": "chat_" + str(i),
            "question": q["question"],
            "options": q["options"],
            "reason": "",
        }
        for i, q in enumerate(questions[:1])
    ]


def execute_turn(connector, state, checkpoint):
    turn = state["conversation_turn"]
    current = turn.get("current_version")
    content = clean_description(state["text"])
    context = clean_description(turn.get("process_context", ""))
    enforce_provider_policy(connector.provider)
    if turn.get("operation") == "review":
        return review_turn(connector, state, checkpoint)
    if re.fullmatch(
        r"\s*(?:спасибо(?:\s+большое)?|благодарю|понятно|хорошо|отлично|thanks(?:\s+a\s+lot)?|thank\s+you|ok)[\s.!😊👍]*",
        content,
        re.I,
    ):
        return {
            "status": "completed",
            "assistant_message": "Пожалуйста. Продолжайте уточнять процесс, когда потребуется.",
            "summary": turn.get("summary", ""),
            "_pending_generation": turn.get("pending_generation"),
        }
    previous_context = context
    history = turn.get("answered_question_history", turn.get("answered_questions", []))
    known_answers = list(
        {a["question"].strip().casefold(): a for a in history}.values()
    )
    actions = _business_actions(content)
    source_correction = explicit_correction(content) or bool(
        re.search(
            r"\b(?:удали\w*|убери\w*|исключи\w*)\b[^.!?\n]*\b(?:выдуман\w*|неподтвержд\w*|ветк\w*|ветв\w*)\b",
            content,
            re.I,
        )
    )
    source_update = bool(
        current
        and current.get("source") == "ai"
        and current.get("outline")
        and (
            actions
            or source_correction
            or re.search(
                r"\b(?:после|затем|потом|если|исправление|поправка|одновременно|заверша\w*)\b",
                content,
                re.I,
            )
        )
        and (
            source_correction
            or not re.search(
                r"\b(?:переимен\w*|удали\w*|добавь|вставь|этот\s+блок|это\s+действие)\b",
                content,
                re.I,
            )
        )
        and not (
            turn.get("selected_element_id")
            and re.search(
                r"\b(?:переимен\w*|удали\w*|добавь|вставь|этот\s+блок|это\s+действие)\b",
                content,
                re.I,
            )
        )
    )
    if current is None or source_update:
        if len(context) + len(content) + 2 > 12000:
            return {
                "status": "completed",
                "assistant_message": "Описание достигло лимита. Сформулируйте текущий процесс компактнее в новом диалоге.",
                "process_context": context,
                "summary": turn.get("summary", ""),
            }
        context = accumulate_process_context(context, content)
    # Persist the newly supplied facts before any inference/checkpoint can
    # fail. A failed attempt must not lose the latest user step on the next turn.
    state["process_context"] = context
    state["answered_question_history"] = known_answers
    state["source_update"] = source_update
    uncertain = (
        uncertain_actions(context, known_answers)
        if current is None or source_update
        else []
    )
    if uncertain:
        import hashlib

        from .bpmn.coverage import source_action_label

        question = "Кто выполняет действие «" + source_action_label(uncertain[0]) + "»?"
        return {
            "status": "completed",
            "assistant_message": "Исполнитель пока не подтверждён. Уточним только его.",
            "process_context": context,
            "summary": turn.get("summary", ""),
            "_pending_generation": None,
            "answered_question_history": known_answers,
            "questions": [
                {
                    "id": "actor_" + hashlib.sha256(question.encode()).hexdigest()[:12],
                    "question": question,
                    "options": [],
                    "reason": "",
                }
            ],
        }
    if (
        (current is None or source_update)
        and collection_pending(context)
        and not (_generation_request(content) and not actions and not source_correction)
    ):
        return {
            "status": "completed",
            "assistant_message": "Сведения сохранены. Продолжим по шагам, без добавления неизвестных веток и окончания.",
            "process_context": context,
            "summary": turn.get("summary", ""),
            "_pending_generation": None,
            "answered_question_history": known_answers,
            "questions": [
                {
                    "id": "chat_next_step",
                    "question": "Что происходит дальше в процессе?",
                    "options": [],
                    "reason": "",
                }
            ],
        }
    if isinstance(connector.provider, FixtureProvider):
        return {
            **fixture_turn(connector, state, context),
            "answered_question_history": known_answers,
        }
    privacy = connector.privacy_factory(
        {
            **(turn.get("pending_generation") or {}).get("pii", {}),
            **state.get("pii", {}),
        }
    )
    old_generation = state.get("generation_state")
    if (
        old_generation
        and not old_generation.get("outline")
        and not old_generation.get("questions_internal")
    ):
        previous_privacy = connector.privacy_factory(old_generation.get("pii", {}))
        state["generation_state"] = {
            "text": clean_description(
                previous_privacy.restore(old_generation.get("text", context))
            ),
            "calls": state.get("calls", 0),
            "tokens": state.get("tokens", 0),
        }
    pending = turn.get("pending_generation")
    # A new business step or correction changes the source, invalidating the
    # old outline's questions. A generation command uses the facts already
    # collected instead of becoming the answer to an unrelated old question.
    answer_values = list((turn.get("answers") or {}).values())
    narrative = content
    for answer in answer_values:
        narrative = re.sub(
            r"(?m)^" + re.escape(answer.strip()) + r"\s*$", "", narrative
        ).strip()
    new_business_facts = (
        bool(_business_actions(narrative)) if answer_values else bool(actions)
    )
    if pending and (
        new_business_facts
        or source_update
        or (
            not answer_values
            and _generation_request(content)
            and pending.get("questions_internal")
        )
    ):
        pending = None
        turn["pending_generation"] = None
        accepted = state.get("generation_state")
        if (
            not accepted
            or clean_description(privacy.restore(accepted.get("text", ""))) != context
        ):
            state.pop("generation_state", None)
            # A new generation has raw authoritative facts and no references
            # to the discarded poll's privacy tokens. Re-detect them using
            # the current recognizer rather than reusing stale false masks.
            privacy = connector.privacy_factory(state.get("pii", {}))
        if _generation_request(content) and not actions:
            context = previous_context
            state["process_context"] = context
    if pending:
        # Same-job retry keeps the accepted answer patch/layout checkpoint.
        # A new job has no generation_state and starts from the saved poll.
        generation = state.get("generation_state") or dict(pending)
        resumed = bool(state.get("generation_state"))
        if not generation.get("outline") and not generation.get("questions_internal"):
            # Older failed jobs may contain pre-fix sources but no validated
            # checkpoint. Reuse the user's facts, not stale parser records.
            generation = {
                "text": clean_description(privacy.restore(pending.get("text", context)))
            }
        if not resumed:
            generation.update(calls=0, tokens=0, attempts=[])
        generation["request_id"] = state.get("request_id")
        qs = generation.get("questions_internal", [])
        from .contracts import Question

        supplied = {**generation.get("chat_answers", {}), **(turn.get("answers") or {})}
        remaining = [
            q
            for q in qs
            if not supplied.get(Question.model_validate(q).public()["id"], "").strip()
        ]
        if (
            remaining
            and not turn.get("answers")
            and ("?" in content or re.search(r"\b(?:кстати|неважно)\b", content, re.I))
        ):
            return {
                "status": "completed",
                "assistant_message": "Описание процесса сохранено. Можно продолжить с последнего уточнения или добавить следующий шаг.",
                "process_context": previous_context,
                "summary": turn.get("summary", ""),
                "questions": [Question.model_validate(remaining[0]).public()],
                "_pending_generation": pending,
            }
        if remaining and not turn.get("answers"):
            supplied[Question.model_validate(remaining[0]).public()["id"]] = content
            remaining = remaining[1:]
        if remaining:
            return {
                "status": "completed",
                "assistant_message": "Ответ сохранён. Уточним следующий шаг.",
                "questions": [Question.model_validate(remaining[0]).public()],
                "process_context": context,
                "summary": turn.get("summary", ""),
                "_pending_generation": {**pending, "chat_answers": supplied},
            }
        if not resumed or generation.get("new_answers"):
            generation["new_answers"] = [
                {
                    "key": Question.model_validate(q).key,
                    "answer": supplied[Question.model_validate(q).public()["id"]],
                    "requirement_id": q["requirement_id"],
                    "field": q["field"],
                }
                for q in qs
            ]
        generation["chat_answers"] = supplied
        state["generation_state"] = generation

        def saved(stage):
            state["generation_state"] = generation
            state["calls"] = generation.get("calls", 0)
            checkpoint(stage)

        result = connector.generate(generation, saved)
        return _finalize_generation(
            result, generation, context, turn.get("summary", ""), known_answers, current
        )
    data = {
        "summary": turn.get("summary", ""),
        "source_context": context,
        "recent_messages": [
            {"role": m["role"], "content": m["content"][:1500]}
            for m in turn.get("messages", [])[-10:]
            if m["role"] == "user"
        ],
        "current_graph": canonical_graph(current["bpmn"]) if current else None,
        "selected_element_id": turn.get("selected_element_id"),
        "latest_request": content,
    }
    data["answered_questions"] = turn.get("answered_questions", [])
    data["answered_question_history"] = known_answers
    if data["selected_element_id"] and not any(
        n["id"] == data["selected_element_id"]
        for n in (data["current_graph"] or {}).get("nodes", [])
    ):
        data["selected_element_id"] = None
    selected = next(
        (
            n
            for n in (data["current_graph"] or {}).get("nodes", [])
            if n["id"] == data["selected_element_id"]
            and n["kind"] in {"task", "userTask", "scriptTask"}
        ),
        None,
    )
    if selected:
        data["default_insertion_actor"] = selected.get("actor")
    inherit_selected_actor = False
    if selected:
        from .bpmn.coverage import _doc, _lemmas, source_actions
        from .privacy import common_role

        roles = {n["actor"] for n in data["current_graph"]["nodes"] if n.get("actor")}
        mentioned = _lemmas(content, {"NOUN", "PROPN", "ADJ"})
        explicit_actor = any(
            r.get("actor")
            and (
                common_role(r["actor"])
                or any(t.pos_ == "PROPN" for t in _doc(r["actor"]))
                or any(
                    _lemmas(r["actor"], {"NOUN", "PROPN", "ADJ"})
                    & _lemmas(role, {"NOUN", "PROPN", "ADJ"})
                    for role in roles
                )
            )
            for r in source_actions({"request": content}, roles)
        )
        named_role = any(
            (words := _lemmas(role, {"NOUN", "PROPN", "ADJ"})) and words <= mentioned
            for role in roles
        )
        inherit_selected_actor = (
            not explicit_actor
            and not named_role
            and not re.search(
                r"\b(?:исполнител\w*|ответствен\w*|для|друг\w*)\b|в\s+дорожк",
                content,
                re.I,
            )
        )
    data["available_versions"] = [
        {"version_number": v["version_number"], "source": v["source"]}
        for v in turn.get("versions", [])
    ]
    # Rich, explicit first descriptions use the existing exact generation input
    # unchanged. Short turns are interpreted before a diagram can be published.
    full_description = False
    if current is None or source_update:
        # A stale conversational summary must not indefinitely block explicit
        # user facts. The generation pipeline still checks all missing evidence.
        from .bpmn.coverage import source_actions

        inventory = source_actions({"description": context})
        full_description = (
            bool(
                actions
                or source_update
                or _generation_request(content)
                or turn.get("answers")
            )
            and len(
                [
                    r
                    for r in inventory
                    if r["applicable"] and r.get("normalized_action") and r.get("actor")
                ]
            )
            >= 2
        )
    interpretation = None
    if not full_description:
        # With one explicitly performed, owned step, the first executor is
        # already known. Invite the next step without another model interview.
        # An explicit build command still follows the generation path below.
        collected_actions = _business_actions(context) if current is None else []
        if (
            current is None
            and actions
            and len(collected_actions) == 1
            and collected_actions[0].get("actor")
            and not _generation_request(content)
        ):
            return {
                "status": "completed",
                "assistant_message": "Первый шаг сохранён. Продолжим постепенно.",
                "process_context": context,
                "summary": turn.get("summary", ""),
                "questions": [
                    {
                        "id": "chat_next_step",
                        "question": "Что происходит после этого шага?",
                        "options": [],
                        "reason": "",
                    }
                ],
                "answered_question_history": known_answers,
                "_pending_generation": None,
            }
        session = InferenceSession(
            connector.provider,
            lambda **values: record(
                request_id=state.get("request_id"),
                model=connector.provider.model_id,
                **values,
            ),
        )
        session.calls = state.get("calls", 0)
        session.stage = "conversation"

        def saved():
            state.update(
                calls=session.calls, tokens=session.tokens, pii=privacy.mapping
            )
            checkpoint("conversation")

        session.before_call = saved
        session.after_call = saved
        session.on_attempt = lambda values: state.setdefault("attempts", []).append(
            values
        )
        # Keep response protocol IDs intact; user-facing text is masked again.
        import json

        from .provider import _parse_json_payload

        session.sanitize_response = lambda raw: json.dumps(
            _mask_context(_parse_json_payload(raw), privacy), ensure_ascii=False
        )
        if state.get("interpretation"):
            interpretation = ChatInterpretation.model_validate(state["interpretation"])
        else:

            def validate_chat(value):
                russian_presentation(value, privacy)
                if len(value.questions) > 1:
                    raise ValueError(
                        "Ask at most ONE next business question; acknowledge the other supplied facts."
                    )
                for q in privacy.restore(value.model_dump(mode="json"))["questions"]:
                    if re.search(
                        r"идентификатор|\b(?:XOR|AND|End Event|gateway|ID)\b|шлюз|точн\w* (?:имена|назван)|явн\w* (?:точк|событи)|по умолчанию|ветвь.*перв",
                        q["question"],
                        re.I,
                    ):
                        raise ValueError(
                            "Ask only a missing business fact, never technical identifiers, exact labels, notation or branch ordering."
                        )
                    if any(
                        q["question"].strip().casefold()
                        == a["question"].strip().casefold()
                        for a in known_answers
                    ):
                        raise ValueError(
                            "This question is already answered in answered_question_history; accept its bound answer."
                        )
                if not value.contributes_to_process and (
                    value.ready_for_diagram or value.edits or value.questions
                ):
                    raise ValueError(
                        "An unrelated conversational turn has no diagram changes or process clarification questions."
                    )
                if inherit_selected_actor and any(
                    e.operation == "insert_after"
                    and e.target_id == selected["id"]
                    and e.actor is not None
                    and privacy.restore(e.actor) != selected.get("actor")
                    for e in value.edits
                ):
                    raise ValueError(
                        "The latest request names no new executor. For an insertion after selected_element_id, use actor=null to inherit the CURRENT anchor actor; do not invent a role."
                    )
                if value.questions and value.edits:
                    raise ValueError(
                        "Return either unapplied clarification questions or applicable edits, never both. Facts already explicit in latest_request need no confirmation."
                    )
                if (
                    selected
                    and re.search(r"\b(?:добавь|добавить)\b", content, re.I)
                    and re.search(r"отправляет|выполняет|исполнитель", content, re.I)
                    and value.questions
                    and all(
                        re.search(r"тип|содержан|способ|нотац", q.question, re.I)
                        for q in value.questions
                    )
                ):
                    raise ValueError(
                        "The task and executor are stated. Message contents/technology/notation are not material missing process facts; apply the requested task."
                    )
                if (
                    selected
                    and re.search(
                        r"\b(?:добавь|вставь|добавить|вставить)\b", content, re.I
                    )
                    and not re.search(
                        r"\b(?:друг\w*|исполнитель|выполня\w*)\b", content, re.I
                    )
                    and value.questions
                    and all(
                        re.search(r"кто|исполнител|выполн", q.question, re.I)
                        for q in value.questions
                    )
                ):
                    raise ValueError(
                        "For a selected insertion anchor, inherit its CURRENT actor with actor=null; no actor clarification is needed."
                    )

            interpretation = session.complete(
                prompts.CHAT,
                _mask_context(data, privacy),
                ChatInterpretation,
                validate=validate_chat,
            )
            state["interpretation"] = interpretation.model_dump(mode="json")
            saved()
        output = privacy.restore(interpretation.model_dump(mode="json"))
        if not current and not interpretation.ready_for_diagram:
            if not interpretation.contributes_to_process:
                context = clean_description(turn.get("process_context", ""))
            output.update(
                status="completed",
                process_context=context,
                questions=_public_chat_questions(output["questions"]),
                _pending_generation=turn.get("pending_generation")
                if not interpretation.contributes_to_process
                else None,
            )
            return output
        if current:
            if interpretation.restore_version_number is not None:
                version = next(
                    (
                        v
                        for v in turn.get("versions", [])
                        if v["version_number"] == interpretation.restore_version_number
                    ),
                    None,
                )
                if version is None:
                    raise ValueError("Unknown restore version")
                output.update(status="completed", _restore_version_id=version["id"])
                return output
            if interpretation.questions or not interpretation.edits:
                output.update(
                    status="completed",
                    questions=_public_chat_questions(output["questions"]),
                )
                if interpretation.questions:
                    output["assistant_message"] = (
                        "Для изменения диаграммы уточните детали ниже."
                    )
                return output
            edits = [DiagramEdit.model_validate(e) for e in output["edits"]]
            candidate = apply_edits(
                current["bpmn"], edits, remove_empty_lanes=current.get("source") == "ai"
            )
            checkpoint("layout")
            imported = connector.import_bpmn(candidate)
            edited = imported["bpmn"]
            output.update(
                status="completed",
                bpmn=edited,
                graph=canonical_graph(edited),
                outline=None,
                validation=imported["validation"],
                review_status="draft",
                semantic_status="DRAFT",
                semantic_issues=[
                    {
                        "kind": "missing_evidence",
                        "confirmation": "unconfirmed",
                        "element_ids": [],
                        "explanation": "Изменения применены к текущей диаграмме. Проверьте обновлённые действия и маршруты.",
                    }
                ],
                change_summary=output["assistant_message"],
            )
            return output
    generation = state.setdefault(
        "generation_state",
        {
            "text": context,
            "calls": state.get("calls", 0),
            "tokens": state.get("tokens", 0),
            "answered_questions": known_answers,
        },
    )

    def saved(stage):
        state["calls"] = generation.get("calls", 0)
        checkpoint(stage)

    result = connector.generate(generation, saved)
    return _finalize_generation(
        result,
        generation,
        context,
        privacy.restore(interpretation.summary)
        if interpretation
        else turn.get("summary", ""),
        known_answers,
        current if source_update else None,
    )


def _finalize_generation(
    result, generation, context, summary, known_answers=(), current=None
):
    output = _generation_result(result, generation, context, summary)
    output["answered_question_history"] = list(known_answers)
    if (
        current
        and current.get("source") == "ai"
        and current.get("outline")
        and output.get("bpmn")
    ):
        from .diagram_state import preserve_element_ids, remap_issue_elements

        output["bpmn"], mapping = preserve_element_ids(current["bpmn"], output["bpmn"])
        output["xml"] = output["bpmn"]
        output["graph"] = canonical_graph(output["bpmn"])
        output["element_id_map"] = mapping
        output["semantic_issues"] = remap_issue_elements(
            output.get("semantic_issues", []), mapping
        )

        def remap_trace(value, key=""):
            if isinstance(value, dict):
                return {k: remap_trace(v, k) for k, v in value.items()}
            if isinstance(value, list):
                return [remap_trace(v, key) for v in value]
            return (
                mapping.get(value, value)
                if isinstance(value, str)
                and key in {"graph_nodes", "bpmn_elements", "bpmn_element_id"}
                else value
            )

        output["coverage_report"] = remap_trace(output.get("coverage_report"))
        # compiler_issues retain compiler IDs internally; verify_current maps
        # them once together with newly calculated issues.
        output["assistant_message"] = (
            "Обновил диаграмму с учётом новых сведений. Можно продолжать описание по шагам."
        )
    return output


def _generation_result(result, generation, context, summary):
    result = dict(result)
    if result["status"] == "completed" and not result.get("fixture"):
        actions = [
            r
            for r in (result.get("requirements") or {}).get("items", [])
            if r["kind"] == "action"
        ]
        if not result.get("plan", {}).get("lanes") or len(actions) < 2:
            return {
                "status": "completed",
                "process_context": context,
                "summary": summary,
                "assistant_message": "Для первой диаграммы нужно уточнить исполнителей и следующий основной шаг.",
                "questions": [
                    {
                        "id": "process_context",
                        "question": "Кто выполняет следующие действия и чем завершается процесс?",
                        "options": [
                            "Другой участник продолжает работу",
                            "Тот же участник завершает процесс",
                        ],
                    }
                ],
            }
    if result["status"] == "needs_clarification":
        result.update(
            status="completed",
            assistant_message="Нужно уточнить детали процесса. Можно выбрать вариант или ответить сообщением.",
            process_context=context,
            summary=summary,
        )
        result["_pending_generation"] = {
            k: v
            for k, v in generation.items()
            if k
            in {
                "text",
                "sources",
                "outline",
                "requirements",
                "plan",
                "questions_internal",
                "chat_answers",
                "pii",
                "facts",
                "rounds",
                "contract_version",
                "responses",
            }
        }
        result["questions"] = result.get("questions", [])[:1]
    else:
        from .bpmn.warnings import localize_explanation
        from .privacy import PrivacyFilter

        restored_sources = PrivacyFilter(generation.get("pii", {})).restore(
            generation.get("sources")
        )
        result.update(
            assistant_message="Построил диаграмму. Продолжайте уточнять процесс в чате или измените схему в редакторе.",
            process_context=context,
            summary=summary,
            title=result.get("plan", {}).get("title", "Новый процесс"),
            graph=canonical_graph(result["bpmn"]),
            sources=restored_sources,
            compiler_issues=[
                i
                for i in result.get("semantic_issues", [])
                if any(
                    w["kind"] == i["kind"]
                    and localize_explanation(w["explanation"]) == i["explanation"]
                    for w in generation.get("outline_warnings", [])
                )
            ],
        )
        if any(
            w["kind"] == "incomplete_process"
            for w in generation.get("outline_warnings", [])
        ):
            result.update(
                assistant_message="Показал известную часть процесса. Продолжение и окончание пока не заданы.",
                questions=[
                    {
                        "id": "chat_next_step",
                        "question": "Что происходит дальше в процессе?",
                        "options": [],
                        "reason": "",
                    }
                ],
            )
    return result


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "wrong_actor",
        "wrong_order",
        "wrong_branch",
        "wrong_loop",
        "missing_action",
        "missing_evidence",
        "wrong_parallelism",
    ]
    explanation: str = Field(min_length=1, max_length=600)
    element_ids: list[str] = Field(default_factory=list, max_length=8)
    quote: str = Field(default="", max_length=500)
    expected_action: str = Field(default="", max_length=150)


class CurrentReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complete: bool
    issues: list[ReviewIssue] = Field(default_factory=list, max_length=20)


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complete: bool
    accepted_indexes: list[int] = Field(default_factory=list, max_length=20)


def review_turn(connector, state, checkpoint):
    from .diagram_state import verify_current

    turn = state["conversation_turn"]
    current = turn.get("current_version")
    if not current:
        return {
            "status": "completed",
            "assistant_message": "Сначала опишите процесс или импортируйте диаграмму.",
        }
    checkpoint("review")
    checked = verify_current(current["bpmn"], current, connector)
    if not checked["validation"]["valid"]:
        return {
            "status": "completed",
            "review": checked,
            "assistant_message": "Найдены ошибки структуры. Исправьте отмеченные элементы.",
        }
    if isinstance(connector.provider, FixtureProvider):
        checked["review_status"] = "draft"
        return {
            "status": "completed",
            "review": checked,
            "assistant_message": "Структура проверена. Fixture не выполняет смысловую проверку.",
        }
    privacy = connector.privacy_factory(state.get("pii", {}))
    graph = canonical_graph(current["bpmn"])
    session = InferenceSession(
        connector.provider,
        lambda **values: record(
            request_id=state.get("request_id"),
            model=connector.provider.model_id,
            **values,
        ),
    )
    session.calls = state.get("calls", 0)
    session.stage = "review"

    def saved():
        state.update(calls=session.calls, tokens=session.tokens, pii=privacy.mapping)
        checkpoint("review")

    session.before_call = saved
    session.after_call = saved
    import json

    from .provider import _parse_json_payload

    session.sanitize_response = lambda raw: json.dumps(
        _mask_context(_parse_json_payload(raw), privacy), ensure_ascii=False
    )
    data = _mask_context(
        {
            "current_graph": graph,
            "summary": turn.get("summary", ""),
            "recent_messages": [
                {"role": m["role"], "content": m["content"][:1500]}
                for m in turn.get("messages", [])[-10:]
            ],
            "original_source": clean_description(
                (checked.get("sources") or current.get("sources") or {}).get(
                    "description", turn.get("process_context", "")
                )
            ),
        },
        privacy,
    )
    verdict = session.complete(
        prompts.CURRENT_REVIEW,
        data,
        CurrentReview,
        validate=lambda value: russian_presentation(value, privacy),
    )
    allowed = {e["id"] for e in graph["nodes"] + graph["flows"]}
    from .bpmn.coverage import _lemmas, source_actions
    from .contracts import supported

    raw_source = privacy.restore(data["original_source"])
    inventory = source_actions({"description": raw_source})
    model_issues = []
    for issue in privacy.restore(verdict.model_dump())["issues"]:
        if set(issue["element_ids"]) - allowed:
            verdict.complete = False
            continue
        if issue["kind"] in {"missing_action", "wrong_actor"}:
            verbs = _lemmas(issue["expected_action"], {"VERB"})
            if not verbs or not any(
                r["applicable"]
                and r.get("normalized_action") in verbs
                and supported(issue["quote"], r["source_quote"])
                for r in inventory
            ):
                continue
        if (
            issue["kind"] == "missing_evidence"
            and checked["review_status"] == "verified"
            and current.get("outline")
        ):
            # The deterministic source bindings and actual XML already prove
            # coverage. A model's claim that those bindings are absent cannot
            # invalidate their evidence; concrete route/actor defects still can.
            continue
        model_issues.append(
            {
                **issue,
                "confirmation": "unconfirmed",
                "anchor_is_context": not bool(issue["element_ids"]),
            }
        )
    if model_issues:
        decision = session.complete(
            prompts.REVIEW_FINDINGS,
            {**data, "proposed_findings": _mask_context(model_issues, privacy)},
            ReviewDecision,
        )
        model_issues = [
            i
            for index, i in enumerate(model_issues)
            if index in decision.accepted_indexes
        ]
        verdict.complete = decision.complete
    elif (
        verdict.issues
        and checked["review_status"] == "verified"
        and current.get("outline")
    ):
        verdict.complete = True
    # Original compiled source checks remain binding until a user changes the
    # semantic graph. A clean model opinion cannot suppress confirmed defects.
    deterministic = checked["semantic_issues"] if current.get("outline") else []
    all_issues = deterministic + model_issues
    if not verdict.complete and not all_issues:
        all_issues = [
            {
                "kind": "missing_evidence",
                "confirmation": "unconfirmed",
                "element_ids": [],
                "explanation": "Полную смысловую проверку подтвердить не удалось.",
            }
        ]
    checked.update(
        semantic_issues=all_issues,
        review_status="verified" if verdict.complete and not all_issues else "draft",
    )
    return {
        "status": "completed",
        "review": checked,
        "assistant_message": "Проверка завершена. Текущая диаграмма готова к использованию после сверки."
        if checked["review_status"] == "verified"
        else "Проверка завершена. Диаграмма требует сверки; замечания доступны под редактором.",
    }


def fixture_turn(connector, state, context):
    """Offline UI demonstration, explicitly labelled; never claims text semantics."""
    turn = state["conversation_turn"]
    current = turn.get("current_version")
    if current:
        if re.search(r"спасибо|thank", state["text"], re.I):
            return {
                "status": "completed",
                "assistant_message": "Пожалуйста. Демонстрационный режим не анализирует процесс.",
            }
        selected = turn.get("selected_element_id")
        graph = canonical_graph(current["bpmn"])
        anchor = next(
            (
                n
                for n in graph["nodes"]
                if n["id"] == selected
                and n["kind"] in {"task", "userTask", "scriptTask"}
            ),
            None,
        )
        if not anchor:
            anchor = next(
                n
                for n in graph["nodes"]
                if n["kind"] in {"task", "userTask", "scriptTask"}
            )
        candidate = apply_edits(
            current["bpmn"],
            [
                DiagramEdit(
                    operation="insert_after",
                    target_id=anchor["id"],
                    name="Демонстрационное уведомление",
                )
            ],
        )
        imported = connector.import_bpmn(candidate)
        return {
            "status": "completed",
            **imported,
            "review_status": "fixture",
            "fixture": True,
            "assistant_message": "Добавлено демонстрационное уведомление. Fixture не интерпретирует текст.",
        }
    if len(context) < 150:
        return {
            "status": "completed",
            "assistant_message": "Демо: кто участвует и какие действия выполняет? Можно ответить несколькими сообщениями.",
            "process_context": context,
            "title": "Демонстрационный процесс",
            "questions": [
                {
                    "id": "fixture_context",
                    "question": "Кто рассматривает заявку?",
                    "options": ["Руководитель", "Специалист"],
                    "reason": "",
                }
            ],
        }
    generation = state.setdefault("generation_state", {"text": context})
    result = connector.generate(generation)
    result.update(
        assistant_message="Показана фиксированная демонстрационная схема. Fixture не анализирует описание.",
        process_context=context,
        title="Демонстрационный процесс",
        graph=canonical_graph(result["bpmn"]),
    )
    return result
