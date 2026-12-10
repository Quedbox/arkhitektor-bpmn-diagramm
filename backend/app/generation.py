"""Source preparation and durable inference for one generation operation.

The connector owns the business steps. This module owns masking, request budgets
and checkpoints, so a retry can reuse an accepted response without calling a model.
"""

import json
import re

from .errors import ConnectorError
from .generation_types import GenerationState
from .inference import InferenceSession
from .provider import _parse_json_payload
from .telemetry import record

IDENTIFIERS = {
    "id",
    "action_id",
    "actor_id",
    "semantic_stage_id",
    "stage",
    "target_stage",
    "after_stage",
    "trigger_source_ids",
    "source_id",
    "source_ids",
    "source_action_ids",
    "requirement_ids",
    "refs",
    "repeat_of",
    "source",
    "target",
    "node_id",
    "original_node_id",
    "repeated_node_id",
    "key",
    "fact_key",
    "kind",
    "field",
    "end_mode",
    "status",
    "purpose",
}


def prepare_sources(state: GenerationState, privacy, checkpoint):
    if "sources" not in state:
        state["sources"] = {"description": privacy.mask(state["text"])}
        for index, sentence in enumerate(
            re.split(r"(?<=[.!?])\s+|\n+", state["sources"]["description"])
        ):
            if sentence.strip():
                state["sources"][f"s{index + 1}"] = sentence.strip()
        state["pii"] = privacy.mapping
        checkpoint("sources")
    sources = state["sources"]
    facts = state.setdefault("facts", {})
    for index, answer in enumerate(state.pop("answered_questions", [])):
        source_id = "answer_" + str(index + 1)
        sources[source_id] = privacy.mask(
            "Уточнение: "
            + answer.get("question", "")
            + "\nОтвет пользователя: "
            + answer["answer"]
        )
        facts[source_id] = {"source_id": source_id, "answer": sources[source_id]}
    for index, answer in enumerate(state.get("new_answers", [])):
        key = answer["key"]
        if key not in facts:
            source_id = "answer_" + str(len(facts) + 1)
            sources[source_id] = privacy.mask(answer["answer"])
            facts[key] = {"source_id": source_id, "answer": sources[source_id]}
    state["pii"] = privacy.mapping


class GenerationRun:
    def __init__(self, provider, state: GenerationState, privacy, checkpoint):
        self.state, self.privacy, self.checkpoint = state, privacy, checkpoint
        self.session = InferenceSession(
            provider,
            lambda **values: record(
                request_id=state.get("request_id"), model=provider.model_id, **values
            ),
        )
        self.session.calls = state.get("calls", 0)
        self.session.tokens = state.get("tokens", 0)
        self.session.failures = list(state.get("contract_failures", []))
        self.session.sanitize_response = self.sanitize_response
        self.session.before_call = lambda: self.save_transport(True)
        self.session.after_call = lambda: self.save_transport(False)
        self.session.on_attempt = self.record_attempt

    def mask(self, value, field="", protocol_keys=None):
        if isinstance(value, dict):

            def masked_key(key):
                if field == "actor_aliases":
                    return self.privacy.mask(key)
                if (
                    protocol_keys is None
                    or key in protocol_keys
                    or field == "action_evidence"
                    and re.fullmatch(r"r[0-9]+", key)
                ):
                    return key
                return self.privacy.mask(key)

            return {
                masked_key(k): self.mask(v, k, protocol_keys) for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.mask(v, field, protocol_keys) for v in value]
        if isinstance(value, str):
            if field not in IDENTIFIERS or not re.fullmatch(r"[a-z][a-z0-9_:]*", value):
                return self.privacy.mask(value)
        return value

    def sanitize_response(self, raw):
        # JSON keys and contract enums are protocol, not natural language.
        # Masking the serialized document can cause NER to rename its keys.

        try:
            return json.dumps(
                self.mask(
                    _parse_json_payload(raw), protocol_keys=self.session.protocol_keys
                ),
                ensure_ascii=False,
            )
        except json.JSONDecodeError:
            return self.privacy.mask(raw)

    def save_transport(self, pending):
        self.state.update(
            calls=self.session.calls,
            tokens=self.session.tokens,
            inference_pending=pending,
        )
        self.state["pii"] = self.privacy.mapping
        self.state["contract_failures"] = self.session.failures
        self.checkpoint(self.session.stage)

    def record_attempt(self, metadata):
        self.state.setdefault("attempts", []).append(metadata)
        record(
            event="model_attempt", request_id=self.state.get("request_id"), **metadata
        )
        self.save_transport(False)

    def infer(self, name, prompt, data, schema, validate=None):
        saved = self.state.setdefault("responses", {})
        if name in saved:
            value = schema.model_validate(saved[name])
            if validate:
                validate(value)
            return value
        if self.state.get("inference_pending"):
            raise ConnectorError(
                "INFERENCE_INTERRUPTED",
                "Вызов модели был прерван. Результат не подтверждён; автоматический повтор отключён.",
                503,
            )
        self.session.stage = name
        self.checkpoint(name)
        try:
            value = self.session.complete(
                prompt, self.mask(data), schema, validate=validate
            )
        finally:
            self.state["calls"], self.state["tokens"] = (
                self.session.calls,
                self.session.tokens,
            )
            self.state["contract_failures"] = self.session.failures
            self.state["pii"] = self.privacy.mapping
        self.state["inference_pending"] = False
        saved[name] = value.model_dump(mode="json")
        self.state["accepted_checkpoint"] = name
        self.checkpoint(name)
        return value
