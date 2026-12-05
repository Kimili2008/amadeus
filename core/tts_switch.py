"""`amadeus tts use <backend>`: point Open-LLM-VTuber's TTS at local | api | edge.

local = a local OpenAI-compatible server (OLV `openai_tts`), api = Fish Audio cloud
(OLV `fish_api_tts`, streamed), edge = Microsoft Edge voices (OLV `edge_tts`).

Only the `tts_config` block of OLV's conf.yaml is touched, line by line, so all
other settings and comments stay as they are. A timestamped backup is written
first. Values that are null in config/amadeus.yaml are left unchanged in OLV
(e.g. the local server's model name). API keys are never written: the hosted
backend gets `api_key: '${ENV_NAME}'`, which OLV substitutes from the
environment when it loads the file. No voice ID is stored in this repository: for
Fish, a null `reference_id` keeps the one already in OLV's conf.yaml.
"""

from __future__ import annotations

import re
import shutil
from typing import Union
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from core.config import TTSConfig

OLV_ENGINE = {"local": "openai_tts", "api": "fish_api_tts", "edge": "edge_tts"}
Value = Union[str, bool, int, float]


class TTSSwitchError(ValueError):
    pass


@dataclass
class SwitchResult:
    path: Path
    backup: Path
    engine: str
    changed: dict[str, Value]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_content(line: str) -> bool:
    s = line.strip()
    return bool(s) and not s.startswith("#")


def _block(lines: list[str], start: int) -> int:
    """Index one past the end of the mapping block whose header is lines[start]."""
    base = _indent(lines[start])
    end = start + 1
    while end < len(lines) and (not _is_content(lines[end]) or _indent(lines[end]) > base):
        end += 1
    return end


def _find(lines: list[str], key: str, lo: int, hi: int, indent: int | None = None) -> int | None:
    pat = re.compile(rf"^(\s*){re.escape(key)}:(\s|$)")
    for i in range(lo, hi):
        m = pat.match(lines[i])
        if m and (indent is None or len(m.group(1)) == indent):
            return i
    return None


def _quote(value: Value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + value.replace("'", "''") + "'"


def _set(lines: list[str], lo: int, hi: int, indent: int, key: str, value: Value) -> int:
    """Set `key: value` at `indent` inside [lo, hi); insert after lo-1 if missing. Returns new hi."""
    i = _find(lines, key, lo, hi, indent)
    new = f"{' ' * indent}{key}: {_quote(value)}"
    if i is None:
        lines.insert(lo, new)
        return hi + 1
    lines[i] = new + _trailing_comment(lines[i].split(":", 1)[1])
    return hi


def _trailing_comment(rest: str) -> str:
    """The `  # ...` part after a YAML scalar value (quotes respected), or ''."""
    body = rest.lstrip()
    if body[:1] in ("'", '"'):
        q, j = body[0], 1
        while j < len(body):
            if body[j] == q:
                if q == "'" and body[j + 1 : j + 2] == "'":
                    j += 2
                    continue
                break
            j += 2 if q == '"' and body[j] == "\\" else 1
        tail = body[j + 1 :]
    else:
        m = re.search(r"\s#", body)
        tail = body[m.start() :] if m else ""
    return "  " + tail.strip() if tail.strip().startswith("#") else ""


def desired_values(tts: TTSConfig, backend: str) -> tuple[str, dict[str, Value]]:
    if backend not in OLV_ENGINE:
        raise TTSSwitchError(f"unknown backend {backend!r}; choose local, api or edge")
    if backend == "edge":
        return "edge_tts", {"voice": tts.edge.voice}
    if backend == "api":
        f = tts.api
        values: dict[str, Value | None] = {
            "api_key": "${" + f.api_key_env + "}",
            "reference_id": f.reference_id,
            "model": f.model,
            "latency": f.latency,
            "base_url": f.base_url,
            "streaming": f.streaming,
        }
        return "fish_api_tts", {k: v for k, v in values.items() if v is not None}
    b = tts.local
    values = {"base_url": b.base_url, "model": b.model, "voice": b.voice, "file_extension": b.file_extension}
    values["api_key"] = "not-needed"
    return "openai_tts", {k: v for k, v in values.items() if v}


def _check_result(text: str, engine: str) -> None:
    """Refuse to write a Fish config OLV would reject (no voice model ID anywhere)."""
    if engine != "fish_api_tts":
        return
    data = yaml.safe_load(text) or {}
    tts = (data.get("character_config") or data).get("tts_config") or {}
    if not (tts.get("fish_api_tts") or {}).get("reference_id"):
        raise TTSSwitchError(
            "fish_api_tts has no reference_id: set tts.api.reference_id in config/amadeus.yaml "
            "(the voice model ID from its fish.audio page) or add it to OLV's conf.yaml"
        )


def rewrite_tts(text: str, engine: str, values: dict[str, Value]) -> str:
    lines = text.splitlines()
    top = _find(lines, "tts_config", 0, len(lines))
    if top is None:
        raise TTSSwitchError("no tts_config block found")
    end = _block(lines, top)
    child = next((_indent(lines[i]) for i in range(top + 1, end) if _is_content(lines[i])), _indent(lines[top]) + 2)
    end = _set(lines, top + 1, end, child, "tts_model", engine)
    sub = _find(lines, engine, top + 1, end, child)
    if sub is None:
        lines.insert(end, f"{' ' * child}{engine}:")
        sub, end = end, end + 1
    sub_end = _block(lines, sub)
    for key, value in values.items():
        sub_end = _set(lines, sub + 1, sub_end, child + 2, key, value)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def switch_tts(path: Path, tts: TTSConfig, backend: str, *, now: datetime | None = None) -> SwitchResult:
    engine, values = desired_values(tts, backend)
    text = path.read_text(encoding="utf-8")
    new = rewrite_tts(text, engine, values)
    _check_result(new, engine)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak-tts-{stamp}")
    shutil.copy2(path, backup)
    path.write_text(new, encoding="utf-8")
    shown = {k: ("${...}" if k == "api_key" and str(v).startswith("${") else v) for k, v in values.items()}
    return SwitchResult(path, backup, engine, shown)
