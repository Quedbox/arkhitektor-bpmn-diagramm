"""Persistent, encrypted product state. Execution jobs retain their own TTL."""

import hashlib
import hmac
import os
import secrets
import time
import uuid

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    delete,
    func,
    select,
    update,
)

from .jobs import GUARD, JOBS, QueueError

META = MetaData()
USERS = Table(
    "users",
    META,
    Column("id", String, primary_key=True),
    Column("username", String, unique=True, nullable=False),
    Column("password_hash", String, nullable=False),
    Column("role", String, nullable=False),
    Column("is_active", Boolean, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)
SESSIONS = Table(
    "sessions",
    META,
    Column("digest", String, primary_key=True),
    Column("user_id", String, nullable=False, index=True),
    Column("expires", Float, nullable=False),
)
LOGIN_LIMITS = Table(
    "login_limits",
    META,
    Column("key", String, primary_key=True),
    Column("attempts", Integer, nullable=False),
    Column("until", Float, nullable=False),
)
CONVERSATIONS = Table(
    "conversations",
    META,
    Column("id", String, primary_key=True),
    Column("user_id", String, nullable=False, index=True),
    Column("payload", LargeBinary, nullable=False),
    Column("status", String, nullable=False),
    Column("current_version_id", String),
    Column("active_job_id", String),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)
MESSAGES = Table(
    "messages",
    META,
    Column("id", String, primary_key=True),
    Column("conversation_id", String, nullable=False, index=True),
    Column("role", String, nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("job_id", String),
    Column("created_at", Float, nullable=False),
)
VERSIONS = Table(
    "diagram_versions",
    META,
    Column("id", String, primary_key=True),
    Column("conversation_id", String, nullable=False, index=True),
    Column("parent_version_id", String),
    Column("version_number", Integer, nullable=False),
    Column("source", String, nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("semantic_hash", String, nullable=False),
    Column("layout_hash", String, nullable=False),
    Column("review_status", String, nullable=False),
    Column("created_at", Float, nullable=False),
)
JOB_ACCESS = Table(
    "job_access",
    META,
    Column("job_id", String, primary_key=True),
    Column("user_id", String, nullable=False),
    Column("conversation_id", String),
    Column("base_version_id", String),
    Column("committed", Boolean, nullable=False),
)


class ProductError(RuntimeError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def password_hash(password):
    if not 10 <= len(password) <= 1024:
        raise ProductError("Пароль должен содержать от 10 до 1024 символов.", 422)
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=2**17,
        r=8,
        p=1,
        maxmem=256 * 1024 * 1024,
    ).hex()
    return "scrypt$17$8$1$" + salt + "$" + digest


def password_matches(password, encoded):
    try:
        kind, n, r, p, salt, expected = encoded.split("$")
        if kind != "scrypt" or len(password) > 1024:
            return False
        actual = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt),
            n=2 ** int(n),
            r=int(r),
            p=int(p),
            maxmem=256 * 1024 * 1024,
        ).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def public_user(row):
    return {
        k: row[k]
        for k in ("id", "username", "role", "is_active", "created_at", "updated_at")
    }


class ProductStore:
    def __init__(self, jobs):
        self.jobs, self.engine, self.vault = jobs, jobs.engine, jobs.vault
        with self.engine.begin() as con:
            con.execute(
                update(GUARD).where(GUARD.c.id == 1).values(serial=GUARD.c.serial + 1)
            )
            META.create_all(con)

    def lock(self, con):
        con.execute(
            update(GUARD).where(GUARD.c.id == 1).values(serial=GUARD.c.serial + 1)
        )

    def create_user(self, username, password, role="user", bootstrap=False):
        import re

        username = username.strip().casefold()
        if not re.fullmatch(r"[\w.@-]{3,64}", username) or role not in {
            "user",
            "admin",
        }:
            raise ProductError("Проверьте логин и роль пользователя.", 422)
        encoded, now, uid = password_hash(password), time.time(), uuid.uuid4().hex
        with self.engine.begin() as con:
            self.lock(con)
            if (
                bootstrap
                and con.execute(
                    select(USERS.c.id).where(USERS.c.role == "admin")
                ).first()
            ):
                raise ProductError("Первый администратор уже создан.")
            if con.execute(
                select(USERS.c.id).where(USERS.c.username == username)
            ).first():
                raise ProductError("Этот логин уже занят.")
            values = dict(
                id=uid,
                username=username,
                password_hash=encoded,
                role=role,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            con.execute(USERS.insert().values(**values))
        return public_user(values)

    def users(self):
        with self.engine.connect() as con:
            return [
                public_user(r)
                for r in con.execute(
                    select(USERS).order_by(USERS.c.created_at)
                ).mappings()
            ]

    def update_user(self, uid, actor_id, password=None, is_active=None):
        encoded = password_hash(password) if password is not None else None
        with self.engine.begin() as con:
            self.lock(con)
            row = con.execute(select(USERS).where(USERS.c.id == uid)).mappings().first()
            if row is None:
                raise ProductError("Пользователь не найден.", 404)
            if is_active is False and uid == actor_id:
                raise ProductError("Нельзя отключить собственный аккаунт.")
            values = {"updated_at": time.time()}
            if encoded is not None:
                values["password_hash"] = encoded
            if is_active is not None:
                values["is_active"] = is_active
            con.execute(update(USERS).where(USERS.c.id == uid).values(**values))
            if encoded is not None or is_active is False:
                con.execute(delete(SESSIONS).where(SESSIONS.c.user_id == uid))
            return public_user({**dict(row), **values})

    def login(self, username, password, remote):
        username = username.strip().casefold()
        keys = [
            self.vault.digest("login:user:" + username),
            self.vault.digest("login:remote:" + remote),
        ]
        now = time.time()
        with self.engine.begin() as con:
            self.lock(con)
            con.execute(delete(LOGIN_LIMITS).where(LOGIN_LIMITS.c.until < now))
            for key in keys:
                row = (
                    con.execute(select(LOGIN_LIMITS).where(LOGIN_LIMITS.c.key == key))
                    .mappings()
                    .first()
                )
                if row and row["attempts"] >= (10 if key == keys[0] else 50):
                    raise ProductError(
                        "Слишком много попыток входа. Повторите через 15 минут.", 429
                    )
                if row:
                    con.execute(
                        update(LOGIN_LIMITS)
                        .where(LOGIN_LIMITS.c.key == key)
                        .values(attempts=row["attempts"] + 1)
                    )
                else:
                    con.execute(
                        LOGIN_LIMITS.insert().values(
                            key=key, attempts=1, until=now + 900
                        )
                    )
            user = (
                con.execute(select(USERS).where(USERS.c.username == username))
                .mappings()
                .first()
            )
        # Perform the same expensive verification for unknown usernames.
        dummy = "scrypt$17$8$1$" + "0" * 32 + "$" + "0" * 128
        verified = password_matches(password, user["password_hash"] if user else dummy)
        if not user or not user["is_active"] or not verified:
            raise ProductError("Неверный логин или пароль.", 401)
        token = secrets.token_urlsafe(32)
        with self.engine.begin() as con:
            self.lock(con)
            # A reset or deactivation during verification must invalidate login.
            current = (
                con.execute(select(USERS).where(USERS.c.id == user["id"]))
                .mappings()
                .one()
            )
            if (
                not current["is_active"]
                or current["password_hash"] != user["password_hash"]
            ):
                raise ProductError("Неверный логин или пароль.", 401)
            con.execute(delete(LOGIN_LIMITS).where(LOGIN_LIMITS.c.key == keys[0]))
            con.execute(delete(SESSIONS).where(SESSIONS.c.expires < now))
            con.execute(
                SESSIONS.insert().values(
                    digest=hashlib.sha256(token.encode()).hexdigest(),
                    user_id=user["id"],
                    expires=now + int(os.getenv("SESSION_TTL_SECONDS", "604800")),
                )
            )
        return public_user(current), token

    def session_user(self, token):
        if not token:
            return None
        with self.engine.connect() as con:
            row = (
                con.execute(
                    select(USERS)
                    .join(SESSIONS, SESSIONS.c.user_id == USERS.c.id)
                    .where(
                        SESSIONS.c.digest == hashlib.sha256(token.encode()).hexdigest(),
                        SESSIONS.c.expires > time.time(),
                        USERS.c.is_active.is_(True),
                    )
                )
                .mappings()
                .first()
            )
            return public_user(row) if row else None

    def logout(self, token):
        with self.engine.begin() as con:
            con.execute(
                delete(SESSIONS).where(
                    SESSIONS.c.digest
                    == hashlib.sha256((token or "").encode()).hexdigest()
                )
            )

    def access_job(self, job_id, uid, conversation_id=None, base_version_id=None):
        with self.engine.begin() as con:
            existing = (
                con.execute(select(JOB_ACCESS).where(JOB_ACCESS.c.job_id == job_id))
                .mappings()
                .first()
            )
            if existing:
                if existing["user_id"] != uid:
                    raise ProductError("Запрос не найден.", 404)
                return
            con.execute(
                JOB_ACCESS.insert().values(
                    job_id=job_id,
                    user_id=uid,
                    conversation_id=conversation_id,
                    base_version_id=base_version_id,
                    committed=False,
                )
            )

    def owns_job(self, job_id, uid):
        with self.engine.connect() as con:
            return bool(
                con.execute(
                    select(JOB_ACCESS.c.job_id).where(
                        JOB_ACCESS.c.job_id == job_id, JOB_ACCESS.c.user_id == uid
                    )
                ).first()
            )

    def _conversation(self, con, cid, uid):
        row = (
            con.execute(
                select(CONVERSATIONS).where(
                    CONVERSATIONS.c.id == cid, CONVERSATIONS.c.user_id == uid
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ProductError("Диалог не найден.", 404)
        return {
            **dict(row),
            **self.vault.decrypt(row["payload"], "conversation:" + cid),
        }

    def _version(self, con, vid, cid):
        row = (
            con.execute(
                select(VERSIONS).where(
                    VERSIONS.c.id == vid, VERSIONS.c.conversation_id == cid
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ProductError("Версия не найдена.", 404)
        return {
            **{k: v for k, v in row.items() if k != "payload"},
            **self.vault.decrypt(row["payload"], "version:" + vid),
        }

    def _message(self, con, cid, role, content, metadata=None, job_id=None):
        mid = uuid.uuid4().hex
        con.execute(
            MESSAGES.insert().values(
                id=mid,
                conversation_id=cid,
                role=role,
                created_at=time.time(),
                job_id=job_id,
                payload=self.vault.encrypt(
                    {"content": content, "metadata": metadata or {}}, "message:" + mid
                ),
            )
        )

    def create_conversation(self, uid, title="Новый процесс"):
        cid, now = uuid.uuid4().hex, time.time()
        with self.engine.begin() as con:
            con.execute(
                CONVERSATIONS.insert().values(
                    id=cid,
                    user_id=uid,
                    status="collecting_context",
                    current_version_id=None,
                    active_job_id=None,
                    created_at=now,
                    updated_at=now,
                    payload=self.vault.encrypt(
                        {"title": title, "summary": "", "process_context": ""},
                        "conversation:" + cid,
                    ),
                )
            )
        return self.get_conversation(cid, uid)

    def list_conversations(self, uid):
        with self.engine.connect() as con:
            return [
                {
                    **{k: v for k, v in r.items() if k != "payload"},
                    "title": self.vault.decrypt(
                        r["payload"], "conversation:" + r["id"]
                    )["title"],
                }
                for r in con.execute(
                    select(CONVERSATIONS)
                    .where(CONVERSATIONS.c.user_id == uid)
                    .order_by(CONVERSATIONS.c.updated_at.desc())
                ).mappings()
            ]

    def get_conversation(self, cid, uid, internal=False):
        # Product history outlives jobs; a lost/expired execution must not leave
        # the conversation permanently busy.
        with self.engine.begin() as con:
            self.lock(con)
            current = self._conversation(con, cid, uid)
            jid = current["active_job_id"]
            if (
                jid
                and not con.execute(
                    select(JOBS.c.id).where(
                        JOBS.c.id == jid,
                        JOBS.c.expires > time.time(),
                        JOBS.c.status != "deleted",
                    )
                ).first()
            ):
                self._message(
                    con,
                    cid,
                    "assistant",
                    "Срок хранения запроса истёк. История и диаграмма сохранены; продолжите новым сообщением.",
                )
                con.execute(
                    update(CONVERSATIONS)
                    .where(CONVERSATIONS.c.id == cid)
                    .values(active_job_id=None)
                )
                con.execute(
                    update(JOB_ACCESS)
                    .where(JOB_ACCESS.c.job_id == jid)
                    .values(committed=True)
                )
        with self.engine.connect() as con:
            result = self._conversation(con, cid, uid)
            result.pop("payload", None)
            result["messages"] = [
                {
                    **{k: v for k, v in r.items() if k != "payload"},
                    **self.vault.decrypt(r["payload"], "message:" + r["id"]),
                }
                for r in con.execute(
                    select(MESSAGES)
                    .where(MESSAGES.c.conversation_id == cid)
                    .order_by(MESSAGES.c.created_at, MESSAGES.c.id)
                ).mappings()
            ]
            for message in result["messages"]:
                metadata = message.get("metadata", {})
                error = metadata.get("error") or {}
                if error.get("code") == "GENERATION_FAILED" and not error.get(
                    "retryable"
                ):
                    legacy = con.execute(
                        select(JOBS.c.status).where(
                            JOBS.c.id == metadata.get("job_id"),
                            JOBS.c.expires > time.time(),
                        )
                    ).scalar_one_or_none()
                    if legacy == "failed":
                        metadata["error"] = {**error, "retryable": True}
            result["versions"] = [
                dict(r)
                for r in con.execute(
                    select(
                        *(
                            VERSIONS.c[k]
                            for k in (
                                "id",
                                "parent_version_id",
                                "version_number",
                                "source",
                                "review_status",
                                "created_at",
                            )
                        )
                    )
                    .where(VERSIONS.c.conversation_id == cid)
                    .order_by(VERSIONS.c.version_number.desc())
                ).mappings()
            ]
            result["current_version"] = (
                self._version(con, result["current_version_id"], cid)
                if result["current_version_id"]
                else None
            )
            if not internal:
                result.pop("pending_generation", None)
                result.pop("answer_history_since", None)
            return result

    def rename(self, cid, uid, title):
        with self.engine.begin() as con:
            self.lock(con)
            current = self._conversation(con, cid, uid)
            payload = {k: current[k] for k in ("title", "summary", "process_context")}
            payload["pending_generation"] = current.get("pending_generation")
            payload["answer_history_since"] = current.get("answer_history_since")
            payload["title"] = title.strip()[:120]
            con.execute(
                update(CONVERSATIONS)
                .where(CONVERSATIONS.c.id == cid)
                .values(
                    payload=self.vault.encrypt(payload, "conversation:" + cid),
                    updated_at=time.time(),
                )
            )

    def remove_conversation(self, cid, uid):
        with self.engine.begin() as con:
            self.lock(con)
            current = self._conversation(con, cid, uid)
            if current["active_job_id"]:
                raise ProductError("Сначала отмените текущий запрос.")
            for table in (MESSAGES, VERSIONS, JOB_ACCESS):
                con.execute(delete(table).where(table.c.conversation_id == cid))
            con.execute(delete(CONVERSATIONS).where(CONVERSATIONS.c.id == cid))

    def _new_version(self, con, current, snapshot, source, restored_from=None):
        cid = current["id"]
        vid = uuid.uuid4().hex
        number = (
            con.execute(
                select(func.max(VERSIONS.c.version_number)).where(
                    VERSIONS.c.conversation_id == cid
                )
            ).scalar_one()
            or 0
        ) + 1
        from .diagram_state import fingerprints

        semantic, layout = fingerprints(snapshot["bpmn"])
        snapshot = {**snapshot, "restored_from": restored_from}
        # Every version is a branch checkpoint, including semantic manual edits
        # and imports. Restoring it must not reuse context from a later branch.
        snapshot.setdefault("summary", current.get("summary", ""))
        snapshot.setdefault("process_context", current.get("process_context", ""))
        if "answered_question_history" not in snapshot:
            snapshot["answered_question_history"] = self._answer_history(con, current)
        con.execute(
            VERSIONS.insert().values(
                id=vid,
                conversation_id=cid,
                parent_version_id=current["current_version_id"],
                version_number=number,
                source=source,
                semantic_hash=semantic,
                layout_hash=layout,
                review_status=snapshot.get("review_status", "draft"),
                created_at=time.time(),
                payload=self.vault.encrypt(snapshot, "version:" + vid),
            )
        )
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == cid)
            .values(
                current_version_id=vid,
                updated_at=time.time(),
                status="ready"
                if snapshot.get("review_status") == "verified"
                else "needs_review"
                if snapshot.get("semantic_issues")
                else "draft",
            )
        )
        return vid

    def save_manual(self, cid, uid, xml, base_version_id, validation, file_name=None):
        from .diagram_state import canonical_graph, fingerprints

        semantic, layout = fingerprints(xml)
        with self.engine.begin() as con:
            self.lock(con)
            current = self._conversation(con, cid, uid)
            if current["active_job_id"]:
                raise ProductError(
                    "Изменение процесса ещё выполняется. Дождитесь результата."
                )
            if current["current_version_id"] != base_version_id:
                raise ProductError(
                    "Есть более новая версия. Откройте диалог заново перед сохранением."
                )
            old = self._version(con, base_version_id, cid) if base_version_id else None
            if (
                old
                and old["semantic_hash"] == semantic
                and old["layout_hash"] == layout
            ):
                return old["id"]
            snapshot = {
                "bpmn": xml,
                "graph": canonical_graph(xml),
                "outline": None,
                "review_status": "draft",
                "validation": validation,
                "semantic_issues": [],
                "change_summary": "Сохранены ручные изменения.",
                "file_name": file_name or (old.get("file_name") if old else None),
            }
            if old and old["semantic_hash"] == semantic:
                snapshot = {
                    **{k: v for k, v in old.items() if k not in VERSIONS.c},
                    **snapshot,
                    "outline": old.get("outline"),
                    "requirements": old.get("requirements"),
                    "sources": old.get("sources"),
                    "review_status": old["review_status"],
                    "semantic_issues": old.get("semantic_issues", []),
                    "change_summary": "Сохранена раскладка диаграммы.",
                }
            else:
                # A saved/imported semantic graph replaces the pending AI plan.
                # Its old questions cannot subsequently overwrite this XML.
                payload = {
                    k: current.get(k)
                    for k in (
                        "title",
                        "summary",
                        "process_context",
                        "answer_history_since",
                    )
                }
                payload["pending_generation"] = None
                con.execute(
                    update(CONVERSATIONS)
                    .where(CONVERSATIONS.c.id == cid)
                    .values(payload=self.vault.encrypt(payload, "conversation:" + cid))
                )
                current["pending_generation"] = None
            snapshot.update(
                summary=current.get("summary", ""),
                process_context=current.get("process_context", ""),
                answered_question_history=self._answer_history(con, current),
            )
            vid = self._new_version(con, current, snapshot, "manual")
            self._message(
                con,
                cid,
                "assistant",
                snapshot["change_summary"],
                {"applied_version": vid},
            )
            return vid

    def restore(self, cid, uid, vid, base_version_id):
        with self.engine.begin() as con:
            self.lock(con)
            current = self._conversation(con, cid, uid)
            if (
                current["active_job_id"]
                or current["current_version_id"] != base_version_id
            ):
                raise ProductError(
                    "Диалог изменился. Обновите его перед открытием версии."
                )
            old = self._version(con, vid, cid)
            if current["current_version_id"] == vid:
                return vid
            self._select_version(con, current, old)
            return vid

    def _select_version(self, con, current, version):
        # Opening history selects an existing snapshot. A later edit branches
        # from this version and receives the next number in the whole history.
        context_version = version
        seen = set()
        # Legacy manual snapshots may predate contextual checkpoint fields.
        # Inherit only from their own ancestry, never from the active future.
        while not all(key in context_version for key in ("summary", "process_context")):
            parent = context_version.get("parent_version_id")
            if not parent or parent in seen:
                break
            seen.add(parent)
            ancestor = self._version(con, parent, current["id"])
            context_version = {
                **ancestor,
                **{
                    k: v
                    for k, v in context_version.items()
                    if k in ("summary", "process_context")
                },
            }
        current["summary"] = context_version.get("summary", "")
        current["process_context"] = context_version.get(
            "process_context",
            (context_version.get("sources") or {}).get("description", ""),
        )
        current["pending_generation"] = None
        current["answer_history_since"] = time.time()
        payload = {
            k: current.get(k)
            for k in (
                "title",
                "summary",
                "process_context",
                "pending_generation",
                "answer_history_since",
            )
        }
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == current["id"])
            .values(
                current_version_id=version["id"],
                updated_at=time.time(),
                payload=self.vault.encrypt(payload, "conversation:" + current["id"]),
                status="ready"
                if version["review_status"] == "verified"
                else "needs_review"
                if version.get("semantic_issues")
                else "draft",
            )
        )
        current["current_version_id"] = version["id"]

    def _answer_history(self, con, current):
        version = current.get("current_version")
        if version is None and current.get("current_version_id"):
            version = self._version(con, current["current_version_id"], current["id"])
        version = version or {}
        messages = current.get("messages")
        if messages is None:
            messages = [
                {
                    **dict(row),
                    **self.vault.decrypt(row["payload"], "message:" + row["id"]),
                }
                for row in con.execute(
                    select(MESSAGES)
                    .where(MESSAGES.c.conversation_id == current["id"])
                    .order_by(MESSAGES.c.created_at, MESSAGES.c.id)
                ).mappings()
            ]
        since = current.get("answer_history_since") or 0

        def answers(rows):
            return [
                answer
                for message in rows
                if message["role"] == "user"
                for answer in message.get("metadata", {}).get("answers", [])
            ]

        if "answered_question_history" in version:
            history = list(version["answered_question_history"])
            cutoff = max(version["created_at"], since)
        elif since and version:
            # Legacy snapshots have no embedded seed. Recover only replies
            # preceding that snapshot; replies on its discarded future branch
            # lie between snapshot creation and the selection cutoff.
            history = answers(
                m for m in messages if m["created_at"] <= version["created_at"]
            )
            cutoff = since
        else:
            history, cutoff = [], since
        return history + answers(m for m in messages if m["created_at"] > cutoff)

    def answer_history(self, current):
        with self.engine.connect() as con:
            return self._answer_history(con, current)

    def start_turn(
        self, con, cid, uid, content, base_version_id, job_id, metadata=None
    ):
        current = self._conversation(con, cid, uid)
        if current["active_job_id"] or current["current_version_id"] != base_version_id:
            raise ProductError(
                "Диалог изменился или запрос уже выполняется. Обновите диалог."
            )
        con.execute(
            JOB_ACCESS.insert().values(
                job_id=job_id,
                user_id=uid,
                conversation_id=cid,
                base_version_id=base_version_id,
                committed=False,
            )
        )
        self._message(con, cid, "user", content, metadata, job_id=job_id)
        con.execute(
            update(CONVERSATIONS)
            .where(CONVERSATIONS.c.id == cid)
            .values(active_job_id=job_id, updated_at=time.time())
        )

    def finish_turn(self, job_id, result, owner=None, state=None, status="completed"):
        with self.engine.begin() as con:
            self.lock(con)
            if owner:
                job = (
                    con.execute(
                        select(JOBS).where(
                            JOBS.c.id == job_id,
                            JOBS.c.owner == owner,
                            JOBS.c.status == "running",
                            JOBS.c.expires > time.time(),
                        )
                    )
                    .mappings()
                    .first()
                )
                if not job:
                    raise QueueError("JOB_VERSION_CONFLICT")
            access = (
                con.execute(select(JOB_ACCESS).where(JOB_ACCESS.c.job_id == job_id))
                .mappings()
                .first()
            )
            if not access or not access["conversation_id"] or access["committed"]:
                return
            current = self._conversation(
                con, access["conversation_id"], access["user_id"]
            )
            if (
                current["active_job_id"] != job_id
                or current["current_version_id"] != access["base_version_id"]
            ):
                raise ProductError("Версия изменилась до завершения запроса.")
            vid = current["current_version_id"]
            if result.get("_restore_version_id"):
                restored = self._version(
                    con, result["_restore_version_id"], current["id"]
                )
                self._select_version(con, current, restored)
                vid = restored["id"]
            if result.get("review") and vid:
                reviewed = self._version(con, vid, current["id"])
                snapshot = {k: v for k, v in reviewed.items() if k not in VERSIONS.c}
                snapshot.update(result["review"])
                con.execute(
                    update(VERSIONS)
                    .where(VERSIONS.c.id == vid)
                    .values(
                        review_status=snapshot["review_status"],
                        payload=self.vault.encrypt(snapshot, "version:" + vid),
                    )
                )
                con.execute(
                    update(CONVERSATIONS)
                    .where(CONVERSATIONS.c.id == current["id"])
                    .values(
                        status="ready"
                        if snapshot["review_status"] == "verified"
                        else "needs_review"
                    )
                )
            if result.get("bpmn"):
                from .diagram_state import fingerprints

                hashes = fingerprints(result["bpmn"])
                old = self._version(con, vid, current["id"]) if vid else None
                if not old or hashes != (old["semantic_hash"], old["layout_hash"]):
                    vid = self._new_version(con, current, result, "ai")
            metadata = {
                "questions": result.get("questions", []),
                "applied_version": vid,
                "job_id": job_id,
                "change_summary": result.get("change_summary", ""),
                "error": result.get("error"),
                "model_id": result.get("model_id"),
            }
            self._message(
                con,
                current["id"],
                "assistant",
                result.get("assistant_message") or "Диаграмма обновлена.",
                metadata,
                job_id,
            )
            payload = {k: current[k] for k in ("title", "summary", "process_context")}
            if not result.get("_restore_version_id"):
                payload["summary"] = result.get("summary", payload["summary"])[:4000]
                payload["process_context"] = result.get(
                    "process_context", payload["process_context"]
                )[:12000]
            payload["pending_generation"] = (
                None
                if result.get("_restore_version_id")
                else result.get("_pending_generation")
            )
            payload["answer_history_since"] = current.get("answer_history_since")
            if payload["title"] == "Новый процесс" and result.get("title"):
                payload["title"] = result["title"][:120]
            con.execute(
                update(CONVERSATIONS)
                .where(CONVERSATIONS.c.id == current["id"])
                .values(
                    active_job_id=None,
                    payload=self.vault.encrypt(
                        payload, "conversation:" + current["id"]
                    ),
                    updated_at=time.time(),
                )
            )
            con.execute(
                update(JOB_ACCESS)
                .where(JOB_ACCESS.c.job_id == job_id)
                .values(committed=True)
            )
            if state is not None:
                con.execute(
                    update(JOBS)
                    .where(JOBS.c.id == job_id)
                    .values(
                        payload=self.vault.encrypt(state, "job:" + job_id),
                        status=status,
                        stage=status,
                        version=JOBS.c.version + 1,
                    )
                )

    def resume_turn(self, job_id, uid, con=None):
        if con is None:
            with self.engine.begin() as transaction:
                self.lock(transaction)
                return self.resume_turn(job_id, uid, transaction)
        access = (
            con.execute(
                select(JOB_ACCESS).where(
                    JOB_ACCESS.c.job_id == job_id, JOB_ACCESS.c.user_id == uid
                )
            )
            .mappings()
            .first()
        )
        if access and access["conversation_id"]:
            current = self._conversation(con, access["conversation_id"], uid)
            version = (
                self._version(con, current["current_version_id"], current["id"])
                if current["current_version_id"]
                else None
            )
            same_checkpoint = (
                version
                and version["source"] == "ai"
                and version.get("request_id") == job_id
            )
            if current["active_job_id"] or (
                current["current_version_id"] != access["base_version_id"]
                and not same_checkpoint
            ):
                raise ProductError(
                    "Диаграмма изменилась после ошибки. Продолжите новым сообщением."
                )
            con.execute(
                update(CONVERSATIONS)
                .where(CONVERSATIONS.c.id == current["id"])
                .values(active_job_id=job_id)
            )
            con.execute(
                update(JOB_ACCESS)
                .where(JOB_ACCESS.c.job_id == job_id)
                .values(committed=False, base_version_id=current["current_version_id"])
            )

    def cancel_turn(self, job_id, uid):
        with self.engine.begin() as con:
            self.lock(con)
            access = (
                con.execute(
                    select(JOB_ACCESS).where(
                        JOB_ACCESS.c.job_id == job_id, JOB_ACCESS.c.user_id == uid
                    )
                )
                .mappings()
                .first()
            )
            if access and access["conversation_id"] and not access["committed"]:
                current = self._conversation(con, access["conversation_id"], uid)
                if current["active_job_id"] == job_id:
                    self._message(
                        con,
                        current["id"],
                        "assistant",
                        "Запрос отменён; предыдущая диаграмма сохранена.",
                    )
                    con.execute(
                        update(CONVERSATIONS)
                        .where(CONVERSATIONS.c.id == current["id"])
                        .values(active_job_id=None)
                    )
                con.execute(
                    update(JOB_ACCESS)
                    .where(JOB_ACCESS.c.job_id == job_id)
                    .values(committed=True)
                )
