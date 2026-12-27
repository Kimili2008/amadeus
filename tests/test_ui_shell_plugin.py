"""UI shell plugins (core/plugins/shell.py, ui/shell.js): a private package may bring an interface; the user chooses it."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from core.hub import Hub
from core.plugins.api import PluginApi
from core.plugins.loader import PluginError, PluginManager, default_persona, validate_plugin_dir
from core.plugins.packages import PackageError, PluginInstaller
from core.plugins.shell import UiShell
from core.plugins.state import PluginStore

ROOT = Path(__file__).resolve().parents[1]
APP, SHELL, HTML, CSS = ((ROOT / "ui" / n).read_text(encoding="utf-8") for n in ("app.js", "shell.js", "index.html", "app.css"))
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 0000"
MP3 = b"ID3\x04" + b"\0" * 20
PLUGIN = """format: 2
id: {id}
name: {name}
version: 1.0.0
min_core: 0.9.0
distribution: {dist}
languages: {{reply: en}}
persona: {{system: persona/system.md}}
voice: {{provider: fish, voice_id: abc123, fallback: core}}
look: {{kind: orrery}}
requests: [calls]
"""
PART = """shell:
  script: shell/shell.js
  style: shell/shell.css
  html: shell/shell.html
  boot: shell/logo.webp
  live2d: {model: shell/model/a.model3.json, fallback: shell/logo.webp}
  phone: {wallpapers: shell/walls, ringtones: sounds}
  theme: theme/shell.yaml
"""


def make(base: Path, pid: str = "test.shell", *, shell: str | None = PART, dist: str = "private", name: str = "Shelly") -> Path:
    root = base / pid
    files: dict[str, bytes] = {"persona/system.md": b"You are a tutor.", "plugin.yaml": (PLUGIN.format(id=pid, name=name, dist=dist) + (shell or "")).encode()}
    if shell:
        files |= {"shell/shell.js": b"AnagnoShell.register(() => ({}));", "shell/shell.css": b"#shellRoot{}", "shell/shell.html": b"<p>hi</p>",
                  "shell/logo.webp": WEBP, "shell/model/a.model3.json": b"{}", "shell/walls/2-night-of-the-city.webp": WEBP, "shell/walls/1-day.webp": WEBP,
                  "sounds/bell.mp3": MP3, "theme/shell.yaml": b"accent: '#ff8a1e'\nbg: '#080706'\n"}  # fmt: skip
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root


class Rig:
    def __init__(self, tmp: Path) -> None:
        self.plugins, self.state = tmp / "plugins", tmp / "state"
        self.plugins.mkdir(exist_ok=True)
        self.start()

    def start(self) -> None:
        self.hub = Hub(port=0, heartbeat_s=60)
        store = PluginStore(self.state / "plugin.json")
        self.manager = PluginManager(self.plugins, default_persona(None), store=store)
        self.shell = UiShell(self.manager, self.state)
        self.api = PluginApi(self.manager, PluginInstaller(self.plugins), shell=self.shell)
        self.api.register(self.hub)
        self.hub.start()

    def call(self, path: str, body: Any = None) -> tuple[int, dict[str, str], bytes]:
        req = urllib.request.Request(f"http://127.0.0.1:{self.hub.port}/{path}", data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def json(self, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
        code, _, raw = self.call(path, body)
        return code, json.loads(raw)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    make(tmp_path / "plugins")
    r = Rig(tmp_path)
    yield r
    r.hub.stop()


# ---- the package ----

def test_a_shell_is_checked(tmp_path: Path) -> None:
    p = validate_plugin_dir(make(tmp_path / "a"))
    assert p.shell["script"] == "shell/shell.js" and p.shell["theme"]["accent"] == "#ff8a1e"
    with pytest.raises(PluginError, match="only a private package"):
        validate_plugin_dir(make(tmp_path / "b", dist="shareable"))
    root = make(tmp_path / "c")
    (root / "shell" / "shell.css").unlink()
    with pytest.raises(PluginError, match=r"shell\.css is missing"):
        validate_plugin_dir(root)
    for bad in ("../x.js", "/etc/x.js", "persona/system.md"):
        with pytest.raises(PluginError):
            validate_plugin_dir(make(tmp_path / f"d{abs(hash(bad))}", shell=PART.replace("shell/shell.js", bad)))


def test_page_code_only_in_the_shell_folder_of_a_package_that_declares_it(tmp_path: Path) -> None:
    root = make(tmp_path / "a", shell=None)
    (root / "shell").mkdir()
    (root / "shell" / "x.js").write_text("1")
    with pytest.raises(PluginError):
        validate_plugin_dir(root)
    root = make(tmp_path / "b")
    (root / "persona" / "x.js").write_text("1")
    with pytest.raises((PluginError, PackageError)):
        validate_plugin_dir(root)


# ---- choosing it ----

def test_nothing_until_chosen(rig: Rig) -> None:
    code, d = rig.json("plugins/shell")
    assert code == 200 and d["active"] is None and d["parts"] == {} and d["shells"] == [{"id": "test.shell", "name": "Shelly"}]
    assert not rig.hub.shell_on()
    assert rig.call("api/plugins/test.shell/assets/shell/shell.js")[0] in (403, 404)


def test_choose_serve_and_go_back(rig: Rig) -> None:
    code, d = rig.json("plugins/shell", {"id": "test.shell"})
    a = d["active"]
    assert code == 200 and rig.manager.active.id == "test.shell" and rig.hub.shell_on()
    assert a["theme"] == {"--accent": "#ff8a1e", "--bg": "#080706"}
    assert [w["name"] for w in a["phone"]["wallpapers"]] == ["Day", "Night of the City"] and a["phone"]["ringtones"][0]["key"] == "bell"
    code, head, body = rig.call(a["script"].lstrip("/"))
    assert code == 200 and b"register" in body and "javascript" in head["Content-Type"]
    assert rig.call(a["html"].lstrip("/"))[0] == 200
    code, d = rig.json("plugins/shell", {"id": None})
    assert code == 200 and d["active"] is None and rig.manager.active.id == "default" and not rig.hub.shell_on()
    assert rig.call(a["script"].lstrip("/"))[0] in (403, 404)


@pytest.mark.parametrize("rel", ["../plugin.yaml", "shell/../../../x", "%2e%2e/plugin.yaml", "shell/%2e%2e/%2e%2e/state/plugin.json", "/etc/passwd", "shell", "persona/system.md\0"])
def test_no_way_out_of_the_package(rig: Rig, rel: str) -> None:
    rig.json("plugins/shell", {"id": "test.shell"})
    (rig.plugins / "secret.webp").write_bytes(WEBP)
    assert rig.call("api/plugins/test.shell/assets/" + rel.replace("\0", "%00"))[0] in (400, 403, 404)
    assert rig.call("api/plugins/other/assets/shell/shell.js")[0] in (403, 404)


def test_a_symlink_is_not_served(rig: Rig, tmp_path: Path) -> None:
    rig.json("plugins/shell", {"id": "test.shell"})
    (tmp_path / "out.webp").write_bytes(WEBP)
    (rig.plugins / "test.shell" / "shell" / "link.webp").symlink_to(tmp_path / "out.webp")
    assert rig.call("api/plugins/test.shell/assets/shell/link.webp")[0] in (403, 404)


def test_the_choice_and_the_switches_survive_a_restart(rig: Rig) -> None:
    rig.json("plugins/shell", {"id": "test.shell"})
    code, d = rig.json("plugins/shell/parts", {"theme": False, "phone": False})
    assert code == 200 and d["parts"]["theme"] is False and d["parts"]["avatar"] is True
    rig.hub.stop()
    rig.start()
    d = rig.json("plugins/shell")[1]
    assert d["active"]["id"] == "test.shell" and d["parts"]["phone"] is False
    assert json.loads((rig.state / "ui_shell.json").read_text())["shell"] == "test.shell"
    assert rig.json("plugins/shell/parts", {"other": True})[0] == 400 and rig.json("plugins/shell/parts", {"boot": "yes"})[0] == 400


def test_going_back_brings_back_the_plugin_of_before(rig: Rig) -> None:
    make(rig.plugins, "test.other", shell=None, name="Other")
    assert rig.manager.request_switch("test.other")["applied"]
    rig.json("plugins/shell", {"id": "test.shell"})
    rig.json("plugins/shell", {"id": None})
    assert rig.manager.active.id == "test.other"


def test_a_switch_that_waits_is_kept_in_order(rig: Rig) -> None:
    rig.json("plugins/shell", {"id": "test.shell"})
    rig.manager.is_idle = lambda: False
    d = rig.json("plugins/shell", {"id": None})[1]
    assert d["active"] is None and d["switching"] is True      # the interface goes at once, the persona when nothing runs
    rig.json("plugins/shell", {"id": "test.shell"})
    rig.manager.is_idle = lambda: True
    assert rig.json("plugins/shell")[1]["active"]["id"] == "test.shell"
    rig.json("plugins/shell", {"id": None})
    assert rig.manager.active.id == "default"


def test_disabling_or_removing_the_plugin_ends_the_interface(rig: Rig) -> None:
    rig.json("plugins/shell", {"id": "test.shell"})
    assert rig.json("plugins/disable", {"id": "test.shell"})[0] == 200
    assert rig.json("plugins/shell")[1]["active"] is None and not rig.hub.shell_on()
    rig.json("plugins/enable", {"id": "test.shell"})
    assert rig.json("plugins/shell")[1]["active"] is None       # enabling the persona alone does not bring it back


def test_persona_voice_and_calls_have_their_own_switch(rig: Rig) -> None:
    rig.json("plugins/shell", {"id": "test.shell"})
    code, d = rig.json("plugins/shell/parts", {"calls": True, "voice": True})
    assert code == 200, d
    assert d["parts"]["calls"] and d["parts"]["voice"] and rig.manager.allowed("calls") and rig.manager.allowed("fish_tts")
    rig.json("plugins/shell/parts", {"calls": False, "voice": False, "persona": False})
    assert not rig.manager.allowed("calls") and not rig.manager.allowed("fish_tts")
    assert rig.manager.speaker().id == "default" and rig.manager.active.id == "test.shell"


# ---- what the user gives it ----

def test_own_pictures_sounds_and_values(rig: Rig) -> None:
    assert rig.json("plugins/shell/data", {"key": "wallpaper", "value": "x"})[0] == 409
    rig.json("plugins/shell", {"id": "test.shell"})
    code, d = rig.json("plugins/shell/data", {"key": "wallpaper", "file": base64.b64encode(WEBP).decode()})
    assert code == 200 and rig.call(d["url"].lstrip("/"))[2] == WEBP
    assert rig.json("plugins/shell/data", {"key": "ringtone", "value": "bell"})[0] == 200
    a = rig.json("plugins/shell")[1]["active"]
    assert a["values"] == {"ringtone": "bell"} and "wallpaper" in a["files"]
    for bad in ({"key": "../x", "value": 1}, {"key": "a", "file": base64.b64encode(b"<script>").decode()}, {"key": "a", "file": "%%"}, {"key": "a"}):
        assert rig.json("plugins/shell/data", bad)[0] in (400, 422)


def test_the_policy_is_wider_only_with_a_shell(rig: Rig, tmp_path: Path) -> None:
    page = tmp_path / "index.html"
    before = rig.hub.ui_policy(page)
    assert 'unsafe-eval' not in before
    rig.json("plugins/shell", {"id": "test.shell"})
    p = rig.hub.ui_policy(page)
    assert "'wasm-unsafe-eval'" in p and "'unsafe-eval'" not in p
    rig.json("plugins/shell", {"id": None})
    assert rig.hub.ui_policy(page) == before


# ---- the page ----

def test_the_page_loads_the_host_before_the_app_and_has_the_settings_row() -> None:
    assert HTML.index('src="shell.js"') < HTML.index('src="app.js"')
    row = re.search(r'<button class="lk" id="rowShell"[^>]*>', HTML)
    assert row and "hidden" in row.group(0) and 'id="interface"' in HTML       # shown only when a plugin brings an interface
    for label in ("Boot splash screen", "Live2D avatar", "Phone call overlay", "Dark theme", "Persona", "Voice", "Proactive calls", "Anagno (default Paper-Ink)"):
        assert label in SHELL
    assert "on(es, 'ui_shell'" in APP and "SHELL.sync()" in APP


def test_the_styles_of_the_host_need_its_class() -> None:
    block = CSS[CSS.index("/* ---- an interface that a plugin brings"):]
    for rule in re.findall(r"^([^@/\s][^{]*)\{", re.sub(r"/\*.*?\*/", "", block, flags=re.S), re.M):
        assert re.match(r"html\.(shelled|shell-wait|orb)|#shellRoot|\.ui-opt", rule), rule


def test_mount_and_unmount_leave_no_trace() -> None:
    fake = r"""
const cls = () => { const s = new Set(); return {s, add(...a) { a.forEach(x => s.add(x)); }, remove(...a) { a.forEach(x => s.delete(x)); }, toggle(k, on) { on = on === undefined ? !s.has(k) : on; on ? s.add(k) : s.delete(k); return on; }, contains: k => s.has(k)}; };
class N { constructor(t) { this.tag = t; this.kids = []; this.classList = cls(); this.style = {setProperty() {}}; this.dataset = {}; this.hidden = false; }
  append(...a) { for (const n of a) { if (n.parent) n.remove(); n.parent = this; this.kids.push(n); if (n.onload) setTimeout(() => { if (n.tag === 'script') reg(); n.onload(); }); } }
  prepend(n) { n.parent = this; this.kids.unshift(n); } before(n) { n.parent = this.parent; const k = this.parent.kids; k.splice(k.indexOf(this), 0, n); }
  remove() { const k = this.parent.kids; k.splice(k.indexOf(this), 1); this.parent = null; } replaceWith(n) { if (n.parent) n.remove(); const k = this.parent.kids; k[k.indexOf(this)] = n; n.parent = this.parent; this.parent = null; }
  contains() { return false; } setAttribute() {} addEventListener() {} replaceChildren(...a) { this.kids = a; } querySelector() { return null; } }
const html = new N('html'), head = new N('head'), body = new N('body'), home = new N('home'), chat = new N('chat'), line = new N('line'), stage = new N('stage'), pg = new N('page'); pg.hidden = true; home.append(chat, line); body.append(home);
globalThis.window = globalThis; let reloads = 0; globalThis.location = {reload() { reloads++; }}; const ls = {}; globalThis.localStorage = {getItem: k => ls[k] ?? null, setItem(k, v) { ls[k] = v; }};
globalThis.document = {documentElement: html, head, body, createElement: t => new N(t), createComment: t => new N('#' + t), activeElement: null};
"""
    drive = r"""
let unmounted = 0, themes = [], hints = [], H; const reg = () => AnagnoShell.register(h => { H = h; h.adopt('chat', h.root); h.place({left: 1, top: 2, right: 3, bottom: 4}); h.hint('x'); return {unmount() { unmounted++; }}; });
let d = {ok: true, shells: [{id: 'a', name: 'A'}], chosen: 'a', active: {id: 'a', name: 'A', version: '1', script: 's', style: 'c', html: null, theme: {'--bg': '#000'}}, parts: {theme: true}};
const S = AnagnoShell.create({getJSON: async () => d, postJSON: async () => ({status: 200, body: {}}), stage, page: pg, nodes: {chat, line}, look: t => themes.push(t), row() {}, host: {page: 'home', hint: t => hints.push(t), open() {}}});
(async () => { await S.sync(); const on = {on: S.on, cls: [...html.classList.s].sort(), chat: chat.parent.id, inset: stage.style.inset, head: head.kids.length};
  d = {...d, parts: {theme: false}}; await S.sync(); const dark = themes.at(-1);
  d = {ok: true, shells: d.shells, chosen: null, active: null, parts: {}}; await S.sync();
  const back = {on: S.on, cls: [...html.classList.s], order: home.kids.map(n => n.tag), inset: stage.style.inset, head: head.kids.length, body: body.kids.map(n => n.tag), hint: hints.at(-1), theme: themes.at(-1), unmounted, wait: ls['anagno.shell']};
  d = {...d, chosen: 'a', active: {id: 'a', name: 'A', version: '1', theme: {}}}; await S.sync(); console.log(JSON.stringify({on, dark, back, reloads})); })();
"""
    r = subprocess.run(["node", "-e", fake + SHELL + drive], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-1500:]
    out = json.loads(r.stdout)
    assert out["on"] == {"on": True, "cls": ["shell-home", "shell-theme", "shelled"], "chat": "shellRoot", "inset": "2px 3px 4px 1px", "head": 2}
    assert out["dark"] is None
    assert out["back"] == {"on": False, "cls": [], "order": ["chat", "line"], "inset": "", "head": 0, "body": ["home"], "hint": "", "theme": None, "unmounted": 1, "wait": "0"}
    assert out["reloads"] == 1      # starting one later loads the page again, for its policy


def test_the_window_as_a_widget() -> None:
    drive = r"""
const cls = () => { const s = new Set(); return {s, add: (...a) => a.forEach(x => s.add(x)), remove: (...a) => a.forEach(x => s.delete(x)), toggle(k, on) { on = on === undefined ? !s.has(k) : on; on ? s.add(k) : s.delete(k); }}; };
const node = () => ({classList: cls(), style: {}, hidden: true, append() {}, prepend() {}, remove() {}, before() {}, replaceWith() {}});
const html = node(), on = {}; let H, posts = [], got = [], can = true;
Object.assign(globalThis, {window: globalThis, innerWidth: 1400, innerHeight: 800, addEventListener: (k, f) => { on[k] = f; }, removeEventListener: k => { delete on[k]; },
  document: {documentElement: html, head: {append: n => setTimeout(() => { if (n.src) AnagnoShell.register(h => { H = h; h.on('compact', s => got.push([s.on, s.small, s.failed])); return {}; }); n.onload(); })}, body: node(), createElement: node, createComment: node}});
const size = (w, h) => { innerWidth = w; innerHeight = h; if (on.resize) on.resize(); };
"""
    run = r"""
const d = {ok: true, shells: [], active: {id: 'a', name: 'A', version: '1', script: 's', style: 'c'}, parts: {}};
const S = AnagnoShell.create({getJSON: async () => d, postJSON: async () => ({}), stage: node(), page: node(), nodes: {}, look() {}, row() {}, host: {page: 'home', hint() {}}, bridge: m => posts.push(m), canCompact: () => can});
(async () => { await S.sync(); const out = {}, box = {w: 210, h: 415, x: 300, y: 400};
  can = false; out.browser = [H.compact(true, box), posts.length]; can = true;
  out.bad = H.compact(true, {w: 5, h: 5}); out.start = H.compact(true, box); out.cls = html.classList.s.has('compact-widget'); size(210, 415); out.small = S.compact;
  const held = {}, el = {classList: cls(), setPointerCapture() {}, addEventListener: (k, f) => { held[k] = f; }, removeEventListener: k => { delete held[k]; }};
  H.drag({button: 0, currentTarget: el, pointerId: 1, screenX: 10, screenY: 10}); held.pointermove({screenX: 12, screenY: 10}); held.pointermove({screenX: 60, screenY: 30}); held.pointerup({type: 'pointerup', screenX: 61, screenY: 30});
  H.compact(false); out.waits = S.compact; size(1400, 800); out.after = [S.compact, html.classList.s.has('compact-widget'), !!on.resize]; out.posts = posts; out.got = got;
  console.log(JSON.stringify(out)); process.exit(0); })();
"""
    r = subprocess.run(["node", "-e", drive + SHELL + run], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-1500:]
    out = json.loads(r.stdout)
    assert out["browser"] == [False, 0] and out["bad"] is False     # nothing is asked of an app that cannot
    assert out["start"] and out["cls"] and out["small"] and out["waits"]
    assert out["after"] == [False, False, False] and out["got"] == [[True, False, False], [True, True, False], [False, False, False]]
    assert out["posts"][0] == {"type": "compact", "on": True, "w": 210, "h": 415, "x": 300, "y": 400, "hit": []}
    moves = [(m["phase"], m["dx"], m["dy"]) for m in out["posts"] if m["type"] == "orbMove"]
    assert moves == [("start", 0, 0), ("move", 50, 20), ("end", 51, 20)] and out["posts"][-1] == {"type": "compact", "on": False}
