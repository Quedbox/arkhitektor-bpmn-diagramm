"""Server-owned model choices for Hugging Face Inference Billing."""

import os
import re

DEFAULT_HF_MODEL = "openai/gpt-oss-120b:deepinfra"
MODELS = {
    "gpt-oss": ("gpt-oss-120b", "openai/gpt-oss-120b", "HF_GPT_OSS_MODEL"),
    "qwen": ("Qwen3.6 35B-A3B", "Qwen/Qwen3.6-35B-A3B", "HF_QWEN_MODEL"),
}


def routed_model(key):
    label, base, variable = MODELS[key]
    value = os.getenv(variable, base + ":deepinfra").strip()
    if not re.fullmatch(re.escape(base) + r":[a-z0-9-]+", value):
        raise ValueError("MODEL_CONFIGURATION_INVALID")
    return value


def validate_routed_model(value):
    if value not in {routed_model(key) for key in MODELS}:
        raise ValueError("MODEL_SELECTION_INVALID")
    return value


def model_catalog():
    if os.getenv("MODEL_PROVIDER", "fixture").lower() != "hf":
        return {"model_options": [], "default_model": None}
    default = os.getenv("HF_MODEL", DEFAULT_HF_MODEL).split(":", 1)[0]
    key = next(
        (key for key, (_, base, _) in MODELS.items() if base == default), "gpt-oss"
    )
    return {
        "model_options": [
            {"id": key, "label": label} for key, (label, _, _) in MODELS.items()
        ],
        "default_model": key,
    }
