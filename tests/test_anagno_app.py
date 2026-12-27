"""AMA-143: what the core needs to run inside Anagno.app (macapp/scripts/package-anagno-dmg.sh)."""

from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import pytest

from core import cli, screen_read
from core.config import REPO_ROOT, load_config
from core.llm.base import ChatMessage, LLMError
from core.llm.factory import MissingAPIKeyError
from core.screen_confirm import OWN_BUNDLES


def _template(tmp_path):
    spec = importlib.util.spec_from_file_location("anagno_config", REPO_ROOT / "macapp" / "scripts" / "anagno-config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(REPO_ROOT, tmp_path)
    return tmp_path


def test_config_template_shares_nothing_with_amadeus(tmp_path):
    out = _template(tmp_path)
    cfg = load_config(out / "config" / "amadeus.yaml")
    assert cfg.hub.port == 12494 and cfg.voice.engine == "core" and not cfg.screen.enabled
    assert (cfg.screen.ports.brain, cfg.screen.ports.mcp, cfg.screen.ports.hook) == (12491, 12492, 12493)
    assert cfg.dialogue.local_plugins_dir is None and "/Anagno/" in cfg.dialogue.plugins_dir
    assert cfg.resolve(cfg.paths.data_dir) == out / "data"
    # every key stays a comment: a fresh keys.env sets nothing
    assert all(row.startswith("#") for row in (out / "keys.env").read_text(encoding="utf-8").splitlines())


def test_both_apps_are_own_windows():
    assert {"com.kimi.amadeus", "com.kimi.anagno"} <= OWN_BUNDLES


def test_a_missing_key_is_fatal_only_without_the_flag(monkeypatch):
    monkeypatch.setattr(cli, "ensure_key", lambda name: False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cfg = load_config()
    with pytest.raises(MissingAPIKeyError):
        cli._configured_llm(cfg, allow_missing_key=False)
    llm = cli._configured_llm(cfg, allow_missing_key=True)
    with pytest.raises(LLMError):
        llm.complete([ChatMessage("user", "hello")])
    assert cli.build_parser().parse_args(["run", "--allow-missing-key"]).allow_missing_key


def test_pages_come_from_the_app_when_it_says_where(monkeypatch, tmp_path):
    served = []
    hub = SimpleNamespace(url="http://127.0.0.1:0", serve_ui=served.append)
    monkeypatch.setattr(cli, "Hub", lambda *a, **k: SimpleNamespace(start=lambda: hub))
    monkeypatch.setattr(cli, "hub_token_file", lambda cfg: tmp_path / "hub-token")
    monkeypatch.setenv("AMADEUS_UI_DIR", str(tmp_path / "webui"))
    cli.start_hub(load_config())
    monkeypatch.delenv("AMADEUS_UI_DIR")
    cli.start_hub(load_config())
    assert served == [tmp_path / "webui", REPO_ROOT / "ui"]


def test_shipped_helper_is_used_and_not_built(monkeypatch, tmp_path):
    monkeypatch.setattr(screen_read, "NATIVE", True)
    monkeypatch.setattr(screen_read.sys, "platform", "darwin")
    source = tmp_path / "native" / "x.swift"
    source.parent.mkdir()
    source.write_text("// x", encoding="utf-8")
    helper = screen_read.Helper(tmp_path / "data", source=source, runner=lambda *a, **k: pytest.fail("built"))
    shipped = source.parent / "bin" / helper.target().name
    shipped.parent.mkdir()
    shipped.write_text("", encoding="utf-8")
    assert helper.ready() == shipped
