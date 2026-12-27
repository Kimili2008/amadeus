"""v0.8.4 Slice 1: app-native UI bundle at /ui, plugin theme API (spec v0.8.2 Part B.4/B.5), ui.renderer gate.

No network and no live ports: the hub runs in-process on an ephemeral port; plugins live in tmp_path.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from core.config import DEFAULT_CONFIG_PATH, REPO_ROOT, load_config
from core.dialogue.service import DialogueService
from core.hub import Hub
from core.plugins.loader import LINE_KEYS, PluginError, PluginManager, default_persona, validate_plugin_dir
from core.plugins.theme import DEFAULT_THEME, THEME_KEYS, ThemeError, css_vars, load_look, sanitize_theme

LIVE_PORTS = (7769, 8880, 12393, 12394, 12396)
UI_DIR = REPO_ROOT / "ui"


# --- helpers ---------------------------------------------------------------------------------------------

def wait_for(pred, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def make_plugin(root: Path, pid: str = "com.example.alpha", *, theme: dict | None = None,
                look: dict | None = None, marker: str | None = None) -> Path:  # fmt: skip
    d = root / pid
    (d / "persona").mkdir(parents=True, exist_ok=True)
    m = {"format": 1, "id": pid, "name": pid.split(".")[-1].title(), "version": "1.2.3", "min_core": "0.8.0",
         "authors": ["tester"], "languages": {"reply": "en", "subtitle": "fr" if marker else None},
         "content_rating": "general"}  # fmt: skip
    if marker:
        m["subtitle_marker"] = marker
    (d / "plugin.yaml").write_text(yaml.safe_dump(m), encoding="utf-8")
    (d / "persona" / "system.md").write_text("You are a test companion. Reply in {reply_language}.", encoding="utf-8")
    sub = f" {marker} sous-titre." if marker else ""
    lines = {k: [f"[neutral] {pid} {k}.{sub}"] for k in LINE_KEYS}
    (d / "persona" / "lines.yaml").write_text(yaml.safe_dump(lines), encoding="utf-8")
    if theme is not None:
        (d / "theme").mkdir()
        (d / "theme" / "theme.yaml").write_text(yaml.safe_dump(theme), encoding="utf-8")
    if look is not None:
        (d / "look").mkdir()
        (d / "look" / "look.yaml").write_text(yaml.safe_dump(look), encoding="utf-8")
    return d


def raw_get(hub: Hub, path: str, headers: dict | None = None) -> tuple[int, dict, bytes]:
    """GET with the path sent byte-for-byte (no client-side normalisation)."""
    conn = http.client.HTTPConnection(hub.host, hub.port, timeout=5)
    try:
        conn.putrequest("GET", path, skip_accept_encoding=True)
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def post(hub: Hub, route: str, body: dict, origin: str | None = None) -> tuple[int, dict]:
    conn = http.client.HTTPConnection(hub.host, hub.port, timeout=5)
    try:
        h = {"Content-Type": "application/json"}
        if origin:
            h["Origin"] = origin
        conn.request("POST", "/" + route, body=json.dumps(body), headers=h)
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    finally:
        conn.close()


class SSEReader:
    def __init__(self, hub: Hub) -> None:
        self.events: list[tuple[str, dict]] = []
        self.conn = http.client.HTTPConnection(hub.host, hub.port, timeout=10)
        self.conn.request("GET", "/events")
        self.resp = self.conn.getresponse()
        threading.Thread(target=self._read, daemon=True).start()
        assert wait_for(lambda: any(e == "state" for e, _ in self.events))

    def _read(self) -> None:
        event = None
        try:
            while True:
                line = self.resp.fp.readline()
                if not line:
                    return
                line = line.decode().rstrip("\n")
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: ") and event:
                    self.events.append((event, json.loads(line[6:])))
                    event = None
        except (OSError, ValueError):
            return

    def get(self, name: str) -> list[dict]:
        return [d for e, d in self.events if e == name]

    def close(self) -> None:
        self.conn.close()


@pytest.fixture
def ui_hub(tmp_path: Path):
    """An in-process hub serving the real ui/ bundle, a dialogue service with a plugin manager (no model)."""
    pdir = tmp_path / "plugins"
    pdir.mkdir()
    make_plugin(pdir, "com.example.alpha", marker="||SUB||",
                theme={"accent": "#123456", "--font-reply": '"Test Serif", Georgia, serif', "dark": {"bg": "#000000"}},
                look={"kind": "sprites"})  # fmt: skip
    make_plugin(pdir, "com.example.plain")
    bad = make_plugin(pdir, "com.example.bad", theme={"accent": "url(http://x/y.png)"})
    assert bad.is_dir()
    hub = Hub(0, heartbeat_s=0.5).start()
    assert hub.port not in LIVE_PORTS
    service = DialogueService("core", publish=hub.publish)
    plugins = PluginManager(pdir, default_persona(), is_idle=service.is_idle)
    service.attach(None, plugins).register(hub)
    hub.serve_ui(UI_DIR)
    sse = SSEReader(hub)
    yield hub, service, plugins, sse
    sse.close()
    hub.stop()


# --- /ui static bundle --------------------------------------------------------------------------------------

def test_ui_bundle_served(ui_hub):
    hub = ui_hub[0]
    code, h, _ = raw_get(hub, "/ui")
    assert code == 308 and h["location"] == "/ui/"
    code, h, body = raw_get(hub, "/ui/")
    assert code == 200 and h["content-type"].startswith("text/html")
    assert "default-src 'none'" in h["content-security-policy"] and "script-src 'self'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff" and h["cache-control"] == "no-store"
    assert b'src="app.js"' in body and b'src="orb.js"' in body
    for path, ctype in (("/ui/app.js", "text/javascript"), ("/ui/orb.js", "text/javascript"),
                        ("/ui/app.css", "text/css"), ("/ui/fonts/plex-sans-subset.woff2", "font/woff2")):  # fmt: skip
        code, h, body = raw_get(hub, path)
        assert code == 200 and h["content-type"].startswith(ctype) and body, path


@pytest.mark.parametrize("path", [
    "/ui/../core/hub.py", "/ui/%2e%2e/core/hub.py", "/ui/..%2fcore%2fhub.py", "/ui/fonts/../../README.md",
    "/ui/%2e%2e%2f%2e%2e%2fREADME.md", "/ui/..\\core\\hub.py", "/ui/%5c..%5cREADME.md", "/ui/.hidden",
    "/ui/%00app.js", "/ui/app.js%00.css", "/ui//etc/passwd", "/ui/app.js.bak-pre-ui84s1", "/ui/nope.js",
    "/ui/fonts", "/ui/%ff%fe", "/ui/" + "a/" * 120 + "x.js",
])  # fmt: skip
def test_ui_traversal_and_junk_rejected(ui_hub, path: str):
    code, _, body = raw_get(ui_hub[0], path)
    assert code in (400, 403, 404), (path, code)
    assert b"import " not in body and b"# " not in body


def test_ui_symlink_out_of_bundle_rejected(tmp_path: Path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<p>ok</p>", encoding="utf-8")
    secret = tmp_path / "secret.js"
    secret.write_text("SECRET", encoding="utf-8")
    os.symlink(secret, ui / "link.js")
    hub = Hub(0).start().serve_ui(ui)
    try:
        assert raw_get(hub, "/ui/index.html")[0] == 200
        code, _, body = raw_get(hub, "/ui/link.js")
        assert code in (403, 404) and b"SECRET" not in body
    finally:
        hub.stop()


def test_ui_not_served_without_gate():
    hub = Hub(0).start()
    try:
        assert raw_get(hub, "/ui/")[0] == 404 and raw_get(hub, "/ui/app.js")[0] == 404
        # and the hub's own origin is not trusted while /ui is off
        assert post(hub, "overlay/clear", {}, origin=f"http://127.0.0.1:{hub.port}")[0] == 403
    finally:
        hub.stop()


def test_ui_same_origin_allowed_foreign_origin_refused(ui_hub):
    hub = ui_hub[0]
    code, out = post(hub, "dialogue/plugin", {"id": "default"}, origin=f"http://127.0.0.1:{hub.port}")
    assert code == 200 and out["ok"]
    assert post(hub, "dialogue/plugin", {"id": "default"}, origin="http://evil.example")[0] == 403
    assert raw_get(hub, "/dialogue/plugins", {"Origin": "http://evil.example"})[0] == 403


# --- /dialogue/plugins and the live switch ------------------------------------------------------------------

def test_plugin_list_has_theme_vars_and_look(ui_hub):
    hub = ui_hub[0]
    code, _, body = raw_get(hub, "/dialogue/plugins")
    out = json.loads(body)
    assert code == 200 and out["active"] == "default"
    by = {p["id"]: p for p in out["plugins"]}
    assert set(by) == {"default", "com.example.alpha", "com.example.plain", "com.example.bad"}
    d, a = by["default"], by["com.example.alpha"]
    assert d["active"] is True and d["builtin"] is True and d["theme"] == css_vars({})
    assert a["active"] is False and a["valid"] is True and a["version"] == "1.2.3" and a["name"] == "Alpha"
    assert a["theme"]["--accent"] == "#123456" and a["theme"]["--font-reply"].startswith('"Test Serif"')
    assert a["theme"]["--bg"] == DEFAULT_THEME["bg"] and a["theme_dark"] == {"--bg": "#000000"}
    assert a["look"] == {"type": "sprites"} and by["com.example.plain"]["look"] == {"type": "orrery"}
    assert set(a["theme"]) == {f"--{k}" for k in THEME_KEYS}
    assert by["com.example.bad"]["valid"] is False and "forbidden" in by["com.example.bad"]["error"]
    assert "url(" not in body.decode()
    assert out["theme"]["id"] == "default" and out["theme"]["vars"]["--accent"] == DEFAULT_THEME["accent"]


def test_live_switch_emits_plugin_changed(ui_hub):
    hub, service, plugins, sse = ui_hub
    code, out = post(hub, "dialogue/plugin", {"id": "com.example.alpha"})
    assert code == 200 and out["ok"] and out["applied"] and out["active"] == "com.example.alpha"
    assert out["theme"]["vars"]["--accent"] == "#123456" and out["theme"]["subtitle_marker"] == "||SUB||"
    assert wait_for(lambda: sse.get("plugin_changed"))
    ev = sse.get("plugin_changed")[-1]
    assert ev["id"] == "com.example.alpha" and ev["vars"]["--accent"] == "#123456" and ev["look"] == {"type": "sprites"}
    listed = json.loads(raw_get(hub, "/dialogue/plugins")[2])
    assert listed["active"] == "com.example.alpha"
    assert [p["id"] for p in listed["plugins"] if p.get("active")] == ["com.example.alpha"]
    # back to the default edition: a second event with the default vars
    code, out = post(hub, "dialogue/plugin", {"id": None})
    assert code == 200 and out["active"] == "default"
    assert wait_for(lambda: len(sse.get("plugin_changed")) == 2)
    assert sse.get("plugin_changed")[-1]["vars"] == css_vars({})


@pytest.mark.parametrize("pid", ["com.example.bad", "../plugins/com.example.alpha", "com.example.missing", "x" * 101,
                                 "/etc", "com.example.alpha/../com.example.alpha"])  # fmt: skip
def test_bad_switch_refused_and_nothing_changes(ui_hub, pid: str):
    hub, _, plugins, sse = ui_hub
    code, out = post(hub, "dialogue/plugin", {"id": pid})
    assert code in (400, 422) and not out["ok"]
    assert plugins.active.id == "default"
    time.sleep(0.05)
    assert sse.get("plugin_changed") == []


def test_switch_waits_for_idle(ui_hub):
    hub, service, plugins, sse = ui_hub
    service.busy = lambda: True
    code, out = post(hub, "dialogue/plugin", {"id": "com.example.alpha"})
    assert code == 200 and out["applied"] is False and out["pending"] == "com.example.alpha"
    assert plugins.active.id == "default" and sse.get("plugin_changed") == []
    service.busy = lambda: False
    assert plugins.active_persona().id == "com.example.alpha"
    assert wait_for(lambda: sse.get("plugin_changed"))


def test_symlinked_plugin_folder_rejected(tmp_path: Path):
    pdir = tmp_path / "plugins"
    pdir.mkdir()
    real = make_plugin(tmp_path / "elsewhere", "com.example.alpha")
    os.symlink(real, pdir / "com.example.alpha")
    mgr = PluginManager(pdir, default_persona())
    assert [p["id"] for p in mgr.list_plugins()] == ["default"]
    assert mgr.request_switch("com.example.alpha")["ok"] is False


# --- theme sanitization -------------------------------------------------------------------------------------

@pytest.mark.parametrize("theme", [
    {"accent": "url(http://example.com/x.png)"}, {"accent": "expression(alert(1))"}, {"accent": "red; color: blue"},
    {"accent": "#12345g"}, {"accent": "var(--text)"}, {"accent": "</style><script>"}, {"accent": "#fff /* x */"},
    {"accent": "javascript:alert(1)"}, {"accent": "@import 'x'"}, {"accent": "#fff\\9"}, {"accent": "red"},
    {"accent": "#" + "f" * 200}, {"accent": "#fff" + chr(0x00e9)}, {"accent": True}, {"accent": None}, {"accent": ["#fff"]},
    {"bg": "#fff !important"}, {"reply-size": "17pt"}, {"reply-size": "calc(1px + 2px)"}, {"reply-weight": "bold"},
    {"font-reply": "Georgia; x"}, {"font-reply": "'single quoted'"}, {"font-reply": '"a", "b", "c", "d", "e", "f", "g", "h", "i"'},
    {"shadow": "0 0 4px url(x)"}, {"shadow": "0 0 4px red"}, {"unknown-key": "#fff"}, {"--not-a-var": "#fff"},
    {"dark": {"accent": "url(x)"}}, {"dark": "#000"}, {"light": {"nope": "#fff"}}, {7: "#fff"},
])  # fmt: skip
def test_theme_values_rejected(theme: dict):
    with pytest.raises(ThemeError):
        sanitize_theme(theme)


def test_theme_values_accepted_and_merged():
    light, dark = sanitize_theme({
        "accent": "#C9644A", "--text": "rgba(10, 20, 30, 0.9)", "surface": "transparent", "reply-size": 18,
        "reply-weight": 500, "radius-card": "0", "font-ui": '"IBM Plex Sans", -apple-system, sans-serif',
        "shadow": "0 10px 30px rgba(0,0,0,.12), 0 1px 3px rgba(0,0,0,.06)", "light": {"bg": "#fff"},
        "dark": {"bg": "#101010", "--text": "#eeeeee"},
    })  # fmt: skip
    assert light["reply-size"] == "18px" and light["reply-weight"] == "500" and light["bg"] == "#fff"
    assert dark == {"bg": "#101010", "text": "#eeeeee"}
    merged = css_vars(light)
    assert merged["--accent"] == "#C9644A" and merged["--hairline"] == DEFAULT_THEME["hairline"]
    assert all(k.startswith("--") for k in merged) and len(merged) == len(THEME_KEYS)
    # the built-in default edition passes its own checks (a plugin can restate any default value)
    assert sanitize_theme(DEFAULT_THEME)[0] == DEFAULT_THEME


def test_bad_theme_makes_plugin_invalid_bad_look_kind_too(tmp_path: Path):
    with pytest.raises(PluginError, match="forbidden"):
        validate_plugin_dir(make_plugin(tmp_path, "com.example.a", theme={"accent": "url(x)"}))
    with pytest.raises(PluginError, match="kind"):
        validate_plugin_dir(make_plugin(tmp_path, "com.example.b", look={"kind": "html"}))
    with pytest.raises(PluginError, match="unknown key"):
        validate_plugin_dir(make_plugin(tmp_path, "com.example.c", look={"script": "x"}))


def test_unreadable_look_yaml_falls_back_to_default(tmp_path: Path):
    d = make_plugin(tmp_path, "com.example.a")
    (d / "look").mkdir()
    (d / "look" / "look.yaml").write_bytes(b"\x00\x01")
    assert validate_plugin_dir(d).look == "orrery" and load_look(d) == "orrery"


# --- ui.renderer feature gate ---------------------------------------------------------------------------------

def _config_with(tmp_path: Path, ui: object) -> Path:
    data = yaml.safe_load(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    data["ui"] = ui
    p = tmp_path / "amadeus.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def test_renderer_default_is_app(tmp_path: Path):
    # V85S5: independent of the live config (which may run renderer app): a config without `ui:` used the old renderer
    p = tmp_path / "amadeus.yaml"
    p.write_text("timezone: UTC\n", encoding="utf-8")
    assert load_config(p, base_dir=REPO_ROOT).ui.renderer == "app"
    p.write_text("ui:\n  renderer: app\n", encoding="utf-8")
    assert load_config(p, base_dir=REPO_ROOT).ui.renderer == "app"


def test_renderer_app_validates(tmp_path: Path):
    cfg = load_config(_config_with(tmp_path, {"renderer": "app"}), base_dir=REPO_ROOT)
    assert cfg.ui.renderer == "app" and cfg.resolve(cfg.ui.bundle_dir) == UI_DIR


@pytest.mark.parametrize("ui", [{"renderer": "web"}, {"renderer": ""}, {"renderer": None}, {"renderer": "app", "x": 1},
                                "app"])  # fmt: skip
def test_renderer_bad_value_rejected(tmp_path: Path, ui):
    with pytest.raises((ValidationError, ValueError)):
        load_config(_config_with(tmp_path, ui), base_dir=REPO_ROOT)


# --- repo hygiene for the bundle and this slice ------------------------------------------------------------------

# Franchise names, stored reversed so this file does not contain them either.
_BANNED = [w[::-1] for w in ("usiruk", "esikam", "sniets", "ebako", "niuouoh", "iruyam", "ysp le", "hcetagnits")]
_CJK = re.compile("[" + chr(0x3000) + "-" + chr(0x30FF) + chr(0x3400) + "-" + chr(0x4DBF) + chr(0x4E00) + "-"
                  + chr(0x9FFF) + chr(0xF900) + "-" + chr(0xFAFF) + chr(0xFF00) + "-" + chr(0xFFEF) + chr(0xAC00)
                  + "-" + chr(0xD7AF) + "]")  # fmt: skip
SLICE_FILES = [REPO_ROOT / "core" / "plugins" / "theme.py", Path(__file__)]


OFL = "fonts/LICENSES-OFL.txt"


def _bundle_files() -> list[Path]:
    return [p for p in UI_DIR.rglob("*") if p.is_file() and ".bak-" not in p.name and p.name != ".DS_Store"]


def test_bundle_has_only_known_types_and_open_fonts():
    files = _bundle_files()
    assert {p.relative_to(UI_DIR).as_posix() for p in files} >= {"index.html", "app.js", "app.css", "orb.js"}
    # UI84FIX2: the vendored KaTeX (ui/katex: MIT, LICENSE.txt, its own woff2 math fonts); PDF.js (ui/pdfjs: Apache-2.0)
    own = [p for p in files if p.relative_to(UI_DIR).parts[0] not in ("katex", "pdfjs")]
    assert {p.name for p in files if p.relative_to(UI_DIR).parts[0] == "pdfjs"} == {"pdf.mjs", "pdf.worker.mjs", "LICENSE-pdfjs.txt"}
    katex = [p for p in files if p.relative_to(UI_DIR).parts[0] == "katex"]
    # AMA-130: the fonts of the board and of Chinese text, all OFL, and the one text file, their licences
    assert {p.suffix for p in own if p.relative_to(UI_DIR).as_posix() != OFL} <= {".html", ".js", ".css", ".woff2"}
    assert sorted(p.relative_to(UI_DIR).as_posix() for p in own if p.suffix == ".woff2") == [f"fonts/{n}.woff2" for n in (
        "kalam-regular", "lxgw-wenkai-subset", "newsreader-subset", "noto-sans-sc-subset", "noto-serif-sc-subset", "plex-sans-subset")]
    assert (UI_DIR / OFL).is_file()
    assert {p.suffix for p in katex} <= {".js", ".css", ".woff2", ".txt"}
    assert all(p.name.startswith("KaTeX_") for p in katex if p.suffix == ".woff2")


@pytest.mark.parametrize("path", [*_bundle_files(), *SLICE_FILES], ids=lambda p: p.name)
def test_no_cjk_no_franchise_names(path: Path):
    data = path.read_bytes()
    if path.suffix == ".woff2":
        low = data.lower()
        assert not any(w.encode() in low for w in _BANNED)
        return
    text = data.decode("utf-8")
    low = text.lower()
    assert not _CJK.search(text), path
    assert not [w for w in _BANNED if w in low], path


def test_bundle_loads_nothing_remote_and_never_evals():
    for p in _bundle_files():
        # ui/vendor, ui/pdfjs: official library builds (links in comments and messages); the page policies let none of them out
        if p.suffix == ".woff2" or p.relative_to(UI_DIR).parts[0] in ("vendor", "pdfjs"):
            continue
        if p.relative_to(UI_DIR).as_posix() == OFL:   # a licence names its projects by address; no page loads this file
            continue
        text = p.read_text(encoding="utf-8")
        urls = re.findall(r"https?://[^\s\"'`)]+", text)
        if p.name == "plugins.js":   # the placeholder of the address field: words, never fetched
            urls.remove("https://example.com/plugin.zip")
        # loopback only (the AnkiConnect default address): the whole host must match, so 127.0.0.1.evil.example stays remote
        remote = [u for u in urls if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/[^\s]*)?", u)]
        assert all(u.startswith("http://www.w3.org/") for u in remote), (p.name, remote)
        assert "eval(" not in text and "new Function" not in text and "document.write" not in text
    app = (UI_DIR / "app.js").read_text(encoding="utf-8")
    # network data reaches the page as text only: the few innerHTML uses set built-in icons
    assert re.findall(r"\.innerHTML\s*=\s*([^;]+);", app) and all(
        re.search(r"WMIC_ON|OI\.", rhs) for rhs in re.findall(r"\.innerHTML\s*=\s*([^;]+);", app))
