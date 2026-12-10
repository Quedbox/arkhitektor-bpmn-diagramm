"""HTTP-independent BPMN connector and the resumable generation pipeline."""

from __future__ import annotations

import atexit
import os
import time

import httpx
from pydantic import ValidationError

from . import prompts
from .bpmn.control_flow import deduplicate_findings
from .bpmn.coverage import coverage_findings, coverage_report, source_actions
from .bpmn.motifs import analyze_tokens
from .bpmn.planning import ProcessPlan, compile_plan
from .bpmn.validation import MAX_XML, validate_bpmn_acceptance
from .bpmn.warnings import warning_issue
from .bpmn.xml_export import export_semantic_xml
from .bpmn.xsd import validate_xsd
from .contracts import (
    VERSION,
    Audit,
    AuditDecision,
    Finding,
    Requirements,
    gate_questions,
    validate_plan_bindings,
    verify_plan,
)
from .errors import ConnectorError
from .generation import GenerationRun, prepare_sources
from .generation_types import GenerationResult, GenerationState
from .privacy import PrivacyFilter, enforce_provider_policy
from .provider import FixtureProvider

HTTP = httpx.Client(
    timeout=60, limits=httpx.Limits(max_connections=50, max_keepalive_connections=20)
)
atexit.register(HTTP.close)


class BpmnConnector:
    def __init__(self, provider, privacy_factory=PrivacyFilter):
        self.provider = provider
        self.privacy_factory = privacy_factory

    def generate(
        self, state: GenerationState, checkpoint=lambda stage: None
    ) -> GenerationResult:
        started = time.monotonic()
        stored_contract = state.get("contract_version")
        if stored_contract not in {None, VERSION}:
            raise ConnectorError(
                "SESSION_CONTRACT_INCOMPATIBLE",
                "Сохранённая сессия использует неподдерживаемый контракт. Начните новый запрос.",
                409,
            )
        state["contract_version"] = VERSION
        enforce_provider_policy(self.provider)
        if isinstance(self.provider, FixtureProvider):
            checkpoint("fixture")
            plan = self.provider.sample_plan()
            return self._finish(plan, None, [], started, fixture=True)
        privacy = self.privacy_factory(state.get("pii", {}))
        prepare_sources(state, privacy, checkpoint)
        run = GenerationRun(self.provider, state, privacy, checkpoint)
        inventory = source_actions(state["sources"])
        return self._generate_outline(run, started, inventory)

    def _generate_outline(self, run: GenerationRun, started, inventory):
        state, privacy = run.state, run.privacy
        session, infer, checkpoint = run.session, run.infer, run.checkpoint
        from .bpmn.outline import ProcessOutline, compile_outline

        sources = state["sources"]
        facts = state["facts"]

        def compile_candidate(candidate):
            if not candidate.process:
                if (
                    len(
                        [
                            r
                            for r in inventory
                            if r["applicable"] and r.get("normalized_action")
                        ]
                    )
                    >= 2
                ):
                    raise ValueError(
                        "The supplied source contains explicit business actions. Interpret those accumulated facts as a process, rather than treating the last short answer as the whole source."
                    )
                return None
            from .source_text import russian_presentation

            russian_presentation(candidate, privacy)
            return compile_outline(candidate, sources, restore=privacy.restore)

        outline = (
            ProcessOutline.model_validate(state["outline"])
            if state.get("outline")
            else infer(
                "outline",
                prompts.OUTLINE,
                {
                    "sources": {k: v for k, v in sources.items() if k != "description"},
                    "source_inventory": inventory,
                    "facts": facts,
                },
                ProcessOutline,
                validate=compile_candidate,
            )
        )
        if not outline.process:
            raise ConnectorError(
                "NO_PROCESS", "Опишите хотя бы одно действие и его результат."
            )
        state["outline"] = outline.model_dump(mode="json")
        compiled = compile_candidate(outline)
        outline, compiled = self._apply_outline_answers(
            outline, compiled, run, compile_candidate
        )
        outline, compiled = self._repair_outline(
            outline, compiled, run, compile_candidate, inventory
        )
        state.update(
            requirements=compiled.requirements.model_dump(mode="json"),
            plan=compiled.plan.model_dump(mode="json"),
            outline_warnings=compiled.warnings,
            actors=compiled.actors,
        )
        clarification = self._review_outline_questions(outline, compiled, run)
        if clarification:
            return clarification
        checkpoint("plan_ready")
        findings = [Finding.model_validate(w) for w in compiled.warnings]
        checkpoint("layout")
        result = self._finish(
            compiled.plan,
            compiled.requirements,
            [],
            started,
            sources=sources,
            semantic_findings=findings,
        )
        result.update(outline=outline.model_dump(mode="json"), actors=compiled.actors)
        result["cache_eligible"] = (
            not facts
            and not state.get("rounds")
            and result["semantic_status"] == "ACCEPTED"
        )
        result["timings"].update(model_calls=session.calls, tokens=session.tokens)
        state["coverage_report"] = result["coverage_report"]
        return privacy.restore(result)

    def _apply_outline_answers(self, outline, compiled, run, compile_candidate):
        from .bpmn.outline import OutlineFactsPatch

        state, facts = run.state, run.state["facts"]
        sources, infer, checkpoint = state["sources"], run.infer, run.checkpoint
        if state.get("new_answers"):
            questions = {
                q["fact_key"] or f"{q['requirement_id']}:{q['field']}": q
                for q in state.get("questions_internal", [])
            }
            answers = []
            for answer in state["new_answers"]:
                internal = questions.get(answer["key"])
                if internal is None:
                    raise ConnectorError(
                        "OUTLINE_ANSWER_INCOMPATIBLE",
                        "Не удалось связать ответ с сохранённым вопросом.",
                        409,
                    )
                stage = next(
                    (
                        key
                        for key, rids in compiled.stage_requirements.items()
                        if internal["requirement_id"] in rids
                    ),
                    None,
                )
                if stage is None:
                    raise ConnectorError(
                        "OUTLINE_ANSWER_INCOMPATIBLE",
                        "Не удалось связать ответ с сохранённым этапом.",
                        409,
                    )
                answers.append(
                    {
                        "stage": stage,
                        "field": internal["field"],
                        "answer": facts[answer["key"]]["answer"],
                        "source_id": facts[answer["key"]]["source_id"],
                    }
                )

            def apply(patch):
                candidate = patch.apply(outline, answers)
                compile_candidate(candidate)
                return candidate

            patch = infer(
                "outline_answers_" + str(len(facts)),
                prompts.OUTLINE_ANSWERS,
                {
                    "sources": sources,
                    "outline": outline.model_dump(),
                    "accepted_answers": answers,
                },
                OutlineFactsPatch,
                validate=apply,
            )
            outline = apply(patch)
            compiled = compile_candidate(outline)
            state["outline"] = outline.model_dump(mode="json")
            state.pop("new_answers", None)
            checkpoint("answers_applied")
        return outline, compiled

    def _repair_outline(self, outline, compiled, run, compile_candidate, inventory):
        from .bpmn.outline import ProcessOutline

        state, facts = run.state, run.state["facts"]
        sources, infer, checkpoint = state["sources"], run.infer, run.checkpoint
        # One bounded correction of locally demonstrated defects. Preserve
        # unresolved evidence as DRAFT; never suppress the verifier's findings.
        graph = compile_plan(compiled.plan)
        demonstrated = [
            f
            for f in verify_plan(compiled.plan, compiled.requirements)
            if warning_issue(f, compiled.plan, compiled.requirements, graph)[
                "confirmation"
            ]
            == "confirmed"
        ]
        if demonstrated:
            repaired = infer(
                "outline_meaning_repair",
                prompts.OUTLINE,
                {
                    "sources": {k: v for k, v in sources.items() if k != "description"},
                    "source_inventory": inventory,
                    "facts": facts,
                    "previous_outline": outline.model_dump(mode="json"),
                    "corrections_required": [
                        f.model_dump(mode="json") for f in demonstrated
                    ],
                },
                ProcessOutline,
                validate=compile_candidate,
            )
            outline = repaired
            compiled = compile_candidate(outline)
            state["outline"] = outline.model_dump(mode="json")
            checkpoint("outline_repaired")
        return outline, compiled

    def _review_outline_questions(self, outline, compiled, run):
        from .contracts import Question

        state, facts, privacy = run.state, run.state["facts"], run.privacy
        sources, infer, checkpoint = state["sources"], run.infer, run.checkpoint
        session = run.session
        candidates = []
        for q in outline.questions:
            rids = compiled.stage_requirements.get(q.stage, [])
            if not rids or q.source_id not in sources:
                continue
            candidates.append(
                Question(
                    requirement_id=rids[0],
                    field=q.field,
                    question=q.question,
                    options=q.options,
                    quote=sources[q.source_id],
                    impact=q.impact,
                )
            )
        questions = gate_questions(
            Audit(questions=candidates), compiled.requirements, sources, facts
        )
        if questions:
            review = infer(
                "clarification_review_" + str(len(facts)),
                prompts.REVIEW,
                {
                    "sources": sources,
                    "facts": facts,
                    "requirements": state["requirements"],
                    "outline": state["outline"],
                    "findings": [],
                    "questions": [{**q.model_dump(), "key": q.key} for q in questions],
                },
                AuditDecision,
            )
            questions = [q for q in questions if q.key in review.question_keys]
            if questions:
                state["questions_internal"] = [
                    q.model_dump(mode="json") for q in questions
                ]
                state["rounds"] = state.get("rounds", 0) + 1
                if state["rounds"] > 3:
                    raise ConnectorError(
                        "CLARIFICATION_LIMIT",
                        "Остались неразрешённые бизнес-правила. Описание и ответы сохранены.",
                    )
                checkpoint("needs_clarification")
                return privacy.restore(
                    {
                        "status": "needs_clarification",
                        "questions": [q.public() for q in questions],
                        "draft_plan": None,
                        "model_id": self.provider.model_id,
                        "diagnostics": [],
                        "timings": {
                            "model_calls": session.calls,
                            "tokens": session.tokens,
                        },
                    }
                )
        return None

    def _finish(
        self,
        plan,
        requirements,
        diagnostics,
        started,
        fixture=False,
        sources=None,
        semantic_findings=(),
    ):
        graph = compile_plan(plan)
        tokens = analyze_tokens(plan)
        if tokens["deadlocks"]:
            raise ConnectorError(
                "PLAN_TOKEN_DEADLOCK",
                "Граф содержит достижимую взаимную блокировку.",
                issues=tokens["deadlocks"],
            )
        xml = export_semantic_xml(graph)
        schema = validate_xsd(xml)
        if not schema["valid"]:
            raise ConnectorError(
                "GENERATED_XSD_INVALID",
                "XML не соответствует BPMN 2.0.2.",
                issues=schema["issues"],
            )
        xml = self.layout(xml)
        report = self.validate(xml)
        if not report["valid"] or not report["has_di"]:
            raise ConnectorError(
                "GENERATED_XML_INVALID",
                "Проверка сгенерированного XML не пройдена.",
                issues=report["issues"],
            )
        from defusedxml import ElementTree as ET

        elements = {
            el.get("id"): el for el in ET.fromstring(xml).iter() if el.get("id")
        }
        namespace = "{http://www.omg.org/spec/BPMN/20100524/MODEL}"
        lane_members = {
            el.get("id"): {ref.text for ref in el.findall(namespace + "flowNodeRef")}
            for el in elements.values()
            if el.tag == namespace + "lane"
        }
        runtime_nodes = {
            key
            for key, el in elements.items()
            if el.tag.rsplit("}", 1)[-1]
            in {
                "startEvent",
                "endEvent",
                "task",
                "userTask",
                "scriptTask",
                "exclusiveGateway",
                "parallelGateway",
            }
        }
        runtime_flows = {
            key for key, el in elements.items() if el.tag == namespace + "sequenceFlow"
        }
        if (
            runtime_nodes != set(graph.nodes)
            or runtime_flows != set(graph.flows)
            or set(lane_members) != {lane.id for lane in graph.lanes}
            or any(
                node.id not in elements
                or elements[node.id].tag.rsplit("}", 1)[-1] != node.kind
                or elements[node.id].get("name", "") != node.name
                or elements[node.id].findtext(namespace + "documentation")
                != node.documentation
                or (
                    elements[node.id].find(namespace + "terminateEventDefinition")
                    is not None
                )
                != (node.end_mode == "terminate")
                or node.lane_id
                and node.id not in lane_members.get(node.lane_id, set())
                for node in graph.nodes.values()
            )
            or any(
                flow.id not in elements
                or elements[flow.id].get("sourceRef") != flow.source_id
                or elements[flow.id].get("targetRef") != flow.target_id
                or elements[flow.id].findtext(namespace + "conditionExpression")
                != flow.condition
                for flow in graph.flows.values()
            )
        ):
            raise ConnectorError(
                "LAYOUT_GRAPH_CHANGED",
                "Раскладка изменила элементы или связи исходного графа.",
            )

        findings = list(semantic_findings)
        trace = None
        verifier_unavailable = False
        if requirements:
            try:
                validate_plan_bindings(plan, requirements)
            except ValueError:
                findings.append(
                    Finding(
                        kind="missing_evidence",
                        explanation="Optional requirement binding is unconfirmed",
                        quote=plan.start_evidence,
                        confirmation="unconfirmed",
                    )
                )
            try:
                trace = coverage_report(plan, requirements, graph, sources)
                findings.extend(verify_plan(plan, requirements))
                findings.extend(coverage_findings(trace))
            except Exception:
                # A verifier failure cannot discard XML already validated above.
                # Never log source data or raw exception messages.
                verifier_unavailable = True
                findings.append(
                    Finding(
                        kind="missing_evidence",
                        explanation="Semantic verification is unavailable; correspondence is unconfirmed",
                        quote=plan.start_evidence,
                        confirmation="unconfirmed",
                    )
                )
        findings = deduplicate_findings(findings)
        semantic_status = (
            "NOT_APPLICABLE"
            if fixture
            else "DRAFT"
            if findings or not tokens["complete"]
            else "ACCEPTED"
        )
        issues = [warning_issue(f, plan, requirements, graph) for f in findings]
        if not tokens["complete"]:
            issues.append(
                {
                    "kind": "wrong_parallelism",
                    "explanation": "Не удалось подтвердить полную проверку исполнения: достигнут лимит состояний.",
                    "requirement_ids": [],
                    "node_ids": [],
                    "element_ids": [],
                    "anchor_is_context": True,
                    "confirmation": "unconfirmed",
                }
            )
        dimensions = {
            "action_coverage": {
                "missing_action",
                "missing_requirement",
                "unsupported_action",
                "missing_evidence",
            },
            "actor": {"wrong_actor"},
            "branch": {"wrong_branch", "wrong_order", "wrong_parallelism"},
            "loop": {"wrong_loop"},
            "outcome": set(),
        }
        quality = {
            name: (
                "CONFLICT"
                if any(
                    i["kind"] in kinds and i["confirmation"] == "confirmed"
                    for i in issues
                )
                else (
                    "UNCERTAIN"
                    if any(i["kind"] in kinds for i in issues)
                    else "CONFIRMED"
                )
            )
            for name, kinds in dimensions.items()
        }
        quality["outcome"] = (
            "CONFLICT"
            if requirements
            and any(
                r.kind == "outcome"
                and any(
                    r.id in i["requirement_ids"] and i["confirmation"] == "confirmed"
                    for i in issues
                )
                for r in requirements.items
            )
            else "CONFIRMED"
        )
        if verifier_unavailable:
            quality = {
                key: "UNCERTAIN" if value == "CONFIRMED" else value
                for key, value in quality.items()
            }
        return {
            "status": "completed",
            "bpmn": xml,
            "xml": xml,
            "plan": plan.model_dump(mode="json"),
            "requirements": (
                requirements.model_dump(mode="json") if requirements else None
            ),
            "coverage_report": trace,
            "semantic_status": semantic_status,
            "semantic_issues": issues,
            "semantic_quality": quality,
            "review_status": (
                "draft"
                if semantic_status == "DRAFT"
                else "fixture"
                if fixture
                else "verified"
            ),
            "diagnostics": diagnostics,
            "model_id": self.provider.model_id,
            "validation": report,
            "fixture": fixture,
            "contract_version": VERSION,
            "timings": {"processing_seconds": time.monotonic() - started},
        }

    def draft_from_state(self, state: dict, reason: str):
        """Expose a structurally valid partial plan without calling the model again."""
        raw_plan = state.get("plan")
        if (
            raw_plan is None
            or not state.get("requirements")
            or not state.get("sources")
        ):
            return None
        plan = ProcessPlan.model_validate(raw_plan)
        reqs = Requirements.model_validate(state["requirements"])

        saved_findings = []
        for issue in [
            *state.get("issues", []),
            *state.get("outline_warnings", []),
            *state.get("semantic_warnings", []),
        ]:
            if isinstance(issue, dict):
                try:
                    saved_findings.append(Finding.model_validate(issue))
                except ValidationError:
                    pass
        result = self._finish(
            plan,
            reqs,
            ["Черновик: проверка соответствия описанию не завершена."],
            time.monotonic(),
            fixture=False,
            sources=state["sources"],
            semantic_findings=saved_findings,
        )
        result["review_status"] = "draft"
        result["semantic_status"] = "DRAFT"
        result["draft_reason"] = reason
        # Preserve execution-limit diagnostics produced by _finish too.
        if state.get("outline"):
            result["outline"] = state["outline"]
        if state.get("actors"):
            result["actors"] = state["actors"]
        result["cache_eligible"] = False
        return self.privacy_factory(state.get("pii", {})).restore(result)

    def layout(self, xml):
        try:
            response = HTTP.post(
                os.getenv("LAYOUT_URL", "http://127.0.0.1:3001/layout"),
                json={"xml": xml},
            )
            response.raise_for_status()
            return response.json()["xml"]
        except Exception:
            raise ConnectorError(
                "LAYOUT_UNAVAILABLE",
                "Сервис раскладки недоступен или отклонил XML.",
                503,
            ) from None

    def validate(self, xml):
        return validate_bpmn_acceptance(xml)

    def import_bpmn(self, xml):
        report = self.validate(xml)
        if not report["valid"]:
            raise ConnectorError(
                "BPMN_INVALID",
                "Исправьте ошибки XML/BPMN файла.",
                413 if len(xml.encode()) > MAX_XML else 422,
                report["issues"],
            )
        if not report["has_di"]:
            if report["level"] == "partial":
                raise ConnectorError(
                    "LAYOUT_UNSUPPORTED",
                    "Для сложных конструкций требуется файл с существующей раскладкой BPMN DI.",
                )
            xml = self.layout(xml)
            report = self.validate(xml)
            if not report["valid"] or not report["has_di"]:
                raise ConnectorError("LAYOUT_INVALID", "Раскладка не прошла проверку.")
        return {"bpmn": xml, "validation": report}

    def export(self, xml, format="bpmn", scale=2):
        result = self.import_bpmn(xml)
        if format == "bpmn":
            return result["bpmn"].encode(), "application/bpmn20-xml"
        try:
            url = os.getenv("RENDER_URL", "http://127.0.0.1:3001/render")
            response = HTTP.post(url, json={"xml": result["bpmn"], "scale": scale})
            if response.status_code == 413:
                raise ConnectorError(
                    "IMAGE_TOO_LARGE",
                    "Изображение превышает 16 мегапикселей. Уменьшите масштаб.",
                    413,
                )
            response.raise_for_status()
            if not response.content.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError()
            return response.content, "image/png"
        except ConnectorError:
            raise
        except Exception:
            raise ConnectorError(
                "RENDER_UNAVAILABLE", "Не удалось экспортировать изображение.", 503
            ) from None
