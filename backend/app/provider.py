"""Small inference adapters. Schema validation and retries belong to inference.py."""

import json
import os
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from .bpmn.planning import PlanFlow, PlanNode, ProcessPlan


class ProviderError(RuntimeError):
    """A public error code; never include a remote response or credentials."""


@dataclass(frozen=True)
class Completion:
    text: str
    tokens: int = 0


class ModelProvider(Protocol):
    model_id: str
    schema_fallback: bool

    def complete(
        self,
        client: httpx.Client,
        messages: list[dict],
        response_format: dict,
        max_tokens: int,
    ) -> Completion: ...


def _parse_json_payload(raw: str):
    """Accept JSON or a complete fenced JSON document; never invent missing bytes."""
    stripped = raw.strip()
    if stripped.startswith("```json") and stripped.endswith("```"):
        stripped = stripped[7:-3].strip()
    elif stripped.startswith("```") and stripped.endswith("```"):
        stripped = stripped[3:-3].strip()
    # Literal control characters within a complete quoted JSON string have an
    # unambiguous value. The stdlib decoder preserves that value; missing quotes,
    # brackets and trailing commas remain errors. No container is ever invented.
    return json.loads(stripped, strict=False)


def _strict_schema(value):
    """Make a Pydantic schema acceptable to strict JSON Schema providers."""
    if isinstance(value, list):
        return [_strict_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: _strict_schema(item) for key, item in value.items()}
    properties = result.get("properties")
    if isinstance(properties, dict):
        result["required"] = list(properties)
        result["additionalProperties"] = False
    return result


class FixtureProvider:
    """Fixed offline demo; deliberately does not interpret user input."""

    model_id = "fixture:phase-a-xor"

    def sample_plan(self) -> ProcessPlan:
        # The fixture is intentionally a fixed integration example, not a parser.
        return ProcessPlan(
            title="Демонстрационное согласование заявки",
            start_event="Начало",
            start_evidence="Инициатор подаёт заявку",
            lanes=["Инициатор", "Согласующий"],
            nodes=[
                PlanNode(
                    id="submit",
                    name="Подать заявку",
                    kind="userTask",
                    actor="Инициатор",
                    evidence=["подаёт заявку"],
                ),
                PlanNode(
                    id="review",
                    name="Проверить заявку",
                    kind="userTask",
                    actor="Согласующий",
                    evidence=["проверяет её"],
                ),
                PlanNode(
                    id="decision",
                    name="Заявка одобрена?",
                    kind="exclusiveGateway",
                    actor="Согласующий",
                    evidence=["если одобрена", "иначе"],
                ),
                PlanNode(
                    id="approve",
                    name="Подтвердить заявку",
                    kind="userTask",
                    actor="Инициатор",
                    evidence=["подтвердить заявку"],
                ),
                PlanNode(
                    id="reject",
                    name="Сообщить об отказе",
                    kind="userTask",
                    actor="Согласующий",
                    evidence=["сообщить об отказе"],
                ),
                PlanNode(
                    id="approved_end",
                    name="Заявка согласована",
                    kind="endEvent",
                    evidence=["если одобрена"],
                ),
                PlanNode(
                    id="rejected_end",
                    name="Заявка отклонена",
                    kind="endEvent",
                    evidence=["иначе сообщить об отказе"],
                ),
            ],
            flows=[
                PlanFlow(
                    source="start", target="submit", evidence="Инициатор подаёт заявку"
                ),
                PlanFlow(
                    source="submit",
                    target="review",
                    evidence="Согласующий проверяет её",
                ),
                PlanFlow(
                    source="review",
                    target="decision",
                    evidence="проверяет её: если одобрена",
                ),
                PlanFlow(
                    source="decision",
                    target="approve",
                    condition="Одобрена",
                    evidence="если одобрена",
                ),
                PlanFlow(
                    source="decision",
                    target="reject",
                    condition="Не одобрена",
                    evidence="иначе сообщить об отказе",
                ),
                PlanFlow(
                    source="approve",
                    target="approved_end",
                    evidence="подтвердить заявку",
                ),
                PlanFlow(
                    source="reject",
                    target="rejected_end",
                    evidence="сообщить об отказе",
                ),
            ],
        )


@dataclass
class HFProvider:
    token: str = field(repr=False)
    model_id: str = "openai/gpt-oss-120b:deepinfra"
    max_tokens: int = 2048
    retry_max_tokens: int = 8192
    timeout_seconds: float = 180

    def completion_options(self):
        # Keep GPT-OSS reasoning bounded for interactive, structured responses.
        return (
            {"reasoning_effort": "low"}
            if self.model_id.split(":", 1)[0] == "openai/gpt-oss-120b"
            else {}
        )

    @classmethod
    def from_environment(cls) -> "HFProvider":
        token = os.getenv("HF_TOKEN", "").strip()
        if not token:
            raise ProviderError("HF_TOKEN_MISSING: задайте HF_TOKEN в корневом .env")
        model_id = os.getenv("HF_MODEL", "openai/gpt-oss-120b:deepinfra").strip()
        max_tokens = int(os.getenv("HF_MAX_TOKENS", "2048"))
        if not 1 <= max_tokens <= 4096:
            raise ProviderError("HF_MAX_TOKENS_INVALID: допускается 1–4096")
        retry_max_tokens = int(
            os.getenv("HF_RETRY_MAX_TOKENS", str(min(max_tokens * 4, 16384)))
        )
        if not max_tokens <= retry_max_tokens <= 32768:
            raise ProviderError(
                "HF_RETRY_MAX_TOKENS_INVALID: значение должно быть от HF_MAX_TOKENS до 32768"
            )
        return cls(
            token=token,
            model_id=model_id,
            max_tokens=max_tokens,
            retry_max_tokens=retry_max_tokens,
        )

    schema_fallback = True

    def complete(self, client, messages, response_format, max_tokens) -> Completion:
        response = client.post(
            "https://router.huggingface.co/v1/chat/completions",
            headers={"Authorization": "Bearer " + self.token},
            json={
                "model": self.model_id,
                "messages": messages,
                "temperature": 0,
                **self.completion_options(),
                "max_tokens": max_tokens,
                "response_format": response_format,
            },
            timeout=self.timeout_seconds,
        )
        if (
            response.status_code in {400, 422}
            and response_format.get("type") == "json_schema"
        ):
            raise ProviderError("SCHEMA_FORMAT_UNSUPPORTED")
        response.raise_for_status()
        body = response.json()
        choice = body["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ProviderError("MODEL_OUTPUT_TRUNCATED")
        return Completion(
            choice["message"]["content"], body.get("usage", {}).get("total_tokens", 0)
        )


class OllamaProvider:
    schema_fallback = False

    def __init__(self, model_id=None, base_url=None):
        self.model_id = model_id or os.getenv("OLLAMA_MODEL", "").strip()
        self.base_url = (
            base_url or os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
        ).rstrip("/")
        if not self.model_id:
            raise ProviderError("OLLAMA_MODEL_MISSING")

    def complete(self, client, messages, response_format, max_tokens) -> Completion:
        response = client.post(
            self.base_url + "/api/chat",
            json={
                "model": self.model_id,
                "messages": messages,
                "stream": False,
                "format": response_format["json_schema"]["schema"],
                "options": {"temperature": 0, "num_predict": max_tokens},
                "keep_alive": "10m",
            },
        )
        response.raise_for_status()
        body = response.json()
        if body.get("done_reason") == "length":
            raise ProviderError("MODEL_OUTPUT_TRUNCATED")
        return Completion(
            body["message"]["content"],
            body.get("prompt_eval_count", 0) + body.get("eval_count", 0),
        )
