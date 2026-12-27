"""Plugin format 2: manifest, packages, install and rollback, grants, the hub routes, the voice of a turn."""

from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path

import pytest
import yaml

from core import lines
from core.config import AmadeusConfig
from core.plugins import packages
from core.plugins.api import PluginApi
from core.plugins.loader import PluginError, PluginManager, default_persona, validate_plugin_dir
from core.plugins.pack import pack
from core.plugins.packages import PackageError, PluginInstaller, checked_target, fetch, parse_catalog, public_address
from core.plugins.state import PluginStore
from core.voice.router import VoiceRouter

PID = "com.example.companion"
MP3, PNG = b"ID3" + b"\0" * 40, b"\x89PNG\r\n\x1a\n" + b"\0" * 40


def files(version: str = "1.0.0", **changes) -> dict[str, bytes]:
    m = {"format": 2, "id": PID, "name": "Companion", "version": version, "min_core": "0.9.0", "distribution": "shareable",
         "languages": {"reply": "en"}, "persona": {"system": "persona/system.md"},
         "voice": {"provider": "fish", "voice_id": "voice-1"}, "sounds": {"ringtone": "sounds/ring.mp3"},
         "look": {"images": {"portrait": "look/a.png"}}, "identity": {"assistant_name": "Companion"},
         "requests": ["calls", "idle_opener"], **changes}  # fmt: skip
    return {"plugin.yaml": yaml.safe_dump({k: v for k, v in m.items() if v is not None}).encode(),
            "persona/system.md": b"You are a test companion.", "sounds/ring.mp3": MP3, "look/a.png": PNG}  # fmt: skip


def zipped(content: dict[str, bytes], top: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in content.items():
            z.writestr(top + name, data)
    return buf.getvalue()


def folder(root: Path, content: dict[str, bytes]) -> Path:
    for name, data in content.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)
    return root


# --- manifest ----------------------------------------------------------------------------------------------


def test_a_full_manifest_loads(tmp_path):
    p = validate_plugin_dir(folder(tmp_path / "p", files()))
    assert p.format == 2 and p.capabilities() == ("calls", "idle_opener", "fish_tts")
    assert dict(p.assets) == {"sound.ringtone": "sounds/ring.mp3", "look.portrait": "look/a.png"}
    assert p.voice.voice_id == "voice-1" and p.applies_to == ("chat", "calls")


@pytest.mark.parametrize("changes", [
    {"tools": ["x"]}, {"routes": {}}, {"command": "say hi"}, {"tier": "auto"}, {"api_key": "k"},   # unknown keys
    {"requests": ["screen_control"]}, {"requests": ["fish_tts"]}, {"distribution": None}, {"distribution": "public"},
    {"voice": {"provider": "fish", "voice_id": "v", "fallback": "fish"}}, {"voice": {"provider": "fish", "voice_id": "v", "key": "k"}},
    {"name": "see https://example.com"}, {"identity": {"input_hint": "www.example.com"}},
    {"sounds": {"ringtone": "../ring.mp3"}}, {"sounds": {"ringtone": "/etc/ring.mp3"}}, {"sounds": {"ringtone": "persona/system.md"}},
    {"sounds": {"ringtone": "sounds/none.mp3"}}, {"look": {"images": {"portrait": "sounds/ring.mp3"}}}, {"min_core": "9.0.0"},
])  # fmt: skip
def test_a_bad_manifest_is_refused(tmp_path, changes):
    with pytest.raises(PluginError):
        validate_plugin_dir(folder(tmp_path / "p", files(**changes)))


@pytest.mark.parametrize("extra", [{"run.sh": b"#!/bin/sh\n"}, {"persona/x.py": b"1"}, {"sounds/ring.mp3": b"#!/bin/sh\necho"},
                                   {"look/a.png": b"\xcf\xfa\xed\xfe" + b"\0" * 40}, {"sounds/ring.mp3": b"not audio at all"}])
def test_programs_and_disguised_files_are_refused(tmp_path, extra):
    with pytest.raises(PluginError):
        validate_plugin_dir(folder(tmp_path / "p", files() | extra))


def test_a_fixed_line_keeps_its_placeholders(tmp_path):
    from core.plugins.loader import LINE_KEYS

    own = {k: ["[neutral] Fine."] for k in LINE_KEYS}
    persona = {"system": "persona/system.md", "lines": "persona/lines.yaml"}
    good = files(persona=persona) | {"persona/lines.yaml": yaml.safe_dump(own | {"lock_confirm": ["[joy] Until {hhmm}!"]}).encode()}
    p = validate_plugin_dir(folder(tmp_path / "good", good))
    lines.set_source(lambda key: (p.lines.get(key) or (None,))[0])
    assert lines.get("lock_confirm", hhmm="14:00") == "[joy] Until 14:00!"
    assert lines.get("lock_failed", code="x") == lines.NEUTRAL["lock_failed"].replace("{code}", "x")
    bad = files(persona=persona) | {"persona/lines.yaml": yaml.safe_dump(own | {"lock_confirm": ["[joy] Locked!"]}).encode()}
    with pytest.raises(PluginError, match="placeholders"):
        validate_plugin_dir(folder(tmp_path / "bad", bad))


# --- download ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ip,ok", [("8.8.8.8", True), ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.1.1", False),
                                   ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False), ("::1", False),
                                   ("fe80::1", False), ("fd00::1", False), ("::ffff:127.0.0.1", False),
                                   ("64:ff9b::7f00:1", False), ("2606:4700::1111", True)])  # fmt: skip
def test_public_addresses_only(ip, ok):
    assert public_address(ip) is ok


@pytest.mark.parametrize("url", ["http://example.com/a.zip", "file:///etc/passwd", "ftp://example.com/a", "https://u:p@example.com/a",
                                 "https://example.com:8443/a", "https:///a", "https://example.com/a b"])
def test_only_plain_https(url):
    with pytest.raises(PackageError) as exc:
        checked_target(url, lambda h: ["8.8.8.8"])
    assert exc.value.code == "bad_url"


def test_one_private_address_among_public_ones_is_enough_to_refuse():
    with pytest.raises(PackageError) as exc:
        checked_target("https://example.com/a", lambda h: ["8.8.8.8", "127.0.0.1"])
    assert exc.value.code == "unsafe_address"


class Conn:
    """One server for `fetch`: replies in order; notes the address each connection went to."""

    def __init__(self, *replies):
        self.replies, self.to = list(replies), []

    def __call__(self, host, address, timeout):
        self.to.append((host, address))
        return self

    def request(self, *a, **kw):
        pass

    def getresponse(self):
        status, headers, body = self.replies.pop(0)
        stream = io.BytesIO(body)

        class R:
            read = staticmethod(stream.read)
            getheader = staticmethod(lambda name, default=None: headers.get(name, default))

        R.status = status
        return R

    def close(self):
        pass


HOSTS = {"good.example": ["8.8.8.8"], "local.example": ["127.0.0.1"]}


def get(conn, url="https://good.example/a.zip", max_bytes=100):
    return fetch(url, max_bytes=max_bytes, timeout_s=5, resolve=HOSTS.__getitem__, connect=conn)


def test_download_goes_to_the_checked_address():
    conn = Conn((302, {"Location": "/b.zip"}, b""), (200, {"Content-Length": "3"}, b"abc"))
    assert get(conn) == b"abc" and conn.to == [("good.example", "8.8.8.8")] * 2


@pytest.mark.parametrize("location,code", [("https://local.example/x", "unsafe_address"), ("http://good.example/x", "bad_url"),
                                           ("file:///etc/passwd", "bad_url")])
def test_each_redirect_is_checked(location, code):
    conn = Conn((302, {"Location": location}, b""), (200, {}, b"never"))
    with pytest.raises(PackageError) as exc:
        get(conn)
    assert exc.value.code == code and len(conn.to) == 1


@pytest.mark.parametrize("replies,code", [
    ([(302, {"Location": "/again"}, b"")] * 9, "bad_url"), ([(404, {}, b"")], "http_error"),
    ([(200, {"Content-Length": "101"}, b"")], "too_large"), ([(200, {}, b"x" * 101)], "too_large"),
    ([(200, {"Content-Length": "50"}, b"x")], "offline"),
])  # fmt: skip
def test_download_limits(replies, code):
    with pytest.raises(PackageError) as exc:
        get(Conn(*replies))
    assert exc.value.code == code


def test_catalog_shows_only_what_can_be_verified():
    ok = {"id": PID, "name": "C", "version": "1.0.0", "url": "https://good.example/a.zip", "sha256": "a" * 64}
    got = parse_catalog(json.dumps({"format": 1, "plugins": [
        ok, {**ok, "id": "b.c.d", "distribution": "private"}, {**ok, "id": "c.d.e", "sha256": ""}, {**ok, "id": "d.e.f", "url": "http://x/"}]}).encode())
    assert [e["id"] for e in got] == [PID]
    with pytest.raises(PackageError):
        parse_catalog(b"<html>")


# --- install ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name,code", [("../evil.md", "unsafe_zip"), ("/evil.md", "unsafe_zip"), ("a\\..\\evil.md", "unsafe_zip"),
                                       ("persona/run.sh", "file_type"), ("PERSONA/system.md", "unsafe_zip")])
def test_bad_zip_entries(tmp_path, name, code):
    inst = PluginInstaller(tmp_path / "plugins")
    with pytest.raises(PackageError) as exc:
        inst.install(zipped(files() | {name: b"x"}))
    assert exc.value.code == code and list((tmp_path / "plugins").iterdir()) == [] and not (tmp_path / "evil.md").exists()


def test_a_link_in_a_zip_is_refused(tmp_path):
    buf = io.BytesIO(zipped(files()))
    with zipfile.ZipFile(buf, "a") as z:
        link = zipfile.ZipInfo("persona/link.md")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(link, "/etc/passwd")
    with pytest.raises(PackageError) as exc:
        PluginInstaller(tmp_path / "plugins").install(buf.getvalue())
    assert exc.value.code == "unsafe_zip"


def test_unpacked_size_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(packages, "MAX_TOTAL_BYTES", 1000)
    with pytest.raises(PackageError) as exc:
        PluginInstaller(tmp_path / "plugins").install(zipped(files() | {"look/big.png": PNG + b"\0" * 5000}))
    assert exc.value.code == "too_large"


def test_hash_and_rollback(tmp_path, monkeypatch):
    inst = PluginInstaller(tmp_path / "plugins")
    one, two = zipped(files()), zipped(files("2.0.0"), top="folder/")
    assert inst.install(one, sha256=hashlib.sha256(one).hexdigest()).version == "1.0.0"
    installed = lambda: validate_plugin_dir(tmp_path / "plugins" / PID).version  # noqa: E731
    with pytest.raises(PackageError) as exc:
        inst.install(two, sha256="0" * 64)
    assert exc.value.code == "hash_mismatch" and installed() == "1.0.0"
    with pytest.raises(PackageError):
        inst.install(zipped(files("2.0.0", tools=[])))
    assert installed() == "1.0.0"

    real = Path.rename                                      # the disk fails at the last step: the old version comes back

    def rename(self, target):
        if self.name == "new":
            raise OSError("disk")
        return real(self, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", rename)
        with pytest.raises(PackageError) as exc:
            inst.install(two)
    assert exc.value.code == "disk_error" and installed() == "1.0.0"
    assert inst.install(two).version == "2.0.0" and installed() == "2.0.0"
    assert [p.name for p in (tmp_path / "plugins").iterdir()] == [PID]


def test_pack_gives_a_package_that_installs(tmp_path):
    src = folder(tmp_path / "src", files())
    sha = pack(src, tmp_path / "a.zip")
    data = (tmp_path / "a.zip").read_bytes()
    assert hashlib.sha256(data).hexdigest() == sha and (tmp_path / "a.zip.sha256").read_text() == f"{sha}  a.zip\n"
    assert pack(src, tmp_path / "b.zip") == sha
    assert PluginInstaller(tmp_path / "plugins").install(data, sha256=sha).id == PID
    with pytest.raises(OSError):
        pack(src, tmp_path / "a.zip")


# --- choice, grants, routes ---------------------------------------------------------------------------------


class Routes:
    """The hub as PluginApi uses it."""

    def __init__(self):
        self.gets, self.posts = {}, {}

    def on_get(self, name, fn):
        self.gets[name] = fn

    def on(self, name, fn):
        self.posts[name] = fn

    def on_tree(self, name, fn):
        self.tree = fn

    def on_files(self, name, fn):
        self.file = fn


class Rig:
    def __init__(self, tmp_path, *, catalog_url=None, fetch=None):
        self.tmp, self.state = tmp_path, tmp_path / "state" / "plugin.json"
        self.manager = self.start()
        self.hub = Routes()
        kw = {"fetch": fetch} if fetch else {}
        PluginApi(self.manager, PluginInstaller(tmp_path / "plugins"), catalog_url=catalog_url, **kw).register(self.hub)

    def start(self) -> PluginManager:
        return PluginManager(self.tmp / "plugins", default_persona(None), store=PluginStore(self.state))

    def post(self, name, **body):
        return self.hub.posts[f"plugins/{name}"](body)

    def install(self, **kw):
        path = self.tmp / "p.zip"
        path.write_bytes(zipped(files(**kw)))
        return self.post("import", path=str(path))


def test_install_enable_grant_module_restart(tmp_path):
    r = Rig(tmp_path)
    code, out = r.install()
    assert code == 200 and out["enabled"] is False and r.manager.active.source == "default"
    assert r.post("enable", id=PID)[0] == 200 and r.manager.active.id == PID
    assert not r.manager.allowed("calls")                      # requested only
    assert r.post("grant", id=PID, capabilities=["calls"])[0] == 200 and not r.manager.allowed("calls")
    assert r.post("modules", calls=True, idle_opener=True)[0] == 200
    assert r.manager.allowed("calls") and not r.manager.allowed("idle_opener")   # never granted
    again = r.start()
    assert again.active.id == PID and again.allowed("calls") and not again.allowed("idle_opener")
    assert r.post("disable")[0] == 200 and r.manager.active.source == "default" and not r.manager.allowed("calls")
    assert r.start().active.source == "default"
    assert r.post("enable", id=PID)[0] == 200 and r.manager.allowed("calls")     # the grant was kept
    assert r.post("uninstall", id=PID)[0] == 200 and not (tmp_path / "plugins" / PID).exists()
    r.install()
    r.post("enable", id=PID)
    assert not r.manager.allowed("calls")                      # a new package under this id starts without grants


def test_verify_says_verified_only_after_an_expected_hash_and_without_a_change(tmp_path):
    r = Rig(tmp_path)
    r.install()
    sha = hashlib.sha256((tmp_path / "p.zip").read_bytes()).hexdigest()
    seen = lambda: [r.post("verify", id=PID)[1][k] for k in ("unchanged", "verified", "sha256")]  # noqa: E731
    assert seen() == [True, False, sha]                        # nobody gave a hash: never "verified"
    assert r.post("import", path=str(tmp_path / "p.zip"), sha256=sha)[1]["verified"] is True and seen() == [True, True, sha]
    r.manager = r.start()                                      # the record outlives a restart
    PluginApi(r.manager, PluginInstaller(tmp_path / "plugins")).register(r.hub)
    assert seen() == [True, True, sha]
    before = r.post("verify", id=PID)[1]["files_sha256"]
    with (tmp_path / "plugins" / PID / "plugin.yaml").open("a") as f:
        f.write("\n# x\n")
    assert seen() == [False, False, None] and r.post("verify", id=PID)[1]["files_sha256"] != before
    r.manager.store.forget(PID)                                # no record: nothing is claimed
    assert seen() == [None, False, None]
    (tmp_path / "plugins" / PID / "plugin.yaml").write_text("format: 9\n")
    assert r.post("verify", id=PID)[1]["code"] == "invalid_plugin" and r.post("verify", id="a.b.c")[0] == 404


def test_route_errors(tmp_path):
    r = Rig(tmp_path)
    r.install(requests=["calls"], voice=None)
    for (code, out), want in [
        (r.post("enable", id="a.b.c"), (404, "not_installed")), (r.post("enable", id="../x"), (404, "not_installed")),
        (r.post("grant", id=PID, capabilities=["idle_opener"]), (422, "not_requested")),
        (r.post("grant", id=PID, capabilities="calls"), (400, "bad_request")),
        (r.post("modules", screen_control=True), (400, "bad_request")), (r.post("install"), (400, "bad_request")),
        (r.post("install", catalog_id=PID), (409, "no_catalog")), (r.post("import", path="p.zip"), (400, "bad_request")),
        (r.post("install", url="http://good.example/a.zip"), (400, "bad_url")),
        (r.post("import", path=str(tmp_path / "none.zip")), (404, "not_found")),
    ]:
        assert (code, out["code"]) == want
    assert r.hub.gets["plugins/catalog"]() == {"ok": True, "status": "unconfigured", "plugins": []}


def test_install_from_the_catalog(tmp_path):
    data = zipped(files())
    entry = {"id": PID, "name": "C", "version": "1.0.0", "url": "https://good.example/a.zip", "sha256": hashlib.sha256(data).hexdigest()}
    served = {"https://good.example/c.json": json.dumps({"format": 1, "plugins": [entry]}).encode(), entry["url"]: data}
    r = Rig(tmp_path, catalog_url="https://good.example/c.json", fetch=lambda url, **kw: served[url])
    assert r.hub.gets["plugins/catalog"]()["plugins"][0]["installed"] is None
    assert r.post("install", catalog_id=PID)[1]["verified"] is True
    assert r.hub.gets["plugins/catalog"]()["plugins"][0]["installed"] == "1.0.0"
    served[entry["url"]] = zipped(files("6.6.6"))
    assert r.post("install", catalog_id=PID)[1]["code"] == "hash_mismatch"
    private = zipped(files(distribution="private"))
    served[entry["url"]] = private
    served["https://good.example/c.json"] = json.dumps({"format": 1, "plugins": [{**entry, "sha256": hashlib.sha256(private).hexdigest()}]}).encode()
    assert r.post("install", catalog_id=PID)[1]["code"] == "private_plugin"


def test_offline_catalog_is_an_answer(tmp_path):
    def offline(url, **kw):
        raise PackageError("offline", "no network", 502)

    r = Rig(tmp_path, catalog_url="https://good.example/c.json", fetch=offline)
    out = r.hub.gets["plugins/catalog"]()
    assert out["status"] == "unavailable" and out["code"] == "offline" and out["plugins"] == []


def test_assets_of_the_active_plugin_only(tmp_path):
    from core.hub import Hub
    from tests.test_hub_auth import ask

    r = Rig(tmp_path)
    r.install()
    hub = Hub(0).start()
    try:
        PluginApi(r.manager, PluginInstaller(tmp_path / "plugins")).register(hub)
        assert ask(hub, "GET", f"/plugin-assets/{PID}/sound.ringtone")[0] == 404          # installed, not active
        r.post("enable", id=PID)
        info = json.loads(ask(hub, "GET", "/plugins/active")[1])
        assert info["identity"] == {"assistant_name": "Companion"} and info["look"]["assets"].keys() == {"portrait"}
        code, body, headers = ask(hub, "GET", info["sounds"]["ringtone"])
        assert (code, body, headers["Content-Type"]) == (200, MP3, "audio/mpeg")
        assert ask(hub, "GET", f"/plugin-assets/{PID}/sound.none")[0] == 404
        for path in ("../plugin.yaml", "..%2fplugin.yaml", "%2e%2e/%2e%2e/state/plugin.json", "sounds/ring.mp3"):
            assert ask(hub, "GET", f"/plugin-assets/{PID}/{path}")[0] == 403, path
        ring = tmp_path / "plugins" / PID / "sounds" / "ring.mp3"
        ring.unlink()
        ring.symlink_to(tmp_path / "state" / "plugin.json")
        assert ask(hub, "GET", f"/plugin-assets/{PID}/sound.ringtone")[0] == 404
    finally:
        hub.stop()


# --- voice --------------------------------------------------------------------------------------------------


def test_the_voice_follows_plugin_and_setting(tmp_path):
    r = Rig(tmp_path)
    r.install()
    told = []
    voice = VoiceRouter(AmadeusConfig(), r.manager, env={"FISH_API_KEY": "k"}, path=tmp_path / "state" / "voice.json", log=told.append)
    names = lambda: [t.name for t in voice.chain()]  # noqa: E731
    assert names() == []                                         # text only by default
    assert voice.set({"provider": "system"})[0] == 200
    core = names()
    r.post("enable", id=PID)
    assert names() == core                                       # Fish not granted: the core voice speaks
    r.post("grant", id=PID, capabilities=["fish_tts"])
    r.post("modules", fish_tts=True)
    assert names() == ["fish", *core] and voice.chain()[0].reference_id == "voice-1"
    r.post("disable")
    assert names() == core                                       # from the next turn on, no restart
    r.install(voice={"provider": "nobody", "voice_id": "x"})
    r.post("enable", id=PID)
    assert names() == core and told                              # an unknown provider is no error
    assert voice.set({"provider": "off"})[0] == 200 and names() == []
    assert voice.set({"provider": "rm -rf"})[0] == 400 and voice.set({"voice": "-o /tmp/x"})[0] == 400
    assert VoiceRouter(AmadeusConfig(), r.manager, path=voice.path).provider == "off"


def test_a_failing_plugin_voice_falls_back_to_the_core_voice():
    from core.voice.stream import SpeechStreamer
    from core.voice.tts import TTSError
    from tests.test_v85s3 import SlowTTS, wait_for

    class Down(SlowTTS):
        def stream(self, text):
            raise TTSError("down")
            yield b""

    events, core = [], SlowTTS(chunks=1, delay=0)
    st = SpeechStreamer(core, lambda n, d: events.append((n, d)), log=lambda _m: None)
    chain = [Down(), core]
    st.voices = lambda: chain
    st.feed("reply.delta", {"text": "Hello there.", "turn_id": "a"})
    st.feed("reply.done", {"text": "", "turn_id": "a", "status": "done"})
    assert wait_for(lambda: any(n == "voice.done" for n, _ in events)) and core.said == ["Hello there."]
    chain.clear()                                                # text only: the turn still ends as usual
    st.feed("reply.delta", {"text": "Second.", "turn_id": "b"})
    st.feed("reply.done", {"text": "", "turn_id": "b", "status": "done"})
    assert wait_for(lambda: any(n == "voice.done" and d["turn_id"] == "b" for n, d in events)) and len(core.said) == 1


# --- the neutral default ------------------------------------------------------------------------------------


def test_the_pipeline_has_a_persona_without_any_folder(tmp_path):
    p = Rig(tmp_path).manager.pipeline_persona()
    text = (p.system_prompt_template + " ".join(lines.samples())).lower()
    assert text.isascii() and not any(w in text for w in ("kurisu", "amadeus", "okabe", "steins", "tsundere"))
