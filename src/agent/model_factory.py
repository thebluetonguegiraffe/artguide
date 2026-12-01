import os
from dataclasses import dataclass
from typing import Any, Dict

from langchain.chat_models import init_chat_model


@dataclass
class ModelSpec:
    """A chat model paired with the structured-output method it supports.

    Different providers accept different values for `with_structured_output`'s
    `method` argument (Gemini wants "function_calling", Mistral "json_schema",
    Groq/OpenAI "json_mode"), so the method travels with the model to keep
    LLMTools provider-agnostic.
    """

    model: Any
    structured_output_method: str

    def structured(self, schema):
        return self.model.with_structured_output(
            schema, method=self.structured_output_method
        )


def build_chat_model(cfg: Dict) -> ModelSpec:
    """Build a ModelSpec from a config dict (see `llm_config` in config.py)."""
    provider = cfg["provider"]
    api_key = os.environ[cfg["api_key_env"]]
    method = cfg.get("structured_output_method", "function_calling")

    if provider == "groq":
        # Groq is OpenAI-compatible, so the init path is "openai" + base_url.
        llm = init_chat_model(
            model=cfg["model"],
            model_provider="openai",
            api_key=api_key,
            base_url=cfg.get("base_url", "https://api.groq.com/openai/v1"),
            reasoning_effort=cfg.get("reasoning_effort", "none"),
        )
    else:
        llm = init_chat_model(
            model=cfg["model"],
            model_provider=provider,
            api_key=api_key,
        )

    return ModelSpec(model=llm, structured_output_method=method)
