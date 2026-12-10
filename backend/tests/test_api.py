import json
import os

import pytest
from fastapi.testclient import TestClient

# Tests must remain deterministic even when a developer's root .env selects HF.
os.environ["MODEL_PROVIDER"] = "fixture"
from app.main import app


def test_health():
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    assert response.json()["provider"].startswith("fixture:")


@pytest.mark.parametrize(
    "origin",
    [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:5174",
        "http://localhost:5174",
    ],
)
def test_cors_allows_loopback_frontend_origins(origin):
    response = TestClient(app).options(
        "/api/v1/bpmn/generate",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def test_structured_json_parser_rejects_incomplete_or_invalid_json():
    from app.provider import _parse_json_payload

    for raw in ['{"a":"unclosed', '{"a":1,}']:
        with pytest.raises(json.JSONDecodeError):
            _parse_json_payload(raw)
    assert _parse_json_payload('```json\n{"a":1}\n```') == {"a": 1}
    assert _parse_json_payload('{"a":"line\nline"}') == {"a": "line\nline"}
