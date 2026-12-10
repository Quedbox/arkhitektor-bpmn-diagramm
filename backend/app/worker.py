"""Leased worker, also embedded for the single-process development server."""

import asyncio
import os
import time
import uuid

from .connector import BpmnConnector, ConnectorError
from .jobs import JobStore, QueueError
from .privacy import PrivacyError
from .provider import ProviderError
from .telemetry import configure, record


def make_provider():
    from .provider import FixtureProvider, HFProvider, OllamaProvider

    kind = os.getenv("MODEL_PROVIDER", "fixture").lower()
    if kind == "fixture":
        return FixtureProvider()
    if kind == "hf":
        return HFProvider.from_environment()
    if kind == "ollama":
        return OllamaProvider()
    raise RuntimeError("MODEL_PROVIDER_INVALID")


def connector_for_job(connector, state):
    model = state.get("inference_model")
    if not model:
        return connector
    from dataclasses import replace

    from .model_selection import validate_routed_model
    from .provider import HFProvider

    if not isinstance(connector.provider, HFProvider):
        raise ProviderError("MODEL_SELECTION_UNAVAILABLE")
    try:
        validate_routed_model(model)
    except ValueError:
        raise ProviderError("MODEL_SELECTION_INVALID") from None
    return BpmnConnector(
        replace(connector.provider, model_id=model),
        privacy_factory=connector.privacy_factory,
    )


def public_model_error(code: str) -> str:
    return {
        "STRUCTURED_RESPONSE_INVALID": "Ответ модели не прошёл проверку контракта. Сохранённый этап можно повторить.",
        "MODEL_JSON_INVALID": "Модель вернула некорректный JSON. Прогресс сохранён; можно повторить этап.",
        "MODEL_SCHEMA_INVALID": "Ответ модели не соответствует контракту текущего этапа. Прогресс сохранён.",
        "MODEL_GRAPH_INVALID": "Модель вернула некорректные связи графа. Требования сохранены; можно повторить построение.",
        "MODEL_BINDINGS_INVALID": "Модель не подтвердила привязку ответа к требованиям. Прогресс сохранён.",
        "MODEL_OUTLINE_INVALID": "Не удалось скомпилировать структуру процесса. Сохранённый этап можно повторить.",
        "MODEL_CALL_BUDGET_EXCEEDED": "Достигнут лимит 10 вызовов модели. Последний подтверждённый этап сохранён.",
        "MODEL_REQUEST_FAILED": "Сервис модели не ответил. Повторите запрос позже.",
        "MODEL_OUTPUT_TRUNCATED": "Ответ модели оборвался на лимите вывода. Прогресс сохранён; можно повторить этап.",
        "PRIVACY_MODELS_MISSING": "Не установлены локальные модели обезличивания. Проверьте настройку сервера.",
        "PRIVACY_UNAVAILABLE": "Локальное обезличивание недоступно. Проверьте настройку сервера.",
    }.get(
        code,
        "Модель не завершила обработку. Повторите запрос или проверьте настройку сервера.",
    )


async def work(store, connector, stop, worker_id=None):
    from .conversation_engine import _finalize_generation, execute_turn
    from .product_store import ProductStore

    product = ProductStore(store)
    owner = worker_id or uuid.uuid4().hex
    stage_started = time.monotonic()
    presence_seen = 0
    while not stop.is_set():
        if time.monotonic() - presence_seen > 15:
            await asyncio.to_thread(store.worker_seen, owner)
            presence_seen = time.monotonic()
        job = await asyncio.to_thread(store.claim, owner)
        if job is None:
            try:
                await asyncio.wait_for(stop.wait(), timeout=0.3)
            except asyncio.TimeoutError:
                pass
            continue
        state = job["payload"]
        state["request_id"] = job["id"]
        started = time.monotonic()
        previous_stage = job["stage"]
        stage_started = started

        def checkpoint(stage):
            nonlocal previous_stage, stage_started
            now = time.monotonic()
            if stage != previous_stage:
                record(
                    event="stage_finished",
                    request_id=job["id"],
                    stage=previous_stage,
                    seconds=now - stage_started,
                )
                previous_stage, stage_started = stage, now
            state["stage"] = stage
            store.save(job["id"], state, "running", stage, owner=owner)
            record(event="stage", request_id=job["id"], stage=stage)

        async def heartbeat():
            while True:
                await asyncio.sleep(30)
                await asyncio.to_thread(store.worker_seen, owner)
                if not await asyncio.to_thread(store.heartbeat, job["id"], owner):
                    return

        pulse = asyncio.create_task(heartbeat())
        job_connector = connector
        try:
            job_connector = connector_for_job(connector, state)
            result = (
                await asyncio.to_thread(execute_turn, job_connector, state, checkpoint)
                if state.get("conversation_turn")
                else await asyncio.to_thread(job_connector.generate, state, checkpoint)
            )
            result["model_id"] = getattr(
                getattr(job_connector, "provider", None), "model_id", None
            )
            result.update(request_id=job["id"], session_id=job["id"])
            result.setdefault("timings", {}).update(
                queue_seconds=max(
                    0, time.time() - job["created"] - (time.monotonic() - started)
                ),
                total_seconds=time.time() - job["created"],
                cache_hit=False,
            )
            state["result"] = result
            status = (
                "completed"
                if result["status"] == "completed"
                else "needs_clarification"
            )
            if state.get("conversation_turn"):
                await asyncio.to_thread(
                    product.finish_turn, job["id"], result, owner, state, status
                )
            else:
                await asyncio.to_thread(
                    store.save, job["id"], state, status, status, owner
                )
            record(
                event="generation",
                status=status,
                request_id=job["id"],
                seconds=time.monotonic() - started,
                questions=len(result.get("questions", [])),
            )
        except QueueError:
            pass  # Cancelled or claimed by another owner; never publish stale work.
        except Exception as exc:
            if isinstance(exc, ConnectorError):
                code, message, http_status = exc.code, exc.message, exc.status
                state["issues"] = exc.issues  # Encrypted diagnostic data only.
            elif isinstance(exc, (ProviderError, PrivacyError)):
                code = str(exc).split(":", 1)[0]
                message = public_model_error(code)
                http_status = 503
            else:
                code, message, http_status = (
                    "GENERATION_FAILED",
                    "Не удалось завершить построение. Описание и ответы сохранены; можно повторить запрос.",
                    500,
                )
                import traceback

                state["internal_failure"] = {
                    "type": type(exc).__name__,
                    "message": str(exc)[:1000],
                    "frames": [
                        {
                            "file": f.filename.rsplit("/", 1)[-1],
                            "line": f.lineno,
                            "function": f.name,
                        }
                        for f in traceback.extract_tb(exc.__traceback__)[-8:]
                    ],
                }
            if code in {
                "STRUCTURED_RESPONSE_INVALID",
                "MODEL_CALL_BUDGET_EXCEEDED",
                "PATCH_SCOPE_INVALID",
                "PATCH_REGRESSION",
                "PROCESS_PLAN_UNRESOLVED",
                "MODEL_REQUEST_FAILED",
                "MODEL_JSON_INVALID",
                "MODEL_SCHEMA_INVALID",
                "MODEL_GRAPH_INVALID",
                "MODEL_BINDINGS_INVALID",
                "MODEL_OUTLINE_INVALID",
                "MODEL_OUTPUT_TRUNCATED",
            }:
                try:
                    generation = state.get("generation_state", state)
                    draft = await asyncio.to_thread(
                        job_connector.draft_from_state, generation, code
                    )
                    if draft:
                        if state.get("conversation_turn"):
                            turn = state["conversation_turn"]
                            draft = _finalize_generation(
                                draft,
                                generation,
                                state.get(
                                    "process_context", turn.get("process_context", "")
                                ),
                                turn.get("summary", ""),
                                state.get("answered_question_history", []),
                                turn.get("current_version")
                                if state.get("source_update")
                                or turn.get("pending_generation")
                                else None,
                            )
                        draft.update(
                            request_id=job["id"],
                            session_id=job["id"],
                            draft_reason=code,
                            model_id=getattr(
                                getattr(job_connector, "provider", None),
                                "model_id",
                                None,
                            ),
                            failure_stage=state.get("stage", "generation"),
                            draft_message=message,
                            retryable=http_status >= 500,
                        )
                        state["result"] = draft
                        if state.get("conversation_turn"):
                            await asyncio.to_thread(
                                product.finish_turn,
                                job["id"],
                                draft,
                                owner,
                                state,
                                "completed",
                            )
                        else:
                            await asyncio.to_thread(
                                store.save,
                                job["id"],
                                state,
                                "completed",
                                "completed",
                                owner,
                            )
                        record(
                            event="generation",
                            status="draft",
                            code=code,
                            request_id=job["id"],
                            seconds=time.monotonic() - started,
                        )
                        continue
                except QueueError:
                    continue
                except Exception:
                    pass  # The original failure remains available when no safe draft can be exported.
            state["error"] = {
                "code": code,
                "message": message,
                "stage": state.get("stage", "generation"),
                "request_id": job["id"],
                "retryable": http_status >= 500,
                "http_status": http_status,
                "model_calls": state.get("calls", 0),
                "checkpoint": state.get("accepted_checkpoint"),
                "attempts": state.get("attempts", []),
            }
            if state.get("conversation_turn"):
                # Durable assistant feedback survives execution-job expiry.
                generation = state.get("generation_state")
                pending = (
                    {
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
                    if generation
                    else state["conversation_turn"].get("pending_generation")
                )
                feedback = {
                    "assistant_message": message,
                    "error": state["error"],
                    "_pending_generation": pending,
                    "process_context": state.get(
                        "process_context",
                        state["conversation_turn"].get("process_context", ""),
                    ),
                }
            try:
                if state.get("conversation_turn"):
                    await asyncio.to_thread(
                        product.finish_turn, job["id"], feedback, owner, state, "failed"
                    )
                else:
                    await asyncio.to_thread(
                        store.save, job["id"], state, "failed", "failed", owner
                    )
            except QueueError:
                pass
            record(
                event="generation",
                status="failed",
                code=code,
                request_id=job["id"],
                seconds=time.monotonic() - started,
            )
        finally:
            record(
                event="stage_finished",
                request_id=job["id"],
                stage=previous_stage,
                seconds=time.monotonic() - stage_started,
            )
            pulse.cancel()
            try:
                await pulse
            except asyncio.CancelledError:
                pass


async def main():
    from pathlib import Path

    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    configure()
    if os.getenv("WORKER_METRICS_PORT"):
        from prometheus_client import start_http_server

        start_http_server(
            int(os.environ["WORKER_METRICS_PORT"]),
            addr=os.getenv("WORKER_METRICS_HOST", "127.0.0.1"),
        )
    store = JobStore()
    connector = BpmnConnector(make_provider())
    stop = asyncio.Event()
    try:
        await asyncio.gather(
            *(
                work(store, connector, stop)
                for _ in range(int(os.getenv("WORKER_CONCURRENCY", "2")))
            )
        )
    finally:
        stop.set()
        store.close()


if __name__ == "__main__":
    asyncio.run(main())
