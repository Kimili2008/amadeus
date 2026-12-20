"""Windows 11 activity event probes: front app, window title, and idle time.

Pure Python standard library (`ctypes` against `user32.dll` and `kernel32.dll`).
Safe to import on non-Windows hosts (probes return `None` when `sys.platform != "win32"`).
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterable
from ctypes import wintypes
from pathlib import PureWindowsPath

from core.clock import Clock
from core.mac_sources import FrontAppSource, IdleSource

WIN_DEFAULT_IGNORE: tuple[str, ...] = (
    "LockApp",
    "SearchHost",
    "ShellExperienceHost",
    "StartMenuExperienceHost",
    "ScreenSaver",
)

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    ]


def _win32_libs() -> tuple[AnyLike, AnyLike] | None:
    if sys.platform != "win32":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    return windll.user32, windll.kernel32


AnyLike = object


def front_app_name() -> str | None:
    """Return the foreground process executable name (without `.exe`), or None."""
    libs = _win32_libs()
    if libs is None:
        return None
    user32, kernel32 = libs
    hwnd = user32.GetForegroundWindow()  # type: ignore[attr-defined]
    if not hwnd:
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))  # type: ignore[attr-defined]
    if not pid.value:
        return None
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)  # type: ignore[attr-defined]
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))  # type: ignore[attr-defined]
        if not ok or not buf.value:
            return None
        stem = PureWindowsPath(buf.value).stem
        return stem or None
    finally:
        kernel32.CloseHandle(handle)  # type: ignore[attr-defined]


def front_window_title() -> str | None:
    """Return the foreground window title text, or None."""
    libs = _win32_libs()
    if libs is None:
        return None
    user32, _ = libs
    hwnd = user32.GetForegroundWindow()  # type: ignore[attr-defined]
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)  # type: ignore[attr-defined]
    if length <= 0:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    copied = user32.GetWindowTextW(hwnd, buf, length + 1)  # type: ignore[attr-defined]
    if copied <= 0:
        return None
    title = buf.value.strip()
    return title or None


def idle_seconds() -> float | None:
    """Return seconds since last keyboard/mouse input, or None."""
    libs = _win32_libs()
    if libs is None:
        return None
    user32, kernel32 = libs
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):  # type: ignore[attr-defined]
        return None
    kernel32.GetTickCount64.restype = ctypes.c_uint64  # type: ignore[attr-defined]
    tick64 = int(kernel32.GetTickCount64())  # type: ignore[attr-defined]
    elapsed_ms = ((tick64 & 0xFFFFFFFF) - int(lii.dwTime)) % (1 << 32)
    return elapsed_ms / 1000.0


def build_win_front_app_source(
    clock: Clock,
    *,
    interval_s: float = 10.0,
    dwell_s: float = 180.0,
    include_window_titles: bool = True,
    emit_on_title_change: bool = True,
    ignore_apps: Iterable[str] = (),
) -> FrontAppSource:
    merged_ignore = list(dict.fromkeys([*ignore_apps, *WIN_DEFAULT_IGNORE]))
    return FrontAppSource(
        clock,
        interval_s=interval_s,
        dwell_s=dwell_s,
        include_window_titles=include_window_titles,
        emit_on_title_change=emit_on_title_change,
        ignore_apps=merged_ignore,
        app_probe=front_app_name,
        title_probe=front_window_title,
    )


def build_win_idle_source(
    clock: Clock,
    *,
    interval_s: float = 15.0,
    threshold_s: float = 600.0,
) -> IdleSource:
    return IdleSource(
        clock,
        interval_s=interval_s,
        threshold_s=threshold_s,
        probe=idle_seconds,
    )
