"""Window shapes of the main window: the phone alone on the desktop, and the character stage without a frame.

Phone ("float"): the window keeps its size, so the page is not laid out again. `SetWindowRgn` removes everything
except the phone (clicks elsewhere reach the desktop) and a drag moves the whole window.
Stage ("solo"): the window shrinks to the stage, exactly where it is on screen. Its frame is only hidden
(WM_NCCALCSIZE), so for Windows it is still an ordinary window: snapping, Win+arrows, maximizing and going back to
the old size work as usual. The page's own title bar starts the system's move.

Changes of shape are shown by closing / opening the window region, which needs no page layout. The Mica backdrop
pywebview turns on ignores the region and would still cover the whole window, so it is off in both shapes.
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

Rect = tuple[int, int, int, int]

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_GWL_STYLE = -16
_WS_MAXIMIZE = 0x01000000
_SW_MAXIMIZE = 3
_SW_RESTORE = 9
_GWLP_WNDPROC = -4
_WM_GETMINMAXINFO = 0x0024
_WM_NCCALCSIZE = 0x0083
_WM_WINDOWPOSCHANGING = 0x0046
_WM_WINDOWPOSCHANGED = 0x0047
_WM_SIZE_CHANGES = (0x0005, _WM_WINDOWPOSCHANGED, 0x007D)  # SIZE, WINDOWPOSCHANGED, STYLECHANGED
_WM_NCLBUTTONDOWN = 0x00A1
_WM_START_MOVE = 0x8000 + 0x2A1  # WM_APP range, posted to ourselves
_WM_CHECK_REGION = _WM_START_MOVE + 1
_HTCAPTION = 2
_SM_CXSIZEFRAME = 32
_SM_CYSIZEFRAME = 33
_SM_CXPADDEDBORDER = 92
_DWMWA_CORNERS = 33
_DWMWA_BORDER_COLOR = 34
_DWMWA_TRANSITIONS_FORCEDISABLED = 3
_RGN_OR = 2
_WINDING = 2
_MONITOR_DEFAULTTONEAREST = 2
_SM_SWAPBUTTON = 23
_DWMWA_SYSTEMBACKDROP_TYPE = 38
_BACKDROP_NONE = 1
_WS_EX_COVER = 0x00080000 | 0x08000000 | 0x00000080 | 0x00000020 | 0x00000008  # layered, no activate, tool, transparent, topmost
_SRCCOPY = 0x00CC0020
_ARC_STEPS = 10
_WIPE_MS = 200  # region closing / opening
_GLIDE_MS = 180
_SOLO_MIN = (170, 190)  # smallest stage window, CSS px


def shape_polygon(shape: dict[str, Any], scale: float) -> list[tuple[int, int]]:
    """Rounded rect in CSS px `{x, y, w, h, r: [tl, tr, br, bl]}` -> polygon in physical px."""
    x, y, w, h = (float(shape[k]) * scale for k in ("x", "y", "w", "h"))
    if not all(map(math.isfinite, (x, y, w, h))) or w < 1 or h < 1:
        return []
    radii = [min(max(0.0, float(r) * scale), w / 2, h / 2) for r in (shape.get("r") or (0, 0, 0, 0))]
    tl, tr, br, bl = radii
    points: list[tuple[int, int]] = []
    for cx, cy, r, start in (
        (x + tl, y + tl, tl, 180),
        (x + w - tr, y + tr, tr, 270),
        (x + w - br, y + h - br, br, 0),
        (x + bl, y + h - bl, bl, 90),
    ):
        steps = _ARC_STEPS if r >= 1 else 0
        for i in range(steps + 1):
            a = math.radians(start + (90 * i / steps if steps else 0))
            points.append((round(cx + r * math.cos(a)), round(cy + r * math.sin(a))))
    return points


def bounds(polygons: list[list[tuple[int, int]]]) -> Rect | None:
    pts = [p for poly in polygons for p in poly]
    if not pts:
        return None
    return min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)


def keep_inside(box: Rect, area: Rect) -> tuple[int, int]:
    """Offset that brings `box` inside `area` (top/left wins when it does not fit)."""
    dx = max(area[0] - box[0], min(0, area[2] - box[2]))
    dy = max(area[1] - box[1], min(0, area[3] - box[3]))
    return dx, dy


def resize_rect(start: Rect, edge: str, dx: int, dy: int, min_w: int, min_h: int) -> Rect:
    """`start` after its `edge` ("n", "se", ...) was dragged by (dx, dy)."""
    x0, y0, x1, y1 = start
    if "w" in edge:
        x0 = min(x0 + dx, x1 - min_w)
    if "e" in edge:
        x1 = max(x1 + dx, x0 + min_w)
    if "n" in edge:
        y0 = min(y0 + dy, y1 - min_h)
    if "s" in edge:
        y1 = max(y1 + dy, y0 + min_h)
    return x0, y0, x1, y1


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


class _WINDOWPOS(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("after", wintypes.HWND)] + [
        (n, ctypes.c_int) for n in ("x", "y", "cx", "cy")
    ] + [("flags", wintypes.UINT)]


class _MINMAXINFO(ctypes.Structure):
    _fields_ = [(n, wintypes.POINT) for n in ("reserved", "maxSize", "maxPosition", "minTrack", "maxTrack")]


_WNDPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t
)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


class Win32Api:
    """The few Win32 calls needed here (tests replace it with a fake)."""

    def __init__(self) -> None:
        # Own library handles: argtypes set here must not leak into ctypes.windll users.
        u = self._u = ctypes.WinDLL("user32")
        g = self._g = ctypes.WinDLL("gdi32")
        d = self._d = ctypes.WinDLL("dwmapi")
        for fn in (d.DwmGetWindowAttribute, d.DwmSetWindowAttribute):
            fn.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
            fn.restype = ctypes.c_long
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT]
        u.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        u.GetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN]
        g.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        g.CreateRectRgn.restype = wintypes.HRGN
        u.IsIconic.argtypes = [wintypes.HWND]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
        u.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWPLACEMENT)]
        u.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *([ctypes.c_int] * 4),
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]  # fmt: skip
        u.CreateWindowExW.restype = wintypes.HWND
        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.UpdateLayeredWindow.argtypes = [
            wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p, wintypes.HDC, ctypes.c_void_p,
            wintypes.COLORREF, ctypes.c_void_p, wintypes.DWORD,
        ]  # fmt: skip
        u.DestroyWindow.argtypes = [wintypes.HWND]
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.BitBlt.argtypes = [wintypes.HDC, *([ctypes.c_int] * 4), wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        g.DeleteDC.argtypes = [wintypes.HDC]
        u.CallWindowProcW.argtypes = [ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        u.CallWindowProcW.restype = ctypes.c_ssize_t
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        u.IsZoomed.argtypes = [wintypes.HWND]
        u.GetDpiForWindow.argtypes = [wintypes.HWND]
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
        u.MonitorFromRect.restype = wintypes.HMONITOR
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        g.CreatePolygonRgn.argtypes = [ctypes.POINTER(wintypes.POINT), ctypes.c_int, ctypes.c_int]
        g.CreatePolygonRgn.restype = wintypes.HRGN
        g.CombineRgn.argtypes = [wintypes.HRGN, wintypes.HRGN, wintypes.HRGN, ctypes.c_int]
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        self._whole = True  # no region is wanted
        self._clearing = False
        self._reacting = 0  # inside WinForms' handling of a size change
        self._procs: list[Any] = []  # window procedures must outlive their last message

    def window_rect(self, hwnd: int) -> Rect:
        r = wintypes.RECT()
        self._u.GetWindowRect(hwnd, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    def client_origin(self, hwnd: int) -> tuple[int, int]:
        p = wintypes.POINT(0, 0)
        self._u.ClientToScreen(hwnd, ctypes.byref(p))
        return p.x, p.y

    def client_size(self, hwnd: int) -> tuple[int, int]:
        r = wintypes.RECT()
        self._u.GetClientRect(hwnd, ctypes.byref(r))
        return r.right, r.bottom

    def remove_frame(self, hwnd: int, rect: Rect) -> Any:
        """Hide title bar and border, window = `rect`. Returns what `restore_frame` needs."""
        wp = _WINDOWPLACEMENT(length=ctypes.sizeof(_WINDOWPLACEMENT))
        self._u.GetWindowPlacement(hwnd, ctypes.byref(wp))
        style = self._u.GetWindowLongPtrW(hwnd, _GWL_STYLE)
        old = self._u.GetWindowLongPtrW(hwnd, _GWLP_WNDPROC)
        proc = _WNDPROC(lambda h, m, w, p: self._frameless_proc(old, h, m, w, p))
        self._procs.append(proc)
        self._u.SetWindowLongPtrW(hwnd, _GWLP_WNDPROC, ctypes.cast(proc, ctypes.c_void_p).value)
        self._u.SetWindowLongPtrW(hwnd, _GWL_STYLE, style & ~_WS_MAXIMIZE)
        self._dwm(hwnd, _DWMWA_CORNERS, 1)  # square, like the page's own frame
        self._dwm(hwnd, _DWMWA_BORDER_COLOR, -2)  # none
        self.set_rect(hwnd, rect, _SWP_FRAMECHANGED)
        return wp, style, old

    def _frameless_proc(self, old: int, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        u = self._u
        if msg == _WM_NCCALCSIZE and wparam:
            if u.IsZoomed(hwnd):  # a maximized window hangs over the screen by its (hidden) border
                r = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT))[0]
                dpi = u.GetDpiForWindow(hwnd)
                pad = u.GetSystemMetricsForDpi(_SM_CXPADDEDBORDER, dpi)
                dx = u.GetSystemMetricsForDpi(_SM_CXSIZEFRAME, dpi) + pad
                dy = u.GetSystemMetricsForDpi(_SM_CYSIZEFRAME, dpi) + pad
                r.left, r.top, r.right, r.bottom = r.left + dx, r.top + dy, r.right - dx, r.bottom - dy
            return 0  # everything is client area
        if msg == _WM_CHECK_REGION:
            if self._whole and self.has_region(hwnd):
                self._clearing = True
                try:
                    self.set_region(hwnd, None)
                finally:
                    self._clearing = False
            return 0
        if msg == _WM_START_MOVE:
            if self.button_down():  # else the window would stick to the cursor
                p = wintypes.POINT(*self.cursor())
                u.ReleaseCapture()
                u.PostMessageW(hwnd, _WM_NCLBUTTONDOWN, _HTCAPTION, (p.y & 0xFFFF) << 16 | (p.x & 0xFFFF))
            return 0
        if msg == _WM_WINDOWPOSCHANGING and self._reacting:
            # WinForms "restores" the size after maximized/minimized itself, and adds the frame that is hidden here
            ctypes.cast(lparam, ctypes.POINTER(_WINDOWPOS))[0].flags |= _SWP_NOSIZE | _SWP_NOMOVE
        reacting = msg in _WM_SIZE_CHANGES
        self._reacting += reacting
        try:
            res = u.CallWindowProcW(old, hwnd, msg, wparam, lparam)
        finally:
            self._reacting -= reacting
        if msg == _WM_WINDOWPOSCHANGED and self._whole and not self._clearing:
            u.PostMessageW(hwnd, _WM_CHECK_REGION, 0, 0)  # the themed frame rounds the corners off after this
        if msg == _WM_GETMINMAXINFO:
            info = ctypes.cast(lparam, ctypes.POINTER(_MINMAXINFO))[0]
            scale = u.GetDpiForWindow(hwnd) / 96
            info.minTrack.x, info.minTrack.y = (round(v * scale) for v in _SOLO_MIN)
        return res

    def _dwm(self, hwnd: int, attribute: int, value: int) -> None:
        self._d.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(ctypes.c_int(value)), 4)

    def system_move(self, hwnd: int) -> None:
        """The system moves the window with the cursor, as if its title bar had been pressed (snapping included)."""
        self._u.PostMessageW(hwnd, _WM_START_MOVE, 0, 0)

    def is_zoomed(self, hwnd: int) -> bool:
        return bool(self._u.IsZoomed(hwnd))

    def zoom(self, hwnd: int, on: bool) -> None:
        self._u.ShowWindowAsync(wintypes.HWND(hwnd), _SW_MAXIMIZE if on else _SW_RESTORE)

    def monitor_rect(self, box: Rect) -> Rect:
        m = self._monitor(box).rcMonitor
        return m.left, m.top, m.right, m.bottom

    def fill(self, hwnd: int, rect: Rect) -> Any:
        """Window = `rect` (a whole screen). Returns what `unfill` needs."""
        wp = _WINDOWPLACEMENT(length=ctypes.sizeof(_WINDOWPLACEMENT))
        self._u.GetWindowPlacement(hwnd, ctypes.byref(wp))
        before, zoomed = self.window_rect(hwnd), self.is_zoomed(hwnd)
        self._clear_zoom(hwnd)
        self.set_rect(hwnd, rect, _SWP_FRAMECHANGED)
        return wp, before, zoomed

    def unfill(self, hwnd: int, saved: Any) -> None:
        wp, before, zoomed = saved
        if zoomed:
            self._u.SetWindowPlacement(hwnd, ctypes.byref(wp))
        else:
            self.set_rect(hwnd, before, _SWP_FRAMECHANGED)

    def _clear_zoom(self, hwnd: int) -> None:
        style = self._u.GetWindowLongPtrW(hwnd, _GWL_STYLE)
        self._u.SetWindowLongPtrW(hwnd, _GWL_STYLE, style & ~_WS_MAXIMIZE)

    def restore_frame(self, hwnd: int, saved: Any, rect: Rect) -> None:
        wp, style, old = saved
        self._dwm(hwnd, _DWMWA_TRANSITIONS_FORCEDISABLED, 1)
        self._clear_zoom(hwnd)
        self.set_rect(hwnd, rect, _SWP_FRAMECHANGED)
        self._u.SetWindowLongPtrW(hwnd, _GWLP_WNDPROC, old)
        self._dwm(hwnd, _DWMWA_CORNERS, 0)
        self._dwm(hwnd, _DWMWA_BORDER_COLOR, -1)  # system default
        self.set_rect(hwnd, rect, _SWP_FRAMECHANGED)
        if style & _WS_MAXIMIZE and self._u.IsWindowVisible(hwnd):
            self._u.SetWindowPlacement(hwnd, ctypes.byref(wp))
        self._dwm(hwnd, _DWMWA_TRANSITIONS_FORCEDISABLED, 0)

    def set_rect(self, hwnd: int, rect: Rect, flags: int = 0) -> None:
        x0, y0, x1, y1 = rect
        self._u.SetWindowPos(hwnd, None, x0, y0, x1 - x0, y1 - y0, _SWP_NOZORDER | _SWP_NOACTIVATE | flags)

    def cover(self, rect: Rect) -> Callable[[], None]:
        """Freeze this part of the screen (a picture of it on top) until the returned function is called."""
        done, ready = threading.Event(), threading.Event()

        def work() -> None:  # a window belongs to the thread that made it
            u, g = self._u, self._g
            x, y, w, h = rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
            hwnd = u.CreateWindowExW(_WS_EX_COVER, "Static", None, 0x80000000, x, y, w, h, None, None, None, None)
            screen = u.GetDC(None)
            mem = g.CreateCompatibleDC(screen)
            bmp = g.CreateCompatibleBitmap(screen, w, h)
            old = g.SelectObject(mem, bmp)
            try:
                g.BitBlt(mem, 0, 0, w, h, screen, x, y, _SRCCOPY)
                pos, size, src = wintypes.POINT(x, y), wintypes.SIZE(w, h), wintypes.POINT(0, 0)
                opaque = 4  # ULW_OPAQUE
                u.UpdateLayeredWindow(
                    hwnd, None, ctypes.byref(pos), ctypes.byref(size), mem, ctypes.byref(src), 0, None, opaque
                )
                u.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                ready.set()
                done.wait(3.0)
            finally:
                ready.set()
                u.DestroyWindow(hwnd)
                g.SelectObject(mem, old)
                g.DeleteObject(bmp)
                g.DeleteDC(mem)
                u.ReleaseDC(None, screen)

        threading.Thread(target=work, name="amadeus-cover", daemon=True).start()
        ready.wait(0.5)
        time.sleep(0.02)  # let it reach the screen
        return done.set

    def unminimize(self, hwnd: int) -> None:
        if self._u.IsIconic(hwnd):
            self._u.ShowWindow(hwnd, _SW_RESTORE)

    def move(self, hwnd: int, x: int, y: int) -> None:
        self._u.SetWindowPos(hwnd, None, x, y, 0, 0, _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE)

    def set_topmost(self, hwnd: int, on: bool) -> None:
        self._u.SetWindowPos(hwnd, wintypes.HWND(-1 if on else -2), 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE)

    def set_region(self, hwnd: int, polygons: list[list[tuple[int, int]]] | None) -> None:
        self._whole = polygons is None
        if polygons is None:
            # The themed frame can put the last region back while this one is being removed: look, and repeat
            for _ in range(5):
                self._u.SetWindowRgn(hwnd, None, True)
                if not self.has_region(hwnd):
                    return
            return
        total = None
        for poly in polygons:
            rgn = self._g.CreatePolygonRgn((wintypes.POINT * len(poly))(*poly), len(poly), _WINDING)
            if not rgn:
                continue
            if total is None:
                total = rgn
            else:
                self._g.CombineRgn(total, total, rgn, _RGN_OR)
                self._g.DeleteObject(rgn)
        if total is not None and not self._u.SetWindowRgn(hwnd, total, True):  # on success Windows owns it
            self._g.DeleteObject(total)

    def has_region(self, hwnd: int) -> bool:
        rgn = self._g.CreateRectRgn(0, 0, 0, 0)
        try:
            return self._u.GetWindowRgn(hwnd, rgn) != 0  # 0 = the window has none
        finally:
            self._g.DeleteObject(rgn)

    def backdrop(self, hwnd: int) -> int:
        v = ctypes.c_int(0)  # 0 = automatic; also the answer on Windows versions without backdrops
        self._d.DwmGetWindowAttribute(hwnd, _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(v), 4)
        return v.value

    def set_backdrop(self, hwnd: int, kind: int) -> None:
        self._d.DwmSetWindowAttribute(hwnd, _DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(ctypes.c_int(kind)), 4)

    def is_shown(self, hwnd: int) -> bool:
        return bool(self._u.IsWindowVisible(hwnd)) and not self._u.IsIconic(hwnd)

    def cursor(self) -> tuple[int, int]:
        p = wintypes.POINT()
        self._u.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def button_down(self) -> bool:
        key = 0x02 if self._u.GetSystemMetrics(_SM_SWAPBUTTON) else 0x01
        return bool(self._u.GetAsyncKeyState(key) & 0x8000)

    def _monitor(self, box: Rect) -> _MONITORINFO:
        info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        self._u.GetMonitorInfoW(self._u.MonitorFromRect(wintypes.RECT(*box), _MONITOR_DEFAULTTONEAREST), ctypes.byref(info))
        return info

    def work_area(self, box: Rect) -> Rect:
        w = self._monitor(box).rcWork
        return w.left, w.top, w.right, w.bottom


def _box(r: Rect) -> list[tuple[int, int]]:
    return [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]


def _mix(a: Rect, b: Rect, u: float) -> Rect:
    return tuple(round(p + (q - p) * u) for p, q in zip(a, b, strict=True))  # type: ignore[return-value]


def _ease(u: float) -> float:
    return 1 - (1 - u) ** 3


class FloatWindow:
    """Shape of one window. Methods may be called from any thread.

    `_op` is the token of the running movement (drag, glide, resize): a new one or a change of shape cancels it.
    """

    def __init__(self, get_hwnd: Callable[[], int], *, api: Any = None, speed: float = 1.0) -> None:
        self._get_hwnd = get_hwnd
        self._api = api or (Win32Api() if sys.platform == "win32" else None)
        self._speed = speed  # multiplies animation times; 0 = none
        self._lock = threading.RLock()
        self._hwnd = 0  # floating phone
        self._solo = 0  # stage window
        self._frame: Any = None
        self._filled: Any = None  # full screen: what `unfill` needs
        self._full: Rect = (0, 0, 0, 0)  # whole window before solo
        self._stage: Rect = (0, 0, 0, 0)  # stage inside that window
        self._hidden = 0  # nothing of the window is shown until the page has drawn its new layout
        self._uncover: Callable[[], None] | None = None
        self._open_from: Rect | None = None  # region `reveal` starts with
        self._home: tuple[int, int] = (0, 0)
        self._mica: int | None = None  # backdrop to put back
        self._phone: Rect | None = None  # phone box relative to the window's top-left
        self._op = 0
        self._busy = False  # a movement is running

    @property
    def active(self) -> bool:
        return bool(self._hwnd)

    @property
    def solo(self) -> bool:
        return bool(self._solo)

    # ---------------------------------------------------------------- phone
    def start(self, msg: dict[str, Any]) -> bool:
        """Cut the window to the phone and keep it on top. With (gx, gy) it follows the cursor; `wipe` animates."""
        with self._lock:
            hwnd = self._hwnd or (self._get_hwnd() if self._api else 0)
            if not hwnd or self._solo:
                return False
            fresh = not self._hwnd
            phone, extra = self._polygons(hwnd, msg)
            if not phone:
                return False
            self._hwnd = hwnd
            self._phone = bounds(phone)
            was_hidden, self._hidden = self._hidden, 0
            if fresh:
                self._home = self._api.window_rect(hwnd)[:2]
            self._mica_off(hwnd)
        if fresh and not was_hidden and msg.get("wipe"):
            self._wipe(hwnd, self._client_box(hwnd), self._phone)
        with self._lock:
            if self._hwnd != hwnd:
                return False  # ended meanwhile
            self._api.set_region(hwnd, phone + extra)
            self._api.set_topmost(hwnd, True)
        if msg.get("gx") is not None:
            self.drag(msg)
        else:
            self._settle()
        return True

    def update(self, msg: dict[str, Any]) -> None:
        with self._lock:
            if not self._hwnd:
                return
            phone, extra = self._polygons(self._hwnd, msg)
            if not phone:
                return
            self._phone = bounds(phone)
            self._api.set_region(self._hwnd, phone + extra)
            if not self._busy:
                self._settle()

    def drag(self, msg: dict[str, Any]) -> None:
        """Keep page point (gx, gy) under the cursor until the mouse button is released."""
        with self._lock:
            if not self._hwnd:
                return
            hwnd = self._hwnd
            scale = float(msg.get("dpr") or 1.0)
            ox, oy = self._client_offset(hwnd)
            grab = (ox + round(float(msg["gx"]) * scale), oy + round(float(msg["gy"]) * scale))
            token = self._begin()
        self._follow(hwnd, token, lambda x, y: self._api.move(hwnd, x - grab[0], y - grab[1]), self._settle)

    def home(self, msg: dict[str, Any]) -> bool:
        """Glide back to the old place (the page scales the phone back meanwhile); `end` finishes it."""
        with self._lock:
            if not self._hwnd:
                return False
            self._api.unminimize(self._hwnd)
            self._glide(self._hwnd, self._home, float(msg.get("ms") or _GLIDE_MS))
            return True

    def end(self, *, topmost: bool, wipe: bool = False) -> bool:
        """Back to the normal window in its old place."""
        with self._lock:
            self._show_hidden()
            if not self._hwnd:
                return False
            hwnd, self._hwnd = self._hwnd, 0
            self._begin(busy=False)
            self._api.move(hwnd, *self._home)
            phone = self._phone
        if wipe and phone:
            self._wipe(hwnd, phone, self._client_box(hwnd))
        with self._lock:
            self._api.set_region(hwnd, None)
            self._mica_on(hwnd)
            self._api.set_topmost(hwnd, topmost)
            return True

    # ---------------------------------------------------------------- stage
    def start_solo(self, msg: dict[str, Any]) -> bool:
        """Shrink the window to the stage rect `{x, y, w, h}` (CSS px of the page), without a frame.

        A still picture covers it until the page has drawn the new layout and calls `reveal`.
        """
        rect = msg.get("rect") or {}
        with self._lock:
            hwnd = self._get_hwnd() if self._api else 0
            if not hwnd or self._solo or self._hwnd or not self._api.is_shown(hwnd):
                return False
            box = bounds([shape_polygon(rect, float(msg.get("dpr") or 1.0))]) if rect else None
            if box is None:
                return False
            ox, oy = self._client_offset(hwnd)
            self._stage = (box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy)
            self._solo = hwnd
            self._begin(busy=False)
            self._full = self._api.window_rect(hwnd)
            self._mica_off(hwnd)
        self._wipe(hwnd, self._client_box(hwnd), self._stage)
        with self._lock:
            if self._solo != hwnd:
                return False
            x, y = self._full[:2]
            s = self._stage
            rect = (s[0] + x, s[1] + y, s[2] + x, s[3] + y)
            self._uncover = self._api.cover(rect)
            self._frame = self._api.remove_frame(hwnd, rect)
            self._api.set_region(hwnd, None)
            return True

    def end_solo(self, *, hide: bool = False, animate: bool = True) -> bool:
        """Frame and old place back, shown by `reveal`. `hide`: shown by `start`, which cuts it to the phone."""
        with self._lock:
            if not self._solo:
                return False
            hwnd = self._solo
            self._api.unminimize(hwnd)
            token = self._begin()
            now = self._api.window_rect(hwnd)
            x, y = self._full[:2]
            big = self._filled is not None or self._api.is_zoomed(hwnd)
            self._filled = None
        if animate and not hide and not big and self._frame is not None:
            self._run(_GLIDE_MS, lambda u: self._step(token, hwnd, now[:2], (self._stage[0] + x, self._stage[1] + y), u))
        with self._lock:
            if self._solo != hwnd:
                return False
            self._solo = 0
            self._begin(busy=False)
            frame, self._frame = self._frame, None
            if animate:
                if not hide:
                    r = self._api.window_rect(hwnd)
                    self._uncover = self._api.cover(r)
                    self._open_from = (r[0] - x, r[1] - y, r[2] - x, r[3] - y)
                self._api.set_region(hwnd, [_box((0, 0, 1, 1))])
                self._hidden = hwnd
                timer = threading.Timer(3.0, self._show_hidden)  # the page never answered
                timer.daemon = True
                timer.start()
            if frame is not None:
                self._api.restore_frame(hwnd, frame, self._full)
            if not animate:
                self._api.set_region(hwnd, None)
                self._mica_on(hwnd)
            return True

    def reveal(self) -> None:
        """The page has drawn the layout for the new window size."""
        with self._lock:
            hwnd, self._hidden = self._hidden, 0
            start, self._open_from = self._open_from, None
            uncover, self._uncover = self._uncover, None
            if hwnd and start:
                self._api.set_region(hwnd, [_box(start)])
            self._whole_stage()
        if hwnd and start:
            time.sleep(0.02 * self._speed)
        if uncover:
            uncover()
        if hwnd:
            if start:
                self._wipe(hwnd, start, self._client_box(hwnd))
            with self._lock:
                if not self._hwnd and not self._solo:
                    self._api.set_region(hwnd, None)
                    self._mica_on(hwnd)

    def drag_solo(self, msg: dict[str, Any]) -> None:
        """Move or resize the stage window with the cursor until the mouse button is released."""
        edge = str(msg.get("edge") or "")
        with self._lock:
            if not self._solo or self._frame is None or not (edge == "move" or (edge and set(edge) <= set("nsew"))):
                return
            hwnd = self._solo
            if self._filled is not None:
                return
            if edge == "move":
                self._api.system_move(hwnd)
                return
            if self._api.is_zoomed(hwnd):
                return
            start, (cx, cy) = self._api.window_rect(hwnd), self._api.cursor()
            scale = float(msg.get("dpr") or 1.0)
            min_w, min_h = (round(v * scale) for v in _SOLO_MIN)
            token = self._begin()
        self._follow(
            hwnd,
            token,
            lambda x, y: self._api.set_rect(hwnd, resize_rect(start, edge, x - cx, y - cy, min_w, min_h)),
            None,
            0.015,  # a new size costs the page a layout: once per screen frame
        )

    def solo_size(self, msg: dict[str, Any]) -> dict[str, bool]:
        """`to`: "full" / "max" switch that state, "normal" leaves full screen, nothing only asks. -> {full, max}"""
        to = msg.get("to")
        with self._lock:
            hwnd = self._solo
            if not hwnd or self._frame is None:
                return {"full": False, "max": False}
            self._whole_stage()
            rect = self._api.window_rect(hwnd)
            if self._filled is not None and rect != self._api.monitor_rect(rect):
                self._filled = None  # moved away by the system (Win+arrow, another screen)
            full, zoomed = self._filled is not None, self._api.is_zoomed(hwnd)
            if full and to in ("full", "max", "normal"):
                saved, self._filled = self._filled, None
                self._api.unfill(hwnd, saved)
                full, zoomed = False, self._api.is_zoomed(hwnd)
            elif to == "full":
                self._begin(busy=False)
                self._filled = self._api.fill(hwnd, self._api.monitor_rect(rect))
                full, zoomed = True, False
            elif to == "max":
                self._begin(busy=False)
                self._api.zoom(hwnd, not zoomed)
                zoomed = not zoomed
            return {"full": full, "max": zoomed}

    def refresh(self) -> None:
        """pywebview turns the backdrop on again when Windows preferences change; keep it off."""
        with self._lock:
            hwnd = self._hwnd or self._solo
            if hwnd and self._api.backdrop(hwnd) != _BACKDROP_NONE:
                self._api.set_backdrop(hwnd, _BACKDROP_NONE)

    # ---------------------------------------------------------------- helpers
    def _begin(self, *, busy: bool = True) -> int:
        self._op += 1
        self._busy = busy
        return self._op

    def _whole_stage(self) -> None:
        """Nothing may be cut off the stage window (asked again when it was shown or got another size)."""
        if self._solo and self._frame is not None and self._api.has_region(self._solo):
            self._api.set_region(self._solo, None)

    def _show_hidden(self) -> None:
        with self._lock:
            hwnd, self._hidden = self._hidden, 0
            if hwnd:
                self._api.set_region(hwnd, None)
                self._mica_on(hwnd)

    def _mica_off(self, hwnd: int) -> None:
        if self._mica is None:
            self._mica = self._api.backdrop(hwnd)
        self._api.set_backdrop(hwnd, _BACKDROP_NONE)

    def _mica_on(self, hwnd: int) -> None:
        if self._mica is not None:
            self._api.set_backdrop(hwnd, self._mica)
            self._mica = None

    def _run(self, ms: float, step: Callable[[float], bool | None]) -> None:
        """Call step(0..1) until it is done or returns False."""
        dur, t0 = ms * self._speed / 1000, time.perf_counter()
        while True:
            u = min(1.0, (time.perf_counter() - t0) / dur) if dur > 0 else 1.0
            if step(_ease(u)) is False or u >= 1:
                return
            time.sleep(0.007)

    def _wipe(self, hwnd: int, a: Rect, b: Rect) -> None:
        self._run(_WIPE_MS, lambda u: self._api.set_region(hwnd, [_box(_mix(a, b, u))]))

    def _step(self, token: int, hwnd: int, a: tuple[int, int], b: tuple[int, int], u: float) -> bool:
        with self._lock:
            if token != self._op:
                return False
            self._api.move(hwnd, round(a[0] + (b[0] - a[0]) * u), round(a[1] + (b[1] - a[1]) * u))
            return True

    def _glide(self, hwnd: int, to: tuple[int, int], ms: float, then: Callable[[], None] | None = None) -> None:
        token = self._begin()
        start = self._api.window_rect(hwnd)[:2]

        def work() -> None:
            self._run(ms, lambda u: self._step(token, hwnd, start, to, u))
            if then is not None:
                with self._lock:
                    if token == self._op:
                        self._busy = False
                        then()

        if self._speed:
            threading.Thread(target=work, name="amadeus-window-glide", daemon=True).start()
        else:
            work()

    def _follow(
        self,
        hwnd: int,
        token: int,
        place: Callable[[int, int], None],
        released: Callable[[], None] | None,
        every: float = 0.006,
    ) -> None:
        def work() -> None:
            last = None
            while True:
                down = self._api.button_down()
                with self._lock:
                    if token != self._op:
                        return
                    cur = self._api.cursor()
                    if cur != last:
                        last = cur
                        place(*cur)
                    if not down:
                        self._busy = False
                        if released is not None:
                            released()
                        return
                time.sleep(every)

        threading.Thread(target=work, name="amadeus-window-drag", daemon=True).start()

    def _settle(self) -> None:
        """Glide the phone back inside the screen when part of it is outside."""
        with self._lock:
            if not self._hwnd or self._phone is None or not self._api.is_shown(self._hwnd):
                return
            x, y = self._api.window_rect(self._hwnd)[:2]
            p = self._phone
            box = (p[0] + x, p[1] + y, p[2] + x, p[3] + y)
            dx, dy = keep_inside(box, self._api.work_area(box))
            if dx or dy:
                self._glide(self._hwnd, (x + dx, y + dy), _GLIDE_MS, self._settle)  # again: the lid may have moved on

    def _client_offset(self, hwnd: int) -> tuple[int, int]:
        r, c = self._api.window_rect(hwnd), self._api.client_origin(hwnd)
        return c[0] - r[0], c[1] - r[1]

    def _client_box(self, hwnd: int) -> Rect:
        (x, y), (w, h) = self._client_offset(hwnd), self._api.client_size(hwnd)
        return x, y, x + w, y + h

    def _polygons(self, hwnd: int, msg: dict[str, Any]) -> tuple[list[Any], list[Any]]:
        scale = float(msg.get("dpr") or 1.0)
        ox, oy = self._client_offset(hwnd)

        def polygons(key: str) -> list[list[tuple[int, int]]]:
            polys = (shape_polygon(s, scale) for s in msg.get(key) or [])
            return [[(x + ox, y + oy) for x, y in p] for p in polys if p]

        return polygons("shapes"), polygons("extra")
