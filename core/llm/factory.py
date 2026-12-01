"""Build an LLM client from config/llm.yaml (`active:` is the one-line switch)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.llm.base import LLMClient
from core.llm.providers.anthropic_native import AnthropicClient
from core.llm.providers.gemini_native import GeminiClient
from core.llm.providers.openai_compat import OpenAICompatClient

PROVIDERS = ("gemini", "anthropic", "openai", "openrouter")


class ConfigError(ValueError):
    """Invalid or incomplete LLM configuration."""


class MissingAPIKeyError(ConfigError):
    """The environment variable named by `key_env` is unset or empty."""


class ProviderConfig(BaseModel):
    # Extra keys (pdf, pdf_engine, ...) are used by later study tools; keep them.
    model_config = ConfigDict(extra="allow")

    api: Literal["native", "openai"]
    base_url: str | None = None
    openai_compat_url: str | None = None
    key_env: str
    model: str
    timeout_s: float = Field(30.0, gt=0)
    max_retries: int = Field(0, ge=0)


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    active: str
    providers: dict[str, ProviderConfig]

    @model_validator(mode="after")
    def _active_exists(self) -> LLMConfig:
        if self.active not in self.providers:
            raise ValueError(f"active provider {self.active!r} not in providers {sorted(self.providers)}")
        return self


def load_llm_config(path: str | Path) -> LLMConfig:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    try:
        return LLMConfig.model_validate(data)
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def is_placeholder(model: str) -> bool:
    return model.strip().startswith("<") or not model.strip()


def build_llm(config: LLMConfig, env: Mapping[str, str] | None = None, *, provider: str | None = None) -> LLMClient:
    """Instantiate the active (or named) provider. Never logs or echoes the key."""
    env = os.environ if env is None else env
    name = provider or config.active
    if name not in config.providers:
        raise ConfigError(f"unknown provider {name!r}")
    pc = config.providers[name]
    if is_placeholder(pc.model):
        raise ConfigError(f"provider {name!r}: model id {pc.model!r} is a placeholder; pin a real model id in llm.yaml")
    key = env.get(pc.key_env, "")
    if not key.strip():
        raise MissingAPIKeyError(
            f"provider {name!r} needs an API key in environment variable {pc.key_env}, which is not set"
        )
    common = {"provider": name, "model": pc.model, "api_key": key, "timeout_s": pc.timeout_s, "max_retries": pc.max_retries}
    if pc.api == "openai":
        base = pc.openai_compat_url if name == "gemini" and pc.openai_compat_url else pc.base_url
        return OpenAICompatClient(base_url=base, **common)
    if name == "gemini":
        return GeminiClient(base_url=pc.base_url, **common)
    if name == "anthropic":
        return AnthropicClient(base_url=pc.base_url, **common)
    raise ConfigError(f"provider {name!r} has no native adapter; set api: openai")
