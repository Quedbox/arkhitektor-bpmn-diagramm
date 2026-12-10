"""No real inference or network connections are allowed in the Python suite."""

import os

import pytest
from offline import block_network

# Set this before test modules import app.main. A developer's .env or HF_TOKEN
# must not select a live provider when the test application starts.
os.environ["MODEL_PROVIDER"] = "fixture"


@pytest.fixture(autouse=True)
def no_network():
    with block_network():
        yield


@pytest.fixture
def client(monkeypatch, tmp_path):
    import app.main as main
    from app.connector import BpmnConnector
    from app.provider import FixtureProvider
    from auth_helpers import sign_in
    from fastapi.testclient import TestClient
    from test_connector import fixture_layout

    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + str(tmp_path / "product.sqlite3"))
    monkeypatch.setenv("DATA_ENCRYPTION_KEY_FILE", str(tmp_path / "key"))
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("MODEL_PROVIDER", "fixture")
    monkeypatch.setenv("EMBEDDED_WORKER", "true")
    connector = BpmnConnector(FixtureProvider())
    monkeypatch.setattr(connector, "layout", fixture_layout)
    monkeypatch.setattr(main, "connector", connector)
    with TestClient(main.app) as c:
        sign_in(c)
        yield c
