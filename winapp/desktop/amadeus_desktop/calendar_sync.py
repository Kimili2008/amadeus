"""ICS calendar parser and snapshot writer matching Core's `FileCalendar` format."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from amadeus_desktop.config import atomic_write_text

_PROP_RE = re.compile(r"^([A-Za-z0-9-]+)((?:;[^:]+)*):(.*)$")


def _unfold_ics(text: str) -> list[str]:
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    for line in raw_lines:
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _unescape_ics(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _parse_dt(value: str, params: str, default_tz: ZoneInfo) -> tuple[datetime, bool]:
    """Parse ICS date / datetime into `(aware_datetime, is_all_day)`."""
    val = value.strip()
    is_date_param = "VALUE=DATE" in params.upper() and "VALUE=DATE-TIME" not in params.upper()
    if len(val) == 8 and val.isdigit():
        d = date(int(val[0:4]), int(val[4:6]), int(val[6:8]))
        return datetime.combine(d, time(0, 0), tzinfo=default_tz), True
    if is_date_param and len(val) >= 8:
        d = date(int(val[0:4]), int(val[4:6]), int(val[6:8]))
        return datetime.combine(d, time(0, 0), tzinfo=default_tz), True

    tz = default_tz
    m = re.search(r"TZID=([^;:]+)", params, re.IGNORECASE)
    if m:
        tz_name = m.group(1).strip().strip('"')
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            tz = default_tz

    if val.endswith("Z"):
        dt = datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt.astimezone(default_tz), False
    if "T" in val:
        clean = val[:15]
        dt = datetime.strptime(clean, "%Y%m%dT%H%M%S").replace(tzinfo=tz)
        return dt.astimezone(default_tz), False
    raise ValueError(f"Unsupported ICS datetime: {value!r}")


def parse_ics(text: str, default_tz: ZoneInfo, calendar_name: str = "Calendar") -> list[dict[str, Any]]:
    """Parse VEVENT blocks from an ICS string into `FileCalendar` event dicts."""
    events: list[dict[str, Any]] = []
    cur: dict[str, tuple[str, str]] | None = None
    for line in _unfold_ics(text):
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            cur = {}
            continue
        if upper == "END:VEVENT":
            if cur and "DTSTART" in cur:
                try:
                    start_val, start_params = cur["DTSTART"]
                    start_dt, all_day = _parse_dt(start_val, start_params, default_tz)
                    end_dt: datetime | None = None
                    if "DTEND" in cur:
                        end_val, end_params = cur["DTEND"]
                        end_dt, _ = _parse_dt(end_val, end_params, default_tz)
                    title = _unescape_ics(cur["SUMMARY"][0]) if "SUMMARY" in cur else "(no title)"
                    location = _unescape_ics(cur["LOCATION"][0]) if "LOCATION" in cur else None
                    uid = cur["UID"][0].strip() if "UID" in cur else f"{title}@{start_dt.isoformat()}"
                    events.append(
                        {
                            "id": uid,
                            "title": title,
                            "start": start_dt.isoformat(),
                            "end": end_dt.isoformat() if end_dt else None,
                            "location": location or None,
                            "all_day": all_day,
                            "calendar": calendar_name,
                        }
                    )
                except (ValueError, KeyError):
                    pass
            cur = None
            continue
        if cur is not None:
            m = _PROP_RE.match(line)
            if m:
                name, params, val = m.group(1).upper(), m.group(2), m.group(3)
                cur[name] = (val, params)
    return events


def fetch_ics_text(url_or_path: str, *, timeout: float = 10.0) -> str:
    target = url_or_path.strip()
    if target.lower().startswith(("http://", "https://")):
        resp = httpx.get(target, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        return resp.text
    return Path(target).expanduser().read_text(encoding="utf-8")


def sync_calendar_snapshot(
    sources: list[dict[str, Any]],
    snapshot_path: Path,
    *,
    tz_name: str = "UTC",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Fetch enabled ICS sources and write `FileCalendar`-compatible `calendar.json`."""
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    cur_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    horizon_start = cur_now - timedelta(days=1)
    horizon_end = cur_now + timedelta(days=7)

    collected: list[dict[str, Any]] = []
    errors: list[str] = []
    for src in sources:
        if not src.get("on", True):
            continue
        url = str(src.get("url") or "").strip()
        if not url:
            continue
        cal_name = str(src.get("title") or "Calendar")
        try:
            ics = fetch_ics_text(url)
            for ev in parse_ics(ics, tz, calendar_name=cal_name):
                ev_start = datetime.fromisoformat(ev["start"])
                ev_end = datetime.fromisoformat(ev["end"]) if ev.get("end") else ev_start
                if ev_end >= horizon_start and ev_start <= horizon_end:
                    collected.append(ev)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{cal_name}: {exc}")

    collected.sort(key=lambda e: (not e["all_day"], e["start"]))
    snapshot = {
        "generated_at": cur_now.isoformat(),
        "status": "granted",
        "events": collected,
    }
    atomic_write_text(snapshot_path, json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
    return {"count": len(collected), "errors": errors, "snapshot": snapshot}
