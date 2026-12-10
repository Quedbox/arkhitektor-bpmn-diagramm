"""Current provider contract, bounded retries and masking. No external requests."""

import json
from types import SimpleNamespace

import httpx
import pytest
from app.bpmn.coverage import source_actions
from app.generation import GenerationRun, prepare_sources
from app.inference import InferenceSession
from app.privacy import PrivacyFilter
from app.provider import HFProvider, OllamaProvider, ProviderError
from pydantic import BaseModel, ConfigDict


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str


def test_hf_schema_retry_uses_one_transport_and_preserves_budget(monkeypatch):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        content = "{}" if len(sent) == 1 else '{"value":"ok"}'
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"total_tokens": 3},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("app.inference.CLIENT", client)
        session = InferenceSession(
            HFProvider(
                "synthetic-token",
                model_id="retry-contract",
                max_tokens=128,
                retry_max_tokens=256,
            )
        )
        result = session.complete("Return a value", {}, Reply)
    assert result.value == "ok" and session.calls == 2 and session.tokens == 6
    assert sent[0]["temperature"] == 0
    assert sent[0]["response_format"]["type"] == "json_schema"
    assert sent[0]["max_tokens"] == 128 and sent[1]["max_tokens"] == 256
    assert len(sent[1]["messages"]) == 4


def test_contract_failure_is_bounded(monkeypatch):
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, json={"choices": [{"message": {"content": "broken"}}]}
            )
        )
    ) as client:
        monkeypatch.setattr("app.inference.CLIENT", client)
        session = InferenceSession(HFProvider("synthetic", model_id="bounded-contract"))
        with pytest.raises(ProviderError, match="MODEL_JSON_INVALID"):
            session.complete("Return a value", {}, Reply)
    assert session.calls == 2


@pytest.mark.parametrize(
    "status,finish,expected",
    [
        (503, None, "MODEL_REQUEST_FAILED"),
        (200, "length", "MODEL_OUTPUT_TRUNCATED"),
    ],
)
def test_remote_failure_never_echoes_credentials(monkeypatch, status, finish, expected):
    body = {
        "choices": [
            {"message": {"content": "synthetic-secret"}, "finish_reason": finish}
        ]
    }
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    ) as client:
        monkeypatch.setattr("app.inference.CLIENT", client)
        with pytest.raises(ProviderError, match=expected) as error:
            InferenceSession(HFProvider("synthetic-secret")).complete(
                "Extract", {}, Reply
            )
    assert "synthetic-secret" not in str(error.value)


def test_ollama_uses_native_schema_and_counts_tokens(monkeypatch):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "message": {"content": '{"value":"local"}'},
                "prompt_eval_count": 2,
                "eval_count": 5,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("app.inference.CLIENT", client)
        session = InferenceSession(OllamaProvider("synthetic-local"))
        assert session.complete("Extract", {}, Reply).value == "local"
    assert sent[0]["format"]["type"] == "object" and session.tokens == 7


def test_masked_model_retry_never_sends_source_answer_or_response_pii(monkeypatch):
    import re

    class Detector:
        def analyze(self, text, **kwargs):
            return [
                SimpleNamespace(
                    start=m.start(), end=m.end(), score=1, entity_type="EMAIL_ADDRESS"
                )
                for m in re.finditer(r"[a-z]+@example.com", text)
            ]

    state = {
        "text": "Send alice@example.com a form.",
        "answered_questions": [{"question": "Кому?", "answer": "bob@example.com"}],
    }
    privacy = PrivacyFilter(detector=Detector())
    prepare_sources(state, privacy, lambda _: None)
    sent = []

    def respond(request):
        sent.append(request.content.decode())
        content = (
            '{"unexpected":"carol@example.com"}' if len(sent) == 1 else '{"value":"ok"}'
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr("app.inference.CLIENT", client)
        run = GenerationRun(
            HFProvider("synthetic", model_id="privacy-retry"),
            state,
            privacy,
            lambda _: None,
        )
        assert (
            run.infer("outline", "Extract", {"sources": state["sources"]}, Reply).value
            == "ok"
        )
        before = len(sent)
        assert run.infer("outline", "Extract", {}, Reply).value == "ok"
        assert len(sent) == before
    assert all(
        email not in "\n".join(sent)
        for email in ["alice@example.com", "bob@example.com", "carol@example.com"]
    )
    assert state["accepted_checkpoint"] == "outline" and not state["inference_pending"]


@pytest.mark.parametrize("prefix", ["5528058f", "12345678", "abcdef01"])
def test_privacy_identifiers_never_become_actions(prefix):
    assert not any(
        row["applicable"]
        for row in source_actions({"answer_1": f"PII_{prefix}_PERSON_1"})
    )
