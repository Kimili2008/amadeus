"""The OLV-side bridge, exercised with fake OLV objects (OLV itself is not installed here)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from dataclasses import dataclass, field

import pytest

from core.config import REPO_ROOT

spec = importlib.util.spec_from_file_location("amadeus_bridge", REPO_ROOT / "integrations" / "olv" / "amadeus_bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


class FakeModel:
    emo_map = {"joy": 3, "smirk": 5}

    def extract_emotion(self, text):
        return [v for k, v in self.emo_map.items() if f"[{k}]" in text.lower()]

    def remove_emotion_keywords(self, text):
        for k in self.emo_map:
            text = text.replace(f"[{k}]", "")
        return text


class FakeAgent:
    def __init__(self):
        self.memory = []

    def _add_message(self, text, role):
        self.memory.append((role, text))


@dataclass
class FakeCC:
    character_name: str = "Amadeus"
    avatar: str = "kurisu.png"
    conf_uid: str = "amadeus_kurisu_001"


@dataclass
class FakeContext:
    live2d_model: FakeModel = field(default_factory=FakeModel)
    agent_engine: FakeAgent = field(default_factory=FakeAgent)
    character_config: FakeCC = field(default_factory=FakeCC)
    tts_engine: object = "tts"
    history_uid: str | None = None


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_text(self, text):
        self.sent.append(json.loads(text))


class FakeHandler:
    def __init__(self):
        self.client_connections = {}
        self.client_contexts = {}
        self.current_conversation_tasks = {}


def test_pick_client_and_busy():
    h = FakeHandler()
    assert bridge.pick_client(h) is None
    h.client_connections = {"old": FakeWS(), "new": FakeWS()}
    assert bridge.pick_client(h) == "new"
    assert not bridge.is_busy(h, "new")

    class Task:
        def __init__(self, done):
            self._done = done

        def done(self):
            return self._done

    h.current_conversation_tasks["new"] = Task(False)
    assert bridge.is_busy(h, "new")
    h.current_conversation_tasks["new"] = Task(True)
    assert not bridge.is_busy(h, "new")


def test_split_emotions():
    assert bridge.split_emotions(FakeModel(), "[smirk]  Back   already?") == ("Back already?", [5])
    assert bridge.split_emotions(None, "plain") == ("plain", [])


def test_remember_agent_memory_and_history(monkeypatch):
    stored = []
    mod = types.ModuleType("src.open_llm_vtuber.chat_history_manager")
    mod.store_message = lambda **kw: stored.append(kw)
    monkeypatch.setitem(sys.modules, "src.open_llm_vtuber.chat_history_manager", mod)
    ctx = FakeContext(history_uid="h1")
    bridge.remember(ctx, "Hello.")
    assert ctx.agent_engine.memory == [("assistant", "Hello.")]
    assert stored[0]["role"] == "ai" and stored[0]["content"] == "Hello." and stored[0]["history_uid"] == "h1"


def _install_fake_olv(monkeypatch, log):
    @dataclass
    class DisplayText:
        text: str
        name: str = "AI"
        avatar: str | None = None

    @dataclass
    class Actions:
        expressions: list | None = None

    class TTSTaskManager:
        async def speak(self, **kw):
            log.append(("speak", kw["tts_text"], kw["actions"].expressions, kw["display_text"].name))

    async def finalize_conversation_turn(tts_manager, websocket_send, client_uid):
        log.append(("finalize", client_uid))

    mods = {
        "src.open_llm_vtuber.agent.output_types": {"DisplayText": DisplayText, "Actions": Actions},
        "src.open_llm_vtuber.conversations.conversation_utils": {"finalize_conversation_turn": finalize_conversation_turn},
        "src.open_llm_vtuber.conversations.tts_manager": {"TTSTaskManager": TTSTaskManager},
    }
    for name, attrs in mods.items():
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        monkeypatch.setitem(sys.modules, name, m)


def test_speak_line(monkeypatch):
    log = []
    _install_fake_olv(monkeypatch, log)
    h = FakeHandler()
    ws, ctx = FakeWS(), FakeContext()
    h.client_connections["c1"], h.client_contexts["c1"] = ws, ctx
    asyncio.run(bridge.speak_line(h, "c1", "[joy] Good work today."))
    assert ws.sent == [{"type": "control", "text": "conversation-chain-start"}]
    assert log == [("speak", "Good work today.", [3], "Amadeus"), ("finalize", "c1")]
    assert ctx.agent_engine.memory == [("assistant", "Good work today.")]


def test_routes(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    log = []
    _install_fake_olv(monkeypatch, log)
    h = FakeHandler()
    router = APIRouter()
    bridge.add_amadeus_routes(router, h)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/amadeus/status").json() == {"ok": True, "clients": 0, "busy": False}
    assert client.post("/amadeus/speak", json={"text": "[joy] Hi."}).status_code == 503
    assert client.post("/amadeus/speak", json={"text": " "}).status_code == 400
    h.client_connections["c1"], h.client_contexts["c1"] = FakeWS(), FakeContext()
    r = client.post("/amadeus/speak", json={"text": "[joy] Hi."})
    assert r.status_code == 200 and r.json()["client"] == "c1"
