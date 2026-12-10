"""FastAPI adapters for the BPMN connector; no process semantics live here."""

import asyncio
import hashlib
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field

from .bpmn.validation import MAX_XML
from .connector import BpmnConnector, ConnectorError
from .contracts import PIPELINE_VERSION, VERSION, Question
from .jobs import JobStore, QueueError
from .product_routes import authentication, router
from .product_store import ProductError, ProductStore
from .telemetry import QUEUE, configure
from .worker import make_provider, work

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
provider = make_provider()
connector = BpmnConnector(provider)


@asynccontextmanager
async def lifespan(app):
    configure()
    app.state.store = JobStore()
    app.state.product = ProductStore(app.state.store)
    stop = asyncio.Event()
    tasks = []
    if os.getenv("EMBEDDED_WORKER", "true").lower() == "true":
        tasks = [
            asyncio.create_task(work(app.state.store, connector, stop))
            for _ in range(int(os.getenv("WORKER_CONCURRENCY", "2")))
        ]
    try:
        yield
    finally:
        stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        app.state.store.close()


app = FastAPI(title="BPMN Connector", version="0.3.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        "ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174",
    ).split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(router)
app.middleware("http")(authentication)


@app.exception_handler(ProductError)
async def product_error(request, error):
    return JSONResponse(
        status_code=error.status,
        content={"detail": {"message": str(error), "code": "PRODUCT_STATE_INVALID"}},
    )


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=3, max_length=12000)


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: dict[str, str] = Field(min_length=1, max_length=3)


class XmlRequest(BaseModel):
    bpmn: str


class ExportRequest(XmlRequest):
    format: Literal["bpmn", "png"] = "bpmn"
    scale: float = Field(default=2, ge=0.5, le=3)


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "code": "REQUEST_INVALID",
                "message": "Проверьте формат и длину входных данных.",
                "stage": "input",
                "request_id": uuid.uuid4().hex,
                "retryable": False,
            }
        },
    )


@app.exception_handler(ConnectorError)
async def connector_error(request, error):
    return JSONResponse(
        status_code=error.status,
        content={
            "detail": {
                "code": error.code,
                "message": error.message,
                "stage": "validation",
                "request_id": uuid.uuid4().hex,
                "retryable": error.status >= 500,
                "issues": error.issues,
            }
        },
    )


@app.exception_handler(QueueError)
async def queue_error(request, error):
    code = str(error)
    status = 429 if code == "QUEUE_FULL" else 410 if code == "RESULT_DELETED" else 409
    return JSONResponse(
        status_code=status,
        headers={"Retry-After": "3"} if status == 429 else {},
        content={
            "detail": {
                "code": code,
                "message": "Очередь занята. Повторите позже."
                if status == 429
                else "Состояние запроса изменилось. Обновите результат.",
                "stage": "queue",
                "request_id": uuid.uuid4().hex,
                "retryable": status == 429,
            }
        },
    )


@app.get("/api/health")
async def health():
    from .model_selection import model_catalog

    return {
        "status": "ok",
        "provider": provider.model_id,
        "contract_version": VERSION,
        "privacy": os.getenv("PRIVACY_MODE", "redacted_external"),
        **model_catalog(),
    }


@app.get("/api/metrics")
async def metrics(request: Request):
    QUEUE.set(await asyncio.to_thread(request.app.state.store.queue_depth))
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/api/ready")
async def readiness(request: Request):
    try:
        ready = await asyncio.to_thread(request.app.state.store.workers_ready)
    except Exception:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unavailable",
                "database_ready": False,
                "worker_ready": False,
            },
        )
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "unavailable",
            "database_ready": True,
            "worker_ready": ready,
        },
    )


def public_job(job):
    body = {
        "job_id": job["id"],
        "request_id": job["id"],
        "status": job["status"],
        "stage": job["stage"],
        "version": job["version"],
    }
    payload = job["payload"]
    if "result" in payload:
        body["result"] = dict(
            {k: v for k, v in payload["result"].items() if not k.startswith("_")},
            request_id=job["id"],
            session_id=job["id"],
        )
        if payload.get("cache_hit"):
            body["result"]["timings"] = {"cache_hit": True, "model_calls": 0}
    if "error" in payload:
        body["error"] = payload["error"]
    body["diagnostics"] = {
        "model_calls": payload.get("calls", 0),
        "checkpoint": payload.get("accepted_checkpoint"),
        "attempts": payload.get("attempts", []),
    }
    return body


def restart_operation(payload):
    if payload.get("calls") or payload.get("attempts"):
        payload.setdefault("operation_history", []).append(
            {
                "stage": payload.get("stage"),
                "calls": payload.get("calls", 0),
                "tokens": payload.get("tokens", 0),
                "attempts": payload.get("attempts", []),
            }
        )
    payload.update(calls=0, tokens=0, attempts=[])


async def get_job(request, job_id):
    if not await asyncio.to_thread(
        request.app.state.product.owns_job, job_id, request.state.user["id"]
    ):
        raise ProductError("Запрос не найден.", 404)
    job = await asyncio.to_thread(request.app.state.store.get, job_id)
    if job is None:
        raise HTTPException(
            404,
            detail={
                "code": "JOB_NOT_FOUND",
                "message": "Запрос удалён или срок хранения истёк.",
                "request_id": job_id,
                "retryable": False,
                "stage": "storage",
            },
        )
    return job


async def wait_result(request, job_id, prefer):
    if prefer and "respond-async" in prefer:
        return JSONResponse(
            status_code=202,
            headers={"Location": "/api/v1/jobs/" + job_id},
            content={"status": "queued", "job_id": job_id},
        )
    deadline = asyncio.get_running_loop().time() + float(
        os.getenv("SYNC_WAIT_SECONDS", "25")
    )
    while asyncio.get_running_loop().time() < deadline:
        job = await get_job(request, job_id)
        if job["status"] in {"completed", "needs_clarification"}:
            return public_job(job)["result"]
        if job["status"] == "failed":
            error = job["payload"]["error"]
            return JSONResponse(
                status_code=error["http_status"],
                content={"detail": error, "job_id": job_id},
            )
        await asyncio.sleep(0.15)
    return JSONResponse(
        status_code=202,
        headers={"Location": "/api/v1/jobs/" + job_id},
        content={"status": "running", "job_id": job_id},
    )


@app.post("/api/v1/bpmn/generate")
async def generate(
    body: GenerateRequest,
    request: Request,
    prefer: str | None = Header(None),
    idempotency_key: str | None = Header(None),
):
    text = body.text.strip()
    if len(text) < 3:
        raise ConnectorError("EMPTY_INPUT", "Опишите процесс.")
    uid = request.state.user["id"]
    fingerprint = hashlib.sha256(
        json.dumps(
            [
                uid,
                text,
                provider.model_id,
                VERSION,
                PIPELINE_VERSION,
                os.getenv("PRIVACY_MODE", "redacted_external"),
            ]
        ).encode()
    ).hexdigest()
    scoped_key = uid + ":" + idempotency_key if idempotency_key else None

    def admission(con, jid):
        from .product_store import JOB_ACCESS

        con.execute(
            JOB_ACCESS.insert().values(job_id=jid, user_id=uid, committed=False)
        )

    job = await asyncio.to_thread(
        request.app.state.store.submit,
        {"text": text},
        scoped_key,
        fingerprint,
        admission,
    )
    return await wait_result(request, job["id"], prefer)


@app.get("/api/v1/jobs/{job_id}")
async def job_status(job_id: str, request: Request):
    return public_job(await get_job(request, job_id))


@app.post("/api/v1/jobs/{job_id}/answers")
async def answer(
    job_id: str,
    body: AnswerRequest,
    request: Request,
    prefer: str | None = Header(None),
):
    job = await get_job(request, job_id)
    answer_digest = hashlib.sha256(
        json.dumps(body.answers, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    if (
        job["status"] != "needs_clarification"
        and job["payload"].get("answer_digest") == answer_digest
    ):
        return await wait_result(request, job_id, prefer)
    if job["status"] != "needs_clarification":
        raise QueueError("JOB_NOT_WAITING")
    payload = job["payload"]
    questions = [Question.model_validate(q) for q in payload["questions_internal"]]
    by_id = {q.public()["id"]: q for q in questions}
    if set(body.answers) != set(by_id) or any(
        not a.strip() or len(a) > 600 for a in body.answers.values()
    ):
        raise ConnectorError(
            "ANSWERS_INVALID", "Ответьте на каждый вопрос; до 600 символов в ответе."
        )
    payload["new_answers"] = [
        {
            "key": by_id[key].key,
            "answer": value.strip(),
            "requirement_id": by_id[key].requirement_id,
            "field": by_id[key].field,
        }
        for key, value in body.answers.items()
    ]
    payload["answer_digest"] = answer_digest
    payload.pop("result", None)
    restart_operation(payload)
    await asyncio.to_thread(
        request.app.state.store.save,
        job_id,
        payload,
        "queued",
        "answers",
        None,
        job["version"],
    )
    return await wait_result(request, job_id, prefer)


@app.delete("/api/v1/jobs/{job_id}", status_code=204)
async def remove(job_id: str, request: Request):
    await get_job(request, job_id)
    await asyncio.to_thread(
        request.app.state.product.cancel_turn, job_id, request.state.user["id"]
    )
    await asyncio.to_thread(request.app.state.store.remove, job_id)
    return Response(status_code=204)


@app.post("/api/v1/jobs/{job_id}/retry", status_code=202)
async def retry(job_id: str, request: Request):
    job = await get_job(request, job_id)
    payload = job["payload"]
    retry_failed = job["status"] == "failed" and (
        payload.get("error", {}).get("retryable")
        or payload.get("error", {}).get("code") == "GENERATION_FAILED"
    )
    retry_draft = (
        job["status"] == "completed"
        and payload.get("result", {}).get("review_status") == "draft"
        and payload.get("result", {}).get("retryable") is True
    )
    if not (retry_failed or retry_draft):
        raise QueueError("JOB_NOT_RETRYABLE")
    payload.pop("error", None)
    payload.pop("result", None)
    payload["inference_pending"] = False
    if payload.get("generation_state"):
        payload["generation_state"]["inference_pending"] = False
        restart_operation(payload["generation_state"])
    restart_operation(payload)

    def admission(con):
        request.app.state.product.resume_turn(job_id, request.state.user["id"], con)

    await asyncio.to_thread(
        request.app.state.store.save,
        job_id,
        payload,
        "queued",
        payload.get("stage", "queued"),
        None,
        job["version"],
        admission,
    )
    return {"job_id": job_id, "status": "queued"}


@app.post("/api/v1/bpmn/validate")
async def validate(body: XmlRequest):
    if len(body.bpmn.encode()) > MAX_XML:
        raise ConnectorError("XML_TOO_LARGE", "XML превышает 2 MiB.", 413)
    return await asyncio.to_thread(connector.validate, body.bpmn)


@app.post("/api/v1/bpmn/import")
async def import_bpmn(file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith((".bpmn", ".xml")):
        raise ConnectorError("FILE_TYPE", "Выберите файл .bpmn или .xml.")
    content = await file.read(MAX_XML + 1)
    if len(content) > MAX_XML:
        raise ConnectorError("XML_TOO_LARGE", "XML превышает 2 MiB.", 413)
    try:
        xml = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ConnectorError("XML_ENCODING", "Используйте XML в UTF-8.") from None
    return await asyncio.to_thread(connector.import_bpmn, xml)


@app.post("/api/v1/bpmn/export")
async def export(body: ExportRequest):
    data, mime = await asyncio.to_thread(
        connector.export, body.bpmn, body.format, body.scale
    )
    return Response(
        data,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="process-edited.{body.format}"'
        },
    )
