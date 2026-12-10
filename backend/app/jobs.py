"""Encrypted durable queue. SQLite single-host, PostgreSQL shared workers."""

import hashlib
import os
import time
import uuid
from pathlib import Path

from sqlalchemy import (
    Column,
    Float,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    func,
    select,
    update,
)

from .crypto import Vault

META = MetaData()
JOBS = Table(
    "jobs",
    META,
    Column("id", String, primary_key=True),
    Column("status", String, nullable=False),
    Column("stage", String, nullable=False),
    Column("payload", LargeBinary, nullable=False),
    Column("version", Integer, nullable=False),
    Column("created", Float, nullable=False),
    Column("expires", Float, nullable=False),
    Column("lease", Float, nullable=False),
    Column("owner", String),
    Column("idem", String, unique=True),
    Column("fingerprint", String, nullable=False),
)
GUARD = Table(
    "queue_guard",
    META,
    Column("id", Integer, primary_key=True),
    Column("serial", Integer, nullable=False),
)
WORKERS = Table(
    "worker_presence",
    META,
    Column("id", String, primary_key=True),
    Column("seen", Float, nullable=False),
)


class QueueError(RuntimeError):
    pass


class JobStore:
    def __init__(self, url=None, key_path=None, capacity=None):
        default = Path(__file__).resolve().parents[1] / ".state/portfolio.sqlite3"
        url = url or os.getenv("DATABASE_URL", "sqlite:///" + str(default))
        if url.startswith("sqlite:///"):
            Path(url.removeprefix("sqlite:///")).parent.mkdir(
                parents=True, exist_ok=True
            )
        self.engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30}
            if url.startswith("sqlite")
            else {},
            pool_pre_ping=True,
        )
        with self.engine.begin() as con:
            if self.engine.dialect.name == "postgresql":
                con.exec_driver_sql("SELECT pg_advisory_xact_lock(617284009)")
            else:
                con.exec_driver_sql("BEGIN IMMEDIATE")
            META.create_all(con)
            existing = con.execute(select(func.count()).select_from(JOBS)).scalar() > 0
            from sqlalchemy import inspect

            if "conversations" in inspect(con).get_table_names():
                existing = (
                    existing
                    or con.exec_driver_sql(
                        "SELECT COUNT(*) FROM conversations"
                    ).scalar()
                    > 0
                )
            # Cross-process startup-safe insertion.
            con.exec_driver_sql(
                "INSERT INTO queue_guard (id, serial) VALUES (1, 0) ON CONFLICT (id) DO NOTHING"
            )
        self.vault = Vault(key_path, existing=existing)
        self.capacity = capacity or int(os.getenv("QUEUE_CAPACITY", "200"))

    def _decode(self, row):
        return {
            **dict(row),
            "payload": self.vault.decrypt(row["payload"], "job:" + row["id"]),
        }

    def submit(self, payload, idem=None, fingerprint=None, admission=None):
        now = time.time()
        job_id = uuid.uuid4().hex
        digest = self.vault.digest(fingerprint or payload["text"])
        idem = hashlib.sha256(idem.encode()).hexdigest() if idem else None
        with self.engine.begin() as con:
            con.execute(
                update(GUARD).where(GUARD.c.id == 1).values(serial=GUARD.c.serial + 1)
            )
            con.execute(delete(JOBS).where(JOBS.c.expires < now))
            if idem:
                row = (
                    con.execute(select(JOBS).where(JOBS.c.idem == idem))
                    .mappings()
                    .first()
                )
                if row:
                    if row["fingerprint"] != digest:
                        raise QueueError("IDEMPOTENCY_CONFLICT")
                    if row["status"] == "deleted":
                        raise QueueError("RESULT_DELETED")
                    return self._decode(row)
            count = con.execute(
                select(func.count())
                .select_from(JOBS)
                .where(JOBS.c.status.in_(["queued", "running"]))
            ).scalar()
            if count >= self.capacity:
                raise QueueError("QUEUE_FULL")
            cached = (
                con.execute(
                    select(JOBS)
                    .where(JOBS.c.fingerprint == digest, JOBS.c.status == "completed")
                    .order_by(JOBS.c.created.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
            status, stage = "queued", "queued"
            if cached and os.getenv("RESULT_CACHE", "true").lower() == "true":
                old = self._decode(cached)["payload"]
                if (
                    old["result"].get("cache_eligible") is True
                    and old["result"].get("semantic_status") == "ACCEPTED"
                    and not old.get("facts")
                    and not old.get("rounds")
                    and not old.get("new_answers")
                ):
                    payload.update(result=old["result"], cache_hit=True)
                    status, stage = "completed", "completed"
            con.execute(
                JOBS.insert().values(
                    id=job_id,
                    status=status,
                    stage=stage,
                    payload=self.vault.encrypt(payload, "job:" + job_id),
                    version=0,
                    created=now,
                    expires=now + 86400,
                    lease=0,
                    owner=None,
                    idem=idem,
                    fingerprint=digest,
                )
            )
            if admission:
                admission(con, job_id)
        return self.get(job_id)

    def get(self, job_id):
        with self.engine.connect() as con:
            row = (
                con.execute(
                    select(JOBS).where(
                        JOBS.c.id == job_id,
                        JOBS.c.expires > time.time(),
                        JOBS.c.status != "deleted",
                    )
                )
                .mappings()
                .first()
            )
        return self._decode(row) if row else None

    def claim(self, owner):
        now = time.time()
        with self.engine.begin() as con:
            con.execute(
                update(GUARD).where(GUARD.c.id == 1).values(serial=GUARD.c.serial + 1)
            )
            con.execute(delete(JOBS).where(JOBS.c.expires < now))
            row = (
                con.execute(
                    select(JOBS)
                    .where(
                        (JOBS.c.status == "queued")
                        | ((JOBS.c.status == "running") & (JOBS.c.lease < now))
                    )
                    .order_by(JOBS.c.created)
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            con.execute(
                update(JOBS)
                .where(JOBS.c.id == row["id"])
                .values(
                    status="running",
                    owner=owner,
                    lease=now + 240,
                    version=JOBS.c.version + 1,
                )
            )
            value = self._decode(row)
            value.update(status="running", owner=owner, version=row["version"] + 1)
            return value

    def heartbeat(self, job_id, owner):
        with self.engine.begin() as con:
            return (
                con.execute(
                    update(JOBS)
                    .where(
                        JOBS.c.id == job_id,
                        JOBS.c.owner == owner,
                        JOBS.c.status == "running",
                    )
                    .values(lease=time.time() + 240)
                ).rowcount
                > 0
            )

    def save(
        self,
        job_id,
        payload,
        status,
        stage,
        owner=None,
        expected_version=None,
        admission=None,
    ):
        condition = [
            JOBS.c.id == job_id,
            JOBS.c.status != "deleted",
            JOBS.c.expires > time.time(),
        ]
        if owner:
            condition += [JOBS.c.owner == owner, JOBS.c.status == "running"]
        if expected_version is not None:
            condition += [JOBS.c.version == expected_version]
        with self.engine.begin() as con:
            con.execute(
                update(GUARD).where(GUARD.c.id == 1).values(serial=GUARD.c.serial + 1)
            )
            changed = con.execute(
                update(JOBS)
                .where(*condition)
                .values(
                    payload=self.vault.encrypt(payload, "job:" + job_id),
                    status=status,
                    stage=stage,
                    version=JOBS.c.version + 1,
                )
            ).rowcount
            if not changed:
                raise QueueError("JOB_VERSION_CONFLICT")
            if admission:
                admission(con)

    def remove(self, job_id):
        # Keep only an idempotency tombstone until TTL; no business payload remains.
        with self.engine.begin() as con:
            con.execute(
                update(JOBS)
                .where(JOBS.c.id == job_id)
                .values(
                    status="deleted",
                    stage="deleted",
                    owner=None,
                    payload=self.vault.encrypt({}, "job:" + job_id),
                    version=JOBS.c.version + 1,
                )
            )

    def close(self):
        self.engine.dispose()

    def queue_depth(self):
        with self.engine.connect() as con:
            return con.execute(
                select(func.count())
                .select_from(JOBS)
                .where(JOBS.c.status == "queued", JOBS.c.expires > time.time())
            ).scalar()

    def worker_seen(self, owner):
        now = time.time()
        with self.engine.begin() as con:
            con.execute(delete(WORKERS).where(WORKERS.c.seen < now - 120))
            existing = con.execute(
                select(WORKERS.c.id).where(WORKERS.c.id == owner)
            ).first()
            if existing:
                con.execute(
                    update(WORKERS).where(WORKERS.c.id == owner).values(seen=now)
                )
            else:
                con.execute(WORKERS.insert().values(id=owner, seen=now))

    def workers_ready(self):
        with self.engine.connect() as con:
            return (
                con.execute(
                    select(func.count())
                    .select_from(WORKERS)
                    .where(WORKERS.c.seen > time.time() - 60)
                ).scalar()
                > 0
            )
