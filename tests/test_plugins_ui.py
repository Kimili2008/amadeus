"""PLUGINS page (ui/plugins.js): what it claims about a hash and a switch, its words, and the neutral page without a plugin.
The clicks themselves are in briefs/plugins-ui-verify/flow.mjs."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.test_competitive import has_cjk
from tests.test_ui84fix3 import _between, node_only

UI = Path(__file__).resolve().parents[1] / "ui"
PAGE, APP, JS, CSS = ((UI / n).read_text(encoding="utf-8") for n in ("index.html", "app.js", "plugins.js", "app.css"))


def node(code: str) -> Any:
    r = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    return json.loads(r.stdout)


def mod(code: str) -> Any:
    return node(f"const P = require({json.dumps(str(UI / 'plugins.js'))}); console.log(JSON.stringify((() => {{ {code} }})()));")


@node_only
def test_verified_is_said_only_when_the_core_says_true() -> None:
    said = mod("""return [{verified: true, sha256: 'a'}, {verified: false, sha256: 'b'}, {sha256: 'c'}, {verified: 'yes', sha256: 'd'}, {verified: true, unchanged: false, files_sha256: 'e'},
      {verified: false, unchanged: null, sha256: null, files_sha256: 'f'}].map(v => [P.shaState(v).text, P.shaState(v).hash, /^Verified/.test(P.checkLine(v))])""")
    none = "No expected hash provided"
    assert said == [["Verified", "a", True], [none, "b", False], [none, "c", False], [none, "d", False], ["Changed since it was installed", "e", False], [none, "f", False]]


@node_only
def test_a_switch_is_on_only_when_everything_behind_it_is() -> None:
    cap = "const c = (g, m) => ({granted: g, module: m}), s = (caps, ks) => { const x = P.stateOf({capabilities: caps}, ks); return [x.on, x.mine, x.some]; }, K = ['calls', 'idle_opener'];"
    assert mod(cap + "return [s({calls: c(true, true), idle_opener: c(true, true)}, K), s({calls: c(true, true), idle_opener: c(true, false)}, K), s({calls: c(false, true)}, K), s({}, K)]") == [
        [True, ["calls", "idle_opener"], ["calls", "idle_opener"]], [False, ["calls", "idle_opener"], ["calls"]], [False, ["calls"], []], [False, [], []]]  # fmt: skip


@node_only
def test_only_what_the_pack_has_is_listed() -> None:
    assert mod("""const base = {theme: {'--accent': '#111'}}, plain = {theme: {'--accent': '#111'}, theme_dark: {}, look: {type: 'orrery'}, assets: ['sound.ring'], capabilities: {}, voice: null};
      return [plain, {...plain, theme: {'--accent': '#222'}, voice: 'fish', capabilities: {idle_opener: {}, fish_tts: {}}}, {...plain, assets: ['look.a']}].map(p => P.parts(p, base))""") == [
        ["Persona"], ["Persona", "Voice", "Look", "Calls & proactive"], ["Persona", "Look"]]  # fmt: skip


@node_only
def test_errors_and_pasted_paths() -> None:
    assert mod("""return [{status: 422, body: {code: 'hash_mismatch', error: 'x'}}, {status: 404, body: {error: 'not found'}}, {status: 500, body: {}}].map(P.why)""") == [
        "The file does not match the expected SHA-256. Nothing was installed.", "This core does not know this action yet. Restart it.", "It did not work. Try again."]  # fmt: skip
    assert mod("""return ["'/a b/c.zip'", ' /a/c.zip ', 'file:///a%20b/c.zip', "/it's.zip"].map(P.cleanPath)""") == ["/a b/c.zip", "/a/c.zip", "/a b/c.zip", "/it's.zip"]


def test_the_page_is_neutral_without_a_plugin() -> None:
    assert "Workshop" not in PAGE + APP + CSS + JS and "setComp" not in PAGE + APP
    assert not re.search(r"'Amadeus'|Ask Amadeus", PAGE + APP + JS) and 'placeholder="Ask a question"' in PAGE and "HINT = 'Ask a question'" in APP
    assert not re.search(r"kurisu|makise|steins|okabe", PAGE + APP + JS + CSS, re.I)
    assert '<span id="pluginName">None</span>' in PAGE and "LOOK.builtin ? 'None'" in APP
    assert PAGE.index("plugins.js") < PAGE.index('"app.js"') and PAGE.count('id="setOut"') == 1 and "'/settings/voice'" in APP


@node_only
def test_a_plugins_colors_go_when_it_goes() -> None:
    code = ("const vars = {}, st = {setProperty(k, v) { vars[k] = v; }, removeProperty(k) { delete vars[k]; }}, document = {documentElement: {style: st}}, PREF = {look: 'paper'}, mqDark = {matches: true};"
            "const LOOK = {builtin: false, vars: {'--accent': '#111', '--bg': 'url(x)'}, dark: {'--accent': '#eee'}, set: new Set()}, refreshInk = () => {}, out = [];\n"
            + _between(APP, "  const VAR_KEY = ", "  let marker") + _between(APP, "  function paint()", "  function loadPlugins()")
            + "const see = () => out.push({...vars}); st.setProperty('--base', '9px'); paint(); see(); PREF.look = 'companion'; paint(); see(); LOOK.builtin = true; paint(); see(); console.log(JSON.stringify(out));")  # fmt: skip
    assert node(code) == [{"--base": "9px", "--accent": "#111"}, {"--base": "9px", "--accent": "#eee"}, {"--base": "9px"}]


@node_only
def test_a_refused_call_gets_a_new_cookie_and_one_reload_at_most() -> None:
    code = ("let good = false, fixes = true, loads = 0; const kept = {}, asked = [], location = {reload() { loads++; }}, sessionStorage = {getItem: k => kept[k] || null, setItem: (k, v) => { kept[k] = v; }, removeItem: k => { delete kept[k]; }};"
            "const reply = (status, b) => ({status, json: async () => b, clone() { return this; }});"
            "const fetch = async p => { asked.push(p); if (p === '/ui/') { good = fixes; return reply(200, {}); } return p === '/no' ? reply(403, {code: 'forbidden'}) : good ? reply(200, {ok: 1}) : reply(403, {code: 'auth_required'}); };\n"
            + _between(APP, "  let renewing = null;", "  // ---- canvas + colours")
            + "(async () => { const out = [await getJSON('/a'), asked.splice(0), loads]; out.push(await getJSON('/no'), asked.splice(0)); good = fixes = false;"
              " await getJSON('/b'); await postJSON('/b', {}); out.push(loads); reloaded(false); await getJSON('/b'); out.push(loads); console.log(JSON.stringify(out)); })();")  # fmt: skip
    assert node(code) == [{"ok": 1}, ["/a", "/ui/", "/a"], 0, {"code": "forbidden"}, ["/no"], 1, 2]


@node_only
def test_the_script_parses() -> None:
    subprocess.run(["node", "--check", str(UI / "plugins.js")], check=True, capture_output=True, timeout=30)


@pytest.mark.parametrize("path", [UI / "plugins.js", UI / "app.js", UI / "app.css", UI / "index.html", UI.parent / "core/plugins/api.py", UI.parent / "core/plugins/state.py", Path(__file__)], ids=lambda p: p.name)
def test_no_cjk(path: Path) -> None:
    assert not has_cjk(path.read_text(encoding="utf-8"))
