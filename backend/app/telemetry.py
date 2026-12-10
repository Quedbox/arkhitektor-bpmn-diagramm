"""Allowlisted metadata only: never serialize request bodies or exception text."""

import json
import logging
import os
import socket
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from prometheus_client import Counter, Gauge, Histogram

CALLS = Counter("bpmn_operations_total", "Operations", ["event", "status"])
DURATION = Histogram(
    "bpmn_stage_seconds",
    "Stage duration",
    ["stage"],
    buckets=(0.05, 0.1, 0.5, 1, 2, 3, 5, 10, 30, 60, 120, 300, 600),
)
QUEUE = Gauge("bpmn_queue_depth", "Queued jobs")
TOKENS = Counter("bpmn_model_tokens_total", "Provider reported tokens")
LOGGER = logging.getLogger("bpmn.operations")
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False
ALLOWED = {
    "event",
    "status",
    "request_id",
    "stage",
    "model",
    "version",
    "seconds",
    "calls",
    "tokens",
    "questions",
    "repairs",
    "code",
    "cache_hit",
    "schema",
    "attempt",
    "checkpoint",
    "format",
}


def configure():
    if LOGGER.handlers:
        return
    directory = Path(
        os.getenv("LOG_DIR", str(Path(__file__).resolve().parents[1] / ".state/logs"))
    )
    directory.mkdir(parents=True, exist_ok=True)
    # Separate writers across workers/containers. Clean abandoned process logs too.
    for path in directory.glob("operations-*.jsonl*"):
        if path.stat().st_mtime < time.time() - 7 * 86400:
            path.unlink(missing_ok=True)
    filename = f"operations-{socket.gethostname()}-{os.getpid()}.jsonl"
    LOGGER.addHandler(
        TimedRotatingFileHandler(
            directory / filename, when="midnight", backupCount=7, encoding="utf-8"
        )
    )


def record(**fields):
    clean = {key: val for key, val in fields.items() if key in ALLOWED}
    LOGGER.info(json.dumps(clean, ensure_ascii=False))
    CALLS.labels(
        str(clean.get("event", "operation")), str(clean.get("status", "ok"))
    ).inc()
    if "seconds" in clean:
        DURATION.labels(
            str(clean.get("stage", clean.get("event", "operation")))
        ).observe(clean["seconds"])
    if clean.get("event") == "inference" and clean.get("tokens"):
        TOKENS.inc(clean["tokens"])
