"""Authenticated product APIs; administrators manage accounts, never others' chats."""

import asyncio
import os
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .product_store import ProductError

router = APIRouter(prefix="/api/v1")
COOKIE = "bpmn_session"
PUBLIC = {"/api/health", "/api/ready", "/api/v1/auth/login"}


async def authentication(request: Request, call_next):
    if not request.url.path.startswith("/api/") or request.method == "OPTIONS":
        return await call_next(request)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        allowed = {
            str(request.base_url).rstrip("/"),
            *os.getenv(
                "ALLOWED_ORIGINS",
                "http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174",
            ).split(","),
        }
        if (
            request.headers.get("sec-fetch-site") == "cross-site"
            or origin
            and origin.rstrip("/") not in allowed
        ):
            return JSONResponse(
                status_code=403,
                content={"detail": {"message": "Недопустимый источник запроса."}},
            )
        # Browsers cannot send this custom header with a cross-origin form.
        if request.headers.get("x-bpmn-client") != "web":
            return JSONResponse(
                status_code=403,
                content={"detail": {"message": "Не указан защищённый клиент запроса."}},
            )
    if request.url.path not in PUBLIC:
        product = getattr(request.app.state, "product", None)
        user = (
            await asyncio.to_thread(product.session_user, request.cookies.get(COOKIE))
            if product
            else None
        )
        if user is None:
            return JSONResponse(
                status_code=401, content={"detail": {"message": "Войдите в аккаунт."}}
            )
        request.state.user = user
        if request.url.path.startswith("/api/v1/admin") and user["role"] != "admin":
            return JSONResponse(
                status_code=403,
                content={"detail": {"message": "Доступ только для администратора."}},
            )
    response = await call_next(request)
    if request.url.path not in {"/api/health", "/api/ready"}:
        response.headers["Cache-Control"] = "no-store"
    return response


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(StrictBody):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


class CreateUser(Login):
    role: Literal["user", "admin"] = "user"


class UserUpdate(StrictBody):
    password: str | None = Field(default=None, min_length=10, max_length=1024)
    is_active: bool | None = None


class Title(StrictBody):
    title: str = Field(min_length=1, max_length=120)


class VersionBase(StrictBody):
    base_version_id: str | None = None


class EditorState(VersionBase):
    bpmn: str = Field(min_length=1, max_length=2 * 1024 * 1024)
    file_name: str | None = Field(default=None, max_length=255)


class Turn(VersionBase):
    model: Literal["gpt-oss", "qwen"] | None = None
    content: str = Field(default="", max_length=12000)
    selected_element_id: str | None = Field(default=None, max_length=120)
    answers: dict[str, Annotated[str, Field(min_length=1, max_length=1200)]] = Field(
        default_factory=dict, max_length=3
    )


class Review(VersionBase):
    model: Literal["gpt-oss", "qwen"] | None = None


@router.post("/auth/login")
async def login(body: Login, request: Request, response: Response):
    user, token = await asyncio.to_thread(
        request.app.state.product.login,
        body.username,
        body.password,
        request.client.host if request.client else "unknown",
    )
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        samesite="strict",
        max_age=int(os.getenv("SESSION_TTL_SECONDS", "604800")),
        path="/",
    )
    return user


@router.get("/auth/me")
async def me(request: Request):
    return request.state.user


@router.post("/auth/logout", status_code=204)
async def logout(request: Request):
    await asyncio.to_thread(
        request.app.state.product.logout, request.cookies.get(COOKIE)
    )
    response = Response(status_code=204)
    response.delete_cookie(COOKIE, path="/")
    return response


@router.get("/admin/users")
async def users(request: Request):
    return await asyncio.to_thread(request.app.state.product.users)


@router.post("/admin/users", status_code=201)
async def create_user(body: CreateUser, request: Request):
    return await asyncio.to_thread(
        request.app.state.product.create_user, body.username, body.password, body.role
    )


@router.patch("/admin/users/{uid}")
async def update_user(uid: str, body: UserUpdate, request: Request):
    return await asyncio.to_thread(
        request.app.state.product.update_user,
        uid,
        request.state.user["id"],
        body.password,
        body.is_active,
    )


@router.get("/conversations")
async def conversations(request: Request):
    return await asyncio.to_thread(
        request.app.state.product.list_conversations, request.state.user["id"]
    )


@router.post("/conversations", status_code=201)
async def create_conversation(request: Request):
    return await asyncio.to_thread(
        request.app.state.product.create_conversation, request.state.user["id"]
    )


@router.get("/conversations/{cid}")
async def conversation(cid: str, request: Request):
    return await asyncio.to_thread(
        request.app.state.product.get_conversation, cid, request.state.user["id"]
    )


@router.patch("/conversations/{cid}", status_code=204)
async def rename(cid: str, body: Title, request: Request):
    await asyncio.to_thread(
        request.app.state.product.rename, cid, request.state.user["id"], body.title
    )
    return Response(status_code=204)


@router.delete("/conversations/{cid}", status_code=204)
async def remove(cid: str, request: Request):
    await asyncio.to_thread(
        request.app.state.product.remove_conversation, cid, request.state.user["id"]
    )
    return Response(status_code=204)


@router.post("/conversations/{cid}/editor")
async def sync_editor(cid: str, body: EditorState, request: Request):
    from .main import connector

    # Ownership is checked before parsing/validation of potentially large XML.
    await conversation(cid, request)
    result = await asyncio.to_thread(connector.import_bpmn, body.bpmn)
    await asyncio.to_thread(
        request.app.state.product.save_manual,
        cid,
        request.state.user["id"],
        result["bpmn"],
        body.base_version_id,
        result["validation"],
        body.file_name,
    )
    return await conversation(cid, request)


@router.post("/conversations/{cid}/versions/{vid}/restore")
async def restore(cid: str, vid: str, body: VersionBase, request: Request):
    await asyncio.to_thread(
        request.app.state.product.restore,
        cid,
        request.state.user["id"],
        vid,
        body.base_version_id,
    )
    return await conversation(cid, request)


def _composer_answer(content, question):
    """Bind an unambiguous short reply while leaving new process facts intact."""
    if not content or len(content) > 240 or "\n" in content or "?" in content:
        return False
    if re.search(
        r"\b(?:сделай|построй|сгенерируй|создай|покажи|продолжай|повтори|попробуй|неважно)\b",
        content,
        re.I,
    ):
        return False
    normalized = re.sub(r"\s+", " ", content.strip(" .!")).casefold()
    if any(
        normalized == re.sub(r"\s+", " ", option.strip(" .!")).casefold()
        for option in question.get("options", [])
    ):
        return True
    # Noun-only occupational names can answer an actor question without
    # matching its suggested roles. Sentences describing work remain facts.
    actor_question = re.search(
        r"\b(?:кто|кем|роль|роли|участник\w*|исполнитель\w*|актор\w*)\b",
        question["question"],
        re.I,
    )
    if not actor_question or len(content.split()) > 6:
        return False
    from .privacy import common_role

    role = re.sub(r"\b(?:по|с|за|в|на|для)\b", " ", content.strip(" .!"), flags=re.I)
    return normalized in {"hr", "it", "система"} or common_role(role)


async def submit_turn(cid, body, request, operation="chat"):
    product = request.app.state.product
    uid = request.state.user["id"]
    current = await asyncio.to_thread(product.get_conversation, cid, uid, True)
    if current["active_job_id"]:
        raise ProductError("Дождитесь завершения текущего запроса.")
    from .model_selection import model_catalog, routed_model

    catalog = model_catalog()
    selected = body.model or catalog["default_model"]
    if selected and not catalog["model_options"]:
        raise ProductError(
            "Выбор модели доступен при подключении Inference Billing.", 422
        )
    inference_model = routed_model(selected) if selected else None
    content = body.content.strip()
    last_message = current["messages"][-1] if current["messages"] else {}
    questions = last_message.get("metadata", {}).get("questions") or []
    if last_message.get("created_at", 0) <= (current.get("answer_history_since") or 0):
        questions = []
    answers = dict(body.answers)
    if (
        operation == "chat"
        and not answers
        and questions
        and _composer_answer(content, questions[0])
    ):
        answers[questions[0]["id"]] = content
    if set(answers) - {q["id"] for q in questions}:
        raise ProductError("Вопросы изменились. Обновите диалог перед ответом.", 409)
    answered = [
        {"id": q["id"], "question": q["question"], "answer": answers[q["id"]].strip()}
        for q in questions
        if answers.get(q["id"], "").strip()
    ]
    facts = list(dict.fromkeys(a["answer"] for a in answered))
    visible_content = content if content not in facts else ""
    if visible_content:
        facts.append(visible_content)
    content = "\n".join(facts)
    if not content:
        raise ProductError("Введите сообщение или ответьте на вопрос.", 422)
    context = {
        k: current.get(k)
        for k in (
            "current_version",
            "summary",
            "process_context",
            "pending_generation",
            "messages",
            "versions",
        )
    }
    context["messages"] = current["messages"][-10:]
    context["answered_question_history"] = await asyncio.to_thread(
        product.answer_history, current
    )
    context["answered_question_history"] += answered
    context.update(
        selected_element_id=body.selected_element_id,
        answers=answers,
        answered_questions=answered,
        operation=operation,
    )

    def admission(con, jid):
        product.start_turn(
            con,
            cid,
            uid,
            visible_content,
            body.base_version_id,
            jid,
            {"answers": answered, "model": selected},
        )

    job = await asyncio.to_thread(
        request.app.state.store.submit,
        {
            "text": content,
            "conversation_turn": context,
            "inference_model": inference_model,
        },
        None,
        uid + ":" + cid + ":" + os.urandom(16).hex(),
        admission,
    )
    return JSONResponse(
        status_code=202, content={"job_id": job["id"], "status": job["status"]}
    )


@router.post("/conversations/{cid}/turns", status_code=202)
async def turn(cid: str, body: Turn, request: Request):
    return await submit_turn(cid, body, request)


@router.post("/conversations/{cid}/review", status_code=202)
async def review(cid: str, body: Review, request: Request):
    return await submit_turn(
        cid,
        Turn(
            content="Проведи финальную проверку текущей диаграммы.",
            base_version_id=body.base_version_id,
            model=body.model,
        ),
        request,
        "review",
    )
