from __future__ import annotations

import logging
import sys
import types
from pathlib import Path

import pytest

from core.config import REPO_ROOT
from core.llm.base import ChatMessage, LLMError, split_system
from core.llm.factory import (
    PROVIDERS,
    ConfigError,
    LLMConfig,
    MissingAPIKeyError,
    build_llm,
    load_llm_config,
)
from core.llm.fake import FakeLLM
from core.llm.providers.anthropic_native import AnthropicClient
from core.llm.providers.gemini_native import GeminiClient
from core.llm.providers.openai_compat import OpenAICompatClient

SECRET = "sk-test-0123456789abcdef"


def cfg(active: str = "gemini", **over) -> LLMConfig:
    data = load_llm_config(REPO_ROOT / "config" / "llm.yaml").model_dump()
    for name in PROVIDERS:
        data["providers"][name]["model"] = f"{name}-pinned-model"
    data["active"] = active
    for name, changes in over.items():
        data["providers"][name].update(changes)
    return LLMConfig.model_validate(data)


ENV = {
    "GEMINI_API_KEY": SECRET,
    "ANTHROPIC_API_KEY": SECRET,
    "OPENAI_API_KEY": SECRET,
    "OPENROUTER_API_KEY": SECRET,
}


def test_repo_llm_yaml_matches_deeptutor_shape():
    c = load_llm_config(REPO_ROOT / "config" / "llm.yaml")
    assert c.active == "openrouter"
    assert set(c.providers) == set(PROVIDERS)
    assert {n: p.key_env for n, p in c.providers.items()} == {
        "gemini": "GEMINI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "openai": "OPENAI_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
    }
    assert c.providers["openrouter"].model == "google/gemini-3.8-flash"
    assert c.providers["openrouter"].base_url == "https://openrouter.ai/api/v1"
    others = [p for n, p in c.providers.items() if n != "openrouter"]
    assert all(p.model.startswith("<") for p in others)  # placeholders until pinned


@pytest.mark.parametrize(
    ("active", "cls", "base"),
    [
        ("gemini", GeminiClient, "https://generativelanguage.googleapis.com"),
        ("anthropic", AnthropicClient, "https://api.anthropic.com"),
        ("openai", OpenAICompatClient, "https://api.openai.com/v1"),
        ("openrouter", OpenAICompatClient, "https://openrouter.ai/api/v1"),
    ],
)
def test_active_switch(active, cls, base):
    client = build_llm(cfg(active), ENV)
    assert isinstance(client, cls)
    assert client.provider == active and client.model == f"{active}-pinned-model" and client.base_url == base


def test_gemini_compat_mode_uses_openai_adapter():
    client = build_llm(cfg("gemini", gemini={"api": "openai"}), ENV)
    assert isinstance(client, OpenAICompatClient)
    assert client.base_url.endswith("/v1beta/openai/")


def test_provider_override_argument():
    assert isinstance(build_llm(cfg("gemini"), ENV, provider="anthropic"), AnthropicClient)
    with pytest.raises(ConfigError):
        build_llm(cfg(), ENV, provider="nope")


def test_unknown_active_rejected():
    data = cfg().model_dump()
    data["active"] = "mistral"
    with pytest.raises(ValueError):
        LLMConfig.model_validate(data)


def test_bad_yaml_raises_config_error(tmp_path):
    p = tmp_path / "llm.yaml"
    p.write_text("active: x\nproviders: {}\n")
    with pytest.raises(ConfigError):
        load_llm_config(p)


def test_openrouter_native_api_rejected():
    with pytest.raises(ConfigError):
        build_llm(cfg("openrouter", openrouter={"api": "native"}), ENV)


@pytest.mark.parametrize("env", [{}, {"GEMINI_API_KEY": ""}, {"GEMINI_API_KEY": "   "}])
def test_missing_env_key_clear_error(env):
    with pytest.raises(MissingAPIKeyError) as exc:
        build_llm(cfg("gemini"), env)
    assert "GEMINI_API_KEY" in str(exc.value) and "gemini" in str(exc.value)


def test_placeholder_model_rejected():
    with pytest.raises(ConfigError, match="placeholder"):
        build_llm(load_llm_config(REPO_ROOT / "config" / "llm.yaml"), ENV, provider="gemini")


def test_repo_default_is_openrouter_compat():
    client = build_llm(load_llm_config(REPO_ROOT / "config" / "llm.yaml"), ENV)
    assert isinstance(client, OpenAICompatClient)
    assert client.provider == "openrouter" and client.model == "google/gemini-3.8-flash"
    assert client.base_url == "https://openrouter.ai/api/v1"


@pytest.mark.parametrize("active", PROVIDERS)
def test_key_never_in_repr_str_or_logs(active, caplog):
    caplog.set_level(logging.DEBUG)
    client = build_llm(cfg(active), ENV)
    logging.getLogger("amadeus.test").info("client=%s %r", client, client)
    assert SECRET not in repr(client) and SECRET not in str(client)
    assert SECRET not in caplog.text
    assert SECRET not in str(vars(client).get("_api_key", ""))
    assert client.redact(f"error with {SECRET}") == "error with ***"


def test_missing_sdk_gives_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)  # makes `import anthropic` fail
    client = build_llm(cfg("anthropic"), ENV)
    with pytest.raises(LLMError, match="uv sync --extra anthropic"):
        client.complete([ChatMessage("user", "hi")])


def test_split_system():
    system, rest = split_system([ChatMessage("system", "a"), ChatMessage("user", "u"), ChatMessage("system", "b")])
    assert system == "a\n\nb" and [m.role for m in rest] == ["user"]


def test_fake_llm_script_and_errors():
    llm = FakeLLM(script=["one", ValueError("boom")], default=lambda msgs: f"n={len(msgs)}")
    msgs = [ChatMessage("user", "hello")]
    assert llm.complete(msgs).text == "one"
    with pytest.raises(ValueError):
        llm.complete(msgs)
    assert llm.complete(msgs, temperature=0.2).text == "n=1"
    assert len(llm.calls) == 3 and llm.calls[2].temperature == 0.2
    with pytest.raises(RuntimeError):
        FakeLLM().complete(msgs)


# --- Provider adapters against stub SDK modules (no network, no real SDKs) -----


MSGS = [ChatMessage("system", "sys"), ChatMessage("user", "u1"), ChatMessage("assistant", "a1"), ChatMessage("user", "u2")]


def _ns(**kw):
    return types.SimpleNamespace(**kw)


def test_anthropic_adapter(monkeypatch):
    captured = {}

    class Messages:
        def create(self, **params):
            captured.update(params)
            return _ns(content=[_ns(type="text", text='{"ok": 1}')], usage=_ns(input_tokens=10, output_tokens=5),
                       stop_reason="end_turn")  # fmt: skip

    class Anthropic:
        def __init__(self, **kw):
            captured["client_kwargs"] = kw
            self.messages = Messages()

    monkeypatch.setitem(sys.modules, "anthropic", _ns(Anthropic=Anthropic))
    client = build_llm(cfg("anthropic"), ENV)
    resp = client.complete(MSGS, max_tokens=50)
    assert resp.text == '{"ok": 1}' and resp.usage.total_tokens == 15 and resp.provider == "anthropic"
    assert captured["system"] == "sys" and [m["role"] for m in captured["messages"]] == ["user", "assistant", "user"]
    assert "temperature" not in captured  # only sent when configured
    assert captured["client_kwargs"]["max_retries"] == 0
    client.complete(MSGS, temperature=0.3)
    assert captured["temperature"] == 0.3


def test_anthropic_adapter_empty_response(monkeypatch):
    class Anthropic:
        def __init__(self, **kw):
            self.messages = _ns(create=lambda **p: _ns(content=[], usage=None, stop_reason="refusal"))

    monkeypatch.setitem(sys.modules, "anthropic", _ns(Anthropic=Anthropic))
    with pytest.raises(LLMError, match="refusal"):
        build_llm(cfg("anthropic"), ENV).complete(MSGS)


def test_openai_adapter(monkeypatch):
    captured = {}

    def create(**params):
        captured.update(params)
        return _ns(choices=[_ns(message=_ns(content="{}"))],
                   usage=_ns(prompt_tokens=7, completion_tokens=2, total_tokens=9))  # fmt: skip

    class OpenAI:
        def __init__(self, **kw):
            captured["client_kwargs"] = kw
            self.chat = _ns(completions=_ns(create=create))

    monkeypatch.setitem(sys.modules, "openai", _ns(OpenAI=OpenAI))
    resp = build_llm(cfg("openai"), ENV).complete(MSGS, max_tokens=99)
    assert resp.usage.total_tokens == 9 and captured["max_completion_tokens"] == 99
    assert captured["response_format"] == {"type": "json_object"} and captured["messages"][0]["role"] == "system"
    build_llm(cfg("openrouter"), ENV).complete(MSGS, max_tokens=77, json_mode=False, temperature=0.1)
    assert captured["max_tokens"] == 77 and captured["temperature"] == 0.1
    assert captured["client_kwargs"]["base_url"] == "https://openrouter.ai/api/v1"


def test_openai_adapter_empty(monkeypatch):
    class OpenAI:
        def __init__(self, **kw):
            self.chat = _ns(completions=_ns(create=lambda **p: _ns(choices=[], usage=None)))

    monkeypatch.setitem(sys.modules, "openai", _ns(OpenAI=OpenAI))
    with pytest.raises(LLMError):
        build_llm(cfg("openai"), ENV).complete(MSGS)


def test_gemini_adapter(monkeypatch):
    captured = {}

    class Types:
        HttpOptions = staticmethod(lambda **kw: kw)
        Content = staticmethod(lambda **kw: kw)
        Part = staticmethod(lambda **kw: kw)
        GenerateContentConfig = staticmethod(lambda **kw: kw)

    def generate_content(**kw):
        captured.update(kw)
        return _ns(text='{"a": 1}', usage_metadata=_ns(prompt_token_count=3, candidates_token_count=4,
                                                         total_token_count=7))  # fmt: skip

    class Client:
        def __init__(self, **kw):
            captured["client_kwargs"] = kw
            self.models = _ns(generate_content=generate_content)

    genai = _ns(Client=Client, types=Types)
    google = types.ModuleType("google")
    google.genai = genai
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", Types)
    resp = build_llm(cfg("gemini"), ENV).complete(MSGS, max_tokens=20)
    assert resp.text == '{"a": 1}' and resp.usage.total_tokens == 7
    assert captured["config"]["system_instruction"] == "sys"
    assert captured["config"]["response_mime_type"] == "application/json"
    assert [c["role"] for c in captured["contents"]] == ["user", "model", "user"]
    assert captured["client_kwargs"]["api_key"] == SECRET  # key reaches the SDK, nowhere else


def test_no_provider_sdk_imported_at_module_load():
    import importlib

    for mod in ("core.llm.factory", "core.llm.providers.gemini_native", "core.llm.providers.anthropic_native",
                "core.llm.providers.openai_compat"):  # fmt: skip
        src = Path(importlib.import_module(mod).__file__).read_text()
        top_level = [line for line in src.splitlines() if line.startswith(("import ", "from "))]
        assert not [line for line in top_level if line.split()[1].split(".")[0] in ("anthropic", "openai", "google")]
