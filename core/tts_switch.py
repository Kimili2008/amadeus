"""`amadeus tts use <backend>`: point Open-LLM-VTuber's TTS at local | api | edge.

Only the `tts_config` block of OLV's conf.yaml is touched, line by line, so all
other settings and comments stay as they are. A timestamped backup is written
first. Values that are null in config/amadeus.yaml are left unchanged in OLV
(e.g. the local server's model name). API keys are never written: the hosted
backend gets `api_key: '${ENV_NAME}'`, which OLV substitutes from the
environment when it loads the file.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from core.config import TTSConfig

OLV_ENGINE = {"local": "openai_tts", "api": "openai_tts", "edge": "edge_tts"}


class TTSSwitchError(ValueError):
    pass


@dataclass
class SwitchResult:
    path: Path
    backup: Path
    engine: str
    changed: dict[str, str]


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


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _set(lines: list[str], lo: int, hi: int, indent: int, key: str, value: str) -> int:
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


def desired_values(tts: TTSConfig, backend: str) -> tuple[str, dict[str, str]]:
    if backend not in OLV_ENGINE:
        raise TTSSwitchError(f"unknown backend {backend!r}; choose local, api or edge")
    if backend == "edge":
        return "edge_tts", {"voice": tts.edge.voice}
    b = tts.local if backend == "local" else tts.api
    values = {"base_url": b.base_url, "model": b.model, "voice": b.voice, "file_extension": b.file_extension}
    if backend == "api":
        missing = [k for k in ("base_url", "model", "voice") if not values[k]]
        if missing:
            raise TTSSwitchError(f"tts.api needs {', '.join(missing)} in config/amadeus.yaml")
        values["api_key"] = "${" + tts.api.api_key_env + "}"
    else:
        values["api_key"] = "not-needed"
    return "openai_tts", {k: v for k, v in values.items() if v}


def rewrite_tts(text: str, engine: str, values: dict[str, str]) -> str:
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
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak-tts-{stamp}")
    shutil.copy2(path, backup)
    path.write_text(new, encoding="utf-8")
    shown = {k: ("${...}" if k == "api_key" and v.startswith("${") else v) for k, v in values.items()}
    return SwitchResult(path, backup, engine, shown)
