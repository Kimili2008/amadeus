"""UI84S2: plugins under both engines (two plugin folders), the voice bridge SSE (state, ASR, mic), formula
events, the websocket observer, and repo hygiene for this slice. In-process hubs on free ports only."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

from core.config import DEFAULT_CONFIG_PATH, REPO_ROOT, AmadeusConfig, load_config
from core.dialogue.service import DialogueService, build_dialogue_service, plugin_manager
from core.hub import ROUTES, Hub
from core.voice_bridge import FormulaError, VoiceBridge, formula_event, publish_formula
from tests.test_ui84s1 import LIVE_PORTS, SSEReader, make_plugin, post, raw_get, wait_for


ALPHA = "com.example.alpha"
MOCK = "com.example.mock-second"


def _cfg(tmp_path: Path, engine: str) -> AmadeusConfig:
    return AmadeusConfig.model_validate({
        "dialogue": {"engine": engine, "plugins_dir": str(tmp_path / "plugins"), "local_plugins_dir": "local-plugins"},
        "paths": {"data_dir": str(tmp_path / "data"), "persona_dir": str(tmp_path / "no-persona")},
        "base_dir": tmp_path})  # fmt: skip


@pytest.fixture
def two_folders(tmp_path: Path) -> Path:
    (tmp_path / "plugins").mkdir()
    (tmp_path / "local-plugins").mkdir()
    make_plugin(tmp_path / "plugins", ALPHA, theme={"accent": "#123456"})
    make_plugin(tmp_path / "local-plugins", MOCK, marker="||SUB||", theme={"accent": "#ffb43c", "bg": "#0a0a0b"})
    make_plugin(tmp_path / "local-plugins", ALPHA, theme={"accent": "#654321"})  # same id: plugins_dir wins
    return tmp_path


def _hub_with(service: DialogueService):
    hub = Hub(0, heartbeat_s=0.5).start()
    assert hub.port not in LIVE_PORTS
    service.register(hub)
    VoiceBridge().register(hub)
    return hub


def _get(hub: Hub, path: str) -> tuple[int, dict]:
    code, _, body = raw_get(hub, path)
    return code, json.loads(body or b"{}")


# --- plugins: two folders, both engines ---------------------------------------------------------------------

def test_manager_searches_both_folders_first_wins(two_folders: Path):
    pm = plugin_manager(_cfg(two_folders, "core"), lambda: True, log=lambda m: None)
    ids = [p["id"] for p in pm.list_plugins()]
    assert ids == ["default", ALPHA, MOCK]
    alpha = next(p for p in pm.list_plugins() if p["id"] == ALPHA)
    assert alpha["theme"]["--accent"] == "#123456"
    assert pm.request_switch(MOCK)["ok"] and pm.active.id == MOCK
    assert not pm.request_switch("com.example.missing")["ok"] and pm.active.id == MOCK


def test_config_default_local_folder_and_renderer_gate(tmp_path):
    assert AmadeusConfig().dialogue.local_plugins_dir == "data/plugins"
    p = tmp_path / "amadeus.yaml"   # V85S5: not the live config (it may run renderer app)
    p.write_text("timezone: UTC\n", encoding="utf-8")
    assert load_config(p, base_dir=REPO_ROOT).ui.renderer == "app"   # the default is the app renderer
    assert "data/" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").split()



def test_dual_plugin_list_and_live_switch(two_folders: Path):
    engine = "core"
    cfg = _cfg(two_folders, engine)
    service = DialogueService("core").attach(None, plugin_manager(cfg, lambda: True, log=lambda m: None))
    service.publish = None
    hub = _hub_with(service)
    sse = SSEReader(hub)
    try:
        code, out = _get(hub, "/dialogue/plugins")
        assert code == 200 and out["engine"] == engine and out["active"] == "default"
        assert [p["id"] for p in out["plugins"]] == ["default", ALPHA, MOCK]
        code, out = post(hub, "dialogue/plugin", {"id": MOCK})
        assert code == 200 and out["applied"] is True and out["active"] == MOCK
        assert out["theme"]["vars"]["--accent"] == "#ffb43c"
        assert wait_for(lambda: any(d.get("id") == MOCK for d in sse.get("plugin_changed")))
        ev = [d for d in sse.get("plugin_changed") if d.get("id") == MOCK][-1]
        assert ev["vars"]["--bg"] == "#0a0a0b" and ev["subtitle_marker"] == "||SUB||"
        assert _get(hub, "/dialogue/plugins")[1]["active"] == MOCK
        code, out = post(hub, "dialogue/plugin", {"id": "default"})
        assert code == 200 and out["active"] == "default"
        assert post(hub, "dialogue/plugin", {"id": "com.example.missing"})[0] == 422
    finally:
        sse.close()
        hub.stop()




# --- voice bridge SSE ----------------------------------------------------------------------------------------

@pytest.fixture
def voice_hub():
    hub = Hub(0, heartbeat_s=0.5).start()
    assert hub.port not in LIVE_PORTS
    VoiceBridge().register(hub)
    sse = SSEReader(hub)
    yield hub, sse
    sse.close()
    hub.stop()


def test_routes_known_to_the_hub():
    assert {"voice/state", "voice/asr", "voice/mic", "formula"} <= set(ROUTES)


def test_voice_state_asr_mic_events(voice_hub):
    hub, sse = voice_hub
    for st in ("thinking", "speaking", "idle"):
        assert post(hub, "voice/state", {"state": st})[0] == 200
    assert post(hub, "voice/asr", {"text": "  what is the gain?  "})[0] == 200
    assert post(hub, "voice/mic", {"on": False})[0] == 200
    assert wait_for(lambda: len(sse.get("voice.state")) == 3 and sse.get("voice.asr") and sse.get("voice.mic"))
    assert [d["state"] for d in sse.get("voice.state")] == ["thinking", "speaking", "idle"]
    assert sse.get("voice.state")[0]["source"] == "app"
    assert sse.get("voice.asr")[0] == {"text": "what is the gain?", "final": True}
    assert sse.get("voice.mic")[0] == {"on": False}
    assert _get(hub, "/voice/status")[1] == {"state": "idle", "mic": False}


@pytest.mark.parametrize("route,body", [
    ("voice/state", {"state": "singing"}), ("voice/state", {"state": "idle", "source": "web"}),
    ("voice/asr", {"text": ""}), ("voice/asr", {"text": 3}), ("voice/asr", {"text": "x", "final": "yes"}),
    ("voice/mic", {"on": "true"}), ("voice/mic", {}),
    ("formula", {}), ("formula", {"steps": []}), ("formula", {"steps": [{"sec": "only a title"}]}),
    ("formula", {"steps": [{"tex": "a", "extra": 1}]}), ("formula", {"step": -1}), ("formula", {"step": True}),
    ("formula", {"topic": "t"}), ("formula", {"steps": [{"tex": "a"}], "step": 1}),
])  # fmt: skip
def test_bad_voice_and_formula_bodies_refused(voice_hub, route: str, body: dict):
    hub, sse = voice_hub
    assert post(hub, route, body)[0] == 400
    assert not sse.get("voice.state") and not sse.get("formula")


def test_formula_open_step_close_events(voice_hub):
    hub, sse = voice_hub
    steps = [{"sec": "Virtual ground"}, {"tex": "v- = 0"}, {"sec": "Gain"}, {"tex": "G = -Rf / R1"}]
    code, out = post(hub, "formula", {"topic": "Inverting amplifier", "steps": steps, "turn_id": "t1"})
    assert code == 200 and out["formula"]["step"] == 0
    assert post(hub, "formula", {"step": 1, "turn_id": "t1"})[0] == 200
    assert post(hub, "formula", {"close": True})[0] == 200
    assert wait_for(lambda: len(sse.get("formula")) == 3)
    first, second, third = sse.get("formula")
    assert first == {"topic": "Inverting amplifier", "steps": steps, "step": 0, "turn_id": "t1"}
    assert second == {"step": 1, "turn_id": "t1"} and third == {"close": True}


def test_formula_helper_trims_and_publishes():
    sent = []
    long = "x" * 1000
    out = publish_formula(lambda n, d: sent.append((n, d)), topic=long, steps=[{"sec": long}, {"tex": long}] * 40)
    assert sent == [("formula", out)]
    assert len(out["topic"]) == 120 and len(out["steps"]) == 60
    assert all(len(s.get("sec", s.get("tex", ""))) <= 400 for s in out["steps"])
    with pytest.raises(FormulaError):
        formula_event()


# --- page wiring and hygiene -----------------------------------------------------------------------------------

def test_app_js_listens_and_bridges():
    app = (REPO_ROOT / "ui" / "app.js").read_text(encoding="utf-8")
    for name in ("voice.state", "voice.asr", "voice.mic", "formula", "plugin_changed"):
        assert f"'{name}'" in app
    assert "'drawer'" not in app and 'id="drawer"' not in (REPO_ROOT / "ui" / "index.html").read_text(encoding="utf-8")  # UI v4
    for msg in ("type: 'orb'", "type: 'mic'", "type: 'orbMove'"):
        assert msg in app


_BANNED = [w[::-1] for w in ("usiruk", "esikam", "sniets", "ebako", "niuouoh", "iruyam", "ysp le", "hcetagnits")]
_CJK = re.compile("[" + chr(0x3000) + "-" + chr(0x30FF) + chr(0x3400) + "-" + chr(0x4DBF) + chr(0x4E00) + "-"
                  + chr(0x9FFF) + chr(0xF900) + "-" + chr(0xFAFF) + chr(0xFF00) + "-" + chr(0xFFEF) + "]")  # fmt: skip
SLICE_FILES = [REPO_ROOT / "core" / "voice_bridge.py", REPO_ROOT / "core" / "plugins" / "loader.py",
               REPO_ROOT / "core" / "dialogue" / "service.py",
               REPO_ROOT / "ui" / "app.js", Path(__file__)]  # fmt: skip


@pytest.mark.parametrize("path", SLICE_FILES, ids=lambda p: p.name)
def test_slice_files_no_cjk_no_franchise_names(path: Path):
    text = path.read_text(encoding="utf-8")
    assert not _CJK.search(text), path
    assert not [w for w in _BANNED if w in text.lower()], path
