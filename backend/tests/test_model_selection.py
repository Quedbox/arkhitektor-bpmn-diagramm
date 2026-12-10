"""Model choice is server-owned, durable and isolated between concurrent jobs."""

import pytest
from app.connector import BpmnConnector
from app.model_selection import model_catalog, routed_model, validate_routed_model
from app.provider import FixtureProvider, HFProvider, ProviderError
from app.worker import connector_for_job


def test_catalog_and_routes(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "hf")
    monkeypatch.setenv("HF_MODEL", "Qwen/Qwen3.6-35B-A3B:deepinfra")
    assert model_catalog()["default_model"] == "qwen"
    assert {m["id"] for m in model_catalog()["model_options"]} == {"gpt-oss", "qwen"}
    assert routed_model("gpt-oss") == "openai/gpt-oss-120b:deepinfra"
    with pytest.raises(ValueError):
        validate_routed_model("other/model:deepinfra")
    monkeypatch.setenv("HF_QWEN_MODEL", "other/model:deepinfra")
    with pytest.raises(ValueError, match="MODEL_CONFIGURATION_INVALID"):
        routed_model("qwen")
    monkeypatch.setenv("MODEL_PROVIDER", "fixture")
    assert model_catalog() == {"model_options": [], "default_model": None}


def test_job_connectors_do_not_mutate_shared_provider():
    provider = HFProvider("offline-test-token", max_tokens=4096, retry_max_tokens=8192)
    privacy = object()
    original = BpmnConnector(provider, privacy_factory=privacy)
    qwen = connector_for_job(original, {"inference_model": routed_model("qwen")})
    gpt = connector_for_job(original, {"inference_model": routed_model("gpt-oss")})
    assert qwen is not original and gpt is not original and gpt is not qwen
    assert qwen.provider.model_id == routed_model("qwen")
    assert original.provider is provider and provider.model_id == routed_model(
        "gpt-oss"
    )
    assert gpt.provider.token == qwen.provider.token == provider.token
    assert qwen.provider.max_tokens == 4096 and qwen.provider.retry_max_tokens == 8192
    assert qwen.privacy_factory is privacy
    assert gpt.provider.completion_options() == {"reasoning_effort": "low"}
    assert qwen.provider.completion_options() == {}
    assert connector_for_job(original, {}) is original
    with pytest.raises(ProviderError, match="MODEL_SELECTION_INVALID"):
        connector_for_job(original, {"inference_model": "other/model:deepinfra"})
    with pytest.raises(ProviderError, match="MODEL_SELECTION_UNAVAILABLE"):
        connector_for_job(
            BpmnConnector(FixtureProvider()), {"inference_model": routed_model("qwen")}
        )


def test_admitted_models_and_retry_keep_original_route(client, monkeypatch):
    import app.main as main

    store = main.app.state.store
    monkeypatch.setattr(store, "claim", lambda owner: None)
    monkeypatch.setenv("MODEL_PROVIDER", "hf")
    monkeypatch.setenv("HF_MODEL", routed_model("gpt-oss"))
    assert client.get("/api/health").json()["default_model"] == "gpt-oss"
    ids = []
    for selected, expected in [
        ("qwen", routed_model("qwen")),
        ("gpt-oss", routed_model("gpt-oss")),
        (None, routed_model("gpt-oss")),
    ]:
        c = client.post("/api/v1/conversations").json()
        body = {"content": "Клиент создаёт заявку.", "base_version_id": None}
        if selected:
            body["model"] = selected
        result = client.post("/api/v1/conversations/" + c["id"] + "/turns", json=body)
        assert result.status_code == 202, result.text
        job_id = result.json()["job_id"]
        ids.append(job_id)
        job = store.get(job_id)
        assert job["payload"]["inference_model"] == expected
        assert client.get("/api/v1/conversations/" + c["id"]).json()["messages"][-1][
            "metadata"
        ]["model"] == (selected or "gpt-oss")
    qwen_id = ids[0]
    payload = store.get(qwen_id)["payload"]
    payload["error"] = {"code": "MODEL_REQUEST_FAILED", "retryable": True}
    main.app.state.product.finish_turn(
        qwen_id,
        {
            "assistant_message": "Повторите попытку генерации.",
            "error": payload["error"],
        },
        state=payload,
        status="failed",
    )
    # Changing the default affects only future messages, not this failed job.
    assert client.post("/api/v1/jobs/" + qwen_id + "/retry").status_code == 202
    assert store.get(qwen_id)["payload"]["inference_model"] == routed_model("qwen")
    c = client.post("/api/v1/conversations").json()
    url = "/api/v1/conversations/" + c["id"] + "/turns"
    assert (
        client.post(
            url, json={"content": "Текст", "model": "other/model:deepinfra"}
        ).status_code
        == 422
    )
    assert (
        client.get("/api/v1/conversations/" + c["id"]).json()["active_job_id"] is None
    )
    monkeypatch.setenv("MODEL_PROVIDER", "fixture")
    assert (
        client.post(url, json={"content": "Текст", "model": "qwen"}).status_code == 422
    )
