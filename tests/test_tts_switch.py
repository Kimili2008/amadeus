"""`amadeus tts use`: rewrite only OLV's tts_config block, with a backup."""

from __future__ import annotations

from datetime import datetime

import pytest
import yaml

from core.cli import main
from core.config import TTSConfig
from core.tts_switch import TTSSwitchError, desired_values, rewrite_tts, switch_tts

CONF = """\
system_config:
  port: 12393
character_config:
  agent_config:
    agent_settings:
      basic_memory_agent:
        llm_provider: 'openai_compatible_llm'
  tts_config:
    tts_model: 'edge_tts'  # revert: 'edge_tts' = Nanami
    # text to speech model options
    edge_tts:
      # doc
      voice: 'en-US-AvaMultilingualNeural' # comment kept

    openai_tts: # Configuration for OpenAI-compatible TTS endpoints
      model: 'kurisu-sbv2'
      voice: 'Tsundere'
      api_key: 'not-needed'
      base_url: 'http://localhost:8880/v1'
      file_extension: 'wav'
  tts_preprocessor_config:
    remove_special_char: True
"""


def load(text):
    return yaml.safe_load(text)["character_config"]


def test_local_keeps_model_and_other_sections():
    engine, values = desired_values(TTSConfig(), "local")
    out = rewrite_tts(CONF, engine, values)
    tts = load(out)["tts_config"]
    assert tts["tts_model"] == "openai_tts"
    assert tts["openai_tts"] == {
        "model": "kurisu-sbv2", "voice": "Neutral", "api_key": "not-needed",
        "base_url": "http://127.0.0.1:8880/v1", "file_extension": "wav",
    }  # fmt: skip
    assert load(out)["tts_preprocessor_config"] == {"remove_special_char": True}
    assert "# text to speech model options" in out and "# comment kept" in out
    assert "tts_model: 'openai_tts'  # revert: 'edge_tts' = Nanami" in out
    assert "model: 'kurisu-sbv2'" in out
    assert out.splitlines()[:7] == CONF.splitlines()[:7]


def test_edge():
    tts = load(rewrite_tts(CONF, *desired_values(TTSConfig(), "edge")))["tts_config"]
    assert tts["tts_model"] == "edge_tts" and tts["edge_tts"] == {"voice": "ja-JP-NanamiNeural"}
    assert tts["openai_tts"]["voice"] == "Tsundere"


def test_api_uses_env_placeholder_and_requires_fields():
    with pytest.raises(TTSSwitchError, match="base_url, model, voice"):
        desired_values(TTSConfig(), "api")
    cfg = TTSConfig.model_validate(
        {"api": {"base_url": "https://tts.example.com/v1", "model": "m1", "voice": "v1", "api_key_env": "FISH_KEY"}}
    )
    tts = load(rewrite_tts(CONF, *desired_values(cfg, "api")))["tts_config"]["openai_tts"]
    assert tts["api_key"] == "${FISH_KEY}" and tts["base_url"] == "https://tts.example.com/v1" and tts["model"] == "m1"
    with pytest.raises(TTSSwitchError, match="unknown backend"):
        desired_values(cfg, "piper")


def test_missing_subsection_is_added_and_missing_block_rejected():
    conf = "character_config:\n  tts_config:\n    tts_model: 'edge_tts'\n  other: 1\n"
    out = rewrite_tts(conf, *desired_values(TTSConfig(), "local"))
    data = yaml.safe_load(out)["character_config"]
    assert data["tts_config"]["openai_tts"]["voice"] == "Neutral" and data["other"] == 1
    with pytest.raises(TTSSwitchError, match="no tts_config"):
        rewrite_tts("a: 1\n", "edge_tts", {})


def test_switch_writes_backup(tmp_path):
    path = tmp_path / "conf.yaml"
    path.write_text(CONF)
    r = switch_tts(path, TTSConfig(), "edge", now=datetime(2026, 12, 1, 22, 0))
    assert r.backup.name == "conf.yaml.bak-tts-20261201-220000" and r.backup.read_text() == CONF
    assert load(path.read_text())["tts_config"]["tts_model"] == "edge_tts"


def test_cli_tts_use(tmp_path, capsys, monkeypatch):
    olv = tmp_path / "olv"
    (olv / "characters").mkdir(parents=True)
    (olv / "conf.yaml").write_text(CONF)
    (olv / "characters" / "amadeus_kurisu.yaml").write_text(CONF)
    monkeypatch.delenv("TTS_API_KEY", raising=False)
    assert main(["tts", "use", "local", "--olv-dir", str(olv)]) == 0
    out = capsys.readouterr().out
    assert "amadeus_kurisu.yaml" in out and "Restart OLV" in out and "local TTS server" in out
    assert main(["tts", "use", "api", "--olv-dir", str(olv)]) == 2
    assert main(["tts", "use", "edge", "--olv-dir", str(tmp_path / "nowhere")]) == 2


def test_trailing_comment_parsing():
    from core.tts_switch import _trailing_comment

    assert _trailing_comment(" 'a''b' # c") == "  # c"
    assert _trailing_comment(' "x\\"y" # d') == "  # d"
    assert _trailing_comment(" plain # e") == "  # e"
    assert _trailing_comment(" plain") == ""
    assert _trailing_comment(" 'v'") == ""
