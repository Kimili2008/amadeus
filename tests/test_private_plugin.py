"""The user's private companion package, if this Mac has it: it validates, installs and behaves like the persona folder did.

Everything happens in a temp data dir. The package itself is never part of the repository."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from core import lines
from core.config import REPO_ROOT, AmadeusConfig, load_config
from core.context import ContextBuilder
from core.events import EventKind
from core.persona import load_persona
from core.plugins.api import PluginApi
from core.plugins.loader import EMOTION_TAGS, PluginManager, default_persona, load_plugin
from core.plugins.pack import pack
from core.plugins.packages import PluginInstaller
from core.plugins.state import PluginStore
from core.voice.router import VoiceRouter
from tests.conftest import make_batch, make_config, make_event
from tests.test_plugin_v2 import Routes

PID = "local.kimi.amadeus"
HOME = Path.home() / "Developer" / "amadeus-private-plugins"
SOURCE, ZIP = HOME / "src" / PID, HOME / f"{PID}-v2.zip"
FOLDER = REPO_ROOT / "persona" / "kurisu"
pytestmark = pytest.mark.skipif(not (ZIP.is_file() or SOURCE.is_dir()), reason="no private package on this Mac")


@pytest.fixture
def rig(tmp_path):
    path = ZIP
    if not ZIP.is_file():
        path = tmp_path / "private.zip"
        pack(SOURCE, path)
    store = PluginStore(tmp_path / "state" / "plugin.json")
    manager = PluginManager(tmp_path / "plugins", default_persona(None), store=store)
    hub = Routes()
    PluginApi(manager, PluginInstaller(tmp_path / "plugins")).register(hub)
    code, out = hub.posts["plugins/import"]({"path": str(path)})
    assert code == 200, out
    assert hub.posts["plugins/enable"]({"id": PID})[0] == 200 and manager.active.id == PID
    return manager, hub


def test_it_is_private_and_asks_for_what_it_needs(rig):
    manager, hub = rig
    p = manager.active
    assert p.format == 2 and p.distribution == "private" and p.capabilities() == ("calls", "idle_opener", "fish_tts")
    assert hub.gets["plugins/active"]()["sounds"].keys() == {"ringtone", "ringtone_alt"}
    assert all(hub.file([PID, k]) is not None for k in p.assets)
    assert not manager.allowed("calls")


def test_granted_and_switched_on_it_has_its_voice_and_may_speak(rig):
    manager, hub = rig
    caps = ["calls", "idle_opener", "fish_tts"]
    hub.posts["plugins/grant"]({"id": PID, "capabilities": caps})
    hub.posts["plugins/modules"](dict.fromkeys(caps, True))
    assert all(manager.allowed(c) for c in caps)
    voice = VoiceRouter(AmadeusConfig(), manager, env={"FISH_API_KEY": "k"}, log=lambda _m: None)
    assert [t.name for t in voice.chain()] == ["fish"] and voice.chain()[0].reference_id


def test_it_says_every_fixed_line_its_own_way(rig):
    manager, _ = rig
    lines.set_source(lambda key: (manager.active.lines.get(key) or (None,))[0], lambda: manager.active.subtitle_marker)
    for key, neutral in lines.NEUTRAL.items():
        said = lines.get(key)
        speech, subtitle = said.split(" ||EN|| ")
        assert said != neutral and not speech.isascii() and subtitle.isascii(), key


def same_but_for_the_owner(private: str, public: str) -> bool:
    """Equal byte for byte, except that where the package names its owner the folder says "the user" / "The user".

    A package has no `user_name`, so the owner's name is taken from its id (`local.<owner>.<name>`)."""
    owner = PID.split(".")[1].capitalize()
    parts = re.split(rf"\b{re.escape(owner)}\b", private)
    return re.fullmatch("[Tt]he user".join(map(re.escape, parts)), public) is not None


def test_only_the_owners_name_may_differ():
    owner = PID.split(".")[1].capitalize()
    private = f"{owner} is up. Ask {owner}'s plan."
    assert same_but_for_the_owner(private, "The user is up. Ask the user's plan.")
    for public in ("The user is up. Ask the user's plans.", "The user is up. Ask a user's plan.",
                   "The user is up.  Ask the user's plan.", "The user is up. Ask the user's plan.\n"):  # fmt: skip
        assert not same_but_for_the_owner(private, public)
    assert not same_but_for_the_owner("Ask them.", "Ask the user.")


@pytest.mark.skipif(not FOLDER.is_dir(), reason="the old persona folder is gone")
def test_the_proactive_prompt_is_the_one_of_the_old_folder(rig, tmp_path, log, clock):
    """The same messages as with `paths.persona_dir: persona/kurisu`, byte for byte but for the owner's name."""
    cfg = make_config(tmp_path)
    cfg.context.reply_language = "ja-JP"
    batch = make_batch(make_event(EventKind.TIMER, clock.now(), label="stretch"))
    folder = load_persona(FOLDER)
    folder.meta.emotion_tags = list(EMOTION_TAGS)    # the folder has its own list; a package gets the app's
    old, new = (ContextBuilder(cfg, p, log).build(batch, clock.now()) for p in (folder, rig[0].pipeline_persona()))
    assert [m.role for m in new] == [m.role for m in old]
    # indexes only: a failure must not print the private text
    assert [i for i, (n, o) in enumerate(zip(new, old, strict=True)) if not same_but_for_the_owner(n.content, o.content)] == []


V1 = load_config().resolve("data/plugins")


@pytest.mark.skipif(not (V1 / PID).is_dir(), reason="the format 1 plugin is gone")
def test_the_chat_persona_is_the_one_of_the_format_1_plugin(rig):
    old, new = load_plugin(V1, PID), rig[0].active
    assert new.system_prompt() == old.system_prompt() and {k: new.lines[k] for k in old.lines} == dict(old.lines)
    assert (new.subtitle_marker, new.subtitle_language, new.reply_language, new.theme, new.look) == (
        old.subtitle_marker, old.subtitle_language, old.reply_language, old.theme, old.look)
    assert new.theme_info() == old.theme_info()
